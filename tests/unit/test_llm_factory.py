# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for agent/llm.py — multi-provider LLM factory."""

from __future__ import annotations

import json
import subprocess
import sys
from unittest.mock import MagicMock, patch

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from openai import AsyncOpenAI

import agent.llm as agent_llm
from agent.llm import (
    ALLOWED_PROVIDERS,
    BYOK_ONLY_PROVIDERS,
    _cache_key,
    clear_llm_cache,
    create_llm,
    create_llm_from_config,
    extract_usage,
    get_llm_for_request,
    reset_llm,
)

# ─── Helpers ──────────────────────────────────────────────────────────────────


def _make_settings(**overrides):
    defaults = dict(
        agent_provider="openai",
        agent_model="gpt-4o-mini",
        agent_max_tokens=4096,
        agent_temperature=0.0,
        openai_api_key="test-openai-key",
        google_api_key="test-google-key",
        openrouter_api_key="test-openrouter-key",
    )
    defaults.update(overrides)
    return MagicMock(**defaults)


# ─── create_llm dispatch ─────────────────────────────────────────────────────


class TestCreateLlm:
    def test_anthropic_provider_is_retired(self):
        settings = _make_settings(agent_provider="anthropic")
        with pytest.raises(ValueError, match="Unknown agent_provider 'anthropic'"):
            create_llm(settings)

    def test_openai_provider(self):
        settings = _make_settings(agent_provider="openai", agent_model="gpt-4o-mini")
        with patch("agent.llm.ChatOpenAI") as MockCls:
            llm = create_llm(settings)
            MockCls.assert_called_once_with(
                model="gpt-4o-mini",
                max_tokens=4096,
                temperature=0.0,
                api_key="test-openai-key",
            )
            assert llm is MockCls.return_value

    def test_google_provider(self):
        settings = _make_settings(agent_provider="google", agent_model="gemini-2.0-flash")
        with patch("agent.llm.ChatGoogleGenerativeAI") as MockCls:
            llm = create_llm(settings)
            MockCls.assert_called_once_with(
                model="gemini-2.0-flash",
                max_tokens=4096,
                temperature=0.0,
                google_api_key="test-google-key",
            )
            assert llm is MockCls.return_value

    def test_openrouter_provider(self):
        settings = _make_settings(
            agent_provider="openrouter",
            agent_model="mistral/mistral-7b-instruct",
            openrouter_api_key="test-openrouter-key",
        )
        with patch("agent.llm.ChatOpenRouter") as MockCls:
            llm = create_llm(settings)
            call_kwargs = MockCls.call_args[1]
            assert call_kwargs["base_url"] == "https://openrouter.ai/api/v1"
            assert call_kwargs["api_key"] == "test-openrouter-key"
            assert "model_kwargs" not in call_kwargs
            assert llm is MockCls.return_value

    def test_openrouter_deepseek_model_does_not_restrict_provider_routing(self):
        settings = _make_settings(
            agent_provider="openrouter",
            agent_model="deepseek/deepseek-v4-flash",
            openrouter_api_key="test-openrouter-key",
        )
        with patch("agent.llm.ChatOpenRouter") as MockCls:
            create_llm(settings)
            call_kwargs = MockCls.call_args[1]
            assert "extra_body" not in call_kwargs

    def test_unknown_provider_raises_value_error(self):
        settings = _make_settings(agent_provider="cohere")
        with pytest.raises(ValueError, match="Unknown agent_provider 'cohere'"):
            create_llm(settings)

    def test_provider_is_case_insensitive(self):
        settings = _make_settings(agent_provider="OPENAI")
        with patch("agent.llm.ChatOpenAI") as MockCls:
            create_llm(settings)
            MockCls.assert_called_once()

    def test_empty_api_key_passes_none(self):
        settings = _make_settings(agent_provider="openai", openai_api_key="")
        with patch("agent.llm.ChatOpenAI") as MockCls:
            create_llm(settings)
            MockCls.assert_called_once_with(
                model="gpt-4o-mini",
                max_tokens=4096,
                temperature=0.0,
                api_key=None,
            )


# ─── extract_usage normalisation ─────────────────────────────────────────────


class TestExtractUsage:
    def test_anthropic_format(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {"input_tokens": 100, "output_tokens": 50}
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 100,
            "tokens_out": 50,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_openai_legacy_format(self):
        """LangChain older versions may pass prompt_tokens/completion_tokens."""
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {"prompt_tokens": 200, "completion_tokens": 75}
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 200,
            "tokens_out": 75,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_normalised_format_preferred(self):
        """When both formats present, input_tokens/output_tokens wins."""
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {
            "input_tokens": 100,
            "output_tokens": 50,
            "prompt_tokens": 999,
            "completion_tokens": 999,
        }
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 100,
            "tokens_out": 50,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_cache_token_fields_extracted(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_input_tokens": 90,
            "cache_creation_input_tokens": 10,
        }
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result["cache_read_input_tokens"] == 90
        assert result["cache_creation_input_tokens"] == 10
        assert result["finish_reason"] == "stop"

    def test_openai_cached_tokens_mapped(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {
            "input_tokens": 120,
            "output_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 80},
        }
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result["cache_read_input_tokens"] == 80
        assert result["finish_reason"] == "stop"

    def test_missing_usage_metadata(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = None
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_no_usage_metadata_attr(self):
        msg = MagicMock(spec=AIMessage, spec_set=False)
        del msg.usage_metadata  # Simulate missing attribute entirely
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_empty_usage_metadata(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {}
        msg.response_metadata = {}
        result = extract_usage(msg)
        assert result == {
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "finish_reason": "stop",
        }

    def test_finish_reason_extracted(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {"input_tokens": 1, "output_tokens": 2}
        msg.response_metadata = {"finish_reason": "length"}
        result = extract_usage(msg)
        assert result["finish_reason"] == "length"

    def test_stop_reason_fallback(self):
        msg = MagicMock(spec=AIMessage)
        msg.usage_metadata = {"input_tokens": 1, "output_tokens": 2}
        msg.response_metadata = {"stop_reason": "max_tokens"}
        result = extract_usage(msg)
        assert result["finish_reason"] == "max_tokens"


# ─── Singleton (get_llm / reset_llm) ─────────────────────────────────────────


class TestSingleton:
    def setup_method(self):
        reset_llm()

    def teardown_method(self):
        reset_llm()

    def test_get_llm_returns_same_instance(self):
        from agent.llm import get_llm

        with patch("agent.llm.create_llm") as mock_create:
            mock_create.return_value = MagicMock()
            a = get_llm()
            b = get_llm()
            assert a is b
            mock_create.assert_called_once()

    def test_reset_llm_clears_cache(self):
        from agent.llm import get_llm

        with patch("agent.llm.create_llm") as mock_create:
            mock_create.side_effect = lambda: MagicMock()
            a = get_llm()
            reset_llm()
            b = get_llm()
            assert a is not b
            assert mock_create.call_count == 2


# ─── Per-request LLM (Phase 2) ───────────────────────────────────────────────


def _make_config(**overrides) -> dict:
    defaults = {
        "provider": "anthropic",
        "model": "claude-haiku-4-5-20251001",
        "api_key": "sk-test-key-12345",
        "api_base": None,
        "max_tokens": 4096,
        "temperature": 0.0,
        "timeout_seconds": 120,
    }
    defaults.update(overrides)
    return defaults


class TestAllowedProviders:
    def test_contains_expected(self):
        assert "anthropic" not in ALLOWED_PROVIDERS
        assert "anthropic" in BYOK_ONLY_PROVIDERS
        assert "openai" in ALLOWED_PROVIDERS
        assert "google" in ALLOWED_PROVIDERS
        assert "openrouter" in ALLOWED_PROVIDERS

    def test_rejects_unknown(self):
        assert "mistral" not in ALLOWED_PROVIDERS

    def test_cache_key_includes_byok_status(self):
        byok_key = _cache_key("anthropic", "claude-sonnet", "same-key", is_byok=True)
        shared_key = _cache_key("anthropic", "claude-sonnet", "same-key", is_byok=False)
        assert byok_key != shared_key


class TestCreateLlmFromConfig:
    def test_anthropic_is_retired(self):
        with pytest.raises(ValueError, match="Unknown provider 'anthropic'"):
            create_llm_from_config(_make_config(provider="anthropic"))

    def test_anthropic_sdk_not_imported_at_module_import(self):
        code = "import sys, agent.llm; assert 'langchain_anthropic' not in sys.modules"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr

    def test_anthropic_missing_package_fails_at_use(self, monkeypatch):
        monkeypatch.setattr(agent_llm, "ChatAnthropic", None)
        monkeypatch.setitem(sys.modules, "langchain_anthropic", None)
        config = _make_config(provider="anthropic", is_byok=True)
        with pytest.raises(RuntimeError, match="langchain-anthropic is not installed"):
            create_llm_from_config(config)

    @patch("agent.llm.ChatAnthropic")
    def test_anthropic_byok(self, mock_cls):
        config = _make_config(provider="anthropic", is_byok=True)
        result = create_llm_from_config(config)
        mock_cls.assert_called_once_with(
            model="claude-haiku-4-5-20251001",
            max_tokens=4096,
            temperature=0.0,
            api_key="sk-test-key-12345",
            base_url="https://api.anthropic.com",
            timeout=120,
        )
        assert result is mock_cls.return_value

    def test_anthropic_real_client_honours_timeout_and_fixed_endpoint(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_URL", "https://proxy.example.com")
        config = _make_config(provider="anthropic", is_byok=True, timeout_seconds=19)
        client = create_llm_from_config(config)
        assert client.anthropic_api_url == "https://api.anthropic.com"
        assert client.default_request_timeout == 19

    def test_anthropic_byok_requires_api_key(self):
        config = _make_config(provider="anthropic", is_byok=True, api_key="")
        with pytest.raises(ValueError, match="non-empty BYOK API key"):
            create_llm_from_config(config)

    async def test_anthropic_byok_sdk_tool_round_trip(self):
        requests = []
        # Newer Anthropic SDKs use httpx2; the mock must match the installed SDK.
        sdk_httpx = httpx2 if issubclass(DefaultAsyncHttpxClient, httpx2.AsyncClient) else httpx

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            assert {"thinking_level", "thinking_budget", "thinking", "reasoning_effort", "reasoning", "extra_body"}.isdisjoint(
                body
            )
            assert "effort" not in body.get("output_config", {})
            assert body["temperature"] == 0.0
            assert request.url.host == "api.anthropic.com"
            # anthropic<2 sends x-api-key; anthropic>=2 sends api_key as a Bearer token.
            assert (
                request.headers.get("x-api-key") == "test-org-key"
                or request.headers.get("authorization") == "Bearer test-org-key"
            )
            first_turn = len(requests) == 1
            content = (
                [{"type": "tool_use", "id": "tool_1", "name": "lookup", "input": {"symbol": "USDC"}}]
                if first_turn
                else [{"type": "text", "text": "USDC balance is 5."}]
            )
            return sdk_httpx.Response(
                200,
                json={
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-4-6",
                    "content": content,
                    "stop_reason": "tool_use" if first_turn else "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 12, "output_tokens": 8},
                },
            )

        config = _make_config(is_byok=True, model="claude-sonnet-4-6", api_key="test-org-key", reasoning_effort="high")
        client = create_llm_from_config(config)
        async with DefaultAsyncHttpxClient(transport=sdk_httpx.MockTransport(respond)) as http_client:
            client._async_client = AsyncAnthropic(
                api_key=config["api_key"], base_url=client.anthropic_api_url, http_client=http_client
            )
            bound = client.bind_tools(
                [
                    {
                        "name": "lookup",
                        "description": "Look up a balance.",
                        "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
                    }
                ]
            )
            messages = [SystemMessage(content="Answer using tools."), HumanMessage(content="USDC balance?")]
            response = await bound.ainvoke(messages)
            assert response.tool_calls[0]["name"] == "lookup"
            assert response.tool_calls[0]["args"] == {"symbol": "USDC"}
            result = await bound.ainvoke([*messages, response, ToolMessage(content="5", tool_call_id="tool_1")])
        assert result.content == "USDC balance is 5."
        assert requests[0]["tools"][0]["name"] == "lookup"
        assert requests[1]["messages"][-1]["content"][0]["type"] == "tool_result"
        assert extract_usage(result)["tokens_in"] == 12

    @patch("agent.llm.ChatOpenAI")
    def test_openai(self, mock_cls):
        mock_cls.return_value = MagicMock()
        config = _make_config(provider="openai", model="gpt-4o-mini")
        result = create_llm_from_config(config)
        assert result is mock_cls.return_value

    @patch("agent.llm.ChatOpenAI")
    def test_openai_with_base_url(self, mock_cls):
        mock_cls.return_value = MagicMock()
        config = _make_config(
            provider="openai",
            model="llama3",
            api_base="http://gpu.example.com:8000/v1",
        )
        create_llm_from_config(config)
        call_kwargs = mock_cls.call_args[1]
        assert call_kwargs["base_url"] == "http://gpu.example.com:8000/v1"

    @patch("agent.llm.ChatGoogleGenerativeAI")
    def test_google(self, mock_cls):
        mock_cls.return_value = MagicMock()
        config = _make_config(provider="google", model="gemini-2.0-flash")
        result = create_llm_from_config(config)
        assert result is mock_cls.return_value

    def test_invalid_provider_raises(self):
        config = _make_config(provider="mistral")
        with pytest.raises(ValueError, match="Unknown provider"):
            create_llm_from_config(config)

    @patch("agent.llm.ChatOpenRouter")
    def test_openrouter(self, mock_cls):
        mock_cls.return_value = MagicMock()
        config = _make_config(
            provider="openrouter",
            model="mistralai/mistral-7b-instruct",
            api_key="sk-or-test",
            api_base=None,
        )
        create_llm_from_config(config)
        call_kwargs = mock_cls.call_args[1]
        assert call_kwargs["base_url"] == "https://openrouter.ai/api/v1"
        assert "model_kwargs" not in call_kwargs

    @patch("agent.llm.ChatOpenRouter")
    def test_openrouter_deepseek_model_does_not_pin_providers(self, mock_cls):
        """DeepSeek provider eligibility is delegated to OpenRouter's API-key policy."""
        mock_cls.return_value = MagicMock()
        config = _make_config(
            provider="openrouter",
            model="deepseek/deepseek-v4-flash",
            api_key="sk-or-test",
            api_base=None,
        )
        create_llm_from_config(config)
        call_kwargs = mock_cls.call_args[1]
        assert call_kwargs["base_url"] == "https://openrouter.ai/api/v1"
        assert "extra_body" not in call_kwargs

    @patch("agent.llm.ChatOpenRouter")
    def test_openrouter_custom_base_url(self, mock_cls):
        """An explicit api_base overrides the OpenRouter default."""
        mock_cls.return_value = MagicMock()
        config = _make_config(
            provider="openrouter",
            model="openai/gpt-4o",
            api_key="sk-or-test",
            api_base="https://custom.proxy.example.com/v1",
        )
        create_llm_from_config(config)
        call_kwargs = mock_cls.call_args[1]
        assert call_kwargs["base_url"] == "https://custom.proxy.example.com/v1"


class TestProviderThinking:
    @pytest.mark.parametrize("factory", ["global", "request"])
    @pytest.mark.parametrize(
        ("model", "effort", "expected"),
        [
            ("gemini-3.8-flash", "none", {"thinking_level": "LOW"}),
            ("gemini-3.8-flash", "minimal", {"thinking_level": "LOW"}),
            ("gemini-3.8-flash", "low", {"thinking_level": "LOW"}),
            ("gemini-3.8-flash", "medium", {"thinking_level": "MEDIUM"}),
            ("gemini-3.8-flash", "high", {"thinking_level": "HIGH"}),
            ("models/gemini-3.8-flash", "none", {"thinking_level": "LOW"}),
            ("gemini-4-argon", "minimal", {"thinking_level": "LOW"}),
            ("gemini-3.6-flash", "none", {"thinking_level": "MINIMAL"}),
            ("gemini-3-flash-preview", "minimal", {"thinking_level": "MINIMAL"}),
            ("gemini-3.1-pro-preview", "none", {"thinking_level": "LOW"}),
            ("gemini-3.1-pro-preview", "medium", {"thinking_level": "MEDIUM"}),
            ("gemini-3.1-flash-lite", "none", {"thinking_level": "MINIMAL"}),
            ("gemini-3.1-flash-lite-image", "low", {"thinking_level": "HIGH"}),
            ("gemini-2.5-pro", "none", {"thinking_budget": 128}),
            # gemini-2.5-flash is served as gemini-3.5-flash-lite: budget 0 is
            # rejected upstream, so the default (minimal) thinking is retained.
            ("gemini-2.5-flash", "none", {}),
            ("gemini-2.5-flash-lite", "none", {"thinking_budget": 0}),
            ("gemini-2.5-flash", "high", {}),
            ("gemini-2.0-flash", "none", {}),
            ("gemini-99-flash", "minimal", {}),
            ("gemini-3.8-flash-custom", "none", {}),
            ("gemini-3.8-flash", None, {}),
        ],
    )
    def test_google_sdk_request_obeys_model_capabilities(self, factory, model, effort, expected):
        settings = _make_settings(
            agent_provider="google",
            agent_model=model,
            model_reasoning_effort={f"google:{model}": effort} if effort else {},
        )
        with patch("agent.llm.get_settings", return_value=settings):
            if factory == "global":
                client = create_llm(settings)
            else:
                client = create_llm_from_config(_make_config(provider="google", model=model))
        request = client._prepare_request([HumanMessage(content="Reply OK")])
        thinking = request["config"].thinking_config
        assert (thinking.model_dump(mode="json", exclude_none=True) if thinking else {}) == expected

    def test_google_request_effort_overrides_operator_default(self):
        settings = _make_settings(model_reasoning_effort={"google:gemini-3.8-flash": "high"})
        with patch("agent.llm.get_settings", return_value=settings):
            client = create_llm_from_config(_make_config(provider="google", model="gemini-3.8-flash", reasoning_effort=" NONE "))
        request = client._prepare_request([HumanMessage(content="Reply OK")])
        assert request["config"].thinking_config.model_dump(mode="json", exclude_none=True) == {"thinking_level": "LOW"}

    @pytest.mark.parametrize(
        ("provider", "model"),
        [("openai", "gpt-4o-mini"), ("openrouter", "deepseek/deepseek-v4-flash")],
    )
    async def test_openai_compatible_wire_reasoning_is_provider_specific(self, provider, model):
        def respond(request):
            body = json.loads(request.content)
            assert {"thinking_level", "thinking_budget", "thinking", "reasoning_effort", "extra_body"}.isdisjoint(body)
            assert "effort" not in body.get("output_config", {})
            if provider == "openrouter":
                assert body["reasoning"] == {"effort": "high"}
            else:
                assert "reasoning" not in body
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": model,
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "Reply complete."}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
                },
            )

        client = create_llm_from_config(_make_config(provider=provider, model=model, reasoning_effort="high"))
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client,
            AsyncOpenAI(api_key="test-openai-key", base_url=client.openai_api_base, http_client=http_client) as sdk_client,
        ):
            client.root_async_client = sdk_client
            client.async_client = sdk_client.chat.completions
            response = await client.ainvoke([HumanMessage(content="Reply OK")])
        assert response.content == "Reply complete."

    @pytest.mark.parametrize("effort", ["none", "minimal"])
    async def test_google_async_generation_no_longer_sends_rejected_minimal(self, effort):
        from google import genai
        from google.genai import types

        def respond(request):
            body = json.loads(request.content)
            thinking = types.ThinkingConfig.model_validate(body["generationConfig"]["thinkingConfig"])
            if thinking.thinking_level == types.ThinkingLevel.MINIMAL:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": 400,
                            "status": "INVALID_ARGUMENT",
                            "message": "Thinking level MINIMAL is not supported for this model.",
                        }
                    },
                )
            assert thinking.thinking_level == types.ThinkingLevel.LOW
            assert thinking.thinking_budget is None
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"role": "model", "parts": [{"text": "Synthesis complete."}]}, "finishReason": "STOP"}
                    ],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4, "totalTokenCount": 14},
                },
            )

        client = create_llm_from_config(_make_config(provider="google", model="gemini-3.8-flash", reasoning_effort=effort))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
            sdk_client = genai.Client(api_key="test-google-key", http_options=types.HttpOptions(httpx_async_client=http_client))
            client.client = sdk_client
            try:
                response = await client.ainvoke([HumanMessage(content="Summarize the tool result.")])
            finally:
                await sdk_client.aio.aclose()
                sdk_client.close()
        assert response.content == "Synthesis complete."


class TestCacheKey:
    def test_deterministic(self):
        k1 = _cache_key("anthropic", "claude-haiku-4-5-20251001", "sk-123")
        k2 = _cache_key("anthropic", "claude-haiku-4-5-20251001", "sk-123")
        assert k1 == k2

    def test_different_keys_differ(self):
        k1 = _cache_key("anthropic", "claude-haiku-4-5-20251001", "sk-123")
        k2 = _cache_key("anthropic", "claude-haiku-4-5-20251001", "sk-456")
        assert k1 != k2

    def test_never_contains_raw_key(self):
        key = _cache_key("anthropic", "model", "super-secret-api-key")
        assert "super-secret-api-key" not in key

    def test_is_16_chars(self):
        key = _cache_key("a", "b", "c")
        assert len(key) == 16

    def test_client_configuration_changes_key(self):
        base = _cache_key("openrouter", "model", "key", max_tokens=4096, reasoning_effort="low")
        larger = _cache_key("openrouter", "model", "key", max_tokens=8192, reasoning_effort="low")
        unbounded = _cache_key("openrouter", "model", "key", max_tokens=4096)
        assert len({base, larger, unbounded}) == 3


class TestGetLlmForRequest:
    def setup_method(self):
        clear_llm_cache()

    def teardown_method(self):
        clear_llm_cache()

    @patch("agent.llm.ChatAnthropic")
    def test_cached_anthropic_byok_cannot_satisfy_shared_config(self, mock_cls):
        config = _make_config(is_byok=True)
        get_llm_for_request(config)
        with pytest.raises(ValueError, match="Unknown provider"):
            get_llm_for_request({**config, "is_byok": False})
        mock_cls.assert_called_once()

    @patch("agent.llm.ChatAnthropic")
    def test_anthropic_timeout_change_builds_new_client(self, mock_cls):
        mock_cls.side_effect = [MagicMock(), MagicMock()]
        config = _make_config(is_byok=True, timeout_seconds=19)
        first = get_llm_for_request(config)
        second = get_llm_for_request({**config, "timeout_seconds": 25})
        assert first is not second
        assert mock_cls.call_args.kwargs["timeout"] == 25

    @patch("agent.llm.get_llm")
    def test_none_config_falls_back_to_singleton(self, mock_get_llm):
        mock_get_llm.return_value = MagicMock()
        result = get_llm_for_request(None)
        assert result is mock_get_llm.return_value

    @patch("agent.llm.create_llm_from_config")
    def test_config_creates_new_llm(self, mock_create):
        mock_create.return_value = MagicMock()
        config = _make_config()
        result = get_llm_for_request(config)
        assert result is mock_create.return_value

    @patch("agent.llm.create_llm_from_config")
    def test_identical_configs_cached(self, mock_create):
        mock_llm = MagicMock()
        mock_create.return_value = mock_llm
        config = _make_config()

        r1 = get_llm_for_request(config)
        r2 = get_llm_for_request(config)

        assert r1 is r2
        assert mock_create.call_count == 1

    @patch("agent.llm.create_llm_from_config")
    def test_different_configs_not_cached(self, mock_create):
        mock_create.side_effect = [MagicMock(), MagicMock()]
        c1 = _make_config(provider="anthropic")
        c2 = _make_config(provider="openai", model="gpt-4o-mini", api_key="sk-other")

        r1 = get_llm_for_request(c1)
        r2 = get_llm_for_request(c2)

        assert r1 is not r2
        assert mock_create.call_count == 2

    @patch("agent.llm.create_llm_from_config")
    def test_different_token_or_reasoning_config_not_cached(self, mock_create):
        mock_create.side_effect = [MagicMock(), MagicMock(), MagicMock()]
        base = _make_config(max_tokens=4096, reasoning_effort="low")
        larger = _make_config(max_tokens=8192, reasoning_effort="low")
        unbounded = _make_config(max_tokens=4096, reasoning_effort=None)

        results = [get_llm_for_request(config) for config in (base, larger, unbounded)]

        assert len({id(result) for result in results}) == 3
        assert mock_create.call_count == 3


class TestReasoningEffortValidation:
    def test_normalises_and_allows_none(self):
        from agent.llm import validate_model_reasoning_effort, validate_reasoning_effort

        assert validate_reasoning_effort(None) is None
        assert validate_reasoning_effort("") is None
        assert validate_reasoning_effort(" High ") == "high"
        assert validate_model_reasoning_effort({"Google:gemini-3.8-flash": "LOW"}) == {"google:gemini-3.8-flash": "low"}

    @pytest.mark.parametrize(
        "efforts",
        [
            {"openrouter:a/b": "max"},
            {"a/b": "low"},
            {"anthropic:claude": "low"},
            {f"openai:m{i}": "low" for i in range(51)},
        ],
    )
    def test_rejects_invalid_maps(self, efforts):
        from agent.llm import validate_model_reasoning_effort

        with pytest.raises(ValueError):
            validate_model_reasoning_effort(efforts)

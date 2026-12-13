# Teardrop Hard Rules

- Money is integer minor units (USDC atomic: 1_000_000 = $1). Never use float for money; use BIGINT/decimal for math.
- Migration prefixes must be unique and chosen from the live `migrations/versions/`; confirm with `scripts/check_migration_prefixes.py`.
- Mocked suites (`tests/unit/`, `tests/api/`) use `-n auto --dist load`. Integration uses `-n 0` with a disposable DB only. Never export a real `DATABASE_URL`/Neon DSN into the test shell.
- Paid research runs require a dry-run with matching `--expect-revision`, `--expect-manifest-sha256`, and `--expect-evidence-dirty`; never auto-`--force` or retry a paid call.
- Treat live source, tests, and migrations as ground truth. `AGENTS.md` and `docs/research/` are navigation aids, not facts.

-- Migration 131: remove the X (Twitter) broadcast feature
-- Domain: scheduling / publishing
-- Invariant: callback_format returns to ('json', 'text'); legacy 'x' schedules become inert
-- because migration 106 required their callback_url to be NULL. The audit ledger is dropped.

DO $$
BEGIN
    UPDATE scheduled_runs
    SET callback_format = 'json'
    WHERE callback_format = 'x';

    ALTER TABLE scheduled_runs
        DROP CONSTRAINT IF EXISTS scheduled_runs_x_sink_chk;

    ALTER TABLE scheduled_runs
        DROP CONSTRAINT IF EXISTS scheduled_runs_callback_format_chk;

    ALTER TABLE scheduled_runs
        ADD CONSTRAINT scheduled_runs_callback_format_chk
        CHECK (callback_format IN ('json', 'text'));
END $$;

DROP TABLE IF EXISTS x_broadcasts;

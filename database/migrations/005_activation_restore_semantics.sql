BEGIN;

ALTER TABLE activation_budget_event
    ADD COLUMN IF NOT EXISTS reconstruction_replay boolean NOT NULL DEFAULT true;
ALTER TABLE activation_budget_event
    ADD COLUMN IF NOT EXISTS provider_spend_during_restore_usd numeric(14,8) NOT NULL DEFAULT 0
    CHECK (provider_spend_during_restore_usd = 0);

INSERT INTO schema_versions(version) VALUES (5) ON CONFLICT DO NOTHING;
COMMIT;

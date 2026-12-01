BEGIN;

CREATE TABLE IF NOT EXISTS activation_budget_event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_key text NOT NULL UNIQUE,
    run_id text NOT NULL,
    provider text NOT NULL,
    reservation_id text NOT NULL,
    units integer NOT NULL CHECK (units > 0),
    reserved_cost_usd numeric(14,8) NOT NULL CHECK (reserved_cost_usd >= 0),
    settled_cost_usd numeric(14,8) NOT NULL CHECK (settled_cost_usd >= 0),
    settlement text NOT NULL,
    replayed_accounting boolean NOT NULL DEFAULT false,
    provider_requests integer NOT NULL DEFAULT 0 CHECK (provider_requests >= 0),
    new_provider_expenditure boolean NOT NULL DEFAULT false,
    cost_basis text NOT NULL,
    source_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    imported_at timestamptz NOT NULL DEFAULT now(),
    CHECK (settlement IN ('prior_accounted','conservative_charge','settled'))
);

CREATE INDEX IF NOT EXISTS idx_activation_budget_event_run_provider
    ON activation_budget_event(run_id, provider, imported_at);

INSERT INTO schema_versions(version) VALUES (3) ON CONFLICT DO NOTHING;
COMMIT;

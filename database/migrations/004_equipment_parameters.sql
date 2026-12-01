BEGIN;

CREATE TABLE IF NOT EXISTS equipment_parameter (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    equipment_listing_id uuid NOT NULL REFERENCES equipment_listing(id),
    canonical_parameter text NOT NULL,
    quantity_kind text NOT NULL,
    subject_component text NOT NULL,
    original_term text NOT NULL,
    original_value jsonb NOT NULL,
    normalized_value jsonb,
    comparison_operator text,
    conditions jsonb NOT NULL DEFAULT '{}'::jsonb,
    verification_state text NOT NULL DEFAULT 'candidate',
    evidence_id uuid REFERENCES evidence(id),
    UNIQUE NULLS NOT DISTINCT (equipment_listing_id, canonical_parameter, evidence_id),
    CHECK (verification_state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence'))
);

CREATE INDEX IF NOT EXISTS idx_equipment_parameter_lookup
    ON equipment_parameter(equipment_listing_id, canonical_parameter);

INSERT INTO schema_versions(version) VALUES (4) ON CONFLICT DO NOTHING;
COMMIT;

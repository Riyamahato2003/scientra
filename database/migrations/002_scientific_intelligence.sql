BEGIN;

CREATE TABLE IF NOT EXISTS source_registry (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_key text NOT NULL UNIQUE,
    name text NOT NULL,
    source_type text NOT NULL,
    access_status text NOT NULL DEFAULT 'unknown',
    rights_status text NOT NULL DEFAULT 'unknown',
    allowed_use text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (access_status IN ('unknown','public','authorized','restricted','challenge','unavailable'))
);
CREATE TABLE IF NOT EXISTS source_snapshot (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL REFERENCES source_registry(id),
    source_url text NOT NULL,
    canonical_url text,
    source_date date,
    source_date_precision text,
    retrieved_at timestamptz,
    retrieval_date date,
    retrieval_date_precision text,
    content_hash text,
    locator text,
    excerpt text,
    extraction_status text NOT NULL DEFAULT 'unknown',
    access_status text NOT NULL DEFAULT 'unknown',
    allowed_use text,
    provenance jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    access_scope text NOT NULL DEFAULT 'public',
    CHECK (access_scope IN ('public','manufacturer_private','customer_private')),
    UNIQUE (source_id, source_url, content_hash, locator)
);
CREATE TABLE IF NOT EXISTS retrieval_attempt (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid REFERENCES source_registry(id),
    requested_url text,
    canonical_url text,
    route text NOT NULL,
    attempted_at timestamptz NOT NULL,
    status_code integer,
    outcome text NOT NULL,
    retryable boolean,
    error_code text,
    safe_fingerprint text,
    provenance jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid REFERENCES source_registry(id),
    snapshot_id uuid REFERENCES source_snapshot(id),
    evidence_key text UNIQUE,
    evidence_type text NOT NULL,
    directness text NOT NULL DEFAULT 'unknown',
    source_url text,
    canonical_url text,
    retrieval_route text,
    retrieved_at timestamptz,
    retrieval_date date,
    retrieval_date_precision text,
    content_hash text,
    locator text,
    excerpt text,
    observed_at timestamptz,
    source_date date,
    source_date_precision text,
    access_status text NOT NULL DEFAULT 'unknown',
    allowed_use text,
    access_scope text NOT NULL DEFAULT 'public',
    provenance jsonb NOT NULL DEFAULT '{}'::jsonb,
    CHECK (directness IN ('direct','provider_mediated','indexed','unknown')),
    CHECK (access_scope IN ('public','manufacturer_private','customer_private'))
);
CREATE TABLE IF NOT EXISTS claim (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_key text NOT NULL UNIQUE,
    subject_type text NOT NULL,
    subject_id uuid,
    predicate text NOT NULL,
    object_value jsonb,
    fact_or_inference text NOT NULL DEFAULT 'fact',
    state text NOT NULL DEFAULT 'candidate',
    temporal_start date,
    temporal_end date,
    scope text NOT NULL DEFAULT 'public',
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (fact_or_inference IN ('fact','inference')),
    CHECK (state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence')),
    CHECK (scope IN ('public','manufacturer_private','customer_private'))
);
CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_id uuid NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    evidence_id uuid NOT NULL REFERENCES evidence(id),
    support_role text NOT NULL DEFAULT 'supports',
    PRIMARY KEY (claim_id, evidence_id, support_role),
    CHECK (support_role IN ('supports','contradicts','context'))
);
CREATE TABLE IF NOT EXISTS verification (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id uuid NOT NULL REFERENCES claim(id),
    decision text NOT NULL,
    verifier_type text NOT NULL,
    verified_at timestamptz NOT NULL,
    rationale text,
    evidence_set jsonb NOT NULL DEFAULT '[]'::jsonb,
    CHECK (decision IN ('confirmed','incorrect','unresolved','conflicted','insufficient_evidence'))
);

CREATE TABLE IF NOT EXISTS researcher (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_key text UNIQUE,
    display_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS researcher_identifier (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    researcher_id uuid NOT NULL REFERENCES researcher(id),
    scheme text NOT NULL,
    value text NOT NULL,
    source_evidence_id uuid REFERENCES evidence(id),
    verified boolean NOT NULL DEFAULT false,
    UNIQUE (scheme, value)
);
CREATE TABLE IF NOT EXISTS identity_link (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    left_type text NOT NULL,
    left_key text NOT NULL,
    right_type text NOT NULL,
    right_key text NOT NULL,
    decision text NOT NULL,
    basis jsonb NOT NULL DEFAULT '{}'::jsonb,
    decided_at timestamptz,
    UNIQUE (left_type, left_key, right_type, right_key),
    CHECK (decision IN ('proposed','confirmed','rejected','conflicting'))
);
CREATE TABLE IF NOT EXISTS institution (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    institution_key text NOT NULL UNIQUE,
    display_name text NOT NULL,
    country_code char(2),
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS institution_identifier (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    institution_id uuid NOT NULL REFERENCES institution(id),
    scheme text NOT NULL,
    value text NOT NULL,
    UNIQUE (scheme, value)
);
CREATE TABLE IF NOT EXISTS affiliation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    researcher_id uuid NOT NULL REFERENCES researcher(id),
    institution_id uuid NOT NULL REFERENCES institution(id),
    role text,
    valid_from date,
    valid_to date,
    temporal_scope text NOT NULL DEFAULT 'unknown',
    evidence_id uuid REFERENCES evidence(id),
    CHECK (temporal_scope IN ('current','historical','publication_time','unknown')),
    UNIQUE NULLS NOT DISTINCT (researcher_id, institution_id, role, valid_from, valid_to, temporal_scope, evidence_id)
);
CREATE TABLE IF NOT EXISTS publication (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_key text NOT NULL UNIQUE,
    title text NOT NULL,
    publication_date date,
    date_precision text,
    doi text,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS authorship (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_id uuid NOT NULL REFERENCES publication(id),
    researcher_id uuid REFERENCES researcher(id),
    author_name text NOT NULL,
    position integer,
    raw_affiliation text,
    evidence_id uuid REFERENCES evidence(id),
    UNIQUE (publication_id, author_name, position)
);
CREATE TABLE IF NOT EXISTS technique (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_name text NOT NULL UNIQUE,
    registry_version text NOT NULL DEFAULT '1'
);
CREATE TABLE IF NOT EXISTS technique_alias (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    technique_id uuid NOT NULL REFERENCES technique(id),
    alias text NOT NULL,
    relation text NOT NULL DEFAULT 'exact_synonym',
    evidence_id uuid REFERENCES evidence(id),
    UNIQUE (alias, technique_id),
    CHECK (relation IN ('exact_synonym','abbreviation','narrower','broader','related','complementary','distinct'))
);
CREATE TABLE IF NOT EXISTS technique_relation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_technique_id uuid NOT NULL REFERENCES technique(id),
    target_technique_id uuid NOT NULL REFERENCES technique(id),
    relation text NOT NULL,
    evidence_id uuid REFERENCES evidence(id),
    CHECK (source_technique_id <> target_technique_id),
    CHECK (relation IN ('narrower','broader','related','complementary','distinct'))
);
CREATE TABLE IF NOT EXISTS research_method (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_id uuid NOT NULL REFERENCES publication(id),
    technique_id uuid REFERENCES technique(id),
    original_term text NOT NULL,
    experimental_role text NOT NULL DEFAULT 'unknown',
    method_context text,
    material_or_specimen text,
    attribution text,
    verification_state text NOT NULL DEFAULT 'candidate',
    evidence_id uuid REFERENCES evidence(id),
    CHECK (experimental_role IN ('performed','abstract_supported','background','literature_review','reference_only','collaborator_or_facility','proposed_future_work','unknown')),
    CHECK (verification_state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence'))
);
CREATE TABLE IF NOT EXISTS research_parameter (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_id uuid NOT NULL REFERENCES publication(id),
    canonical_parameter text,
    quantity_kind text,
    subject_component text,
    original_term text NOT NULL,
    original_value jsonb,
    normalized_value jsonb,
    comparison_operator text,
    conditions jsonb,
    technique_id uuid REFERENCES technique(id),
    scope text NOT NULL DEFAULT 'unknown',
    verification_state text NOT NULL DEFAULT 'candidate',
    evidence_id uuid REFERENCES evidence(id),
    CHECK (verification_state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence'))
);

CREATE TABLE IF NOT EXISTS facility (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    facility_key text NOT NULL UNIQUE,
    institution_id uuid REFERENCES institution(id),
    name text NOT NULL,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS research_project (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_key text UNIQUE,
    title text,
    status text,
    start_date date,
    end_date date,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS project_investigator (
    project_id uuid NOT NULL REFERENCES research_project(id),
    researcher_id uuid NOT NULL REFERENCES researcher(id),
    role text,
    evidence_id uuid REFERENCES evidence(id),
    PRIMARY KEY (project_id, researcher_id, role)
);
CREATE TABLE IF NOT EXISTS funding_observation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid REFERENCES research_project(id),
    institution_id uuid REFERENCES institution(id),
    funder text,
    amount numeric,
    amount_unit text,
    currency char(3),
    equipment_allocation jsonb,
    status text,
    evidence_id uuid REFERENCES evidence(id),
    source_scope text NOT NULL DEFAULT 'unknown',
    UNIQUE NULLS NOT DISTINCT (project_id, institution_id, funder, amount, currency, evidence_id)
);
CREATE TABLE IF NOT EXISTS equipment_listing (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    institution_id uuid REFERENCES institution(id),
    facility_id uuid REFERENCES facility(id),
    manufacturer text,
    model text,
    equipment_class text,
    observed_at timestamptz,
    installation_date date,
    person_owner_id uuid REFERENCES researcher(id),
    evidence_id uuid REFERENCES evidence(id),
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE NULLS NOT DISTINCT (institution_id, facility_id, manufacturer, model, equipment_class, evidence_id)
);

CREATE TABLE IF NOT EXISTS manufacturer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS product_family (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    manufacturer_id uuid NOT NULL REFERENCES manufacturer(id),
    name text NOT NULL,
    UNIQUE (manufacturer_id, name)
);
CREATE TABLE IF NOT EXISTS product_model (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id uuid NOT NULL REFERENCES product_family(id),
    model_key text NOT NULL UNIQUE,
    name text NOT NULL,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS product_module (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id uuid NOT NULL REFERENCES product_family(id),
    module_key text NOT NULL UNIQUE,
    name text NOT NULL,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS model_module (
    model_id uuid NOT NULL REFERENCES product_model(id),
    module_id uuid NOT NULL REFERENCES product_module(id),
    availability text NOT NULL,
    dependency jsonb,
    evidence_id uuid REFERENCES evidence(id),
    PRIMARY KEY (model_id, module_id),
    CHECK (availability IN ('required','optional','supported','excluded','unknown'))
);
CREATE TABLE IF NOT EXISTS product_capability (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_id uuid NOT NULL REFERENCES product_model(id),
    capability_key text NOT NULL,
    value jsonb,
    status text NOT NULL,
    verification_state text NOT NULL DEFAULT 'candidate',
    conditions jsonb,
    module_id uuid REFERENCES product_module(id),
    evidence_id uuid REFERENCES evidence(id),
    scope text NOT NULL DEFAULT 'manufacturer_private',
    UNIQUE NULLS NOT DISTINCT (model_id, capability_key, module_id, evidence_id),
    CHECK (status IN ('documented','optional','excluded','unknown','candidate','disputed')),
    CHECK (verification_state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence')),
    CHECK (scope IN ('public','manufacturer_private','customer_private'))
);
CREATE TABLE IF NOT EXISTS product_specification (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_id uuid NOT NULL REFERENCES product_model(id),
    parameter_key text NOT NULL,
    value jsonb,
    unit text,
    conditions jsonb,
    evidence_id uuid REFERENCES evidence(id),
    verification_state text NOT NULL DEFAULT 'candidate',
    scope text NOT NULL DEFAULT 'manufacturer_private',
    CHECK (verification_state IN ('candidate','supported','verified','disputed','rejected','insufficient_evidence')),
    CHECK (scope IN ('public','manufacturer_private','customer_private'))
);

CREATE TABLE IF NOT EXISTS ingestion_run (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_dataset text NOT NULL,
    source_root text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    status text NOT NULL DEFAULT 'running',
    record_count integer NOT NULL DEFAULT 0,
    error_summary text,
    UNIQUE (source_dataset, source_root),
    CHECK (status IN ('running','completed','failed'))
);
CREATE TABLE IF NOT EXISTS imported_artifact (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ingestion_run_id uuid NOT NULL REFERENCES ingestion_run(id),
    artifact_path text NOT NULL,
    record_key text NOT NULL,
    record_sha256 text NOT NULL,
    payload jsonb NOT NULL,
    UNIQUE (artifact_path, record_key, record_sha256)
);
CREATE TABLE IF NOT EXISTS match_assessment (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    assessment_key text NOT NULL UNIQUE,
    product_model_id uuid REFERENCES product_model(id),
    publication_id uuid REFERENCES publication(id),
    researcher_id uuid REFERENCES researcher(id),
    scientific_relevance text NOT NULL DEFAULT 'unknown',
    technical_compatibility text NOT NULL DEFAULT 'unknown',
    temporal_relevance text NOT NULL DEFAULT 'unknown',
    commercial_qualification text NOT NULL DEFAULT 'unknown',
    evidence_set jsonb NOT NULL DEFAULT '[]'::jsonb,
    unknowns jsonb NOT NULL DEFAULT '[]'::jsonb,
    replay_only boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS parameter_alignment (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    alignment_key text NOT NULL UNIQUE,
    match_assessment_id uuid REFERENCES match_assessment(id),
    research_parameter_key text NOT NULL,
    product_parameter_key text NOT NULL,
    status text NOT NULL,
    normalized_research_value double precision,
    normalized_product_value double precision,
    normalized_unit text,
    conditions_status text NOT NULL DEFAULT 'unknown',
    performance_guarantee text NOT NULL DEFAULT 'not_established',
    evidence_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    rationale text NOT NULL,
    replay_only boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (status IN ('documented_match','potential_match','documented_incompatibility','configuration_dependent','insufficient_evidence'))
);
CREATE TABLE IF NOT EXISTS compatibility_assessment (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    assessment_key text NOT NULL UNIQUE,
    match_assessment_id uuid REFERENCES match_assessment(id),
    product_model_id uuid REFERENCES product_model(id),
    outcome text NOT NULL,
    dimensions jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    unknowns jsonb NOT NULL DEFAULT '[]'::jsonb,
    publishable boolean NOT NULL DEFAULT false,
    replay_only boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tool_call (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    call_key text NOT NULL UNIQUE,
    tool_name text NOT NULL,
    request_fingerprint text,
    status text NOT NULL,
    resource_usage jsonb NOT NULL DEFAULT '{}'::jsonb,
    sanitized_error jsonb,
    replay_only boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS budget_ledger (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ledger_key text NOT NULL UNIQUE,
    provider text NOT NULL,
    call_limit integer NOT NULL,
    reserved_calls integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (call_limit >= 0),
    CHECK (reserved_calls >= 0 AND reserved_calls <= call_limit)
);
CREATE INDEX IF NOT EXISTS idx_snapshot_canonical_url ON source_snapshot(canonical_url);
CREATE INDEX IF NOT EXISTS idx_evidence_source_date ON evidence(source_date);
CREATE INDEX IF NOT EXISTS idx_evidence_canonical_url ON evidence(canonical_url);
CREATE INDEX IF NOT EXISTS idx_claim_subject ON claim(subject_type, subject_id);
CREATE INDEX IF NOT EXISTS idx_affiliation_researcher_dates ON affiliation(researcher_id, valid_from, valid_to);
CREATE INDEX IF NOT EXISTS idx_authorship_researcher ON authorship(researcher_id);
CREATE INDEX IF NOT EXISTS idx_research_method_technique ON research_method(technique_id);
CREATE INDEX IF NOT EXISTS idx_equipment_institution ON equipment_listing(institution_id);
CREATE INDEX IF NOT EXISTS idx_capability_model_status ON product_capability(model_id, status);
CREATE INDEX IF NOT EXISTS idx_imported_payload ON imported_artifact USING gin(payload);
CREATE INDEX IF NOT EXISTS idx_match_product_publication ON match_assessment(product_model_id, publication_id);
CREATE INDEX IF NOT EXISTS idx_alignment_match ON parameter_alignment(match_assessment_id);
CREATE INDEX IF NOT EXISTS idx_tool_call_name_time ON tool_call(tool_name, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_verification_claim_verifier
    ON verification(claim_id, verifier_type);

INSERT INTO schema_versions(version) VALUES (2) ON CONFLICT DO NOTHING;
COMMIT;

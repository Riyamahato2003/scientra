"""Typed domain, account-centric entity, state, and dossier models for Scientra V2.

All commercial judgments are qualitative and evidence-linked. No numerical
commercial priority scores or weighted promotion gates exist in these contracts.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceScope = Literal[
    "full_text",
    "partial_text",
    "abstract_only",
    "title_only",
    "snippet",
    "metadata",
    "unknown",
]

EvidenceStatus = Literal[
    "verified",
    "partial",
    "unresolved",
    "contradictory",
    "blocked",
    "failed",
]

SpecialistCapability = Literal[
    "manufacturer_product_intelligence",
    "institution_account_discovery",
    "scientific_publication_methods",
    "installed_equipment",
    "external_facility_dependence",
    "funding_intelligence",
    "procurement_infrastructure",
    "researcher_contact_collaboration",
    "capability_gap_analysis",
    "independent_verification",
]

CommercialDisposition = Literal[
    "direct_purchasing_opportunity",
    "strong_technical_opportunity",
    "emerging_equipment_demand",
    "existing_equipment_upgrade_opportunity",
    "strategic_technical_engagement",
    "early_qualification",
    "watchlist",
    "no_credible_current_opportunity",
    "deferred",
    "unresolved",
]

QualificationLevel = Literal["none", "L1", "L2", "L3", "L4", "L5"]


def compute_dynamic_window_start(evaluation_date: str, months: int = 24) -> str:
    """Compute a dynamic lookback date relative to evaluation_date (default 24 months)."""
    try:
        ref = date.fromisoformat(evaluation_date[:10])
    except ValueError:
        return ""
    total_months = ref.year * 12 + (ref.month - 1) - months
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    # Clamp day to valid month length (28 is safe for all months)
    day = min(ref.day, 28)
    return date(year, month, day).isoformat()


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_id: str = ""
    source_url: str = ""
    source_title: str = ""
    source_date: str | None = None
    retrieved_at: str = ""
    evidence_scope: EvidenceScope = "unknown"
    status: EvidenceStatus = "unresolved"
    locator: str = ""
    excerpt: str = Field(default="", max_length=4000)
    content: str = Field(default="", max_length=12000)
    content_sha256: str = ""
    provider: str = ""


class AccountRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str
    institution: str
    institution_category: str = "unknown"
    department: str = ""
    laboratory: str = ""
    research_group: str = ""
    geography: str = ""
    shared_facilities: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class ResearcherRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    researcher_id: str
    full_name: str
    designation: str = ""
    current_affiliation: str = ""
    publication_time_affiliations: list[dict[str, str]] = Field(default_factory=list)
    department: str = ""
    official_contact: str = ""
    openalex_author_id: str = ""
    identity_verification_status: Literal[
        "verified", "ambiguous", "unresolved", "misattributed"
    ] = "unresolved"
    relationship_to_opportunity: Literal[
        "pi",
        "group_leader",
        "facility_director",
        "instrument_in_charge",
        "instrument_scientist",
        "technical_researcher",
        "department_head",
        "research_coordinator",
        "procurement_contact",
        "collaborator",
        "unknown",
    ] = "unknown"
    evidence_ids: list[str] = Field(default_factory=list)


class EquipmentAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str
    account_id: str = ""
    manufacturer: str = ""
    model: str = ""
    configuration: str = ""
    installation_date: str | None = None
    scientific_capabilities: list[str] = Field(default_factory=list)
    accessories: list[str] = Field(default_factory=list)
    integration_options: list[str] = Field(default_factory=list)
    operational_status: Literal[
        "operational", "planned", "under_installation", "decommissioned", "unknown"
    ] = "unknown"
    ownership_type: Literal[
        "lab_owned",
        "shared_facility",
        "outsourced",
        "prior_institution",
        "planned",
        "unknown",
    ] = "unknown"
    facility_name: str = ""
    access_rules: str = ""
    limitations: list[str] = Field(default_factory=list)
    upgrade_compatibility: str = "unknown"
    evidence_ids: list[str] = Field(default_factory=list)


class FundingRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    funding_id: str
    account_id: str = ""
    title: str
    agency: str = ""
    grant_identifier: str = ""
    start_date: str | None = None
    end_date: str | None = None
    status: Literal["active", "historical_expired", "announced", "unknown"] = "unknown"
    equipment_budget_status: Literal[
        "confirmed_equipment_allocation", "no_equipment_budget", "unknown"
    ] = "unknown"
    scope: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class ProcurementRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    procurement_id: str
    account_id: str = ""
    title: str
    notice_identifier: str = ""
    lifecycle_status: Literal[
        "planned",
        "proposed",
        "open",
        "under_evaluation",
        "awarded",
        "cancelled",
        "re_tendered",
        "completed",
        "unknown",
    ] = "unknown"
    published_date: str | None = None
    deadline_date: str | None = None
    award_date: str | None = None
    destination_lab: str = ""
    specifications: str = ""
    contacts: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class PublicationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publication_id: str
    work_id: str = ""
    doi: str = ""
    title: str
    publication_date: str | None = None
    authors: list[str] = Field(default_factory=list)
    resolved_author_ids: list[str] = Field(default_factory=list)
    publication_time_affiliation: str = ""
    evidence_scope: EvidenceScope = "abstract_only"
    experimental_objectives: str = ""
    materials_and_samples: list[str] = Field(default_factory=list)
    methods_summary: str = ""
    technique_centrality: Literal[
        "central",
        "recurring_supporting",
        "occasional",
        "external_collaborator",
        "emerging_programme",
        "unknown",
    ] = "unknown"
    equipment_mentioned: list[str] = Field(default_factory=list)
    external_facility_used: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class CollaborationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collaboration_id: str
    account_id: str = ""
    collaborator_name: str = ""
    collaborator_institution: str = ""
    relationship_type: Literal[
        "shared_instrumentation_user",
        "interinstitutional_collaboration",
        "overseas_collaboration",
        "external_measurement_facility",
        "industry_partnership",
        "consortium",
        "shared_decision_maker",
        "other",
    ] = "other"
    shared_facility_or_equipment: str = ""
    implication: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class ClaimRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    opportunity_id: str = ""
    claim_kind: Literal["observed_fact", "scientific_inference", "commercial_hypothesis"]
    domain: Literal[
        "identity",
        "scientific",
        "installed_base",
        "external_dependence",
        "capability_gap",
        "funding",
        "procurement",
        "collaboration",
        "commercial",
    ]
    statement: str
    temporal_scope: str = ""
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    status: Literal["supported", "contradicted", "unresolved", "revised"] = "unresolved"
    uncertainty_note: str = ""


class OpportunityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    account_id: str = ""
    title: str = ""
    discovery_pathway: Literal[
        "scientific",
        "institution",
        "installed_base",
        "external_dependence",
        "funding",
        "infrastructure",
        "procurement",
        "relationship",
        "manual_seed",
    ] = "manual_seed"
    institution: str = ""
    researcher_summary: str = ""
    researcher_ids: list[str] = Field(default_factory=list)
    equipment_ids: list[str] = Field(default_factory=list)
    funding_ids: list[str] = Field(default_factory=list)
    procurement_ids: list[str] = Field(default_factory=list)
    publication_ids: list[str] = Field(default_factory=list)
    collaboration_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    initial_signal: str = ""
    seed_urls: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    status: Literal["unexamined", "researching", "deferred", "assessed", "rejected"] = "unexamined"
    deferred_reason: str = ""
    revisit_conditions: list[str] = Field(default_factory=list)


class CoverageTracker(BaseModel):
    model_config = ConfigDict(extra="forbid")

    explored_segments: list[str] = Field(default_factory=list)
    unexplored_segments: list[str] = Field(default_factory=list)
    productive_segments: list[str] = Field(default_factory=list)
    discovery_pathways_used: list[str] = Field(default_factory=list)
    coverage_notes: list[str] = Field(default_factory=list)


class SpecialistTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    capability: SpecialistCapability
    opportunity_id: str = ""
    objective: str = Field(max_length=1000)
    specific_questions: list[str] = Field(default_factory=list)
    relevant_evidence_ids: list[str] = Field(default_factory=list)
    max_tool_calls: int = Field(default=4, ge=1, le=10)


class SpecialistResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    capability: SpecialistCapability
    opportunity_id: str = ""
    status: Literal["completed", "partial", "failed", "timed_out"]
    summary: str = Field(default="", max_length=4000)
    evidence_added: list[EvidenceItem] = Field(default_factory=list)
    claims: list[ClaimRecord] = Field(default_factory=list)
    accounts: list[AccountRecord] = Field(default_factory=list)
    researchers: list[ResearcherRecord] = Field(default_factory=list)
    equipment_assets: list[EquipmentAsset] = Field(default_factory=list)
    funding_records: list[FundingRecord] = Field(default_factory=list)
    procurement_records: list[ProcurementRecord] = Field(default_factory=list)
    publications: list[PublicationRecord] = Field(default_factory=list)
    collaborations: list[CollaborationRecord] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    error_category: str = ""


class CoordinatorAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal[
        "search_web",
        "search_openalex",
        "search_author_publications",
        "fetch_source",
        "read_source",
        "delegate_specialist",
        "delegate_batch",
        "upsert_entity",
        "record_claim",
        "defer_opportunity",
        "add_opportunity",
        "stop",
    ]
    opportunity_id: str = ""
    question: str = Field(default="", max_length=500)
    rationale: str = Field(default="", max_length=1000)
    query: str = Field(default="", max_length=600)
    url: str = Field(default="", max_length=2000)
    source_id: str = ""
    researcher: str = ""
    institution: str = ""
    author_id: str = ""
    specialist_task: SpecialistTask | None = None
    specialist_batch: list[SpecialistTask] = Field(default_factory=list)
    candidate: OpportunityRecord | None = None
    claim: ClaimRecord | None = None
    entity_payload: dict[str, Any] = Field(default_factory=dict)
    deferred_reason: str = ""
    revisit_conditions: list[str] = Field(default_factory=list)
    coverage_update: dict[str, Any] = Field(default_factory=dict)


class RecommendedSalesAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_contact: str = "unresolved"
    contact_role: str = "unknown"
    why_relevant: str = ""
    capability_to_discuss: str = ""
    technical_conversation_starter: str = ""
    technical_uncertainties_to_clarify: list[str] = Field(default_factory=list)
    involve_oem_application_specialist: bool = False
    engagement_format: Literal[
        "technical_meeting",
        "demonstration",
        "webinar",
        "laboratory_visit",
        "application_note_share",
        "procurement_clarification",
        "monitor_only",
    ] = "monitor_only"
    rationale: str = ""


class OpportunityDossierV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    institution_and_account: str = ""
    relevant_researchers_and_contacts: list[dict[str, str]] = Field(default_factory=list)
    current_scientific_research: str = ""
    relevant_publications: list[dict[str, str]] = Field(default_factory=list)
    actual_experimental_requirements: str = ""
    existing_equipment_and_access: str = "unknown"
    external_instrumentation_dependence: str = "unknown"
    manufacturer_specific_fit: str = ""
    documented_or_hypothesized_capability_gap: str = "unknown"
    funding_and_procurement_context: str = "unknown"
    scientific_relevance: str = "unresolved"
    capability_gap_confidence: str = "unresolved"
    buying_confidence: str = "unresolved"
    outreach_value: str = "unresolved"
    evidence_confidence: str = "unresolved"
    disposition: CommercialDisposition = "unresolved"
    qualification_level: QualificationLevel = "none"
    qualification_rationale: str = ""
    recommended_next_sales_action: RecommendedSalesAction = Field(
        default_factory=RecommendedSalesAction
    )
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradictory_findings: list[str] = Field(default_factory=list)
    material_uncertainties: list[str] = Field(default_factory=list)
    revisit_conditions: list[str] = Field(default_factory=list)
    verification_status: Literal["pending", "completed", "incomplete", "failed", "not_run"] = (
        "pending"
    )


class CoordinatorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: CoordinatorAction
    comparative_rationale: str = Field(default="", max_length=2000)
    dossiers: list[OpportunityDossierV2] = Field(default_factory=list)


class ToolReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: str
    opportunity_id: str = ""
    status: Literal["ok", "partial", "blocked", "failed", "unavailable"]
    evidence: list[EvidenceItem] = Field(default_factory=list)
    result_summary: str = Field(default="", max_length=3000)
    source_ids: list[str] = Field(default_factory=list)
    error_category: str = ""


class VerificationResultV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opportunity_id: str = ""
    status: Literal["completed", "incomplete", "failed"]
    supported_claim_ids: list[str] = Field(default_factory=list)
    contradicted_claim_ids: list[str] = Field(default_factory=list)
    unresolved_claim_ids: list[str] = Field(default_factory=list)
    material_contradictions: list[str] = Field(default_factory=list)
    requested_checks: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ResearchStateV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    run_id: str
    mode: Literal["controlled_reasoning", "autonomous_discovery"]
    evaluation_date: str
    dynamic_window_start: str = ""
    geography: str
    commercial_objective: str
    manufacturer: str
    product_family: str
    product_profile_summary: str = Field(default="", max_length=12000)
    manufacturer_profile: dict[str, Any] = Field(default_factory=dict)

    accounts: dict[str, AccountRecord] = Field(default_factory=dict)
    researchers: dict[str, ResearcherRecord] = Field(default_factory=dict)
    equipment_assets: dict[str, EquipmentAsset] = Field(default_factory=dict)
    funding_records: dict[str, FundingRecord] = Field(default_factory=dict)
    procurement_records: dict[str, ProcurementRecord] = Field(default_factory=dict)
    publications: dict[str, PublicationRecord] = Field(default_factory=dict)
    collaborations: dict[str, CollaborationRecord] = Field(default_factory=dict)
    claims: dict[str, ClaimRecord] = Field(default_factory=dict)
    evidence_ledger: dict[str, EvidenceItem] = Field(default_factory=dict)

    opportunities: list[OpportunityRecord] = Field(default_factory=list)
    coverage: CoverageTracker = Field(default_factory=CoverageTracker)
    decisions: list[dict[str, Any]] = Field(default_factory=list)
    tool_receipts: list[ToolReceipt] = Field(default_factory=list)
    specialist_results: list[SpecialistResult] = Field(default_factory=list)

    dossiers: list[OpportunityDossierV2] = Field(default_factory=list)
    deferred_or_rejected: list[dict[str, Any]] = Field(default_factory=list)
    verifications: list[VerificationResultV2] = Field(default_factory=list)

    status: Literal[
        "pending", "running", "completed", "partial", "failed", "cancelled", "interrupted"
    ] = "pending"
    execution_status: str = "not_started"
    synthesis_status: str = "not_started"
    verification_status: str = "not_started"
    stopping_reason: str = ""
    error_category: str = ""

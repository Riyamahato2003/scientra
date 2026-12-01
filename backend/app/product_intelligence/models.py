"""Strict, evidence-linked contracts for scientific product intelligence."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClaimStatus(StrEnum):
    DOCUMENTED = "documented"
    OPTIONAL = "optional"
    UNKNOWN = "unknown"
    EXCLUDED = "excluded"
    DISPUTED = "disputed"


class VerificationState(StrEnum):
    CANDIDATE = "candidate"
    SUPPORTED = "supported"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    REJECTED = "rejected"
    INSUFFICIENT = "insufficient_evidence"


class SourceEvidence(StrictModel):
    evidence_id: UUID | None = None
    source_url: HttpUrl
    canonical_url: HttpUrl | None = None
    source_type: str
    retrieval_route: str
    retrieved_at: datetime | None = None
    retrieval_date: date | None = None
    retrieval_date_precision: str | None = None
    source_date: date | None = None
    source_date_value: str | None = None
    source_date_precision: str | None = None
    locator: str
    excerpt: str | None = Field(default=None, max_length=2000)
    content_hash: str | None = None
    access_status: str = "public"
    allowed_use: str = "unknown"
    verification: VerificationState = VerificationState.CANDIDATE


class ProductCapability(StrictModel):
    capability_id: str
    product_id: str
    model_name: str
    field: str
    value: Any = None
    original_value: Any = None
    original_unit: str | None = None
    normalized_value: Any = None
    normalized_unit: str | None = None
    operator: str | None = None
    conditions: str | None = None
    status: ClaimStatus
    configuration_dependency: str | None = None
    source: SourceEvidence

    @model_validator(mode="after")
    def unknown_has_no_asserted_value(self) -> ProductCapability:
        if self.status == ClaimStatus.UNKNOWN and self.value not in (None, "not established"):
            raise ValueError("unknown capability cannot contain an asserted value")
        if (
            self.status in {ClaimStatus.DOCUMENTED, ClaimStatus.OPTIONAL}
            and not self.source.excerpt
        ):
            raise ValueError("material capability requires a permitted source excerpt")
        return self


class ProductModule(StrictModel):
    module_id: str
    product_id: str
    name: str
    status: ClaimStatus
    source: SourceEvidence


class ConfigurationDependency(StrictModel):
    capability_id: str
    requires_module_id: str
    condition: str
    source: SourceEvidence


class ProductProfile(StrictModel):
    product_id: str
    manufacturer: str
    model_name: str
    category: str
    source: SourceEvidence
    capabilities: tuple[ProductCapability, ...] = ()
    modules: tuple[ProductModule, ...] = ()
    dependencies: tuple[ConfigurationDependency, ...] = ()
    profile_version: str = "1"
    commercial_demand: str = "unknown"


class MethodRole(StrEnum):
    PERFORMED = "performed"
    ABSTRACT_SUPPORTED = "abstract_supported"
    BACKGROUND = "background"
    LITERATURE_REVIEW = "literature_review"
    REFERENCE_ONLY = "reference_only"
    COLLABORATOR_OR_FACILITY = "collaborator_or_facility_contribution"
    PROPOSED_FUTURE = "proposed_future_work"
    UNKNOWN = "unknown"


class MethodObservation(StrictModel):
    publication_id: str
    original_term: str
    canonical_term: str | None = None
    role: MethodRole
    method_context: str | None = None
    material_or_specimen: str | None = None
    attribution: str = "unknown"
    observed_at: datetime | None = None
    observed_date: date | None = None
    observed_date_value: str | None = None
    observed_date_precision: str | None = None
    verification: VerificationState
    evidence: SourceEvidence


class ParameterObservation(StrictModel):
    parameter_id: str
    quantity_kind: str
    subject: str
    original_term: str
    original_value: float | None = Field(default=None, allow_inf_nan=False)
    original_unit: str | None = None
    normalized_value: float | None = Field(default=None, allow_inf_nan=False)
    normalized_unit: str | None = None
    operator: str = "="
    lower_bound: float | None = Field(default=None, allow_inf_nan=False)
    upper_bound: float | None = Field(default=None, allow_inf_nan=False)
    conditions: str | None = None
    technique_context: str | None = None
    product_model_scope: str | None = None
    configuration_dependency: str | None = None
    verification: VerificationState = VerificationState.CANDIDATE
    evidence: SourceEvidence

    @model_validator(mode="after")
    def bounds_are_ordered(self) -> ParameterObservation:
        if self.lower_bound is not None and self.upper_bound is not None:
            if self.lower_bound > self.upper_bound:
                raise ValueError("lower_bound cannot exceed upper_bound")
        return self


class AlignmentProposal(StrictModel):
    """Model-produced candidate mapping; validated, never trusted automatically."""

    observed_parameter_id: str
    product_parameter_id: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str


class AlignmentStatus(StrEnum):
    DOCUMENTED_MATCH = "documented_match"
    POTENTIAL_MATCH = "potential_match"
    DOCUMENTED_INCOMPATIBILITY = "documented_incompatibility"
    CONFIGURATION_DEPENDENT = "configuration_dependent"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class ParameterAlignment(StrictModel):
    research_parameter_id: str
    product_parameter_id: str
    status: AlignmentStatus
    normalized_research_value: float | None = None
    normalized_product_value: float | None = None
    normalized_unit: str | None = None
    conditions_status: str = "unknown"
    reason: str
    evidence_ids: tuple[UUID, ...] = ()
    performance_guarantee: str = "not_established"


class ProductMatch(StrictModel):
    product_id: str
    publication_id: str
    methods: tuple[MethodObservation, ...]
    scientific_relevance: str
    technical_compatibility: str
    temporal_relevance: str
    commercial_qualification: str = "unknown"
    evidence_ids: tuple[UUID, ...] = ()
    unknowns: tuple[str, ...] = ()

"""Opportunity-centric data models, dual scoring, decision journal, and resource accounting for Scientra V1."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.commercial.adaptive_qualification import BuyingPotentialBreakdown

OpportunityStage = Literal[
    "scientific_prospect",
    "emerging_sales_opportunity",
    "capability_or_specification_planning",
    "qualified_future_buying_opportunity",
    "formal_procurement",
    "supplier_selected",
    "purchased_or_installed",
    "watchlist_or_unresolved",
    "commercially_inaccessible_or_incompatible",
]

AcquisitionStrategy = Literal[
    "buy_turnkey",
    "indigenous_build",
    "upgrade_component",
    "shared_facility",
    "outsource",
    "unknown",
]

DiscoveryStrategy = Literal[
    "researcher_first",
    "emerging_demand_first",
    "funding_first",
    "infrastructure_first",
    "agent_generated",
]

TechnicalQualificationState = Literal[
    "supported_match",
    "plausible_hypothesis",
    "insufficient_evidence",
    "incompatible",
]


class OutreachPriorityBreakdown(BaseModel):
    """Score A — Sales Outreach Priority (0-100): should a technical salesperson engage now?"""

    model_config = ConfigDict(extra="forbid")

    scientific_and_product_compatibility: int = Field(ge=0, le=30)
    emerging_research_activity: int = Field(ge=0, le=25)
    proposed_equipment_value: int = Field(ge=0, le=25)
    engagement_relevance_and_timing: int = Field(ge=0, le=20)
    dimension_justifications: dict[str, str] = Field(default_factory=dict)

    @property
    def total(self) -> int:
        return (
            self.scientific_and_product_compatibility
            + self.emerging_research_activity
            + self.proposed_equipment_value
            + self.engagement_relevance_and_timing
        )


class TemporalEvidence(BaseModel):
    """Evidence item preserving event date vs public availability date vs retrieval date."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = ""
    source_url: str
    source_title: str = ""
    source_type: str = ""
    supporting_passage: str = ""
    researcher_attribution: str = ""
    institution_attribution: str = ""
    project_identifier: str = ""
    document_date: str | None = None
    event_date: str | None = None
    public_availability_date: str | None = None
    public_availability_verified: bool = False
    availability_proof_type: str = ""
    availability_proof_url: str = ""
    availability_proof_quote: str = ""
    historical_snapshot_date: str | None = None
    historical_snapshot_verified: bool = False
    retrieval_date: str = ""
    evidence_scope: Literal["full_text", "partial_text", "abstract_only", "title_only", "snippet", "metadata"] = "snippet"
    claim_kind: Literal["observed_fact", "scientific_inference", "commercial_prediction"] = "observed_fact"
    confidence: Literal["high", "medium", "low"] = "medium"
    uncertainty_note: str = ""


class ConsortiumRoles(BaseModel):
    model_config = ConfigDict(extra="forbid")

    funding_hub: str = ""
    spoke_institution: str = ""
    purchasing_organization: str = ""
    equipment_destination: str = ""


class ResearchDecisionRecord(BaseModel):
    """Inspectable decision record for hypothesis-driven agentic investigation (§13)."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    step_index: int = 1
    evidence_obtained: str
    outstanding_uncertainty: str
    selected_follow_up_question: str
    tool_used: str
    search_objective: str
    source_references: list[str] = Field(default_factory=list)
    outcome: Literal["supported", "contradicted", "unresolved"]
    resulting_decision: Literal["continue", "deepen", "switch_strategy", "deprioritize", "terminate", "promote"]
    rationale: str = ""
    recorded_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class OpportunitySeed(BaseModel):
    """Level 1 discovery output representing a candidate opportunity (not merely a bare researcher)."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    account_key: str
    discovery_strategy: DiscoveryStrategy
    researcher_name: str = ""
    laboratory: str = ""
    institution: str
    institution_category: str = ""
    project_or_programme: str = ""
    initial_signal: str = ""
    seed_urls: list[str] = Field(default_factory=list)
    source_date: str | None = None
    relevant_publications: list[dict[str, Any]] = Field(default_factory=list)
    broad_scientific_enrichment_status: Literal[
        "not_attempted", "completed", "partial", "failed", "timed_out", "skipped"
    ] = "not_attempted"
    related_candidates: list[dict[str, Any]] = Field(default_factory=list)
    consolidation_evidence: list[str] = Field(default_factory=list)
    topic_scientific_evidence: list[dict[str, Any]] = Field(default_factory=list)


class OpportunityDossier(BaseModel):
    """Complete customer-facing opportunity dossier (§15, §53)."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: str
    account_key: str
    product_key: str
    discovery_strategy: DiscoveryStrategy
    investigation_status: Literal["completed", "incomplete", "failed", "not_run"] = "not_run"
    investigation_stop_reason: str = ""
    finalization_status: Literal[
        "not_run", "already_completed", "synthesized_partial", "completed", "worker_timeout", "structured_output_failure"
    ] = "not_run"

    # Account identity
    researcher_name: str
    researcher_role: str = "Principal Investigator"
    openalex_author_id: str = ""
    contact_info: str = ""
    laboratory: str = ""
    institution: str
    institution_category: str = ""
    consortium_roles: ConsortiumRoles = Field(default_factory=ConsortiumRoles)
    previous_institution: str = ""
    relocation_detected: bool = False
    research_programme: str = ""

    # Scientific intelligence
    materials_and_objectives: str = ""
    existing_experimental_processes: str = ""
    scientific_requirements_or_limitations: str = ""
    relevant_publications: list[dict[str, Any]] = Field(default_factory=list)
    broad_scientific_enrichment_status: Literal[
        "not_attempted", "completed", "partial", "failed", "timed_out", "skipped"
    ] = "not_attempted"
    associated_researchers: list[dict[str, Any]] = Field(default_factory=list)
    consolidation_evidence: list[str] = Field(default_factory=list)
    unattributed_topic_evidence: list[dict[str, Any]] = Field(default_factory=list)
    proposed_manufacturer_configuration: str = ""
    expected_experimental_benefits: str = ""
    alternative_approaches: str = ""
    technical_qualification: TechnicalQualificationState = "insufficient_evidence"

    # Commercial intelligence
    commercial_opportunity_type: Literal[
        "emerging_equipment_demand",
        "technical_engagement",
        "replacement_upgrade_expansion",
        "strategic_scientific_engagement",
        "watchlist_unresolved_rejected",
    ] = "watchlist_unresolved_rejected"
    emerging_demand_hypothesis: str = ""
    existing_equipment_and_facility_access: str = ""
    incremental_equipment_rationale: str = ""
    funding_and_financial_pathway: str = ""
    commercial_timing: str = ""
    acquisition_strategy: AcquisitionStrategy = "unknown"
    supplier_eligibility: str = "eligible"
    procurement_stage: OpportunityStage = "watchlist_or_unresolved"

    # Dual scoring & evaluation
    outreach_priority_score: int = Field(ge=0, le=100)
    outreach_priority_breakdown: OutreachPriorityBreakdown
    buying_confidence_score: int | None = Field(default=None, ge=0, le=100)
    buying_confidence_breakdown: BuyingPotentialBreakdown | None = None
    applied_cap: int | None = None
    applied_cap_reasons: list[str] = Field(default_factory=list)
    evidence_confidence: Literal["high", "medium", "low"] = "low"
    commercial_eligibility: Literal["eligible", "ineligible_completed", "ineligible_indigenous", "late_stage_tender", "unresolved"] = "unresolved"
    commercial_disposition: Literal["pursue_now", "qualify_further", "reinvestigate", "hold", "disqualify"] = "hold"

    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    remaining_uncertainties: list[str] = Field(default_factory=list)
    temporal_evidence: list[TemporalEvidence] = Field(default_factory=list)
    decision_journal: list[ResearchDecisionRecord] = Field(default_factory=list)

    # Recommended sales action
    recommended_sales_action: str = ""
    frozen_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class DecisionJournalStore:
    """Thread-safe, file-locked persistent store for agentic ResearchDecisionRecords."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.records: list[dict[str, Any]] = []
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("decisions"), list):
                    self.records = data["decisions"]
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "decisions": self.records}, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        with self._lock, open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load()
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def append(self, record: ResearchDecisionRecord) -> dict[str, Any]:
        with self._locked():
            item = record.model_dump(mode="json")
            self.records.append(item)
            self._save()
            return {"status": "recorded", "opportunity_id": record.opportunity_id, "step_index": record.step_index}

    def for_opportunity(self, opportunity_id: str) -> list[ResearchDecisionRecord]:
        with self._locked():
            return [
                ResearchDecisionRecord.model_validate(r)
                for r in self.records
                if r.get("opportunity_id") == opportunity_id
            ]


class ResourceLedger:
    """Incremental, persistent resource accounting across stages, strategies, and opportunities (§26)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {
            "totals": self._empty_bucket(),
            "by_stage": {},
            "by_strategy": {},
            "by_opportunity": {},
            "provider_charges_note": (
                "Keenable usage credits and reported charges are captured per provider request; "
                "TinyFish does not expose per-request usage in these REST responses. "
                "Model, OpenAlex, and direct-fetch charges are tracked separately or unavailable."
            ),
        }
        if self.path.exists():
            self._load()

    @staticmethod
    def _empty_bucket() -> dict[str, Any]:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "model_calls": 0,
            "parallel_search_calls": 0,
            "parallel_search_failures": 0,
            "parallel_extract_calls": 0,
            "exa_search_calls": 0,
            "exa_search_failures": 0,
            "provider_circuit_suppressions": 0,
            "document_extraction_calls": 0,
            "openalex_calls": 0,
            "openalex_failures": 0,
            "archive_lookup_calls": 0,
            "archive_lookup_failures": 0,
            "direct_fetch_calls": 0,
            "direct_fetch_failures": 0,
            "retry_attempts": 0,
            "failed_calls": 0,
            "unknown_usage_calls": 0,
            "cancelled_calls": 0,
            "cache_hits": 0,
            "access_restricted_denials": 0,
            "provider_usage": {},
            "execution_time_s": 0.0,
        }

    def _load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and "totals" in loaded:
                    self.data = loaded
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        with self._lock, open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load()
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def record(
        self,
        *,
        stage: str,
        strategy: str = "",
        opportunity_id: str = "",
        metrics: dict[str, Any],
    ) -> None:
        with self._locked():
            buckets = [
                self.data["totals"],
                self.data["by_stage"].setdefault(stage, self._empty_bucket()),
            ]
            if strategy:
                buckets.append(self.data["by_strategy"].setdefault(strategy, self._empty_bucket()))
            if opportunity_id:
                buckets.append(self.data["by_opportunity"].setdefault(opportunity_id, self._empty_bucket()))
            for b in buckets:
                for k in self._empty_bucket():
                    if k == "provider_usage":
                        current = b.setdefault(k, {})
                        for operation, counters in (metrics.get(k) or {}).items():
                            target = current.setdefault(operation, {})
                            for counter, value in counters.items():
                                target[counter] = int(target.get(counter, 0)) + int(value or 0)
                    elif k == "execution_time_s":
                        b[k] = round(float(b.get(k, 0.0)) + float(metrics.get(k, 0.0) or 0.0), 3)
                    else:
                        b[k] = int(b.get(k, 0)) + int(metrics.get(k, 0) or 0)
            self._save()

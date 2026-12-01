"""Framework-independent, typed scientific tools for future orchestration.

This module exposes deterministic service boundaries only. Live provider and LLM
adapters are injected by the caller; replay outputs must be labeled as replay.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.models import (
    OpenAlexWorksRequest,
    ProviderResponse,
    SearchRequest,
    SourceObservation,
)
from app.product_intelligence.methods import MethodAssessment, assess_method_relevance
from app.product_intelligence.models import (
    AlignmentProposal,
    MethodObservation,
    ParameterAlignment,
    ParameterObservation,
    ProductProfile,
)
from app.product_intelligence.parameters import align_parameters as deterministic_align_parameters
from app.product_intelligence.profiles import load_cp4_profiles
from app.product_intelligence.terminology import TerminologyRegistry


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VerificationStatus(StrEnum):
    CANDIDATE = "candidate"
    SUPPORTED = "supported"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    REJECTED = "rejected"
    INSUFFICIENT = "insufficient_evidence"


class StructuredError(StrictModel):
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ResourceUsage(StrictModel):
    provider_calls: int = 0
    llm_calls: int = 0
    bytes_read: int = 0


class ToolResult[T](BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: str
    data: T | None = None
    entity_ids: tuple[str, ...] = ()
    evidence_ids: tuple[UUID, ...] = ()
    unknowns: tuple[str, ...] = ()
    verification: VerificationStatus = VerificationStatus.CANDIDATE
    error: StructuredError | None = None
    resource_usage: ResourceUsage = Field(default_factory=ResourceUsage)
    replay: bool = False


class DocumentInput(StrictModel):
    local_path: str
    source_url: str
    retrieval_route: str = "direct_official_download"
    retrieved_at: datetime
    retrieval_date_precision: str = "second"
    allowed_use: str = "research_replay_only"
    source_date: date | None = None
    source_date_precision: str | None = None


class StagedDocument(StrictModel):
    source_url: str
    canonical_url: str
    retrieval_route: str
    retrieved_at: datetime
    retrieval_date_precision: str = "second"
    content_sha256: str
    byte_length: int
    media_type: str
    local_path: str
    allowed_use: str
    source_date: date | None = None
    source_date_precision: str | None = None
    page_count: int | None = None


class IdentityCandidate(StrictModel):
    source_entity_id: str
    name: str | None = None
    orcid: str | None = None
    openalex_author_id: str | None = None
    institution_id: str | None = None
    institution_name: str | None = None
    affiliation_scope: str = "unknown"
    source_evidence_ids: tuple[str, ...] = ()


class IdentityResolution(StrictModel):
    status: str
    canonical_researcher_id: str | None = None
    matched_identifiers: tuple[str, ...] = ()
    rationale: str
    current_affiliation: str | None = None


class ResearcherContext(StrictModel):
    researcher: IdentityCandidate
    publications: tuple[dict[str, Any], ...] = ()
    evidence: tuple[dict[str, Any], ...] = ()
    unknowns: tuple[str, ...] = (
        "current affiliation",
        "individual equipment operation",
        "equipment ownership",
        "available purchasing budget",
        "purchase intention",
    )
    commercial_qualification: str = "unknown"


class SearchAdapter(Protocol):
    def search(self, request: SearchRequest) -> ProviderResponse: ...


class OpenAlexAdapter(Protocol):
    def search_works(self, request: OpenAlexWorksRequest) -> ProviderResponse: ...


def ingest_document(document: DocumentInput) -> ToolResult[StagedDocument]:
    """Hash and identify a caller-supplied brochure/snapshot without altering it."""
    import hashlib
    import mimetypes
    from pathlib import Path
    from urllib.parse import urldefrag, urlparse

    path = Path(document.local_path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return ToolResult(
            status="error",
            error=StructuredError(code="document_unreadable", message=str(exc)),
        )
    if not raw:
        return ToolResult(
            status="error",
            error=StructuredError(code="empty_document", message="Document has no bytes."),
        )
    parsed_url = urlparse(document.source_url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.username
        or parsed_url.password
    ):
        return ToolResult(
            status="error",
            error=StructuredError(
                code="invalid_source_url",
                message="Source URL must be credential-free HTTPS.",
            ),
        )
    canonical_url = urldefrag(document.source_url)[0]
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if media_type == "application/pdf" and not raw.startswith(b"%PDF-"):
        return ToolResult(
            status="error",
            error=StructuredError(
                code="invalid_pdf", message="File extension indicates PDF but header is invalid."
            ),
        )
    if document.retrieved_at.tzinfo is None or document.retrieved_at.utcoffset() is None:
        return ToolResult(
            status="error",
            error=StructuredError(
                code="timezone_required", message="retrieved_at must include a timezone."
            ),
        )
    staged = StagedDocument(
        source_url=document.source_url,
        canonical_url=canonical_url,
        retrieval_route=document.retrieval_route,
        retrieved_at=document.retrieved_at.astimezone(UTC),
        retrieval_date_precision=document.retrieval_date_precision,
        content_sha256=hashlib.sha256(raw).hexdigest(),
        byte_length=len(raw),
        media_type=media_type,
        local_path=str(path.resolve()),
        allowed_use=document.allowed_use,
        source_date=document.source_date,
        source_date_precision=document.source_date_precision,
    )
    return ToolResult(
        status="staged",
        data=staged,
        entity_ids=(staged.content_sha256,),
        verification=VerificationStatus.SUPPORTED,
        resource_usage=ResourceUsage(bytes_read=len(raw)),
        replay=True,
    )


def extract_product_profile(
    profiles_jsonl: str,
    *,
    product_id: str,
    staged_document: StagedDocument | None = None,
) -> ToolResult[ProductProfile]:
    """Load a saved CP4 extraction, explicitly labeled as a replay result."""
    try:
        profiles = load_cp4_profiles(profiles_jsonl)
        profile = next(item for item in profiles if item.product_id == product_id)
    except (OSError, ValueError, StopIteration) as exc:
        return ToolResult(
            status="error",
            error=StructuredError(code="profile_not_available", message=str(exc)),
            replay=True,
        )
    if staged_document and profile.source.canonical_url == staged_document.canonical_url:
        updated_source = profile.source.model_copy(
            update={
                "content_hash": staged_document.content_sha256,
                "retrieved_at": staged_document.retrieved_at,
                "retrieval_date": staged_document.retrieved_at.date(),
                "retrieval_date_precision": staged_document.retrieval_date_precision,
                "retrieval_route": staged_document.retrieval_route,
                "allowed_use": staged_document.allowed_use,
            }
        )
        profile = profile.model_copy(update={"source": updated_source})
    return ToolResult(
        status="replay_loaded",
        data=profile,
        entity_ids=(profile.product_id,),
        unknowns=("installed modules", "commercial demand", "purchase intention"),
        verification=VerificationStatus.CANDIDATE,
        replay=True,
    )


def generate_discovery_queries(profile: Any) -> ToolResult[dict[str, tuple[str, ...]]]:
    """Generate separate publication-first and institution-first query profiles."""
    from app.discovery.queries import (
        DiscoveryProfile,
        institution_first_queries,
        publication_first_queries,
    )
    from app.product_intelligence.profiles import profile_method_terms

    query_profile = DiscoveryProfile(
        product_name=f"{profile.manufacturer} {profile.model_name}",
        techniques=profile_method_terms(profile),
        country="India",
    )
    queries = {
        "publication_first": publication_first_queries(query_profile),
        "institution_first": institution_first_queries(query_profile),
    }
    return ToolResult(
        status="generated",
        data=queries,
        entity_ids=(profile.product_id,),
        unknowns=("retrieval coverage", "commercial demand"),
        verification=VerificationStatus.SUPPORTED,
        replay=True,
    )


def search_publications(
    request: OpenAlexWorksRequest, adapter: OpenAlexAdapter
) -> ToolResult[ProviderResponse]:
    """Call an injected OpenAlex adapter; usage is recorded from its response only."""
    try:
        response = adapter.search_works(request)
    except Exception as exc:
        return ToolResult(
            status="error",
            error=StructuredError(code="provider_error", message=type(exc).__name__),
            resource_usage=ResourceUsage(provider_calls=1),
        )
    return ToolResult(
        status="succeeded",
        data=response,
        resource_usage=ResourceUsage(provider_calls=1),
    )


def search_institutions(
    request: SearchRequest, adapter: SearchAdapter
) -> ToolResult[ProviderResponse]:
    """Call an injected institution discovery adapter (Parallel in production)."""
    try:
        response = adapter.search(request)
    except Exception as exc:
        return ToolResult(
            status="error",
            error=StructuredError(code="provider_error", message=type(exc).__name__),
            resource_usage=ResourceUsage(provider_calls=1),
        )
    return ToolResult(
        status="succeeded",
        data=response,
        resource_usage=ResourceUsage(provider_calls=1),
    )


def collect_source_evidence(
    observations: tuple[SourceObservation, ...],
) -> ToolResult[tuple[SourceObservation, ...]]:
    from app.discovery.evidence import grade_observation

    graded = tuple(
        item.model_copy(update={"grade": grade_observation(item)}) for item in observations
    )
    rejected = tuple(item.canonical_url for item in graded if item.grade.value == "rejected")
    return ToolResult(
        status="collected",
        data=graded,
        entity_ids=tuple(item.canonical_url for item in graded),
        unknowns=rejected,
        verification=VerificationStatus.CANDIDATE,
        replay=True,
    )


def resolve_identity(
    candidate: IdentityCandidate, known: tuple[IdentityCandidate, ...]
) -> ToolResult[IdentityResolution]:
    """Resolve only on exact ORCID/OpenAlex identifiers, never name similarity."""
    stable_ids = {
        "orcid": candidate.orcid,
        "openalex_author_id": candidate.openalex_author_id,
    }
    matches_by_entity: dict[str, set[str]] = {}
    for other in known:
        matches = {
            key for key, value in stable_ids.items() if value and value == getattr(other, key)
        }
        if matches:
            matches_by_entity.setdefault(other.source_entity_id, set()).update(matches)
    if len(matches_by_entity) == 1:
        entity_id, matches = next(iter(matches_by_entity.items()))
        resolved = IdentityResolution(
            status="confirmed_identifier_match",
            canonical_researcher_id=entity_id,
            matched_identifiers=tuple(sorted(matches)),
            rationale="Exact stable external identifier match.",
            current_affiliation=None,
        )
        return ToolResult(
            status=resolved.status,
            data=resolved,
            entity_ids=(entity_id,),
            unknowns=("current affiliation",),
            verification=VerificationStatus.SUPPORTED,
            replay=True,
        )
    if len(matches_by_entity) > 1:
        resolved = IdentityResolution(
            status="conflicting_identifier_matches",
            matched_identifiers=tuple(sorted(stable_ids)),
            rationale=(
                "Candidate identifiers resolve to multiple distinct people; no merge was made."
            ),
        )
        return ToolResult(
            status=resolved.status,
            data=resolved,
            entity_ids=tuple(sorted(matches_by_entity)),
            unknowns=("identity conflict", "current affiliation"),
            verification=VerificationStatus.DISPUTED,
            replay=True,
        )
    resolution = IdentityResolution(
        status="unresolved",
        rationale=(
            "No corroborated stable identifier match; names are not used to merge identities."
        ),
    )
    return ToolResult(
        status="unresolved",
        data=resolution,
        unknowns=("identity link", "current affiliation"),
        replay=True,
    )


def classify_research_method(
    observation: MethodObservation,
    *,
    product_terms: tuple[str, ...],
    registry: TerminologyRegistry,
) -> ToolResult[tuple[MethodAssessment, ...]]:
    results = assess_method_relevance(observation, product_terms, registry)
    return ToolResult(
        status="classified",
        data=results,
        entity_ids=(observation.publication_id,),
        evidence_ids=(observation.evidence.evidence_id,)
        if observation.evidence.evidence_id
        else (),
        unknowns=("individual equipment operation",),
        verification=VerificationStatus(observation.verification.value),
        replay=True,
    )


def align_parameters(
    research: ParameterObservation,
    product: ParameterObservation,
    proposal: AlignmentProposal | None,
    *,
    configuration_available: bool | None = None,
) -> ToolResult[ParameterAlignment]:
    result = deterministic_align_parameters(
        research,
        product,
        proposal,
        configuration_available=configuration_available,
    )
    return ToolResult(
        status=result.status.value,
        data=result,
        entity_ids=(research.parameter_id, product.parameter_id),
        evidence_ids=result.evidence_ids,
        unknowns=() if result.status.value != "insufficient_evidence" else (result.reason,),
        verification=VerificationStatus.SUPPORTED
        if result.status.value != "insufficient_evidence"
        else VerificationStatus.INSUFFICIENT,
        replay=True,
    )


def compare_requirements(
    research: ParameterObservation,
    product: ParameterObservation,
    proposal: AlignmentProposal | None,
    *,
    configuration_available: bool | None = None,
) -> ToolResult[ParameterAlignment]:
    """Compatibility comparison is a parameter-level finding, not a guarantee."""
    return align_parameters(
        research,
        product,
        proposal,
        configuration_available=configuration_available,
    )


def verify_claims(
    claims: tuple[dict[str, Any], ...],
    independent_decisions: dict[str, str],
) -> ToolResult[tuple[dict[str, Any], ...]]:
    results: list[dict[str, Any]] = []
    failures: list[str] = []
    if not claims:
        failures.append("empty_claim_set")
    for claim in claims:
        claim_id = str(claim.get("claim_id", ""))
        decision = independent_decisions.get(claim_id, "not_reviewed")
        row = {**claim, "verification_decision": decision}
        claim_state = str(claim.get("status", claim.get("state", "unknown"))).casefold()
        if (
            not (claim.get("evidence_ids") or claim.get("evidence_refs"))
            or decision not in {"confirmed", "supported"}
            or claim_state not in {"documented", "candidate", "supported", "verified"}
        ):
            failures.append(claim_id or "claim_without_id")
        results.append(row)
    return ToolResult(
        status="quality_gate_failed" if failures else "quality_gate_passed",
        data=tuple(results),
        entity_ids=tuple(str(claim.get("claim_id", "")) for claim in claims),
        unknowns=tuple(f"claim_not_publishable:{claim_id}" for claim_id in failures),
        verification=(
            VerificationStatus.INSUFFICIENT
            if failures
            else VerificationStatus.VERIFIED
            if all(
                independent_decisions.get(str(claim.get("claim_id", ""))) == "confirmed"
                for claim in claims
            )
            else VerificationStatus.SUPPORTED
        ),
        replay=True,
    )


def get_researcher_context(
    candidate: IdentityCandidate, context: ResearcherContext
) -> ToolResult[ResearcherContext]:
    if context.researcher.source_entity_id != candidate.source_entity_id:
        return ToolResult(
            status="error",
            error=StructuredError(
                code="context_identity_mismatch",
                message="Context belongs to another source entity.",
            ),
        )
    return ToolResult(
        status="context_loaded",
        data=context,
        entity_ids=(candidate.source_entity_id,),
        unknowns=context.unknowns,
        verification=VerificationStatus.SUPPORTED,
        replay=True,
    )

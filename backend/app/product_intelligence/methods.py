"""Evidence-preserving method classification and relevance screening."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.product_intelligence.models import (
    MethodObservation,
    MethodRole,
    SourceEvidence,
    VerificationState,
)
from app.product_intelligence.terminology import (
    TerminologyRegistry,
    default_registry,
    normalize_term,
)


@dataclass(frozen=True)
class MethodAssessment:
    publication_id: str
    product_term: str
    research_term: str
    role: MethodRole
    relation: str | None
    relevance: str
    reason: str
    evidence_url: str
    locator: str
    attribution: str


def classify_method(
    *,
    publication_id: str,
    original_term: str,
    role: MethodRole,
    evidence: SourceEvidence,
    registry: TerminologyRegistry,
    context: str | None = None,
) -> MethodObservation:
    """Attach a canonical term when reviewed aliases support it; preserve the supplied role."""
    canonical = registry.canonicalize(original_term, context=f"{context or ''} {original_term}")
    return MethodObservation(
        publication_id=publication_id,
        original_term=original_term,
        canonical_term=canonical,
        role=role,
        method_context=context,
        evidence=evidence,
        verification=evidence.verification,
        attribution="unknown",
        observed_date=evidence.source_date,
        observed_date_value=evidence.source_date_value,
        observed_date_precision=evidence.source_date_precision,
    )


def method_observation_from_cp4(
    publication: dict,
    method_evidence: dict,
    *,
    retrieval_date: date | None,
    verification: VerificationState = VerificationState.CANDIDATE,
    registry: TerminologyRegistry | None = None,
) -> MethodObservation:
    """Adapt frozen CP4 method rows without upgrading their verification state."""
    attribution = str(method_evidence.get("attribution", "unknown")).casefold()
    role_map = {
        "performed": MethodRole.PERFORMED,
        "mentioned": MethodRole.BACKGROUND,
        "background": MethodRole.BACKGROUND,
        "literature review": MethodRole.LITERATURE_REVIEW,
        "reference-only": MethodRole.REFERENCE_ONLY,
        "proposed": MethodRole.PROPOSED_FUTURE,
        "future work": MethodRole.PROPOSED_FUTURE,
        "facility": MethodRole.COLLABORATOR_OR_FACILITY,
        "collaborator": MethodRole.COLLABORATOR_OR_FACILITY,
    }
    role = role_map.get(attribution, MethodRole.UNKNOWN)
    performer_context = str(method_evidence.get("performer") or "").casefold()
    if any(
        term in performer_context for term in ("shared facility", "facility-based", "facility use")
    ):
        role = MethodRole.COLLABORATOR_OR_FACILITY
    url = publication.get("url")
    if not url:
        raise ValueError("CP4 publication observation has no source URL")
    retrieved = retrieval_date or (
        date.fromisoformat(publication["retrieved_on"]) if publication.get("retrieved_on") else None
    )
    year = publication.get("year")
    original_term = str(method_evidence.get("technique", "unknown"))
    terms = registry or default_registry()
    evidence = SourceEvidence(
        source_url=url,
        canonical_url=url,
        source_type=(
            "publication_full_text"
            if publication.get("source_level") == "full_article_text"
            else "publication_record"
        ),
        retrieval_route="saved_cp4_replay",
        retrieval_date=retrieved,
        retrieval_date_precision="day" if retrieved else None,
        source_date_value=str(year) if year is not None else None,
        source_date_precision="year" if year is not None else None,
        locator=str(method_evidence.get("locator", "locator unavailable")),
        excerpt=method_evidence.get("quote"),
        access_status="saved_observation",
        allowed_use="offline replay; verify current rights before external reuse",
        verification=verification,
    )
    return MethodObservation(
        publication_id=str(publication.get("doi") or publication.get("id") or "unknown"),
        original_term=original_term,
        canonical_term=terms.canonicalize(
            original_term,
            context=f"{method_evidence.get('locator', '')} {original_term}",
        ),
        role=role,
        method_context=str(method_evidence.get("locator", "")),
        attribution=str(method_evidence.get("performer", "unknown")),
        observed_date_value=str(year) if year is not None else None,
        observed_date_precision="year" if year is not None else None,
        verification=verification,
        evidence=evidence,
    )


def assess_method_relevance(
    observation: MethodObservation,
    product_terms: tuple[str, ...],
    registry: TerminologyRegistry,
) -> tuple[MethodAssessment, ...]:
    results: list[MethodAssessment] = []
    evidence_url = str(observation.evidence.canonical_url or observation.evidence.source_url)
    term = (
        observation.canonical_term
        or registry.canonicalize(observation.original_term, context=observation.method_context)
        or observation.original_term
    )
    for product_term in product_terms:
        relation = registry.relevance_relation(term, product_term)
        if observation.role == MethodRole.PERFORMED and observation.verification in {
            VerificationState.SUPPORTED,
            VerificationState.VERIFIED,
        }:
            if relation == "equivalent":
                relevance, reason = (
                    "direct_relevance",
                    "Verified performed technique has an exact reviewed mapping.",
                )
            elif relation in {"broader", "narrower", "related_scope"}:
                relevance, reason = (
                    "potential_relevance",
                    "A broader or narrower method relation supports follow-up only.",
                )
            elif relation in {"related", "complementary"}:
                relevance, reason = (
                    "discovery_expansion",
                    "Related or complementary methods support discovery expansion only.",
                )
            else:
                relevance, reason = (
                    "no_match",
                    "No reviewed method relation supports this product term.",
                )
        elif observation.role == MethodRole.ABSTRACT_SUPPORTED and relation:
            relevance, reason = (
                "potential_relevance",
                "Abstract evidence is insufficient to assert performed methodology "
                "from full methods.",
            )
        elif observation.role in {
            MethodRole.BACKGROUND,
            MethodRole.LITERATURE_REVIEW,
            MethodRole.REFERENCE_ONLY,
            MethodRole.PROPOSED_FUTURE,
        }:
            relevance, reason = (
                "not_performed",
                f"Method role {observation.role.value} is not performed evidence.",
            )
        elif observation.role == MethodRole.COLLABORATOR_OR_FACILITY:
            relevance, reason = (
                "facility_context",
                "Facility or collaborator contribution does not establish personal operation.",
            )
        else:
            relevance, reason = (
                "insufficient_evidence",
                "Method role or source verification is unknown.",
            )
        results.append(
            MethodAssessment(
                publication_id=observation.publication_id,
                product_term=product_term,
                research_term=term,
                role=observation.role,
                relation=relation,
                relevance=relevance,
                reason=reason,
                evidence_url=evidence_url,
                locator=observation.evidence.locator,
                attribution=observation.attribution,
            )
        )
    return tuple(results)


def observed_method_key(observation: MethodObservation) -> str:
    return normalize_term(observation.canonical_term or observation.original_term)

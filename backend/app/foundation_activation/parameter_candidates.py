"""Conservative offline candidate generation before semantic parameter alignment."""

from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum

from app.foundation_activation.llm import AzureStructuredOutputAdapter, StrictOutput
from app.foundation_activation.product import ParameterComparison, compare_product_requirement
from app.product_intelligence.models import ParameterObservation
from app.product_intelligence.parameters import PARAMETERS, normalize_value


class CandidateDisposition(StrEnum):
    SUBMIT = "submit"
    EXCLUDE = "exclude"


class ParameterPairCandidate(StrictOutput):
    research_parameter_id: str
    product_parameter_id: str
    research_observation_ref: str
    product_observation_ref: str
    disposition: CandidateDisposition
    reasons: tuple[str, ...] = ()
    configuration_dependent: bool = False
    manual_review_exists: bool = False
    source_ref_ids: tuple[str, ...] = ()


class ParameterCandidateSet(StrictOutput):
    candidates: tuple[ParameterPairCandidate, ...]
    excluded_pairs: tuple[ParameterPairCandidate, ...]
    input_research_count: int
    input_product_count: int


class SubmittedParameterCandidate(StrictOutput):
    candidate: ParameterPairCandidate
    comparison: ParameterComparison
    result_classification: str = "candidate_only_requires_human_review"
    sales_qualification: str = "unknown"
    performance_guarantee: str = "not_established"


class ParameterCandidateSubmission(StrictOutput):
    generated: ParameterCandidateSet
    submitted: tuple[SubmittedParameterCandidate, ...]
    llm_calls: int


def generate_parameter_candidates(
    research_parameters: Iterable[ParameterObservation],
    product_parameters: Iterable[ParameterObservation],
    *,
    manually_reviewed_pairs: frozenset[tuple[str, str]] = frozenset(),
) -> ParameterCandidateSet:
    """Select plausible pairs using exact semantic, subject, unit, context, and scope gates.

    This function only selects pairs for a later structured proposal. An emitted pair is
    not an alignment, product fit, compatibility claim, or commercial recommendation.
    """
    research = tuple(research_parameters)
    products = tuple(product_parameters)
    candidates: list[ParameterPairCandidate] = []
    excluded: list[ParameterPairCandidate] = []
    for r in research:
        for p in products:
            pair = (r.parameter_id, p.parameter_id)
            reasons: list[str] = []
            if r.parameter_id not in PARAMETERS or p.parameter_id not in PARAMETERS:
                reasons.append("unknown_canonical_parameter")
            elif r.parameter_id != p.parameter_id:
                reasons.append("canonical_parameter_mismatch")
            if r.quantity_kind != p.quantity_kind:
                reasons.append("quantity_kind_mismatch")
            if not _subjects_match(r.parameter_id, r.subject, p.subject):
                reasons.append("physical_subject_mismatch")
            if _normalize_observation(r) is None or _normalize_observation(p) is None:
                reasons.append("unit_missing_or_incompatible")
            technique_ok, technique_reason = _technique_compatible(r, p)
            if not technique_ok:
                # An explicitly recorded human alignment may remain visible as a
                # manual-only candidate when the saved source lacks technique context.
                # Conflicting technique evidence still excludes it.
                if not (
                    pair in manually_reviewed_pairs
                    and technique_reason == "technique_context_missing"
                ):
                    reasons.append(technique_reason)
            if (
                r.product_model_scope
                and p.product_model_scope
                and r.product_model_scope.casefold().strip()
                != p.product_model_scope.casefold().strip()
            ):
                reasons.append("product_model_scope_conflict")
            disposition = CandidateDisposition.EXCLUDE if reasons else CandidateDisposition.SUBMIT
            research_ref = _observation_ref(r)
            product_ref = _observation_ref(p)
            record = ParameterPairCandidate(
                research_parameter_id=r.parameter_id,
                product_parameter_id=p.parameter_id,
                research_observation_ref=research_ref,
                product_observation_ref=product_ref,
                disposition=disposition,
                reasons=tuple(reasons) if reasons else ("same canonical quantity and subject",),
                configuration_dependent=bool(p.configuration_dependency),
                manual_review_exists=pair in manually_reviewed_pairs,
                source_ref_ids=tuple(
                    value
                    for value in (
                        str(r.evidence.evidence_id or r.evidence.content_hash or ""),
                        str(p.evidence.evidence_id or p.evidence.content_hash or ""),
                    )
                    if value
                ),
            )
            (excluded if reasons else candidates).append(record)

    def key(item: ParameterPairCandidate) -> tuple[object, ...]:
        return (
            item.research_parameter_id,
            item.product_parameter_id,
            item.research_observation_ref,
            item.product_observation_ref,
            item.disposition.value,
            item.reasons,
        )

    candidates = list({key(item): item for item in candidates}.values())
    excluded = list({key(item): item for item in excluded}.values())
    return ParameterCandidateSet(
        candidates=tuple(sorted(candidates, key=key)),
        excluded_pairs=tuple(sorted(excluded, key=key)),
        input_research_count=len(research),
        input_product_count=len(products),
    )


def submit_parameter_candidates(
    generated: ParameterCandidateSet,
    research_parameters: Iterable[ParameterObservation],
    product_parameters: Iterable[ParameterObservation],
    *,
    adapter: AzureStructuredOutputAdapter,
    configuration_available: bool | None = None,
) -> ParameterCandidateSubmission:
    """Submit only generated plausible pairs to the existing structured interface."""
    research_by_ref = {_observation_ref(item): item for item in research_parameters}
    products_by_ref = {_observation_ref(item): item for item in product_parameters}
    submitted: list[SubmittedParameterCandidate] = []
    for pair in generated.candidates:
        r = research_by_ref.get(pair.research_observation_ref)
        p = products_by_ref.get(pair.product_observation_ref)
        if r is None or p is None:
            continue
        comparison = compare_product_requirement(
            r,
            p,
            adapter=adapter,
            configuration_available=configuration_available,
        )
        submitted.append(SubmittedParameterCandidate(candidate=pair, comparison=comparison))
    return ParameterCandidateSubmission(
        generated=generated,
        submitted=tuple(submitted),
        llm_calls=sum(item.comparison.llm_calls for item in submitted),
    )


def _normalize_observation(value: ParameterObservation) -> tuple[float, str] | None:
    for number, unit in (
        (value.original_value, value.original_unit),
        (value.normalized_value, value.normalized_unit),
    ):
        if number is not None and unit:
            return normalize_value(number, unit, value.quantity_kind)
    return None


def _observation_ref(value: ParameterObservation) -> str:
    """Stable identity for one source observation, distinct from its semantic ID."""
    evidence = value.evidence.evidence_id or value.evidence.content_hash or "no-hash"
    return f"{evidence}:{value.evidence.locator}"


def _subjects_match(parameter_id: str, left: str, right: str) -> bool:
    aliases = {
        "specimen_diameter": {"specimen", "sample", "wafer", "substrate"},
        "substrate_temperature": {"substrate", "specimen", "sample"},
        "target_diameter": {"target", "sputter target"},
    }
    left_norm = _normalize_subject(left)
    right_norm = _normalize_subject(right)
    if left_norm == right_norm:
        return True
    permitted = aliases.get(parameter_id, set())
    return left_norm in permitted and right_norm in permitted


def _normalize_subject(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    aliases = {"wafer": "wafer", "substrate wafer": "wafer", "sample": "sample"}
    return aliases.get(normalized, normalized)


def _technique_compatible(
    research: ParameterObservation, product: ParameterObservation
) -> tuple[bool, str]:
    # Parameter-specific context is authoritative. Source excerpts may cover multiple
    # sequential steps (e.g., sputter-prepared substrate followed by CVD growth).
    research_context = research.technique_context or research.evidence.excerpt or ""
    product_context = product.technique_context or product.evidence.excerpt or ""
    research_tags = _technique_tags(research_context)
    product_tags = _technique_tags(product_context)
    if not research_tags or not product_tags:
        return False, "technique_context_missing"
    specific = {"sputtering", "evaporation", "cvd", "pld", "ibad"}
    r_specific = research_tags & specific
    p_specific = product_tags & specific
    if r_specific and p_specific and not r_specific.intersection(p_specific):
        return False, "technique_context_conflict"
    if research_tags.intersection(product_tags):
        return True, "technique_context_compatible"
    if "thin_film_deposition" in research_tags or "thin_film_deposition" in product_tags:
        return True, "generic_deposition_context"
    return False, "technique_context_conflict"


def _technique_tags(value: str) -> set[str]:
    text = value.casefold()
    tags: set[str] = set()
    if re.search(r"\bsputter(?:ing)?\b", text):
        tags.add("sputtering")
    if re.search(r"\b(?:e\s*beam|electron[- ]beam|thermal) evaporation\b", text):
        tags.add("evaporation")
    if re.search(r"\b(?:cvd|chemical vapor deposition)\b", text):
        tags.add("cvd")
    if re.search(r"\b(?:pld|pulsed laser deposition)\b", text):
        tags.add("pld")
    if re.search(r"\b(?:ibad|ion beam assisted deposition)\b", text):
        tags.add("ibad")
    if re.search(r"\b(?:thin[- ]film|pvd|deposition)\b", text):
        tags.add("thin_film_deposition")
    return tags

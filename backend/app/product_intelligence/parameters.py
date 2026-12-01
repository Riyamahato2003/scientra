"""Semantic alignment gates followed by conservative deterministic comparisons."""

from __future__ import annotations

from dataclasses import dataclass
from math import isclose

from app.product_intelligence.models import (
    AlignmentProposal,
    AlignmentStatus,
    ParameterAlignment,
    ParameterObservation,
    VerificationState,
)


@dataclass(frozen=True)
class ParameterDefinition:
    parameter_id: str
    quantity_kind: str
    canonical_unit: str
    subject: str
    aliases: tuple[str, ...] = ()


PARAMETERS: dict[str, ParameterDefinition] = {
    "specimen_diameter": ParameterDefinition(
        "specimen_diameter", "length", "mm", "specimen", ("wafer diameter", "sample diameter")
    ),
    "target_diameter": ParameterDefinition(
        "target_diameter", "length", "mm", "sputter target", ("magnetron target size",)
    ),
    "target_thickness": ParameterDefinition("target_thickness", "length", "mm", "sputter target"),
    "target_to_substrate_distance": ParameterDefinition(
        "target_to_substrate_distance", "length", "mm", "target and substrate"
    ),
    "chamber_base_pressure": ParameterDefinition(
        "chamber_base_pressure", "pressure", "Pa", "chamber", ("ultimate pressure",)
    ),
    "process_working_pressure": ParameterDefinition(
        "process_working_pressure", "pressure", "Pa", "process chamber", ("deposition pressure",)
    ),
    "substrate_temperature": ParameterDefinition(
        "substrate_temperature", "temperature", "C", "substrate"
    ),
    "rf_source_power": ParameterDefinition("rf_source_power", "power", "W", "RF source"),
    "dc_source_power": ParameterDefinition("dc_source_power", "power", "W", "DC source"),
    "oxygen_concentration": ParameterDefinition(
        "oxygen_concentration", "concentration", "ppm", "atmosphere", ("oxygen level",)
    ),
    "water_concentration": ParameterDefinition(
        "water_concentration", "concentration", "ppm", "atmosphere", ("moisture concentration",)
    ),
    "excitation_wavelength": ParameterDefinition(
        "excitation_wavelength", "length", "nm", "excitation source"
    ),
}

UNIT_SCALE: dict[str, tuple[str, float, float]] = {
    "mm": ("length", 1.0, 0.0),
    "cm": ("length", 10.0, 0.0),
    "m": ("length", 1000.0, 0.0),
    "um": ("length", 0.001, 0.0),
    "µm": ("length", 0.001, 0.0),
    "nm": ("length", 0.000001, 0.0),
    "in": ("length", 25.4, 0.0),
    "inch": ("length", 25.4, 0.0),
    "inches": ("length", 25.4, 0.0),
    "pa": ("pressure", 1.0, 0.0),
    "kpa": ("pressure", 1000.0, 0.0),
    "mpa": ("pressure", 1_000_000.0, 0.0),
    "bar": ("pressure", 100_000.0, 0.0),
    "mbar": ("pressure", 100.0, 0.0),
    "c": ("temperature", 1.0, 0.0),
    "°c": ("temperature", 1.0, 0.0),
    "k": ("temperature", 1.0, -273.15),
    "w": ("power", 1.0, 0.0),
    "kw": ("power", 1000.0, 0.0),
    "ppm": ("concentration", 1.0, 0.0),
    "ppb": ("concentration", 0.001, 0.0),
}


def normalize_value(
    value: float | None, unit: str | None, quantity_kind: str
) -> tuple[float, str] | None:
    if value is None or unit is None:
        return None
    scale = UNIT_SCALE.get(unit.strip().casefold())
    if scale is None or scale[0] != quantity_kind:
        return None
    canonical_unit = {
        "length": "mm",
        "pressure": "Pa",
        "temperature": "C",
        "power": "W",
        "concentration": "ppm",
    }[quantity_kind]
    canonical_scale = UNIT_SCALE[canonical_unit.casefold()]
    base_value = value * scale[1] + scale[2]
    normalized = (base_value - canonical_scale[2]) / canonical_scale[1]
    return normalized, canonical_unit


def _evidence_ids(*observations: ParameterObservation) -> tuple:
    return tuple(o.evidence.evidence_id for o in observations if o.evidence.evidence_id is not None)


def _normalized_observation_value(
    observation: ParameterObservation,
) -> tuple[float, str] | None:
    """Normalize from the original measurement and reject inconsistent cached values."""
    source_value = observation.original_value
    source_unit = observation.original_unit
    if source_value is not None and source_unit is not None:
        converted = normalize_value(source_value, source_unit, observation.quantity_kind)
        if converted is None:
            return None
        if observation.normalized_value is not None or observation.normalized_unit is not None:
            if observation.normalized_value is None or observation.normalized_unit is None:
                return None
            cached = normalize_value(
                observation.normalized_value,
                observation.normalized_unit,
                observation.quantity_kind,
            )
            if cached is None or not isclose(converted[0], cached[0], rel_tol=1e-9, abs_tol=1e-9):
                return None
        return converted
    if observation.normalized_value is not None and observation.normalized_unit is not None:
        return normalize_value(
            observation.normalized_value,
            observation.normalized_unit,
            observation.quantity_kind,
        )
    return None


def align_parameters(
    research: ParameterObservation,
    product: ParameterObservation,
    proposal: AlignmentProposal | None,
    *,
    configuration_available: bool | None = None,
) -> ParameterAlignment:
    """Validate an LLM alignment proposal before numerical comparison.

    A semantic ID is part of the frozen domain contract. Units alone never align quantities.
    """
    ids = _evidence_ids(research, product)
    base = dict(
        research_parameter_id=research.parameter_id,
        product_parameter_id=product.parameter_id,
        evidence_ids=ids,
    )
    if (
        proposal is None
        or proposal.observed_parameter_id != research.parameter_id
        or proposal.product_parameter_id != product.parameter_id
    ):
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            reason="No matching structured semantic alignment proposal was supplied.",
        )
    if proposal.confidence < 0.8:
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            reason="Alignment confidence is below the reviewed acceptance threshold.",
        )
    research_definition = PARAMETERS.get(research.parameter_id)
    product_definition = PARAMETERS.get(product.parameter_id)
    if (
        research_definition is None
        or product_definition is None
        or research_definition.parameter_id != product_definition.parameter_id
        or research.quantity_kind != product.quantity_kind
        or research_definition.quantity_kind != product_definition.quantity_kind
        or research.subject.casefold().strip() != product.subject.casefold().strip()
    ):
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            reason=(
                "Canonical quantity, subject, or physical quantity kind differs; "
                "values were not compared."
            ),
        )
    r_value = _normalized_observation_value(research)
    p_value = _normalized_observation_value(product)
    if r_value is None or p_value is None:
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            reason="One or both values lack a supported unit conversion.",
        )
    accepted_states = {VerificationState.SUPPORTED, VerificationState.VERIFIED}
    if (
        research.verification not in accepted_states
        or product.verification not in accepted_states
        or research.evidence.verification not in accepted_states
        or product.evidence.verification not in accepted_states
        or not research.evidence.excerpt
        or not product.evidence.excerpt
        or research.evidence.evidence_id is None
        or product.evidence.evidence_id is None
    ):
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            normalized_research_value=r_value[0],
            normalized_product_value=p_value[0],
            normalized_unit=r_value[1],
            reason=(
                "Both observations and their source evidence must be supported or verified, "
                "have source excerpts, and link to persisted evidence IDs."
            ),
        )
    if (
        product.product_model_scope
        and research.product_model_scope
        and product.product_model_scope != research.product_model_scope
    ):
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            reason="Product model scope does not match the requested scope.",
        )
    if configuration_available is False:
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.DOCUMENTED_INCOMPATIBILITY,
            normalized_research_value=r_value[0],
            normalized_product_value=p_value[0],
            normalized_unit=r_value[1],
            reason="Required configuration is documented as unavailable.",
        )
    if configuration_available is None and product.configuration_dependency:
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.CONFIGURATION_DEPENDENT,
            normalized_research_value=r_value[0],
            normalized_product_value=p_value[0],
            normalized_unit=r_value[1],
            reason=(
                f"Required optional configuration is unresolved: {product.configuration_dependency}"
            ),
        )
    if (
        research.conditions
        and product.conditions
        and research.conditions.casefold().strip() != product.conditions.casefold().strip()
    ):
        return ParameterAlignment(
            **base,
            status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
            normalized_research_value=r_value[0],
            normalized_product_value=p_value[0],
            normalized_unit=r_value[1],
            conditions_status="mismatch",
            reason="Operating conditions differ.",
        )
    conditions_status = "text_match" if research.conditions and product.conditions else "unknown"
    operator = product.operator
    requested = r_value[0]
    documented = p_value[0]
    if operator in {"<=", "max", "maximum"}:
        required_upper = requested
        if research.upper_bound is not None:
            bound = normalize_value(
                research.upper_bound,
                research.original_unit or research.normalized_unit,
                research.quantity_kind,
            )
            if bound is None:
                return ParameterAlignment(
                    **base,
                    status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
                    reason="Research range has no supported unit for its upper bound.",
                )
            required_upper = bound[0]
        compatible = required_upper <= documented
        required_lower = requested
        if research.lower_bound is not None:
            bound = normalize_value(
                research.lower_bound,
                research.original_unit or research.normalized_unit,
                research.quantity_kind,
            )
            if bound is None:
                return ParameterAlignment(
                    **base,
                    status=AlignmentStatus.INSUFFICIENT_EVIDENCE,
                    reason="Research range has no supported unit for its lower bound.",
                )
            required_lower = bound[0]
        range_overlaps = required_lower <= documented
        status = (
            AlignmentStatus.DOCUMENTED_MATCH
            if compatible and conditions_status == "text_match"
            else AlignmentStatus.POTENTIAL_MATCH
            if compatible
            else AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
            if not range_overlaps
            else AlignmentStatus.INSUFFICIENT_EVIDENCE
        )
        reason = (
            "Requirement is within the documented dimensional ceiling."
            if compatible
            else "Required range exceeds the documented product ceiling."
            if status == AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
            else (
                "Required range crosses the documented product ceiling; "
                "compatibility is not established."
            )
        )
    elif operator == "<":
        # An upper bound less stringent than requested cannot establish the requirement.
        status = (
            AlignmentStatus.INSUFFICIENT_EVIDENCE
            if documented >= requested
            else AlignmentStatus.POTENTIAL_MATCH
        )
        reason = (
            "The documented strict bound does not establish the stricter required threshold."
            if status == AlignmentStatus.INSUFFICIENT_EVIDENCE
            else "The documented strict bound is numerically stricter; operating "
            "conditions still require confirmation."
        )
    elif operator in {">=", "min", "minimum"}:
        compatible = requested >= documented
        status = (
            AlignmentStatus.DOCUMENTED_MATCH
            if compatible and conditions_status == "text_match"
            else AlignmentStatus.POTENTIAL_MATCH
            if compatible
            else AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
        )
        reason = (
            "Requirement meets the documented lower bound."
            if compatible
            else "Requirement falls below the documented lower bound."
        )
    else:
        equal = isclose(requested, documented, rel_tol=1e-9, abs_tol=1e-9)
        status = (
            AlignmentStatus.DOCUMENTED_MATCH
            if equal and conditions_status == "text_match"
            else AlignmentStatus.POTENTIAL_MATCH
            if equal
            else AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
        )
        reason = (
            "Normalized values match, but this is a parameter-level comparison only."
            if equal
            else "Normalized parameter values differ."
        )
    return ParameterAlignment(
        **base,
        status=status,
        normalized_research_value=requested,
        normalized_product_value=documented,
        normalized_unit=r_value[1],
        conditions_status=conditions_status,
        reason=reason,
    )

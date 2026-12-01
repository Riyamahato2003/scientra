"""Deterministic comparison of independently reviewed source assertions.

This module never creates manufacturer commitments. It requires source,
extraction, and semantic-alignment records before comparing values.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from app.commercial.qualification import Strict
from app.product_intelligence.parameters import normalize_value


class EvidenceSource(Strict):
    evidence_id: str = Field(min_length=1)
    document_role: Literal["customer_requirement", "manufacturer_declaration"]
    source_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str = Field(min_length=1)
    text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    extraction_id: str = Field(min_length=1)
    locator: str = Field(min_length=1)
    source_date: date | None = None
    retrieved_at: datetime

    @model_validator(mode="after")
    def check_source_integrity(self):
        actual_hash = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        if actual_hash != self.text_sha256:
            raise ValueError("extracted source text hash mismatch")
        if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
            raise ValueError("source retrieval time must include a timezone")
        return self


class AlignmentReview(Strict):
    review_id: str = Field(min_length=1)
    assertion_ids: tuple[str, ...] = Field(min_length=1)
    verdict: Literal["aligned", "unresolved", "misaligned"]
    reviewer_id: str = Field(min_length=1)
    reviewed_at: datetime

    @model_validator(mode="after")
    def check_review_time(self):
        if self.reviewed_at.tzinfo is None or self.reviewed_at.utcoffset() is None:
            raise ValueError("alignment review time must include a timezone")
        return self


class Assertion(Strict):
    assertion_id: str = Field(min_length=1)
    document_role: Literal["customer_requirement", "manufacturer_declaration"]
    parameter: str
    subject: str
    quantity_kind: Literal["length", "pressure", "temperature", "power", "concentration"]
    scope: str
    conditions: str
    pressure_basis: Literal["absolute", "gauge", "differential", "unknown"] = "unknown"
    temperature_basis: Literal["absolute", "delta", "unknown"] = "unknown"
    assertion_semantics: Literal[
        "requirement", "guarantee", "capability_range", "setpoint", "unknown"
    ] = "unknown"
    operator: Literal["=", "<=", ">=", "<", ">", "range"]
    value: float = Field(allow_inf_nan=False)
    unit: str
    upper_value: float | None = Field(default=None, allow_inf_nan=False)
    tolerance: float = Field(default=0, ge=0, allow_inf_nan=False)
    evidence_id: str = Field(min_length=1)
    locator: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)
    extraction_id: str = Field(min_length=1)
    alignment_review_id: str = Field(min_length=1)
    source_date: date | None = None
    critical: bool = False

    @model_validator(mode="after")
    def check_bounds_and_physical_values(self):
        if not self.locator.strip() or not self.excerpt.strip():
            raise ValueError("source locator and excerpt must be non-empty")
        if self.operator == "range" and (self.upper_value is None or self.upper_value < self.value):
            raise ValueError("range requires ordered endpoints")
        if self.operator != "range" and self.upper_value is not None:
            raise ValueError("upper endpoint requires range")
        if self.tolerance and self.operator != "=":
            raise ValueError("tolerance currently supported only for equality")
        if self.quantity_kind == "length":
            values = (self.value,) if self.upper_value is None else (self.value, self.upper_value)
            if (
                any(value < 0 for value in values)
                or self.operator == "="
                and self.value == 0
                or self.operator == "="
                and self.value - self.tolerance < 0
            ):
                raise ValueError("physical dimensions cannot be negative or zero")
        if self.quantity_kind in {"power", "concentration"}:
            values = (self.value,) if self.upper_value is None else (self.value, self.upper_value)
            if any(value < 0 for value in values):
                raise ValueError("power and concentration cannot be negative")
        if self.quantity_kind == "pressure" and self.pressure_basis == "absolute":
            values = (self.value,) if self.upper_value is None else (self.value, self.upper_value)
            if any(value < 0 for value in values):
                raise ValueError("absolute pressure cannot be negative")
        if self.quantity_kind != "pressure" and self.pressure_basis != "unknown":
            raise ValueError("pressure basis is only valid for pressure quantities")
        if self.quantity_kind != "temperature" and self.temperature_basis != "unknown":
            raise ValueError("temperature basis is only valid for temperature quantities")
        if self.quantity_kind == "temperature" and self.temperature_basis == "absolute":
            unit = self.unit.strip().casefold()
            scale = {"c": (1.0, 0.0), "°c": (1.0, 0.0), "k": (1.0, -273.15)}.get(unit)
            if scale is not None:
                values = (
                    (self.value,) if self.upper_value is None else (self.value, self.upper_value)
                )
                if any(value * scale[0] + scale[1] < -273.15 for value in values):
                    raise ValueError("absolute temperature is below zero kelvin")
        return self


def _source_map(
    evidence_sources: Mapping[str, EvidenceSource | dict] | None,
) -> dict[str, EvidenceSource]:
    if evidence_sources is None:
        return {}
    sources: dict[str, EvidenceSource] = {}
    for key, value in evidence_sources.items():
        try:
            source = (
                value if isinstance(value, EvidenceSource) else EvidenceSource.model_validate(value)
            )
        except ValidationError:
            return {}
        if key != source.evidence_id or key in sources:
            return {}
        sources[key] = source
    return sources


def _review_map(
    alignment_reviews: Mapping[str, AlignmentReview | dict] | None,
) -> dict[str, AlignmentReview]:
    if alignment_reviews is None:
        return {}
    reviews: dict[str, AlignmentReview] = {}
    for key, value in alignment_reviews.items():
        try:
            review = (
                value
                if isinstance(value, AlignmentReview)
                else AlignmentReview.model_validate(value)
            )
        except ValidationError:
            return {}
        if key != review.review_id or key in reviews:
            return {}
        reviews[key] = review
    return reviews


def _normal(assertion: Assertion, value: float) -> float | None:
    """Normalize a finite value without erasing absolute/delta semantics."""
    if not math.isfinite(value):
        return None
    if assertion.quantity_kind == "pressure" and assertion.unit.casefold() in {"torr", "mtorr"}:
        normalized = (
            value * 133.32236842105263 * (0.001 if assertion.unit.casefold() == "mtorr" else 1)
        )
        return normalized if math.isfinite(normalized) else None
    if assertion.quantity_kind == "temperature" and assertion.temperature_basis == "delta":
        unit = assertion.unit.strip().casefold()
        factors = {"c": 1.0, "°c": 1.0, "k": 1.0}
        factor = factors.get(unit)
        normalized = value * factor if factor is not None else None
        return normalized if normalized is not None and math.isfinite(normalized) else None
    converted = normalize_value(value, assertion.unit, assertion.quantity_kind)
    if converted is None or not math.isfinite(converted[0]):
        return None
    return converted[0]


def _interval(assertion: Assertion):
    value = _normal(assertion, assertion.value)
    if value is None:
        return None
    if assertion.operator == "=":
        lo = _normal(assertion, assertion.value - assertion.tolerance)
        hi = _normal(assertion, assertion.value + assertion.tolerance)
        return (lo, hi, True, True) if lo is not None and hi is not None else None
    if assertion.operator == "range":
        high = _normal(assertion, assertion.upper_value)
        return (value, high, True, True) if high is not None else None
    if assertion.operator in {"<", "<="}:
        return (float("-inf"), value, False, assertion.operator == "<=")
    return (value, float("inf"), assertion.operator == ">=", False)


def _same_context(first: Assertion, second: Assertion) -> bool:
    fields = ("parameter", "subject", "quantity_kind", "scope", "conditions")
    if not all(
        getattr(first, field).strip().casefold() not in {"", "unknown", "unspecified", "not stated"}
        and getattr(first, field).strip().casefold() == getattr(second, field).strip().casefold()
        for field in fields
    ):
        return False
    if first.quantity_kind == "pressure":
        if first.pressure_basis == "unknown" or second.pressure_basis == "unknown":
            return False
        if first.pressure_basis != second.pressure_basis:
            return False
    if first.quantity_kind == "temperature":
        if first.temperature_basis == "unknown" or second.temperature_basis == "unknown":
            return False
        if first.temperature_basis != second.temperature_basis:
            return False
    return True


def _ready(
    assertion: Assertion,
    evidence_ids: frozenset[str],
    sources: Mapping[str, EvidenceSource],
    reviews: Mapping[str, AlignmentReview],
) -> bool:
    source = sources.get(assertion.evidence_id)
    review = reviews.get(assertion.alignment_review_id)
    if source is None or review is None:
        return False
    normalized_excerpt = " ".join(assertion.excerpt.split())
    normalized_source = " ".join(source.text.split())
    return bool(
        assertion.evidence_id in evidence_ids
        and source.document_role == assertion.document_role
        and source.extraction_id == assertion.extraction_id
        and source.locator == assertion.locator
        and (assertion.source_date is None or assertion.source_date == source.source_date)
        and len(normalized_excerpt) >= 3
        and normalized_excerpt in normalized_source
        and review.verdict == "aligned"
        and assertion.assertion_id in review.assertion_ids
    )


def _subset(inner, outer) -> bool:
    first_low, first_high, first_low_closed, first_high_closed = inner
    outer_low, outer_high, outer_low_closed, outer_high_closed = outer
    return (
        first_low > outer_low
        or first_low == outer_low
        and (not first_low_closed or outer_low_closed)
    ) and (
        first_high < outer_high
        or first_high == outer_high
        and (not first_high_closed or outer_high_closed)
    )


def _disjoint(first, second) -> bool:
    return (
        first[1] < second[0]
        or second[1] < first[0]
        or first[1] == second[0]
        and not (first[3] and second[2])
        or second[1] == first[0]
        and not (second[3] and first[2])
    )


def compare(
    requirement: Assertion,
    declaration: Assertion,
    *,
    evidence: frozenset[str],
    evidence_sources: Mapping[str, EvidenceSource | dict] | None = None,
    alignment_reviews: Mapping[str, AlignmentReview | dict] | None = None,
) -> dict:
    result = {
        "requirement_id": requirement.assertion_id,
        "declaration_id": declaration.assertion_id,
        "evidence_ids": [requirement.evidence_id, declaration.evidence_id],
        "critical": requirement.critical,
        "status": "unclear",
        "reason": "Source, extraction, semantic alignment, scope or condition is unresolved.",
    }
    sources = _source_map(evidence_sources)
    reviews = _review_map(alignment_reviews)
    if (
        requirement.document_role != "customer_requirement"
        or declaration.document_role != "manufacturer_declaration"
        or requirement.assertion_semantics != "requirement"
        or declaration.assertion_semantics not in {"guarantee", "capability_range", "setpoint"}
        or not _ready(requirement, evidence, sources, reviews)
        or not _ready(declaration, evidence, sources, reviews)
        or not _same_context(requirement, declaration)
    ):
        return result
    required_values = _interval(requirement)
    declared_values = _interval(declaration)
    if required_values is None or declared_values is None:
        return {**result, "reason": "Unsupported or nonfinite unit conversion."}
    if declaration.assertion_semantics == "guarantee" and _subset(declared_values, required_values):
        return {
            **result,
            "status": "supported",
            "reason": "Manufacturer-declared values are contained in the requirement.",
        }
    if declaration.assertion_semantics == "capability_range":
        if declaration.operator in {"range", "="} and _subset(required_values, declared_values):
            return {
                **result,
                "status": "supported",
                "reason": "The complete requirement is within the documented capability range.",
            }
        if _disjoint(required_values, declared_values):
            return {
                **result,
                "status": "mismatch",
                "reason": "The documented capability range does not reach the requirement.",
            }
        return {
            **result,
            "reason": "The capability statement does not establish a complete supported range.",
        }
    if declaration.assertion_semantics == "setpoint":
        if declared_values == required_values:
            return {
                **result,
                "status": "supported",
                "reason": "The manufacturer declaration matches the requested setpoint.",
            }
        if _disjoint(required_values, declared_values):
            return {
                **result,
                "status": "mismatch",
                "reason": "The declared setpoint is disjoint from the requested setpoint.",
            }
        return {
            **result,
            "reason": "A declaration overlap does not establish the requested setpoint.",
        }
    if _disjoint(required_values, declared_values):
        return {
            **result,
            "status": "mismatch",
            "reason": "Declared values are disjoint from the required values.",
        }
    return {
        **result,
        "reason": "Declared and required ranges overlap without establishing compliance.",
    }


def contradictions(
    declarations: tuple[Assertion, ...],
    *,
    evidence: frozenset[str],
    evidence_sources: Mapping[str, EvidenceSource | dict] | None = None,
    alignment_reviews: Mapping[str, AlignmentReview | dict] | None = None,
) -> list[dict]:
    sources = _source_map(evidence_sources)
    reviews = _review_map(alignment_reviews)
    result = []
    for index, first in enumerate(declarations):
        for second in declarations[index + 1 :]:
            if (
                first.document_role == second.document_role == "manufacturer_declaration"
                and _ready(first, evidence, sources, reviews)
                and _ready(second, evidence, sources, reviews)
                and _same_context(first, second)
            ):
                left, right = _interval(first), _interval(second)
                if left is not None and right is not None and _disjoint(left, right):
                    result.append(
                        {
                            "status": "contradictory_declarations",
                            "assertions": [first.assertion_id, second.assertion_id],
                            "evidence_ids": [first.evidence_id, second.evidence_id],
                            "action": (
                                "Request manufacturer clarification; do not issue a commitment."
                            ),
                        }
                    )
    return result

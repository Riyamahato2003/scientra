"""Evidence stages, not purchase probabilities. All dates are evaluated as-of."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReviewedSignal(Strict):
    signal_id: str = Field(min_length=1, max_length=240)
    account_id: str
    product_id: str
    kind: Literal[
        "application_fit",
        "ongoing_research",
        "awarded_funding",
        "equipment_requirement",
        "sanctioned_equipment_funding",
        "open_procurement",
        "confirmed_requirement",
        "installed_equipment",
        "historical_award",
    ]
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    source_date: date
    retrieved_at: datetime
    valid_until: date | None = None
    project_id: str | None = None
    # Repeated IDs are versions of one reviewed record. Later versions must
    # explicitly supersede the previous version; otherwise the ID is ambiguous.
    version: int = Field(default=1, ge=1)
    supersedes_version: int | None = Field(default=None, ge=1)
    independent_review: Literal["supported", "partial", "unresolved", "contradicted"]
    primary_source: bool = False
    eligibility: Literal["eligible", "ineligible", "unknown"] = "unknown"
    fit_basis: Literal["direct", "potential", "unresolved"] = "unresolved"
    notice_status: Literal["active", "closed", "cancelled", "revoked", "unknown"] = "unknown"


class Qualification(Strict):
    account_id: str
    product_id: str
    level: Literal["unknown", "L1", "L2", "L3", "L4", "L5"]
    evidence_ids: tuple[str, ...] = ()
    signal_ids: tuple[str, ...] = ()
    explanation: str
    procurement_eligibility: str = "unknown"
    bid_ready: bool = False
    unknowns: tuple[str, ...] = ()
    next_action: str


def qualify(
    account_id: str,
    product_id: str,
    signals: tuple[ReviewedSignal, ...],
    *,
    as_of: date,
    resolved_evidence_ids: frozenset[str],
) -> Qualification:
    """Only trusted host-reviewed inputs, never model/client-asserted review flags.

    Conservative date policy: active signals require an explicit validity interval.
    No automatic L6. Historical installations/awards do not create current demand.
    """
    by_id: dict[str, list[ReviewedSignal]] = {}
    for signal in signals:
        by_id.setdefault(signal.signal_id, []).append(signal)

    effective: list[ReviewedSignal] = []
    for versions in by_id.values():
        # Ignore future information before resolving versions. An observation
        # retrieved after the as-of date cannot revoke an earlier result yet.
        dated = [
            item
            for item in versions
            if item.source_date <= as_of
            and item.retrieved_at.tzinfo is not None
            and item.retrieved_at.date() <= as_of
        ]
        if not dated:
            continue
        version_map: dict[int, ReviewedSignal] = {}
        ambiguous = False
        for item in dated:
            if item.version in version_map:
                ambiguous = True
                break
            version_map[item.version] = item
        if ambiguous:
            continue
        ordered = [version_map[n] for n in sorted(version_map)]
        if [item.version for item in ordered] != list(range(1, len(ordered) + 1)):
            continue
        if ordered[0].supersedes_version is not None:
            continue
        for previous, current in zip(ordered, ordered[1:], strict=False):
            if (
                current.supersedes_version != previous.version
                or current.retrieved_at < previous.retrieved_at
            ):
                ambiguous = True
                break
        if ambiguous:
            continue
        effective.append(ordered[-1])

    eligible = [
        s
        for s in effective
        if s.account_id == account_id
        and s.product_id == product_id
        and s.independent_review == "supported"
        and s.primary_source
        and set(s.evidence_ids) <= resolved_evidence_ids
    ]

    def by_kind(*kinds: str, active: bool = False) -> list[ReviewedSignal]:
        return [
            s
            for s in eligible
            if s.kind in kinds
            and (not active or s.valid_until is not None and s.valid_until >= as_of)
        ]

    fit = [s for s in by_kind("application_fit") if s.fit_basis == "direct"]
    activity = by_kind("ongoing_research", active=True)
    grants = [
        s
        for s in by_kind("awarded_funding", active=True)
        if s.project_id and any(a.project_id == s.project_id for a in activity)
    ]
    demand = by_kind("equipment_requirement", "sanctioned_equipment_funding", active=True)
    notices = [
        s
        for s in by_kind("open_procurement", "confirmed_requirement", active=True)
        if s.notice_status == "active"
    ]
    level, used, reason, action = (
        "unknown",
        [],
        "Relevant account not independently established.",
        "Investigate original evidence.",
    )
    if fit:
        level, used, reason, action = (
            "L1",
            fit,
            "Verified application fit; no current demand established.",
            "Check current research and equipment needs.",
        )
        if activity:
            level, used, reason, action = (
                "L2",
                fit + activity,
                "Dated relevant activity remains valid.",
                "Investigate linked awarded funding.",
            )
        if activity and grants:
            level, used, reason, action = (
                "L3",
                fit + activity + grants,
                "Awarded funding linked to active research; equipment allocation is not implied.",
                "Check sanctioned equipment allocation or documented need.",
            )
        if demand:
            level, used, reason, action = (
                "L4",
                fit + demand,
                "Specific active equipment demand or sanctioned equipment funding.",
                "Confirm requirement, timing and eligibility.",
            )
        if notices:
            level, used, reason, action = (
                "L5",
                fit + notices,
                "Active primary procurement or documented requirement.",
                "Sales reviewer must confirm fit, need and pursuit.",
            )
    eligibility = "unknown"
    if level == "L5":
        values = {s.eligibility for s in notices}
        eligibility = values.pop() if len(values) == 1 else "unknown"
        if eligibility == "ineligible":
            action = "Eligibility is ineligible; do not pursue this procurement."
        elif eligibility == "unknown":
            action = "Verify procurement eligibility before recommending pursuit."
    return Qualification(
        account_id=account_id,
        product_id=product_id,
        level=level,
        evidence_ids=tuple(sorted({e for s in used for e in s.evidence_ids})),
        signal_ids=tuple(sorted({s.signal_id for s in used})),
        explanation=reason,
        procurement_eligibility=eligibility,
        # Even L5 does not establish all bid-ready requirements.
        unknowns=("installed configuration", "remaining budget", "sales confirmation"),
        next_action=action,
    )

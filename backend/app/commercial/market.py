"""Build documented market records without inferring absent installations."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field

from app.commercial.qualification import Strict


class MarketRecord(Strict):
    record_id: str = Field(min_length=1, max_length=240)
    account_id: str
    manufacturer: str
    model: str | None = None
    category: str
    kind: Literal["documented_installation", "historical_purchase", "historical_award"]
    observed_on: date
    retrieved_on: date
    version: int = Field(default=1, ge=1)
    supersedes_version: int | None = Field(default=None, ge=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    independent_review: Literal["supported", "partial", "unresolved", "contradicted"]
    primary_source: bool


def _current_records(records: tuple[MarketRecord, ...], *, as_of: date) -> tuple[MarketRecord, ...]:
    by_id: dict[str, list[MarketRecord]] = {}
    for record in records:
        if record.observed_on <= as_of and record.retrieved_on <= as_of:
            by_id.setdefault(record.record_id, []).append(record)

    current = []
    for versions in by_id.values():
        version_map: dict[int, MarketRecord] = {}
        ambiguous = False
        for record in versions:
            if record.version in version_map:
                ambiguous = True
                break
            version_map[record.version] = record
        if ambiguous:
            continue
        ordered = [version_map[n] for n in sorted(version_map)]
        if [record.version for record in ordered] != list(range(1, len(ordered) + 1)):
            continue
        if ordered[0].supersedes_version is not None:
            continue
        for previous, record in zip(ordered, ordered[1:], strict=False):
            if (
                record.supersedes_version != previous.version
                or record.retrieved_on < previous.retrieved_on
            ):
                ambiguous = True
                break
        if not ambiguous:
            current.append(ordered[-1])
    return tuple(current)


def market_map(
    records: tuple[MarketRecord, ...],
    *,
    as_of: date,
    resolved_evidence_ids: frozenset[str],
    product_category: str,
    product_manufacturer: str | None = None,
    product_model: str | None = None,
    relevant_accounts: tuple[str, ...] = (),
) -> dict:
    """Return only records within the selected product's explicit market scope.

    Unknown product categories cannot establish coverage. Record conflicts are
    resolved only by explicit, chronological version links; duplicate or gapped
    versions remain unknown. Awards never count as installations.
    """
    accepted = []
    for record in _current_records(records, as_of=as_of):
        if not (
            record.primary_source
            and record.independent_review == "supported"
            and set(record.evidence_ids) <= resolved_evidence_ids
        ):
            continue
        if (
            product_category.casefold() == "unknown"
            or record.category.strip().casefold() != product_category.strip().casefold()
        ):
            continue
        if (
            product_manufacturer
            and record.manufacturer.strip().casefold() != product_manufacturer.strip().casefold()
        ):
            continue
        if (
            product_model
            and (record.model or "").strip().casefold() != product_model.strip().casefold()
        ):
            continue
        accepted.append(record)

    covered = {record.account_id for record in accepted if record.kind == "documented_installation"}
    return {
        "as_of": as_of.isoformat(),
        "scope": {
            "product_category": product_category,
            "manufacturer": product_manufacturer,
            "model": product_model,
        },
        "records": [record.model_dump(mode="json") for record in accepted],
        "accounts_to_investigate": [
            {"account_id": account, "installation_status": "unknown"}
            for account in sorted(set(relevant_accounts) - covered)
        ],
        "market_share": "not_established",
        "current_operating_status": "not_established",
        "note": "No record is not evidence of no installation. Historical awards are not installs.",
    }

"""Read-only, opt-in localhost showcase of a completed CP5 run.

No request-supplied paths, writes, uploads, inference, or customer documents.
This is not tenant authentication. The server operator controls the single run
directory and access token. Never expose it publicly.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException

from app.commercial.demo_audit import synthetic_audit
from app.commercial.market import MarketRecord, market_map
from app.commercial.qualification import ReviewedSignal, qualify
from app.cp5.evidence import (
    Candidate,
    Capability,
    Evidence,
    FindingProposal,
    Review,
    canonical,
    exact_quote,
    key,
)

router = APIRouter(prefix="/v1/showcase", tags=["local-showcase"])
MAX_BYTES = 16_000_000
ROOT = Path(__file__).resolve().parents[3]


def _read(path: Path) -> str:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ValueError("missing or oversized local replay artifact")
    return path.read_text(encoding="utf-8")


def _public_url(value: str) -> bool:
    parsed = urlparse(value)
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not (parsed.username or parsed.password)
    )


def _discovery_summary(result: dict) -> dict:
    raw = result.get("discovery_usage") or {}
    skipped = raw.get("skipped") or {}
    failed_lanes = [
        lane
        for lane, key in (
            ("publication_search", "publication_search_failed"),
            ("institution_search", "institution_search_failed"),
        )
        if skipped.get(key, 0)
    ]
    return {
        "mode": raw.get("mode", "unknown"),
        "fixture_provider_attempts": raw.get("fixture_provider_attempts", 0),
        "external_provider_calls": raw.get("external_provider_calls", 0),
        "failed_lanes": failed_lanes,
        "skipped": skipped,
    }


def _authorized(token: str | None) -> Path:
    expected = os.environ.get("SCIENTRA_SHOWCASE_TOKEN", "")
    configured = os.environ.get("SCIENTRA_SHOWCASE_RUN_DIR", "")
    if not expected or not configured or len(expected) < 24:
        raise HTTPException(status_code=404, detail="Showcase disabled")
    if token is None or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Showcase access denied")
    configured_path = Path(configured)
    if configured_path.is_symlink():
        raise HTTPException(status_code=503, detail="Invalid showcase run configuration")
    run = configured_path.resolve()
    allowed = (ROOT / "experiments" / "scientific_research_runs").resolve()
    if not run.is_relative_to(allowed):
        raise HTTPException(status_code=503, detail="Invalid showcase run configuration")
    return run


def _supplement(run: Path, evidence: dict[str, Evidence]):
    """Operator-reviewed public records only; the research agent cannot write this sidecar.
    These are not verified merely because JSON says so. The local reviewer must
    attest the underlying original sources, attribution, dates and reuse rights.
    """
    path = run / "reviewed_commercial.json"
    if not path.exists():
        return (), ()
    raw = json.loads(_read(path))
    if raw.get("mode") != "operator_reviewed_saved_public_evidence":
        raise ValueError("unreviewed commercial sidecar")
    for row in raw.get("evidence", []):
        row = dict(row)
        eid = row.pop("evidence_id")
        e = Evidence.model_validate(row)
        if (
            eid != e.evidence_id
            or not _public_url(e.source_url)
            or e.source_kind
            not in {
                "funding_record",
                "equipment_record",
                "procurement_record",
                "commercial_activity",
                "purchase_award",
            }
        ):
            raise ValueError("invalid commercial evidence")
        evidence[eid] = e
    signals = []
    records = []
    signal_kinds = {
        "ongoing_research": {"commercial_activity"},
        "awarded_funding": {"funding_record"},
        "equipment_requirement": {"equipment_record", "procurement_record"},
        "sanctioned_equipment_funding": {"funding_record"},
        "open_procurement": {"procurement_record"},
        "confirmed_requirement": {"procurement_record", "equipment_record"},
        "installed_equipment": {"equipment_record"},
        "historical_award": {"purchase_award"},
    }
    for row in raw.get("signals", []):
        row = dict(row)
        quotes = row.pop("quotes", {})
        sig = ReviewedSignal.model_validate(row)
        allowed = signal_kinds.get(sig.kind, set())
        if allowed and all(
            eid in evidence
            and evidence[eid].source_kind in allowed
            and exact_quote(quotes.get(eid, ""), evidence[eid].text)
            for eid in sig.evidence_ids
        ):
            signals.append(sig)
    market_kinds = {
        "documented_installation": {"equipment_record"},
        "historical_purchase": {"purchase_award"},
        "historical_award": {"purchase_award"},
    }
    for row in raw.get("market_records", []):
        row = dict(row)
        quotes = row.pop("quotes", {})
        rec = MarketRecord.model_validate(row)
        if all(
            eid in evidence
            and evidence[eid].source_kind in market_kinds[rec.kind]
            and exact_quote(quotes.get(eid, ""), evidence[eid].text)
            for eid in rec.evidence_ids
        ):
            records.append(rec)
    return tuple(signals), tuple(records)


def _load_run_unchecked(run: Path) -> dict:
    result = json.loads(_read(run / "result.json"))
    if result.get("mode") != "offline_replay":
        raise ValueError("only replay artifacts supported")
    evidence: dict[str, Evidence] = {}
    verified: dict[str, dict] = {}
    captured: dict[str, dict] = {}
    inspected: dict[str, set[str]] = {}
    for line in _read(run / "events.jsonl").splitlines():
        event = json.loads(line)
        if event.get("kind") == "evidence":
            row = dict(event["data"])
            eid = row.pop("evidence_id")
            e = Evidence.model_validate(row)
            if eid != e.evidence_id or not _public_url(e.source_url):
                raise ValueError("invalid retained evidence identity")
            evidence[eid] = e
        if event.get("kind") == "candidate_finding":
            row = event["data"]
            captured[row["finding_id"]] = row
        if event.get("kind") == "inspect_case":
            row = event["data"]
            inspected[row["case_id"]] = set(row["evidence_ids"])
        if event.get("kind") == "verification":
            row = event["data"]
            verified[row["finding_id"]] = row
    plan = result.get("product_plan") or {}
    caps = {}
    for raw in plan.get("capabilities", []):
        cap = Capability.model_validate(raw)
        if (
            cap.evidence_id in evidence
            and evidence[cap.evidence_id].source_kind == "product_page"
            and exact_quote(cap.quote, evidence[cap.evidence_id].text)
        ):
            caps[cap.capability_id] = cap
    product_id = key(
        "product",
        {
            "manufacturer": plan.get("manufacturer"),
            "family": plan.get("family"),
            "sources": sorted(
                {
                    e.source_hash
                    for e in evidence.values()
                    if e.source_kind == "product_page" and e.source_hash
                }
            ),
        },
    )
    signals_extra, market_records = _supplement(run, evidence)
    findings = []
    # Never surface accepted output from a blocked run, even when failure was late.
    if result.get("status") in {"completed", "partial_discovery"}:
        for row in result.get("accepted", []):
            if verified.get(row.get("finding_id")) != row:
                continue
            rev = Review.model_validate(row["review"])
            proposal = FindingProposal.model_validate(
                {k: row[k] for k in FindingProposal.model_fields}
            )
            if key("finding", proposal) != row["finding_id"] or rev.finding_id != row["finding_id"]:
                continue
            if captured.get(row["finding_id"]) != {
                "finding_id": row["finding_id"],
                **proposal.model_dump(mode="json"),
            }:
                continue
            if proposal.evidence_id not in inspected.get(proposal.case_id, set()):
                continue
            if (
                row.get("status") != "supported"
                or rev.verdict != "supported"
                or not all(
                    (
                        rev.attribution_supported,
                        rev.method_supported,
                        rev.product_scope_supported,
                        rev.relevance_supported,
                    )
                )
            ):
                continue
            if proposal.relevance not in {"direct_relevance", "potential_relevance"}:
                continue
            cap = caps.get(proposal.capability_id)
            e = evidence.get(proposal.evidence_id)
            if not cap or not e or not exact_quote(proposal.quote, e.text):
                continue
            if proposal.relevance == "direct_relevance" and (
                proposal.method_role != "performed" or e.source_kind != "publication_methods"
            ):
                continue
            c = row["candidate"]
            institutions = c.get("institutions", [])
            # A multi-affiliation publication is not collapsed into a single account.
            for institution in institutions:
                account = key("account", institution)
                # L1 is historical documented application fit only, not current employment/need.
                signals = []
                try:
                    published = date.fromisoformat(c.get("publication_date") or "")
                    retrieved = datetime.fromisoformat(e.retrieved_at.replace("Z", "+00:00"))
                    if (
                        proposal.method_role == "performed"
                        and e.source_kind == "publication_methods"
                        and c.get("affiliation_scope") == "publication_time_only"
                        and proposal.relevance == "direct_relevance"
                    ):
                        signals = [
                            ReviewedSignal(
                                signal_id=row["finding_id"],
                                account_id=account,
                                product_id=product_id,
                                kind="application_fit",
                                evidence_ids=(e.evidence_id, cap.evidence_id),
                                source_date=published,
                                retrieved_at=retrieved,
                                independent_review="supported",
                                primary_source=True,
                                fit_basis="direct",
                            )
                        ]
                except ValueError:
                    pass
                qual = qualify(
                    account,
                    product_id,
                    tuple(signals) + signals_extra,
                    as_of=datetime.now(UTC).date(),
                    resolved_evidence_ids=frozenset(evidence),
                )
                findings.append(
                    {
                        "finding_id": row["finding_id"],
                        "account_id": account,
                        "researcher": c["name"],
                        "institution": institution,
                        "affiliation_scope": c.get("affiliation_scope"),
                        "publication": c.get("title"),
                        "publication_date": c.get("publication_date"),
                        "method": proposal.method,
                        "relevance": proposal.relevance,
                        "rationale": proposal.rationale,
                        "capability": cap.technology,
                        "availability": cap.availability,
                        "scope": cap.scope,
                        "qualification": qual.model_dump(mode="json"),
                        "evidence": [
                            {
                                "source_url": e.source_url,
                                "locator": e.locator,
                                "excerpt": proposal.quote,
                                "retrieved_at": e.retrieved_at,
                            }
                        ],
                        "product_evidence": {
                            "source_url": evidence[cap.evidence_id].source_url,
                            "locator": evidence[cap.evidence_id].locator,
                            "excerpt": cap.quote,
                            "retrieved_at": evidence[cap.evidence_id].retrieved_at,
                        },
                        "commercial_evidence": [
                            {
                                "source_url": evidence[eid].source_url,
                                "locator": evidence[eid].locator,
                                "excerpt": evidence[eid].text[:1200],
                                "retrieved_at": evidence[eid].retrieved_at,
                            }
                            for eid in qual.evidence_ids
                            if eid not in {e.evidence_id, cap.evidence_id}
                        ],
                        "unknowns": row.get("unknowns", []),
                    }
                )
    findings.sort(
        key=lambda f: (
            int(f["qualification"]["level"][1:])
            if f["qualification"]["level"].startswith("L")
            else 0,
            f["publication_date"] or "",
        ),
        reverse=True,
    )
    market = market_map(
        market_records,
        as_of=datetime.now(UTC).date(),
        resolved_evidence_ids=frozenset(evidence),
        product_category=plan.get("product_category", "unknown"),
        product_manufacturer=plan.get("manufacturer"),
        product_model=plan.get("family"),
        relevant_accounts=tuple(f["account_id"] for f in findings),
    )
    for rec in market["records"]:
        rec["evidence"] = [
            {
                "source_url": evidence[eid].source_url,
                "locator": evidence[eid].locator,
                "excerpt": evidence[eid].text[:1200],
            }
            for eid in rec["evidence_ids"]
        ]
    return {
        "mode": "offline_replay",
        "run_status": result.get("status"),
        "product_id": product_id,
        "product": {
            "manufacturer": plan.get("manufacturer"),
            "family": plan.get("family"),
            "category": plan.get("product_category", "unknown"),
            "capabilities": [
                {
                    "capability_id": c.capability_id,
                    "technology": c.technology,
                    "scope": c.scope,
                    "availability": c.availability,
                    "evidence": {
                        "source_url": evidence[c.evidence_id].source_url,
                        "locator": evidence[c.evidence_id].locator,
                        "excerpt": c.quote,
                        "retrieved_at": evidence[c.evidence_id].retrieved_at,
                    },
                }
                for c in caps.values()
            ],
        },
        "opportunities": findings,
        "market": market,
        "compliance": synthetic_audit(),
        "counts": {
            "researchers": len({f["researcher"] for f in findings}),
            "accounts": len({f["account_id"] for f in findings}),
            "qualified": sum(f["qualification"]["level"] != "unknown" for f in findings),
            "withheld": len(result.get("withheld", [])),
        },
        "model_usage": result.get("model_usage", {}),
        "discovery": _discovery_summary(result),
        "limitations": result.get("limitations", []),
    }


def _validate_artifacts(run: Path) -> tuple[dict, list[dict], dict[str, dict], set[str], str]:
    if run.is_symlink():
        raise ValueError("symlinked run directory")
    result = json.loads(_read(run / "result.json"))
    if not isinstance(result, dict) or result.get("mode") != "offline_replay":
        raise ValueError("only replay artifacts supported")
    events = [json.loads(line) for line in _read(run / "events.jsonl").splitlines()]
    if any(
        not isinstance(event, dict) or not isinstance(event.get("kind"), str) for event in events
    ):
        raise ValueError("invalid journal event")

    sequences = [event.get("sequence") for event in events]
    if any(sequence is not None for sequence in sequences):
        if any(not isinstance(sequence, int) for sequence in sequences):
            raise ValueError("invalid journal sequence")
        if len(set(sequences)) != len(sequences):
            raise ValueError("duplicate journal sequence")
        if sequences != list(range(1, len(events) + 1)):
            raise ValueError("journal order is inconsistent")

    chain_fields = ["event_hash" in event or "previous_hash" in event for event in events]
    if any(chain_fields) and not all(
        "event_hash" in event and "previous_hash" in event for event in events
    ):
        raise ValueError("partial journal hash chain")
    if any(chain_fields):
        previous = "0" * 64
        for event in events:
            if event["previous_hash"] != previous:
                raise ValueError("journal hash chain is out of order")
            body = {name: value for name, value in event.items() if name != "event_hash"}
            digest = hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
            if event["event_hash"] != digest:
                raise ValueError("journal event hash mismatch")
            previous = digest
        if result.get("journal_head_sha256") != previous:
            raise ValueError("report and journal head do not match")
        integrity = "hash_chain_verified"
    else:
        if result.get("journal_head_sha256"):
            raise ValueError("report references a missing journal hash chain")
        integrity = "legacy_unhashed"

    evidence: dict[str, Evidence] = {}
    for event in events:
        if event["kind"] != "evidence":
            continue
        row = dict(event.get("data") or {})
        evidence_id = row.pop("evidence_id", None)
        item = Evidence.model_validate(row)
        if evidence_id != item.evidence_id or not _public_url(item.source_url):
            raise ValueError("invalid retained evidence identity")
        if evidence_id in evidence:
            raise ValueError("duplicate retained evidence")
        evidence[evidence_id] = item

    plan = result.get("product_plan") or {}
    plan_events = [event for event in events if event["kind"] == "product_plan"]
    if plan:
        if len(plan_events) != 1 or plan_events[0].get("data") != plan:
            raise ValueError("result and journal product plans are inconsistent")
    elif plan_events:
        raise ValueError("unreported product plan in journal")
    cap_ids = set()
    for raw in plan.get("capabilities", []):
        capability = Capability.model_validate(raw)
        source = evidence.get(capability.evidence_id)
        if (
            not source
            or source.source_kind != "product_page"
            or not exact_quote(capability.quote, source.text)
        ):
            raise ValueError("product capability does not resolve to its cited source")
        if capability.capability_id in cap_ids:
            raise ValueError("duplicate product capability")
        cap_ids.add(capability.capability_id)

    index_events = [event for event in events if event["kind"] == "candidate_index"]
    if len(index_events) > 1:
        raise ValueError("duplicate candidate index")
    index: dict[str, dict] = {}
    full_case_packets = True
    if index_events:
        raw_index = index_events[0].get("data")
        if not isinstance(raw_index, list):
            raise ValueError("malformed candidate index")
        for raw in raw_index:
            if not isinstance(raw, dict) or not isinstance(raw.get("case_id"), str):
                raise ValueError("malformed candidate case packet")
            case_id = raw["case_id"]
            if case_id in index:
                raise ValueError("duplicate candidate case packet")
            index[case_id] = raw
            required = {
                "candidate_id",
                "work_id",
                "affiliation_scope",
                "identity_basis",
                "evidence_ids",
            }
            if not required <= raw.keys():
                full_case_packets = False
            else:
                evidence_ids = raw["evidence_ids"]
                if (
                    not isinstance(evidence_ids, list)
                    or len(set(evidence_ids)) != len(evidence_ids)
                    or any(evidence_id not in evidence for evidence_id in evidence_ids)
                ):
                    raise ValueError("candidate case packet has invalid source membership")
                try:
                    candidate = Candidate(
                        candidate_id=raw["candidate_id"],
                        work_id=raw["work_id"],
                        name=raw["name"],
                        lane=raw["lane"],
                        title=raw.get("title"),
                        publication_date=raw.get("date"),
                        institutions=tuple(raw.get("institutions", [])),
                        affiliation_scope=raw["affiliation_scope"],
                        identity_basis=raw["identity_basis"],
                        evidence=tuple(evidence[evidence_id] for evidence_id in evidence_ids),
                    )
                except (KeyError, TypeError, ValueError):
                    raise ValueError("invalid candidate case packet") from None
                if candidate.case_id != case_id:
                    raise ValueError("candidate stable ID does not match its case packet")
    elif any(event["kind"] in {"candidate_finding", "verification"} for event in events):
        raise ValueError("finding journal lacks its canonical candidate index")

    captured: dict[str, dict] = {}
    captured_at: dict[str, int] = {}
    inspected: dict[str, set[str]] = {}
    verified: dict[str, dict] = {}
    for event in events:
        sequence = event.get("sequence", 0)
        if event["kind"] == "inspect_case":
            row = event.get("data") or {}
            case_id, evidence_ids = row.get("case_id"), row.get("evidence_ids")
            if (
                case_id not in index
                or not isinstance(evidence_ids, list)
                or len(set(evidence_ids)) != len(evidence_ids)
                or any(evidence_id not in evidence for evidence_id in evidence_ids)
            ):
                raise ValueError("inspected case has invalid source membership")
            if case_id in inspected and inspected[case_id] != set(evidence_ids):
                raise ValueError("replayed case inspection changed source membership")
            inspected[case_id] = set(evidence_ids)
        elif event["kind"] == "candidate_finding":
            row = event.get("data") or {}
            finding_id = row.get("finding_id")
            if not isinstance(finding_id, str) or finding_id in captured:
                raise ValueError("duplicate or malformed captured finding")
            try:
                proposal = FindingProposal.model_validate(
                    {field: row[field] for field in FindingProposal.model_fields}
                )
            except (KeyError, TypeError, ValueError):
                raise ValueError("malformed captured finding") from None
            if key("finding", proposal) != finding_id:
                raise ValueError("captured finding ID does not match its proposal")
            if proposal.case_id not in index or proposal.evidence_id not in inspected.get(
                proposal.case_id, set()
            ):
                raise ValueError("captured finding lacks an inspected canonical source")
            captured[finding_id] = row
            captured_at[finding_id] = sequence
        elif event["kind"] == "verification":
            row = event.get("data") or {}
            finding_id = row.get("finding_id")
            if not isinstance(finding_id, str) or finding_id in verified:
                raise ValueError("duplicate or malformed verification decision")
            if finding_id not in captured or sequence <= captured_at[finding_id]:
                raise ValueError("stale or replayed verification decision")
            if row.get("case_id") != captured[finding_id].get("case_id"):
                raise ValueError("verification decision changed the captured case")
            candidate = row.get("candidate") or {}
            indexed = index[row["case_id"]]
            for output_field, index_field in (
                ("name", "name"),
                ("lane", "lane"),
                ("title", "title"),
                ("publication_date", "date"),
                ("institutions", "institutions"),
            ):
                if candidate.get(output_field) != indexed.get(index_field):
                    raise ValueError(
                        "verification attribution differs from canonical candidate index"
                    )
            for field in ("candidate_id", "work_id", "affiliation_scope", "identity_basis"):
                if field in indexed and candidate.get(field) != indexed[field]:
                    raise ValueError("verification identity differs from canonical case packet")
            verified[finding_id] = row

    plan_review_events = [event for event in events if event["kind"] == "product_plan_review"]
    if len(plan_review_events) > 1:
        raise ValueError("duplicate product plan review")
    semantically_reviewed: set[str] = set()
    if plan_review_events:
        review_data = plan_review_events[0].get("data") or {}
        if review_data.get("product_category", "unknown") != plan.get(
            "product_category", "unknown"
        ):
            raise ValueError("product category differs from semantic review")
        reported_ids = set(review_data.get("supported_capability_ids", []))
        if reported_ids != cap_ids:
            raise ValueError("product plan capabilities differ from semantic review")
        category_review = review_data.get("review") or {}
        category = plan.get("product_category", "unknown")
        if not isinstance(category, str):
            raise ValueError("product category is malformed")
        if category.casefold() != "unknown":
            category_quote = category_review.get("product_category_support_quote")
            if (
                category_review.get("product_category_supported") is not True
                or not isinstance(category_quote, str)
                or not any(
                    source.source_kind == "product_page"
                    and exact_quote(category_quote, source.text)
                    for source in evidence.values()
                )
                or " ".join(category.split()).casefold()
                not in " ".join(category_quote.split()).casefold()
            ):
                raise ValueError("product category lacks a validated manufacturer support span")
        candidate_caps = {
            Capability.model_validate(raw).capability_id: Capability.model_validate(raw)
            for raw in review_data.get("candidate_capabilities", [])
        }
        rows = (review_data.get("review") or {}).get("reviews", [])
        review_rows = {row.get("capability_id"): row for row in rows}
        if len(candidate_caps) != len(rows) or set(candidate_caps) != set(review_rows):
            raise ValueError("product semantic review is incomplete or duplicated")
        for capability_id in reported_ids:
            row = review_rows[capability_id]
            candidate = candidate_caps[capability_id]
            source = evidence.get(candidate.evidence_id)
            if (
                row.get("verdict") != "supported"
                or not all(
                    row.get(field) is True
                    for field in (
                        "technology_supported",
                        "scope_supported",
                        "availability_supported",
                    )
                )
                or source is None
                or not all(
                    isinstance(row.get(field), str) and exact_quote(row[field], source.text)
                    for field in (
                        "technology_support_quote",
                        "scope_support_quote",
                        "availability_support_quote",
                    )
                )
            ):
                raise ValueError("product capability lacks validated semantic support spans")
        semantically_reviewed = reported_ids
    else:
        # Older saved runs predate the product-plan review stage. Keep only a
        # capability later supported by the isolated finding reviewer.
        semantically_reviewed = {
            row.get("capability_id")
            for row in verified.values()
            if (row.get("review") or {}).get("verdict") == "supported"
            and (row.get("review") or {}).get("product_scope_supported") is True
            and row.get("capability_id") in cap_ids
        }
        if plan or cap_ids:
            full_case_packets = False

    accepted = result.get("accepted", [])
    withheld = result.get("withheld", [])
    if not isinstance(accepted, list) or not isinstance(withheld, list):
        raise ValueError("malformed final review sets")
    accepted_ids = [row.get("finding_id") for row in accepted]
    withheld_ids = [row.get("finding_id") for row in withheld]
    if (
        len(set(accepted_ids)) != len(accepted_ids)
        or len(set(withheld_ids)) != len(withheld_ids)
        or set(accepted_ids) & set(withheld_ids)
    ):
        raise ValueError("duplicate or conflicting final review rows")
    if result.get("status") in {
        "completed",
        "partial_discovery",
        "partial_no_supported_findings",
    }:
        if set(verified) != set(captured) or set(accepted_ids) | set(withheld_ids) != set(verified):
            raise ValueError("independent review set is incomplete")
        if any(verified.get(row["finding_id"]) != row for row in accepted + withheld):
            raise ValueError("final report differs from its verification event")
    elif accepted:
        raise ValueError("blocked run cannot publish accepted findings")

    if index_events and full_case_packets:
        integrity = "full_case_packets_" + integrity
    return result, events, index, semantically_reviewed, integrity


def load_run(run: Path) -> dict:
    run = Path(run)
    result, _events, _index, semantically_reviewed, integrity = _validate_artifacts(run)
    data = _load_run_unchecked(run)
    data["artifact_integrity"] = integrity
    data["product"]["capabilities"] = [
        {
            **capability,
            "review_status": "independently_semantically_reviewed",
        }
        for capability in data["product"]["capabilities"]
        if capability["capability_id"] in semantically_reviewed
    ]
    verification = {
        event["data"]["finding_id"]: event["data"]
        for event in _events
        if event["kind"] == "verification"
    }
    for finding in data["opportunities"]:
        candidate = verification[finding["finding_id"]]["candidate"]
        finding["researcher_id"] = candidate["candidate_id"]
        finding["publication_id"] = candidate.get("work_id")
    findings = data["opportunities"]
    data["counts"] = {
        "researchers": len({finding["researcher_id"] for finding in findings}),
        "institutions": len({finding["account_id"] for finding in findings}),
        "accounts": len({finding["account_id"] for finding in findings}),
        "publications": len(
            {finding["publication_id"] for finding in findings if finding["publication_id"]}
        ),
        "findings": len({finding["finding_id"] for finding in findings}),
        "qualified": sum(finding["qualification"]["level"] != "unknown" for finding in findings),
        "withheld": len(result.get("withheld", [])),
    }
    return data


@router.get("/run")
def read_showcase(x_showcase_token: Annotated[str | None, Header()] = None) -> dict:
    run = _authorized(x_showcase_token)
    try:
        return load_run(run)
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        raise HTTPException(
            status_code=503, detail="Replay artifact unavailable or invalid"
        ) from None

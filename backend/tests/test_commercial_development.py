"""Focused CP6–CP10 regressions; run locally before any live inference."""

import json
import socket
from datetime import UTC, date, datetime
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.appserver_chat import AppServerError, InferenceLedger
from app.commercial.compliance import (
    AlignmentReview,
    Assertion,
    EvidenceSource,
    compare,
    contradictions,
)
from app.commercial.demo_audit import synthetic_audit
from app.commercial.evaluation import DomainReview, top20_quality
from app.commercial.market import MarketRecord, market_map
from app.commercial.qualification import ReviewedSignal, qualify
from app.commercial.showcase import ROOT, _discovery_summary, _read, load_run
from app.cp5.evidence import exact_quote
from app.main import app

ASOF = date(2026, 11, 29)
IDS = frozenset({"e1", "e2", "e3", "e4"})


def signal(kind, **changes):
    return ReviewedSignal(
        **(
            {
                "signal_id": str(uuid4()),
                "account_id": "account-a",
                "product_id": "product-a",
                "kind": kind,
                "evidence_ids": ("e1",),
                "source_date": date(2026, 11, 1),
                "retrieved_at": datetime(2026, 11, 2, tzinfo=UTC),
                "valid_until": date(2026, 12, 1),
                "independent_review": "supported",
                "primary_source": True,
                "project_id": "p1",
                "fit_basis": "direct" if kind == "application_fit" else "unresolved",
                "notice_status": "active"
                if kind in {"open_procurement", "confirmed_requirement"}
                else "unknown",
            }
            | changes
        )
    )


def level(*signals):
    return qualify("account-a", "product-a", signals, as_of=ASOF, resolved_evidence_ids=IDS)


def test_publication_only_l1():
    assert level(signal("application_fit")).level == "L1"
    assert level(signal("application_fit"), signal("installed_equipment")).level == "L1"


def test_funding_not_demand():
    fit = signal("application_fit")
    active = signal("ongoing_research")
    assert level(fit, active, signal("awarded_funding")).level == "L3"
    assert level(fit, active, signal("awarded_funding", project_id="another")).level == "L2"
    assert level(fit, signal("sanctioned_equipment_funding")).level == "L4"


def test_expired_and_cross_account_and_future():
    fit = signal("application_fit")
    assert level(fit, signal("open_procurement", valid_until=date(2026, 11, 28))).level == "L1"
    assert level(fit, signal("open_procurement", account_id="account-b")).level == "L1"
    assert level(fit, signal("open_procurement", source_date=date(2026, 12, 1))).level == "L1"
    assert (
        level(fit, signal("open_procurement", retrieved_at=datetime(2026, 12, 1, tzinfo=UTC))).level
        == "L1"
    )
    assert level(fit, signal("open_procurement", evidence_ids=("missing",))).level == "L1"


def test_active_notice_not_bid_ready_or_l6():
    q = level(signal("application_fit"), signal("open_procurement"))
    assert q.level == "L5" and not q.bid_ready and q.procurement_eligibility == "unknown"
    assert level(signal("open_procurement")).level == "unknown"


def test_market_award_not_installation():
    a = MarketRecord(
        record_id="a",
        account_id="x",
        manufacturer="Synthetic",
        category="PVD",
        kind="historical_award",
        observed_on=ASOF,
        retrieved_on=ASOF,
        evidence_ids=("e1",),
        independent_review="supported",
        primary_source=True,
    )
    result = market_map(
        (a,),
        as_of=ASOF,
        resolved_evidence_ids=IDS,
        product_category="PVD",
        relevant_accounts=("x", "y"),
    )
    assert len(result["records"]) == 1
    assert len(result["accounts_to_investigate"]) == 2


def assertion(role, **changes):
    assertion_id = changes.pop("assertion_id", str(uuid4()))
    excerpt = changes.get("excerpt", "synthetic source")
    locator = changes.get("locator", "p. 2")
    evidence_id = changes.get("evidence_id", f"evidence:{assertion_id}")
    extraction_id = changes.get("extraction_id", f"extract:{assertion_id}")
    return Assertion(
        **(
            {
                "assertion_id": assertion_id,
                "document_role": role,
                "parameter": "specimen_diameter",
                "subject": "specimen",
                "quantity_kind": "length",
                "scope": "model-a",
                "conditions": "same documented setup",
                "operator": "=",
                "value": 130,
                "assertion_semantics": "requirement"
                if role == "customer_requirement"
                else "guarantee",
                "unit": "mm",
                "pressure_basis": "absolute"
                if changes.get("quantity_kind") == "pressure"
                else "unknown",
                "temperature_basis": "absolute"
                if changes.get("quantity_kind") == "temperature"
                else "unknown",
                "evidence_id": evidence_id,
                "locator": locator,
                "excerpt": excerpt,
                "extraction_id": extraction_id,
                "alignment_review_id": changes.get("alignment_review_id", f"review:{assertion_id}"),
                "critical": True,
            }
            | changes
        )
    )


def compliance_context(*assertions, unresolved=()):
    sources = {}
    reviews = {}
    for item in assertions:
        text_hash = sha256(item.excerpt.encode("utf-8")).hexdigest()
        sources[item.evidence_id] = EvidenceSource(
            evidence_id=item.evidence_id,
            document_role=item.document_role,
            source_hash=sha256(f"source:{item.evidence_id}".encode()).hexdigest(),
            text=item.excerpt,
            text_sha256=text_hash,
            extraction_id=item.extraction_id,
            locator=item.locator,
            source_date=date(2026, 11, 1),
            retrieved_at=datetime(2026, 11, 2, tzinfo=UTC),
        )
        if item.assertion_id not in unresolved:
            reviews[item.alignment_review_id] = AlignmentReview(
                review_id=item.alignment_review_id,
                assertion_ids=(item.assertion_id,),
                verdict="aligned",
                reviewer_id="synthetic-reviewer",
                reviewed_at=datetime(2026, 11, 3, tzinfo=UTC),
            )
    return frozenset(sources), sources, reviews


def test_compliance_unit_equivalence_and_discrepancy():
    r = assertion("customer_requirement")
    a = assertion("manufacturer_declaration", value=13, unit="cm")
    ids, sources, reviews = compliance_context(r, a)
    assert (
        compare(r, a, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "supported"
    )
    a = assertion("manufacturer_declaration", value=100)
    ids, sources, reviews = compliance_context(r, a)
    assert (
        compare(r, a, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "mismatch"
    )
    a = assertion("manufacturer_declaration", subject="holder")
    ids, sources, reviews = compliance_context(r, a)
    assert (
        compare(r, a, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "unclear"
    )
    a = assertion("manufacturer_declaration")
    ids, sources, reviews = compliance_context(r, a, unresolved=(a.assertion_id,))
    assert (
        compare(r, a, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "unclear"
    )


def test_compliance_range_tolerance_and_contradiction():
    r = assertion("customer_requirement", tolerance=2)
    a = assertion("manufacturer_declaration", value=129)
    b = assertion("manufacturer_declaration", value=134)
    c = assertion("manufacturer_declaration", operator="range", value=129, upper_value=140)
    ids, sources, reviews = compliance_context(r, a, b, c)
    assert (
        compare(r, a, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "supported"
    )
    assert (
        compare(r, b, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "mismatch"
    )
    assert (
        compare(r, c, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "unclear"
    )
    assert (
        len(
            contradictions(
                (a, b), evidence=ids, evidence_sources=sources, alignment_reviews=reviews
            )
        )
        == 1
    )


def test_compliance_withholds_missing_source_locator_or_excerpt():
    r = assertion("customer_requirement")
    missing_source = assertion("manufacturer_declaration", evidence_id="missing")
    ids, sources, reviews = compliance_context(r, missing_source)
    assert (
        compare(
            r,
            missing_source,
            evidence=frozenset({r.evidence_id}),
            evidence_sources=sources,
            alignment_reviews=reviews,
        )["status"]
        == "unclear"
    )
    with pytest.raises(ValidationError):
        assertion("manufacturer_declaration", locator=" ")
    with pytest.raises(ValidationError):
        assertion("manufacturer_declaration", excerpt=" ")


def test_base_and_working_pressure_are_not_comparable():
    r = assertion(
        "customer_requirement",
        parameter="base_pressure",
        subject="chamber",
        quantity_kind="pressure",
        unit="Torr",
        operator="<",
        value=0.001,
    )
    d = assertion(
        "manufacturer_declaration",
        parameter="working_pressure",
        subject="chamber",
        quantity_kind="pressure",
        unit="Torr",
        operator="<",
        value=0.001,
    )
    wrong_quantity = assertion(
        "manufacturer_declaration",
        parameter="base_pressure",
        subject="chamber",
        quantity_kind="length",
        unit="mm",
        operator="<",
        value=0.001,
    )
    ids, sources, reviews = compliance_context(r, d, wrong_quantity)
    assert (
        compare(r, d, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "unclear"
    )
    assert (
        compare(
            r, wrong_quantity, evidence=ids, evidence_sources=sources, alignment_reviews=reviews
        )["status"]
        == "unclear"
    )


def test_strict_pressure_threshold():
    r = assertion(
        "customer_requirement",
        parameter="working_pressure",
        subject="chamber",
        quantity_kind="pressure",
        unit="Torr",
        operator="<",
        value=0.001,
    )
    d = assertion(
        "manufacturer_declaration",
        parameter="working_pressure",
        subject="chamber",
        quantity_kind="pressure",
        unit="Torr",
        operator="<=",
        value=0.001,
    )
    ids, sources, reviews = compliance_context(r, d)
    assert (
        compare(r, d, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)["status"]
        == "unclear"
    )


def test_incomplete_top20_never_passes():
    ids = tuple(str(i) for i in range(20))
    reviews = tuple(
        DomainReview(
            result_id=i, verdict="relevant", reviewer_id="reviewer", reviewed_at=datetime.now(UTC)
        )
        for i in ids
    )
    assert not top20_quality(ids[:5], reviews, frozenset(ids))["gate_passed"]
    assert not top20_quality(ids, reviews[:16], frozenset(ids))["gate_passed"]
    assert top20_quality(ids, reviews, frozenset(ids))["gate_passed"]


def test_exact_quote_preserves_signs_and_numbers():
    assert exact_quote("pressure < 5 Torr", "pressure < 5 Torr")
    assert not exact_quote("pressure > 5 Torr", "pressure < 5 Torr")
    assert not exact_quote("1000 deg C max", "10000 deg C max")


def test_failed_attempts_count():
    ledger = InferenceLedger(max_turns=1)
    ledger.reserve()
    with pytest.raises(AppServerError):
        ledger.reserve()
    assert ledger.summary()["failed_or_incomplete_attempts"] == 1


def test_showcase_disabled_and_token_gate(monkeypatch):
    c = TestClient(app)
    monkeypatch.delenv("SCIENTRA_SHOWCASE_TOKEN", raising=False)
    assert c.get("/v1/showcase/run").status_code == 404
    monkeypatch.setenv("SCIENTRA_SHOWCASE_TOKEN", "t" * 32)
    monkeypatch.setenv("SCIENTRA_SHOWCASE_RUN_DIR", "/tmp")
    assert c.get("/v1/showcase/run").status_code == 403
    assert c.get("/v1/showcase/run", headers={"X-Showcase-Token": "t" * 32}).status_code == 503


def test_showcase_token_length_and_path_traversal(monkeypatch):
    c = TestClient(app)
    monkeypatch.setenv("SCIENTRA_SHOWCASE_TOKEN", "short")
    monkeypatch.setenv(
        "SCIENTRA_SHOWCASE_RUN_DIR", str(ROOT / "experiments/scientific_research_runs")
    )
    assert c.get("/v1/showcase/run").status_code == 404
    monkeypatch.setenv("SCIENTRA_SHOWCASE_TOKEN", "t" * 32)
    monkeypatch.setenv(
        "SCIENTRA_SHOWCASE_RUN_DIR",
        str(ROOT / "experiments/scientific_research_runs/../../integration_inputs/cp2_r4"),
    )
    assert c.get("/v1/showcase/run", headers={"X-Showcase-Token": "t" * 32}).status_code == 503


def test_showcase_rejects_symlink_and_corrupt_journal(tmp_path):
    target = tmp_path / "source.json"
    target.write_text("{}")
    link = tmp_path / "linked.json"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        _read(link)

    run = tmp_path / "run"
    run.mkdir()
    (run / "result.json").write_text(json.dumps({"mode": "offline_replay"}))
    (run / "events.jsonl").write_text("{corrupt journal row}\n")
    with pytest.raises(json.JSONDecodeError):
        load_run(run)


def test_showcase_load_is_offline(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    (run / "result.json").write_text(
        json.dumps(
            {
                "mode": "offline_replay",
                "status": "partial_no_supported_findings",
                "product_plan": {},
                "accepted": [],
                "withheld": [],
            }
        )
    )
    (run / "events.jsonl").write_text("")

    def no_network(*_args, **_kwargs):
        raise AssertionError("showcase loader attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    result = load_run(run)
    assert result["mode"] == "offline_replay"
    assert result["opportunities"] == []


def test_synthetic_audit_label_and_actual_results():
    result = synthetic_audit()
    assert result["mode"] == "synthetic_test_fixture"
    assert [x["status"] for x in result["comparisons"]] == ["mismatch", "supported"]


def test_showcase_discovery_summary_exposes_incomplete_lanes_not_queries():
    result = _discovery_summary(
        {
            "discovery_usage": {
                "mode": "offline_replay",
                "fixture_provider_attempts": 4,
                "external_provider_calls": 0,
                "calls": [{"query": "sensitive search string"}],
                "skipped": {"institution_search_failed": 1},
            }
        }
    )
    assert result == {
        "mode": "offline_replay",
        "fixture_provider_attempts": 4,
        "external_provider_calls": 0,
        "failed_lanes": ["institution_search"],
        "skipped": {"institution_search_failed": 1},
    }
    assert "sensitive search string" not in str(result)

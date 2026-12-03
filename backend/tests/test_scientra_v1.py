"""Unit and contract tests for Scientra V1 hybrid architecture components."""

from __future__ import annotations

from pathlib import Path

from app.commercial.adaptive_qualification import parse_validation_report
from app.research_harness.adaptive_planner import classify_institution_category
from app.research_harness.opportunity_models import (
    DecisionJournalStore,
    OutreachPriorityBreakdown,
    ResearchDecisionRecord,
    ResourceLedger,
)
from app.research_harness.product_profile import build_product_profile_from_brochure


def test_dual_scoring_and_indigenous_control():
    # Scenario 14A: Strong scientific fit, uncertain equipment budget -> high outreach, capped buying confidence
    rep_a = parse_validation_report(
        candidate_key="cand_a",
        name="Dr. A",
        institution="IIT Madras",
        product_key="prevac_mbe",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 18,
                "emerging_equipment_requirement": 24,
                "future_buying_potential_and_timing": 26,
                "financial_institutional_capacity": 8,
            },
            "outreach_breakdown": {
                "scientific_and_product_compatibility": 27,
                "emerging_research_activity": 22,
                "proposed_equipment_value": 22,
                "engagement_relevance_and_timing": 16,
            },
            "opportunity_stage_flags": {"uncertain_financial_capacity": True},
            "evidence_confidence": "medium",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "qualify_further",
            "why_pursue_or_not": "Strong fit, budget pending.",
            "recommended_sales_action": "Discuss epitaxial growth specs.",
        },
    )
    assert rep_a.buying_potential_score == 69
    assert rep_a.outreach_priority_score == 87
    assert rep_a.outreach_priority_score > rep_a.buying_potential_score

    # Scenario 8 / 14: Indigenous development control -> capped <= 25, held, acquisition_strategy=indigenous_build
    rep_ind = parse_validation_report(
        candidate_key="iisc_inox",
        name="INOX Lab",
        institution="IISc Bangalore",
        product_key="prevac_mbe",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 19,
                "emerging_equipment_requirement": 25,
                "future_buying_potential_and_timing": 20,
                "financial_institutional_capacity": 14,
            },
            "opportunity_stage_flags": {"indigenous_equipment_development": True},
            "evidence_confidence": "high",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "pursue_now",
            "why_pursue_or_not": "Building indigenous MBE in-house.",
            "recommended_sales_action": "Only explore component/UHV module supply if open.",
        },
    )
    assert rep_ind.buying_potential_score == 25
    assert rep_ind.acquisition_strategy == "indigenous_build"
    assert rep_ind.procurement_stage == "commercially_inaccessible_or_incompatible"
    assert rep_ind.commercial_disposition == "hold"


def test_research_relevance_without_equipment_need_or_timing_is_scientific_prospect():
    report = parse_validation_report(
        candidate_key="paper_only",
        name="Dr. Example",
        institution="IIT Delhi",
        product_key="prevac_mbe",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 16,
                "emerging_equipment_requirement": 16,
                "future_buying_potential_and_timing": 10,
                "financial_institutional_capacity": 8,
            },
            "outreach_breakdown": {
                "scientific_and_product_compatibility": 24,
                "emerging_research_activity": 15,
                "proposed_equipment_value": 14,
                "engagement_relevance_and_timing": 16,
            },
            "evidence_confidence": "medium",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "reinvestigate",
            "why_pursue_or_not": "Relevant research, but no equipment gap or purchase timing is established.",
        },
    )
    assert report.buying_potential_score == 50
    assert report.outreach_priority_score == 69
    assert report.procurement_stage == "scientific_prospect"


def test_emerging_sales_stage_requires_equipment_need_and_timing():
    report = parse_validation_report(
        candidate_key="timed_need",
        name="Dr. Example",
        institution="IIT Delhi",
        product_key="prevac_mbe",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 16,
                "emerging_equipment_requirement": 18,
                "future_buying_potential_and_timing": 12,
                "financial_institutional_capacity": 8,
            },
            "outreach_breakdown": {
                "scientific_and_product_compatibility": 24,
                "emerging_research_activity": 15,
                "proposed_equipment_value": 14,
                "engagement_relevance_and_timing": 16,
            },
            "evidence_confidence": "medium",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "qualify_further",
            "why_pursue_or_not": "An equipment requirement and future timing are supported.",
        },
    )
    assert report.procurement_stage == "emerging_sales_opportunity"


def test_decision_journal_and_resource_ledger(tmp_path: Path):
    dj = DecisionJournalStore(tmp_path / "decision_journal.json")
    rec = ResearchDecisionRecord(
        opportunity_id="praveen_kumar_plaksha__nqm",
        step_index=1,
        evidence_obtained="Postdoc recruitment mentions h-BN and MBE.",
        outstanding_uncertainty="Does Plaksha already have an MBE system?",
        selected_follow_up_question="Check Plaksha University existing MBE/UHV facilities.",
        tool_used="scientra_web_search",
        search_objective="Verify Plaksha UHV MBE facility status",
        source_references=["https://example.org/postdoc"],
        outcome="supported",
        resulting_decision="deepen",
    )
    res = dj.append(rec)
    assert res["status"] == "recorded"
    loaded = dj.for_opportunity("praveen_kumar_plaksha__nqm")
    assert len(loaded) == 1
    assert loaded[0].resulting_decision == "deepen"

    ledger = ResourceLedger(tmp_path / "resource_ledger.json")
    ledger.record(
        stage="waterfall_investigate",
        strategy="emerging_demand_first",
        opportunity_id="praveen_kumar_plaksha__nqm",
        metrics={"input_tokens": 1000, "output_tokens": 250, "total_tokens": 1250, "model_calls": 3, "execution_time_s": 4.2},
    )
    assert ledger.data["totals"]["total_tokens"] == 1250
    assert ledger.data["by_strategy"]["emerging_demand_first"]["model_calls"] == 3


def test_institution_category_classification():
    assert classify_institution_category("IIT Delhi") == "IIT"
    assert classify_institution_category("NIT Nagaland") == "NIT"
    assert classify_institution_category("IISER Pune") == "IISER"
    assert classify_institution_category("Indian Institute of Science") == "IISc"
    assert classify_institution_category("CSIR-CGCRI") == "CSIR"
    assert classify_institution_category("Plaksha University") == "Private Research University"
    assert classify_institution_category("Panjab University") == "State University"


def test_brochure_heuristic_extraction(tmp_path: Path):
    html_p = tmp_path / "demo_brochure.html"
    html_p.write_text("<html><body><h1>ACME Quantum Cryostat</h1><p>Base temperature 1.5 K, superconducting magnet 9 T.</p></body></html>", encoding="utf-8")
    prof = build_product_profile_from_brochure(html_p, product_key="acme_cryo", cache_dir=tmp_path, use_llm=False)
    assert prof.product_key == "acme_cryo"
    assert prof.extraction_source == "brochure_heuristic"
    assert (tmp_path / f"acme_cryo_{prof.brochure_sha256[:12]}.profile.json").exists()
    rx = prof.experimental_regex()
    assert rx.search("thin film vacuum deposition") is not None


def test_outreach_priority_model():
    ob = OutreachPriorityBreakdown(
        scientific_and_product_compatibility=26,
        emerging_research_activity=20,
        proposed_equipment_value=22,
        engagement_relevance_and_timing=17,
    )
    assert ob.total == 85


def test_existing_equipment_without_expansion_caps_outreach_and_breakdown():
    report = parse_validation_report(
        candidate_key="existing_mbe",
        name="Dr Existing",
        institution="IIT Example",
        product_key="prevac_mbe",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 18,
                "emerging_equipment_requirement": 8,
                "future_buying_potential_and_timing": 8,
                "financial_institutional_capacity": 10,
            },
            "outreach_breakdown": {
                "scientific_and_product_compatibility": 30,
                "emerging_research_activity": 20,
                "proposed_equipment_value": 20,
                "engagement_relevance_and_timing": 15,
            },
            "opportunity_stage_flags": {"existing_equivalent_without_expansion": True},
            "evidence_confidence": "high",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "pursue_now",
            "why_pursue_or_not": "Existing equivalent equipment and no expansion evidence.",
            "recommended_sales_action": "Maintain existing-customer relationship; verify new capability needs.",
        },
    )
    assert report.outreach_priority_score == 39
    assert sum(report.outreach_breakdown.values()) == 39
    assert report.buying_potential_score <= 39
    assert report.commercial_disposition == "hold"

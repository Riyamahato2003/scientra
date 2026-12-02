"""Unit tests for Milestone 3/4 per-opportunity attribution, 20/30/35/15 ranking, and compact validator packets."""

from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    ProductCapabilityMatch,
    ScientificPainPoint,
)
from app.research_harness.population_pipeline import (
    CommercialSignal,
    aggregate_and_rank_accounts,
    build_compact_evidence_packet,
    normalize_institution,
    normalize_researcher,
)


def test_normalize_institution_and_researcher() -> None:
    assert normalize_institution("Indian Institute of Technology Delhi") == "iit delhi"
    assert normalize_institution("IIT Delhi") == "iit delhi"
    assert normalize_institution("Indian Institute of Science Bangalore") == "iisc bangalore"
    assert normalize_researcher("Dr. Ravi Prakash Srivastava") == "ravi prakash srivastava"


def test_per_opportunity_isolation_and_convergence_ranking() -> None:
    # Paper-only researcher at IIT Bombay with pain points but NO commercial timing
    rec_paper_only = PaperEvidenceRecord(
        work_id="https://openalex.org/W1",
        doi="10.1/a",
        title="Perovskite film limitation",
        publication_year=2025,
        source_url="https://openalex.org/W1",
        content_scope="full_text",
        evidence_confidence="high",
        full_text_source="openalex_grobid_xml",
        lead_researchers=["Student One", "Prof. Paper Only"],
        institutions=["Indian Institute of Technology Bombay"],
        materials=["MAPbI3"],
        existing_methods_instruments=["Spin coating"],
        pain_points=[
            ScientificPainPoint(
                category="thickness_control",
                description="Pinholes in spin-coated films",
                claim_type="explicit_limitation",
                section="Results",
                verbatim_passage="Pinholes limited device yield.",
                attribution_is_authors_own_system=True,
            )
        ],
        product_match=ProductCapabilityMatch(
            product_configuration="HEX thermal + glovebox",
            addresses_pain_point=True,
            expected_scientific_improvement="Uniform pinhole-free evaporation",
            adequate_solution_already_exists=False,
            creates_future_opportunity=True,
            rationale="Direct fit.",
        ),
    )
    # Different researcher at IIT Bombay with a completed purchase (must NOT penalize Prof. Paper Only or other researchers)
    sig_other_awarded = CommercialSignal(
        signal_type="procurement_or_award",
        institution="IIT Bombay",
        researcher="Dr. Purchased",
        title="PO awarded for sputtering system",
        url="https://example.org/iitb-po",
        summary="Contract already awarded.",
        is_already_purchased_or_awarded=True,
    )
    # Convergent opportunity: new lab + active grant + perovskite/thin-film fit
    sig_new_lab = CommercialSignal(
        signal_type="new_lab_or_faculty",
        institution="IIT Jodhpur",
        researcher="Dr. New PI",
        title="Dr. New PI joins IIT Jodhpur to establish perovskite lab",
        url="https://example.org/iitj-fac",
        summary="New lab setup for perovskite solar cells and thin-film batteries.",
        is_already_purchased_or_awarded=False,
    )
    sig_grant = CommercialSignal(
        signal_type="grant_or_funding",
        institution="IIT Jodhpur",
        researcher="Dr. New PI",
        title="SERB grant for perovskite HTL thin-film deposition",
        url="https://example.org/iitj-grant",
        summary="Active 2025-2026 funded project on CuI thin films.",
        is_already_purchased_or_awarded=False,
    )

    ranked = aggregate_and_rank_accounts([rec_paper_only], [sig_other_awarded, sig_new_lab, sig_grant])
    assert len(ranked) == 3

    # Convergent new-lab + grant opportunity must outrank paper-only without commercial timing
    assert ranked[0].account_key == "iit jodhpur::new pi"
    assert ranked[0].preliminary_breakdown is not None
    assert ranked[0].preliminary_breakdown.future_buying_potential_and_timing > 8

    # Paper-only researcher at IIT Bombay is NOT penalized by Dr. Purchased's PO at IIT Bombay
    paper_only = next(a for a in ranked if a.account_key == "iit bombay::paper only")
    purchased = next(a for a in ranked if a.account_key == "iit bombay::purchased")
    assert "negative_own_opportunity_signal" not in paper_only.rank_reasons
    assert "negative_own_opportunity_signal" in purchased.rank_reasons
    assert paper_only.rank_score > purchased.rank_score
    assert paper_only.preliminary_breakdown is not None
    assert paper_only.preliminary_breakdown.future_buying_potential_and_timing <= 8

    pkt = build_compact_evidence_packet(ranked[0], "Verified new faculty setup.")
    assert "Opportunity Key: iit jodhpur::new pi" in pkt
    assert "Unresolved Questions to Challenge:" in pkt


def test_incomplete_validator_assessment_and_project_signal_attribution() -> None:
    from app.commercial.adaptive_qualification import parse_validation_report
    from app.research_harness.population_pipeline import projects_to_commercial_signals

    inc = parse_validation_report(
        candidate_key="k1",
        name="Prof. X",
        institution="VNIT Nagpur",
        product_key="korvus",
        raw={},
    )
    assert inc.assessment_status == "incomplete"
    assert inc.buying_potential_score is None
    assert inc.failure_reason is not None

    sigs = projects_to_commercial_signals(
        [
            {
                "investigator": "Dr. Nikhil Deep Gupta",
                "laboratory": "Centre for VLSI and Nanotechnology",
                "institution": "VNIT Nagpur",
                "project_objective": "DST-FIST cleanroom and glovebox development",
                "funding_agency": "DST-FIST",
                "amount": "270 lakh",
                "sanction_date": "2024-12-01",
                "experimental_requirements": "Controlled-atmosphere thin-film deposition",
                "equipment_need_rationale": "New cleanroom + glovebox commissioning",
                "is_already_purchased_or_awarded": False,
                "signal_type": "facility_expansion",
                "source_url": "https://vnit.ac.in/r-d-projects/",
            }
        ]
    )
    assert len(sigs) == 1
    assert sigs[0].laboratory == "Centre for VLSI and Nanotechnology"
    ranked = aggregate_and_rank_accounts([], sigs)
    assert ranked[0].laboratory == "Centre for VLSI and Nanotechnology"
    assert ranked[0].lead_researcher == "Dr. Nikhil Deep Gupta"


def test_lab_facility_accounts_without_pi_remain_distinct_and_eligible() -> None:
    sigs = [
        CommercialSignal(
            signal_type="facility_expansion",
            institution="CSIR-CECRI",
            researcher="",
            laboratory="Lithium-ion Battery Facility",
            title="New battery fabrication facility",
            url="https://cecri.res.in/facility",
            summary="Cleanroom and dry-room battery electrode deposition setup.",
        ),
        CommercialSignal(
            signal_type="facility_expansion",
            institution="CSIR-CECRI",
            researcher="",
            laboratory="Solar Energy Materials Lab",
            title="Perovskite solar lab expansion",
            url="https://cecri.res.in/solar",
            summary="Thermal evaporation for perovskite tandem cells.",
        ),
    ]
    ranked = aggregate_and_rank_accounts([], sigs)
    assert len(ranked) == 2
    keys = {a.account_key for a in ranked}
    assert "csir cecri::lithium ion battery facility" in keys
    assert "csir cecri::solar energy materials lab" in keys
    eligible = [a for a in ranked if (a.lead_researcher or a.laboratory or a.commercial_signals) and a.institution != "Unknown Institution"]
    assert len(eligible) == 2


def test_blinded_dossier_omits_validator_scores_and_dispositions(tmp_path) -> None:
    from app.research_harness.adaptive_scout_comparison import (
        DEFAULT_EXCLUDED_CANDIDATES,
        write_blinded_dossiers_markdown,
    )

    assert "Nikhil Deep Gupta" in DEFAULT_EXCLUDED_CANDIDATES
    assert "Santanu Manna" in DEFAULT_EXCLUDED_CANDIDATES

    out = write_blinded_dossiers_markdown(
        arm_a_report={
            "validated_leads": [
                {
                    "researcher": "Dr. Fresh PI",
                    "laboratory": "Thin Film Lab",
                    "institution": "IISER Pune",
                    "validation": {
                        "report": {
                            "buying_potential_score": 82,
                            "commercial_disposition": "pursue_now",
                            "why_future_purchase": "Establishing new perovskite lab.",
                            "recommended_sales_action": "Discuss glovebox HEX config.",
                            "supporting_evidence": ["New lab grant"],
                            "contradictory_evidence": [],
                            "weaknesses": [],
                        }
                    },
                }
            ]
        },
        arm_b_report={"validated_leads": []},
        out_path=tmp_path / "blinded.md",
    )
    txt = out.read_text()
    assert "Dr. Fresh PI" in txt
    assert "pursue_now" not in txt
    assert "82" not in txt


def test_technical_hypothesis_distinguishes_modalities_and_propagates_doi() -> None:
    rec = PaperEvidenceRecord(
        work_id="https://openalex.org/W99",
        doi="10.1000/ald-only",
        title="ALD W-doped SnO2 TFTs",
        publication_year=2025,
        source_url="https://openalex.org/W99",
        content_scope="full_text",
        evidence_confidence="high",
        full_text_source="openalex_grobid_xml",
        lead_researchers=["Prof. Device PI"],
        institutions=["IISER Pune"],
        materials=["W-doped SnO2", "HfO2"],
        existing_methods_instruments=["Atomic layer deposition (ALD)"],
        pain_points=[
            ScientificPainPoint(
                category="integration",
                description="Contact metal deposition required external facility.",
                claim_type="explicit_limitation",
                section="Methods",
                verbatim_passage="Top contacts were deposited at an external cleanroom.",
                attribution_is_authors_own_system=True,
            )
        ],
        product_match=ProductCapabilityMatch(
            product_configuration="Korvus HEX with mini e-beam evaporator for top metal contacts",
            addresses_pain_point=True,
            expected_scientific_improvement="In-house contact metallization without external wait times",
            alternative_solutions="Continue using external cleanroom",
            creates_future_opportunity=True,
            rationale="Explicit external facility dependence for contact metallization.",
        ),
    )
    ranked = aggregate_and_rank_accounts([rec], [])
    assert len(ranked) == 1
    acct = ranked[0]
    assert acct.linked_papers and acct.linked_papers[0]["doi"] == "10.1000/ald-only"
    assert acct.technical_hypothesis is not None
    assert "ALD" in acct.technical_hypothesis.existing_experimental_process
    assert acct.technical_hypothesis.claim_basis == "explicit"
    assert "mini e-beam" in acct.technical_hypothesis.recommended_configuration
    pkt = build_compact_evidence_packet(acct, "Verified external contact metallization.")
    assert "DOI:10.1000/ald-only" in pkt
    assert "Technical Hypothesis (explicit):" in pkt

"""Mocked unit tests for verified OpenAlex author resolution, attribution, and technical qualification."""

from __future__ import annotations

from pathlib import Path

from app.discovery.budget import SharedSearchBudget
from app.discovery.providers import HTTPResult, OpenAlexClient
from app.research_harness.bidirectional_enrichment import (
    _signal_belongs_to_target,
    compute_convergence_metrics,
    enrich_commercial_first_accounts,
    verify_openalex_author,
)
from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    ProductCapabilityMatch,
    ScientificPainPoint,
)
from app.research_harness.population_pipeline import (
    CommercialSignal,
    RankedAccount,
    aggregate_and_rank_accounts,
    qualify_technical_fit,
)


def test_openalex_author_resolution_never_blindly_picks_first_and_queries_by_author_id(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def fake_transport(method: str, url: str, *, headers, body, timeout):
        seen_urls.append(url)
        if "/authors?" in url:
            return HTTPResult(
                status_code=200,
                headers={},
                body={
                    "results": [
                        {
                            "id": "https://openalex.org/A1111111",
                            "display_name": "Nikhil Deep Gupta",
                            "orcid": None,
                            "works_count": 40,
                            "affiliations": [
                                {"institution": {"id": "https://openalex.org/I99", "display_name": "Some Other University", "country_code": "US"}, "years": [2024]}
                            ],
                            "topics": [{"display_name": "Agricultural Economics"}],
                        },
                        {
                            "id": "https://openalex.org/A2222222",
                            "display_name": "Nikhil Deep Gupta",
                            "orcid": "https://orcid.org/0000-0002-1234-5678",
                            "works_count": 28,
                            "affiliations": [
                                {"institution": {"id": "https://openalex.org/I100", "display_name": "Visvesvaraya National Institute of Technology", "country_code": "IN"}, "years": [2024, 2025]}
                            ],
                            "topics": [{"display_name": "Semiconductor thin-film devices"}],
                        },
                    ]
                },
            )
        return HTTPResult(
            status_code=200,
            headers={},
            body={
                "results": [
                    {
                        "id": "https://openalex.org/W555",
                        "doi": "https://doi.org/10.1000/vnit-tft",
                        "title": "Thin-film semiconductor device fabrication",
                        "publication_year": 2025,
                        "publication_date": "2025-03-01",
                        "type": "article",
                        "open_access": {"is_oa": True},
                        "authorships": [
                            {
                                "author": {"id": "https://openalex.org/A2222222", "display_name": "Nikhil Deep Gupta"},
                                "institutions": [{"id": "https://openalex.org/I100", "display_name": "Visvesvaraya National Institute of Technology", "country_code": "IN"}],
                            }
                        ],
                        "abstract": "Thin films were deposited in a cleanroom glovebox setup.",
                    }
                ]
            },
        )

    client = OpenAlexClient(
        budget=SharedSearchBudget(20, openalex_limit=20, provider_limit=0),
        transport=fake_transport,
        max_retries=0,
    )
    acct_ok = RankedAccount(
        account_key="vnit nagpur::nikhil deep gupta",
        institution="Visvesvaraya National Institute of Technology, Nagpur",
        lead_researcher="Nikhil Deep Gupta",
        commercial_signals=[
            CommercialSignal(
                signal_type="facility_expansion",
                institution="VNIT Nagpur",
                researcher="Nikhil Deep Gupta",
                title="DST-FIST Cleanroom",
                url="https://vnit.ac.in/r-d-projects/",
                summary="Cleanroom + glovebox",
            )
        ],
    )
    acct_unresolved = RankedAccount(
        account_key="unknown inst::nonexistent person",
        institution="Nonexistent Institute",
        lead_researcher="Nonexistent Person",
    )

    res = enrich_commercial_first_accounts(
        accounts=[acct_ok, acct_unresolved],
        product_key="korvus",
        out_dir=tmp_path,
        alex_client=client,
    )
    assert res["resolved_count"] == 1
    assert res["unresolved_count"] == 1
    assert res["resolutions"][0]["author_id"] == "https://openalex.org/A2222222"
    assert res["resolutions"][1]["status"] == "unresolved"
    assert any("authorships.author.id%3AA2222222" in u or "authorships.author.id:A2222222" in u for u in seen_urls)
    assert res["raw_hits_count"] == 1


def test_paper_first_attribution_rejects_unrelated_researcher() -> None:
    target = RankedAccount(
        account_key="iit bombay::saurabh lodha",
        institution="IIT Bombay",
        lead_researcher="Saurabh Lodha",
    )
    sig_good = CommercialSignal(
        signal_type="grant_or_funding",
        institution="Indian Institute of Technology Bombay",
        researcher="Saurabh Lodha",
        title="Lab grant",
        url="https://iitb.ac.in/lodha",
        summary="Active lab grant.",
    )
    sig_other = CommercialSignal(
        signal_type="grant_or_funding",
        institution="Indian Institute of Technology Bombay",
        researcher="Dinesh Kabra",
        title="Other group grant",
        url="https://iitb.ac.in/kabra",
        summary="Perovskite lab.",
    )
    assert _signal_belongs_to_target(sig_good, target) is True
    assert _signal_belongs_to_target(sig_other, target) is False


def test_technical_qualification_controls_and_8_metrics() -> None:
    # Negative control 1: Bijoy Krishna Das (DBR silicon photonics, No HEX PVD configuration)
    rec_das = PaperEvidenceRecord(
        work_id="https://openalex.org/W1",
        doi="10.1117/1.jom.4.4.041403",
        title="DBR filters for silicon photonics",
        source_url="https://openalex.org/W1",
        content_scope="full_text",
        lead_researchers=["Bijoy Krishna Das"],
        institutions=["IIT Madras"],
        materials=["SOI"],
        existing_methods_instruments=["CMOS silicon photonics"],
        pain_points=[
            ScientificPainPoint(
                category="other",
                description="Stopband shifted due to fabrication variation",
                claim_type="explicit_limitation",
                section="Results",
                verbatim_passage="Measured stopband shifted from designed wavelength.",
                attribution_is_authors_own_system=True,
            )
        ],
        product_match=ProductCapabilityMatch(
            product_configuration="No HEX PVD configuration is substantiated as a solution.",
            addresses_pain_point=False,
            expected_scientific_improvement="None",
            creates_future_opportunity=False,
            rationale="Silicon photonics DBR process.",
        ),
    )
    # Negative control 2: Saurabh Lodha (ALD channel issue, No direct HEX configuration)
    rec_lodha = PaperEvidenceRecord(
        work_id="https://openalex.org/W2",
        doi="10.1063/5.0339526",
        title="ALD W-doped SnO2 TFTs",
        source_url="https://openalex.org/W2",
        content_scope="full_text",
        lead_researchers=["Saurabh Lodha"],
        institutions=["IIT Bombay"],
        materials=["SnOx", "HfO2"],
        existing_methods_instruments=["Veeco FIJI ALD"],
        pain_points=[
            ScientificPainPoint(
                category="other",
                description="Excessive channel electron concentration in ALD SnOx",
                claim_type="explicit_limitation",
                section="Results",
                verbatim_passage="Did not show gate modulation before leakage.",
                attribution_is_authors_own_system=True,
            )
        ],
        product_match=ProductCapabilityMatch(
            product_configuration="No direct HEX configuration is indicated for ALD channel issues.",
            addresses_pain_point=False,
            expected_scientific_improvement="None",
            creates_future_opportunity=False,
            rationale="Channel deposited by ALD.",
        ),
    )
    # Positive control: Compatible glovebox PVD need
    rec_pos = PaperEvidenceRecord(
        work_id="https://openalex.org/W3",
        doi="10.1000/pos-pvd",
        title="Air-sensitive perovskite/oxide interface deposition",
        source_url="https://openalex.org/W3",
        content_scope="full_text",
        lead_researchers=["Dr. Positive Control"],
        institutions=["IISER Pune"],
        materials=["MAPbI3", "Ag"],
        existing_methods_instruments=["Spin coating", "External thermal evaporator"],
        pain_points=[
            ScientificPainPoint(
                category="external_facility",
                description="Air exposure during transfer to external evaporator degraded interfaces.",
                claim_type="explicit_limitation",
                section="Methods",
                verbatim_passage="Films degraded during ambient transfer to external evaporator.",
                attribution_is_authors_own_system=True,
            )
        ],
        product_match=ProductCapabilityMatch(
            product_configuration="Korvus HEX with thermal evaporation and glovebox integration",
            addresses_pain_point=True,
            expected_scientific_improvement="Air-free in-situ top electrode evaporation",
            creates_future_opportunity=True,
            rationale="Direct glovebox PVD fit.",
        ),
    )
    sig_pos = CommercialSignal(
        signal_type="new_lab_or_faculty",
        institution="IISER Pune",
        researcher="Dr. Positive Control",
        title="New perovskite lab",
        url="https://iiserpune.ac.in/pos",
        summary="New lab establishing glovebox-integrated device line.",
    )

    # Insufficient evidence control: abstract_only record with no established bottleneck
    rec_abstract = PaperEvidenceRecord(
        work_id="https://openalex.org/W4",
        doi="10.1000/abs-only",
        title="Thin film optical study",
        source_url="https://openalex.org/W4",
        content_scope="abstract_only",
        lead_researchers=["Dr. Abstract Only"],
        institutions=["NIT Trichy"],
        materials=["ZnO"],
        existing_methods_instruments=[],
        pain_points=[],
        product_match=ProductCapabilityMatch(
            product_configuration="No clear match from abstract",
            addresses_pain_point=False,
            expected_scientific_improvement="Unknown",
            creates_future_opportunity=False,
            rationale="Abstract-only record lacks fabrication details.",
            adequate_solution_already_exists=None,
        ),
    )
    # Plausible hypothesis control: commercial signal with thin-film growth programme, no papers yet
    sig_plausible = CommercialSignal(
        signal_type="new_lab_or_faculty",
        institution="IIT Kanpur",
        researcher="Dr. Plausible Lead",
        title="PVD sputtering cleanroom facility grant",
        url="https://iitk.ac.in/plausible",
        summary="New lab establishing PVD sputtering capability.",
    )
    # Affirmative adequate solution control: full_text record where existing solution is adequate
    rec_adequate = PaperEvidenceRecord(
        work_id="https://openalex.org/W5",
        doi="10.1000/adeq",
        title="Routine film growth on existing cluster",
        source_url="https://openalex.org/W5",
        content_scope="full_text",
        lead_researchers=["Dr. Adequate Solution"],
        institutions=["IIT Delhi"],
        materials=["GaN"],
        existing_methods_instruments=["In-house UHV cluster"],
        pain_points=[],
        product_match=ProductCapabilityMatch(
            product_configuration="No clear match needed",
            addresses_pain_point=False,
            expected_scientific_improvement="None",
            creates_future_opportunity=False,
            rationale="Authors report existing in-house UHV system meets all growth targets.",
            adequate_solution_already_exists=True,
        ),
    )

    ranked = aggregate_and_rank_accounts([rec_das, rec_lodha, rec_pos, rec_abstract, rec_adequate], [sig_pos, sig_plausible])
    by_k = {a.account_key: a for a in ranked}
    assert by_k["iit madras::bijoy krishna das"].technical_qualification == "incompatible"
    assert by_k["iit bombay::saurabh lodha"].technical_qualification == "incompatible"
    assert by_k["iiser pune::positive control"].technical_qualification == "supported_match"
    assert by_k["nit trichy::abstract only"].technical_qualification == "insufficient_evidence"
    assert by_k["iit kanpur::plausible lead"].technical_qualification == "plausible_hypothesis"
    assert by_k["iit delhi::adequate solution"].technical_qualification == "incompatible"

    metrics = compute_convergence_metrics(
        commercial_first_resolutions=[{"status": "resolved"}],
        publications_retrieved_for_target=3,
        scientifically_relevant_publications=1,
        paper_first_attributed_signals=1,
        ranked_accounts=ranked,
        validated_leads=[{"validation": {"report": {"buying_potential_score": 82}}}],
    )
    assert metrics["target_researchers_resolved"] == 1
    assert metrics["valid_product_specific_hypotheses"] == 2
    assert metrics["convergent_same_equipment_requirement"] == 1
    assert metrics["independently_validated_prospects"] == 1

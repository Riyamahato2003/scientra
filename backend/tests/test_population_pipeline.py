"""Unit tests for Milestone 3 population-first discovery & account ranking."""

from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    ProductCapabilityMatch,
    ScientificPainPoint,
)
from app.research_harness.population_pipeline import (
    CommercialSignal,
    aggregate_and_rank_accounts,
    normalize_institution,
)


def test_normalize_institution_aliases() -> None:
    assert normalize_institution("Indian Institute of Technology Delhi") == "iit delhi"
    assert normalize_institution("IIT Delhi") == "iit delhi"
    assert normalize_institution("Indian Institute of Science Bangalore") == "iisc bangalore"


def test_aggregate_and_rank_accounts_prioritizes_corroborated_future_need() -> None:
    rec_high = PaperEvidenceRecord(
        work_id="https://openalex.org/W1",
        doi="10.1/a",
        title="Perovskite film limitation",
        publication_year=2025,
        source_url="https://openalex.org/W1",
        content_scope="full_text",
        evidence_confidence="high",
        full_text_source="openalex_grobid_xml",
        lead_researchers=["Dr. A"],
        institutions=["Indian Institute of Technology Madras"],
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
    rec_awarded = PaperEvidenceRecord(
        work_id="https://openalex.org/W2",
        doi="10.1/b",
        title="Existing sputtering work",
        publication_year=2025,
        source_url="https://openalex.org/W2",
        content_scope="abstract_only",
        evidence_confidence="low",
        lead_researchers=["Dr. B"],
        institutions=["IIT Bombay"],
    )
    sigs = [
        CommercialSignal(
            signal_type="new_lab_or_faculty",
            institution="IIT Madras",
            researcher="Dr. A",
            title="Dr. A joins IIT Madras to establish perovskite lab",
            url="https://example.org/iitm",
            summary="New lab setup with startup grant.",
            is_already_purchased_or_awarded=False,
        ),
        CommercialSignal(
            signal_type="procurement_or_award",
            institution="IIT Bombay",
            researcher="Dr. B",
            title="PO awarded for sputtering system",
            url="https://example.org/iitb",
            summary="Contract already awarded.",
            is_already_purchased_or_awarded=True,
        ),
    ]
    ranked = aggregate_and_rank_accounts([rec_high, rec_awarded], sigs)
    assert len(ranked) == 2
    assert ranked[0].account_key == "iit madras"
    assert ranked[0].lead_researcher == "Dr. A"
    assert ranked[0].rank_score > ranked[1].rank_score
    assert "multi_source_corroboration" in ranked[0].rank_reasons
    assert "signal_purchased_or_awarded_penalty" in ranked[1].rank_reasons

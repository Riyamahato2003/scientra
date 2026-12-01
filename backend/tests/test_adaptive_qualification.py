from __future__ import annotations

from datetime import date

from app.commercial.adaptive_qualification import qualify_adaptive_candidate
from app.research_harness.engine import (
    Citation,
    ProductCapability,
    PublicationReference,
    ResearchBrief,
)

AS_OF = date(2026, 11, 29)
PRODUCT_QUOTE = "The Atlas Series documents powder diffraction for materials research."
DOI = "10.1234/example.2025.17"
TITLE = "Exact Study of Materials"
METHOD_QUOTE = (
    "Dr Ada Rao used powder diffraction for thin-film analysis. Published 2025-04-03. "
    f"Title: {TITLE}. DOI: {DOI}."
)
AFFILIATION_QUOTE = f"Dr Ada Rao, Example University. Authors on {TITLE}. DOI: {DOI}."
PUBLICATION = PublicationReference(
    title="Exact Study of Materials",
    doi="https://doi.org/10.1234/example.2025.17",
    method="powder diffraction",
)


def brief(
    *,
    availability: str = "core",
    scope: str = "documented method for Atlas Series",
    technique: str = "powder diffraction",
) -> ResearchBrief:
    return ResearchBrief(
        manufacturer="Example Instruments",
        product_family="Atlas Series",
        instrument_category="X-ray diffractometer",
        capabilities=(
            ProductCapability(
                capability_id="capability-1",
                technique=technique,
                scope=scope,
                availability=availability,  # type: ignore[arg-type]
                citation=Citation(source_id="product-source-1", quote=PRODUCT_QUOTE),
            ),
        ),
        applications=("materials research",),
        research_objective="Find researchers whose documented work aligns with this product.",
        terminology=(),
        initial_queries=("powder diffraction experimental methods",),
        exclusions=(),
    )


def candidate(**changes):
    claims = [
        {
            "kind": "performed_method",
            "statement": "Dr Ada Rao used powder diffraction for thin-film analysis.",
            "citation": {"source_id": "method-source-1", "quote": METHOD_QUOTE},
            "source_date": "2025-04-03",
            "source_year": 2025,
            "publication": PUBLICATION.model_dump(mode="json"),
            "institution": "Example University",
        },
        {
            "kind": "publication_affiliation",
            "statement": "Dr Ada Rao is an author affiliated with Example University.",
            "citation": {"source_id": "affiliation-source-1", "quote": AFFILIATION_QUOTE},
            "source_date": "2025-04-03",
            "source_year": 2025,
            "publication": PUBLICATION.model_dump(mode="json"),
            "institution": "Example University",
        },
    ]
    value = {
        "lead_id": "lead-ada-rao",
        "name": "Dr Ada Rao",
        "institution": "Example University",
        "capability_index": 0,
        "disposition": "supported_scientific_candidate",
        "researcher_identity": "supported",
        "publication_affiliation": "supported",
        "scientific_relevance": "supported",
        "technical_compatibility": "unknown",
        "commercial_demand": "unknown",
        "independent_validation_satisfied": True,
        "independently_supported_claim_ids": ["claim-method-1"],
        "claim_ids": ["claim-method-1", "claim-affiliation-1"],
        "claims": claims,
        "review": {"claim_verdicts": ["supported", "supported"]},
    }
    value.update(changes)
    return value


def sources(
    *,
    method_route: str = "direct_public_source",
    method_retrieved: str = "2026-11-28T10:00:00+00:00",
):
    return {
        "product-source-1": {
            "route": "manufacturer_document",
            "text": PRODUCT_QUOTE,
            "retrieved_at": "2026-11-28T09:00:00+00:00",
        },
        "method-source-1": {
            "route": method_route,
            "url": "https://example.edu/paper",
            "locator": "p. 2",
            "text": METHOD_QUOTE,
            "retrieved_at": method_retrieved,
        },
        "affiliation-source-1": {
            "route": "direct_public_source",
            "url": "https://example.edu/paper",
            "locator": "p. 1",
            "text": AFFILIATION_QUOTE,
            "retrieved_at": "2026-11-28T10:00:00+00:00",
        },
    }


def test_publication_identity_must_appear_in_both_retained_sources_or_doi_urls() -> None:
    method_quote_without_identity = (
        "Dr Ada Rao used powder diffraction for thin-film analysis. Published 2025-04-03."
    )
    affiliation_quote_without_identity = (
        "Dr Ada Rao, Example University. Authors on a separate study."
    )
    no_publication_identity = sources()
    no_publication_identity["method-source-1"]["text"] = method_quote_without_identity
    no_publication_identity["affiliation-source-1"]["text"] = affiliation_quote_without_identity
    no_publication_identity["affiliation-source-1"]["url"] = "https://example.edu/unrelated"
    no_identity_row = candidate()
    no_identity_row["claims"][0]["citation"]["quote"] = method_quote_without_identity
    no_identity_row["claims"][1]["citation"]["quote"] = affiliation_quote_without_identity
    assert (
        qualify_adaptive_candidate(
            candidate=no_identity_row,
            brief=brief(),
            sources=no_publication_identity,
            as_of=AS_OF,
        ).level
        == "unknown"
    )

    canonical_doi_sources = sources()
    canonical_doi_sources["method-source-1"]["text"] = method_quote_without_identity
    canonical_doi_sources["affiliation-source-1"]["text"] = affiliation_quote_without_identity
    canonical_url = f"https://doi.org/{DOI}"
    canonical_doi_sources["method-source-1"]["url"] = canonical_url
    canonical_doi_sources["affiliation-source-1"]["url"] = canonical_url
    canonical_doi_row = candidate()
    canonical_doi_row["claims"][0]["citation"]["quote"] = method_quote_without_identity
    canonical_doi_row["claims"][1]["citation"]["quote"] = affiliation_quote_without_identity
    assert (
        qualify_adaptive_candidate(
            candidate=canonical_doi_row,
            brief=brief(),
            sources=canonical_doi_sources,
            as_of=AS_OF,
        ).level
        == "L1"
    )

    method_title_quote = (
        "Dr Ada Rao used powder diffraction for thin-film analysis. Published 2025-04-03. "
        f"Title: {TITLE}."
    )
    affiliation_title_quote = f"Dr Ada Rao, Example University. Authors on {TITLE}."
    title_sources = sources()
    title_sources["method-source-1"]["text"] = method_title_quote
    title_sources["affiliation-source-1"]["text"] = affiliation_title_quote
    title_row = candidate()
    title_row["claims"][0]["citation"]["quote"] = method_title_quote
    title_row["claims"][1]["citation"]["quote"] = affiliation_title_quote
    assert (
        qualify_adaptive_candidate(
            candidate=title_row, brief=brief(), sources=title_sources, as_of=AS_OF
        ).level
        == "L1"
    )


def test_claim_metadata_cannot_reuse_invented_publication_identity() -> None:
    unrelated = sources()
    method_quote = "Dr Ada Rao used powder diffraction. Published 2025-04-03."
    affiliation_quote = "Dr Ada Rao, Example University. Authors on a different paper."
    unrelated["method-source-1"]["text"] = method_quote
    unrelated["affiliation-source-1"]["text"] = affiliation_quote
    unrelated["method-source-1"]["url"] = "https://example.edu/record-a"
    unrelated["affiliation-source-1"]["url"] = "https://example.edu/record-b"
    unrelated_row = candidate()
    unrelated_row["claims"][0]["citation"]["quote"] = method_quote
    unrelated_row["claims"][1]["citation"]["quote"] = affiliation_quote
    assert (
        qualify_adaptive_candidate(
            candidate=unrelated_row, brief=brief(), sources=unrelated, as_of=AS_OF
        ).level
        == "unknown"
    )


def test_strict_direct_and_publication_linked_support_produces_l1_only() -> None:
    result = qualify_adaptive_candidate(
        candidate=candidate(), brief=brief(), sources=sources(), as_of=AS_OF
    )

    assert result.level == "L1"
    assert result.account_id == "lead-ada-rao"
    assert result.evidence_ids == ("affiliation-source-1", "method-source-1", "product-source-1")
    assert result.signal_ids == ("claim-method-1",)
    assert result.procurement_eligibility == "unknown"
    assert result.bid_ready is False
    assert not {"award", "equipment_requirement", "open_procurement"} & set(result.signal_ids)


def test_missing_or_unquoted_day_date_remains_unknown() -> None:
    missing_date_claims = candidate()["claims"]
    missing_date_claims[0]["source_date"] = None
    missing_date = candidate(claims=missing_date_claims)
    unquoted_claims = candidate()["claims"]
    unquoted_claims[0]["source_date"] = "2025-04-04"
    unquoted = candidate(claims=unquoted_claims)
    year_only_claims = candidate()["claims"]
    year_only_claims[0]["source_date"] = "2025"
    year_only = candidate(claims=year_only_claims)

    for row in (missing_date, unquoted, year_only):
        assert (
            qualify_adaptive_candidate(
                candidate=row, brief=brief(), sources=sources(), as_of=AS_OF
            ).level
            == "unknown"
        )


def test_optional_configuration_dependent_and_incompatible_capabilities_do_not_qualify() -> None:
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(availability="optional"),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(availability="configuration_dependent"),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(availability="unknown"),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(scope="available only with an optional stage"),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(technical_compatibility="incompatible"),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(technique="magnetron sputtering"),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )


def test_independent_method_support_and_candidate_axes_are_required() -> None:
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(independent_validation_satisfied=False),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(independently_supported_claim_ids=["claim-affiliation-1"]),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "L1"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(independently_supported_claim_ids=["not-a-candidate-claim"]),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(scientific_relevance="unresolved"),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(disposition="provisional"),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )


def test_publication_mismatch_or_non_direct_quote_fails_closed() -> None:
    mismatch = candidate()["claims"]
    mismatch[1]["publication"] = {
        "title": "Another Different Published Study",
        "doi": "10.1234/other",
    }
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(claims=mismatch), brief=brief(), sources=sources(), as_of=AS_OF
        ).level
        == "unknown"
    )
    statement_only = candidate()
    no_product_method_quote = "Dr Ada Rao used thermal evaporation. Published 2025-04-03."
    statement_only["claims"][0]["citation"]["quote"] = no_product_method_quote
    statement_only["claims"][0]["statement"] = "The person used powder diffraction."
    statement_sources = sources()
    statement_sources["method-source-1"]["text"] = no_product_method_quote
    assert (
        qualify_adaptive_candidate(
            candidate=statement_only,
            brief=brief(),
            sources=statement_sources,
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(),
            sources=sources(method_route="provider_extract"),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    broken_quote_sources = sources()
    broken_quote_sources["method-source-1"]["text"] = "Different content without the cited words."
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(), brief=brief(), sources=broken_quote_sources, as_of=AS_OF
        ).level
        == "unknown"
    )


def test_future_source_or_retrieval_dates_do_not_qualify() -> None:
    future_date_claims = candidate()["claims"]
    future_date_claims[0]["source_date"] = "2026-12-01"
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(claims=future_date_claims),
            brief=brief(),
            sources=sources(),
            as_of=AS_OF,
        ).level
        == "unknown"
    )
    assert (
        qualify_adaptive_candidate(
            candidate=candidate(),
            brief=brief(),
            sources=sources(method_retrieved="2026-12-01T00:00:00+00:00"),
            as_of=AS_OF,
        ).level
        == "unknown"
    )


def test_evidence_of_demand_does_not_create_higher_level() -> None:
    row = candidate(commercial_demand="strong", equipment_requirement="purchase planned")
    result = qualify_adaptive_candidate(
        candidate=row, brief=brief(), sources=sources(), as_of=AS_OF
    )
    assert result.level == "L1"
    assert result.bid_ready is False
    assert result.explanation == "Verified application fit; no current demand established."
    assert result.signal_ids == ("claim-method-1",)

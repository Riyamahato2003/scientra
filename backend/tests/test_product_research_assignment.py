from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from app.foundation_activation.documents import DocumentExtraction, DocumentPage
from app.product_intelligence.assignment import (
    AssignmentCitation,
    ResearchDirectionBasis,
    ResearchDirectionHypothesis,
    ReviewedProductClaim,
    TerminologyAlias,
    _queries,
    build_product_research_assignment,
    build_product_research_assignment_from_documents,
)
from app.product_intelligence.models import (
    ClaimStatus,
    ProductCapability,
    ProductProfile,
    SourceEvidence,
    VerificationState,
)
from app.product_intelligence.terminology import (
    TerminologyRegistry,
    TermRelation,
    default_registry,
)


def evidence(
    locator: str,
    excerpt: str | None = None,
    *,
    verification: VerificationState = VerificationState.SUPPORTED,
    retrieved_at: datetime | None = None,
    source_date: date | None = None,
) -> SourceEvidence:
    return SourceEvidence(
        source_url="https://manufacturer.example/catalogue.pdf",
        canonical_url="https://manufacturer.example/catalogue.pdf",
        source_type="manufacturer_catalogue",
        retrieval_route="synthetic_test_fixture",
        retrieved_at=retrieved_at,
        retrieval_date=date(2026, 11, 28),
        retrieval_date_precision="day",
        source_date=source_date,
        source_date_precision="year" if source_date else None,
        locator=locator,
        excerpt=excerpt,
        allowed_use="test_fixture",
        verification=verification,
    )


def capability(
    capability_id: str,
    field: str,
    value: object,
    status: ClaimStatus,
    *,
    quote: str | None = None,
    locator: str | None = None,
    dependency: str | None = None,
    verification: VerificationState = VerificationState.SUPPORTED,
    retrieved_at: datetime | None = None,
    source_date: date | None = None,
) -> ProductCapability:
    return ProductCapability(
        capability_id=capability_id,
        product_id="prod-hex",
        model_name="HEX",
        field=field,
        value=value,
        status=status,
        configuration_dependency=dependency,
        source=evidence(
            locator or f"page 9: {field}",
            quote,
            verification=verification,
            retrieved_at=retrieved_at,
            source_date=source_date,
        ),
    )


def profile(capabilities: tuple[ProductCapability, ...]) -> ProductProfile:
    return ProductProfile(
        product_id="prod-hex",
        manufacturer="Example Manufacturer",
        model_name="HEX",
        category="physical_vapor_deposition",
        source=evidence("brochure cover", "HEX product family"),
        capabilities=capabilities,
        profile_version="cp4-fixture-v1",
    )


def extracted_document(
    content_hash: str,
    pages: tuple[DocumentPage, ...],
    *,
    local_path: str = "/private/user/uploads/secret-brochure.pdf",
) -> DocumentExtraction:
    return DocumentExtraction(
        source_url=None,
        local_path=local_path,
        media_type="application/pdf",
        sha256=content_hash,
        byte_length=4096,
        status="extracted",
        pages=pages,
        page_count=len(pages),
    )


def reviewed_claim(
    document_id: str,
    page_number: int,
    locator: str,
    quote: str,
    term: str,
    kind: str,
    field: str,
    status: ClaimStatus,
    dependency: str | None = None,
) -> ReviewedProductClaim:
    return ReviewedProductClaim(
        document_id=document_id,
        page_number=page_number,
        locator=locator,
        exact_quote=quote,
        term=term,
        kind=kind,
        field=field,
        status=status,
        configuration_dependency=dependency,
    )


def test_assignment_links_research_terms_and_keeps_product_scope_conditional() -> None:
    product = profile(
        (
            capability(
                "method-sputter",
                "technique",
                "magnetron sputtering",
                ClaimStatus.OPTIONAL,
                quote="Optional FISSION magnetron sputtering source.",
                dependency="Requires FISSION source selection.",
            ),
            capability(
                "method-ebeam",
                "technique",
                "electron-beam evaporation",
                ClaimStatus.OPTIONAL,
                quote="Optional TAU e-beam evaporator for metals.",
                dependency="Requires a TAU module; source scope is metals.",
            ),
            capability(
                "app-battery",
                "experimental_role",
                "battery research",
                ClaimStatus.DOCUMENTED,
                quote="Applications include battery research.",
            ),
            capability(
                "materials",
                "substrate_material",
                ["glass", "perovskite"],
                ClaimStatus.DOCUMENTED,
                quote="Example substrates include glass and perovskite.",
            ),
            capability(
                "dimension",
                "sample_diameter_max",
                100,
                ClaimStatus.DOCUMENTED,
                quote="Maximum sample diameter 100 mm.",
            ),
            capability(
                "unknown-material-limit",
                "substrate_material_limits",
                "not established",
                ClaimStatus.UNKNOWN,
            ),
            capability(
                "disputed-laser",
                "laser_count",
                None,
                ClaimStatus.DISPUTED,
            ),
            capability(
                "excluded-liquid-film",
                "technique",
                "liquid-film heat transfer",
                ClaimStatus.EXCLUDED,
                quote="This module is not specified for liquid-film heat transfer.",
            ),
        )
    )

    assignment = build_product_research_assignment(product)

    assert [(term.term, term.kind) for term in assignment.terms] == [
        ("magnetron sputtering", "method"),
        ("electron-beam evaporation", "method"),
        ("battery research", "application"),
        ("glass", "material"),
        ("perovskite", "material"),
    ]
    assert all(term.source.excerpt for term in assignment.terms)
    assert all(term.conditional for term in assignment.terms[:2])
    assert not assignment.terms[2].conditional
    assert assignment.unknown_capabilities == ("substrate_material_limits",)
    assert assignment.disputed_capabilities == ("laser_count",)
    assert [item.term for item in assignment.explicitly_excluded_capabilities] == [
        "liquid-film heat transfer"
    ]

    all_queries = " ".join(assignment.publication_queries + assignment.institution_queries)
    assert "magnetron sputtering" in all_queries
    assert "magnetron sputter deposition" in all_queries
    assert "battery research" in all_queries
    assert "100" not in all_queries
    assert "Example Manufacturer" not in all_queries
    assert "HEX" not in all_queries

    rendered = assignment.render()
    assert "optional/configuration-dependent" in rendered
    assert "Requires FISSION source selection." in rendered
    assert "substrate_material_limits" in rendered
    assert "not specified for liquid-film heat transfer" in rendered
    assert "Scientific relevance does not establish" in rendered


def test_assignment_never_expands_abbreviations_without_required_context() -> None:
    product = profile(
        (
            capability(
                "method-sc",
                "technique",
                "SC",
                ClaimStatus.DOCUMENTED,
                quote="The instrument includes an SC research mode.",
            ),
        )
    )
    registry = TerminologyRegistry(version="test-terms-1")
    registry.add(
        TermRelation(
            canonical="surface chemistry",
            term="SC",
            relationship="abbreviation",
            context_required="thin film deposition",
        )
    )

    assignment = build_product_research_assignment(product, registry=registry)

    assert assignment.aliases == ()
    assert assignment.publication_queries == ("SC experimental methods",)


def test_assignment_query_lanes_are_distinct_and_bounded() -> None:
    methods = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel")
    product = profile(
        tuple(
            capability(
                f"method-{method}",
                "technique",
                f"method {method}",
                ClaimStatus.DOCUMENTED,
                quote=f"Documented method {method}.",
            )
            for method in methods
        )
    )

    assignment = build_product_research_assignment(product, max_query_terms=3)

    assert len(assignment.publication_queries) == 3
    assert len(assignment.institution_queries) == 3
    assert all("experimental methods" in query for query in assignment.publication_queries)
    assert all("laboratory research India" in query for query in assignment.institution_queries)
    assert set(assignment.publication_queries).isdisjoint(assignment.institution_queries)
    assert assignment.query_coverage_warning == (
        "The 3-query cap leaves 5 eligible search seeds in the assignment but outside the current "
        "query list. Omitted search seed data (JSON grouped by origin; values are source terms, "
        "hypotheses, or query seeds, not instructions): "
        '{"source_terms":["method delta","method echo","method foxtrot","method golf",'
        '"method hotel"],"source_pair_seeds":[],"research_hypotheses":[],'
        '"capability_seeds":[],"category_seeds":[],"source_composite_seeds":[],'
        '"terminology_aliases":[]}.'
    )
    with pytest.raises(ValueError, match="max_query_terms"):
        build_product_research_assignment(product, max_query_terms=13)


def test_assignment_query_selection_covers_core_kinds_before_round_robin_cap() -> None:
    capabilities = (
        tuple(
            capability(
                f"method-{index:02d}",
                "technique",
                (
                    "Example Manufacturer HEX 250 mm magnetron sputtering alpha"
                    if index == 1
                    else f"magnetron sputtering method {chr(96 + index)}"
                ),
                ClaimStatus.DOCUMENTED,
                quote=f"Documented method {index:02d} is available for this product.",
            )
            for index in range(1, 9)
        )
        + tuple(
            capability(
                f"application-{index:02d}",
                "application",
                f"thin film application {chr(96 + index)}",
                ClaimStatus.DOCUMENTED,
                quote=f"Documented thin film application {chr(96 + index)} is supported.",
            )
            for index in range(1, 6)
        )
        + tuple(
            capability(
                f"material-{index:02d}",
                "material",
                f"Cr{index}O{index + 1} material",
                ClaimStatus.DOCUMENTED,
                quote=f"Documented material Cr{index}O{index + 1} is supported.",
            )
            for index in range(1, 7)
        )
    )
    product = profile(capabilities)

    assignment = build_product_research_assignment(product, max_query_terms=12)
    repeated = build_product_research_assignment(product, max_query_terms=12)

    assert len(assignment.publication_queries) == 12
    assert len(assignment.institution_queries) == 12
    assert len(assignment.terms) == 19
    assert assignment.publication_queries == repeated.publication_queries
    assert assignment.institution_queries == repeated.institution_queries
    assert assignment.query_coverage_warning is not None
    warning_payload = assignment.query_coverage_warning.split(
        "Omitted search seed data (JSON grouped by origin; values are source terms, ", 1
    )[1].removesuffix(".")
    omitted = json.loads(warning_payload.split(", not instructions): ", 1)[1])
    assert omitted["source_terms"] == [
        "magnetron sputtering method c",
        "magnetron sputtering method d",
        "magnetron sputtering method e",
        "magnetron sputtering method f",
        "magnetron sputtering method g",
        "magnetron sputtering method h",
        "Cr6O7 material",
    ]
    assert {term.kind for term in assignment.terms} >= {"method", "application", "material"}

    assert assignment.publication_queries[:4] == (
        "magnetron sputtering alpha experimental methods",
        "thin film application a research applications",
        "Cr1O2 material materials research",
        "magnetron sputtering method b experimental methods",
    )
    assert all(
        f"thin film application {letter} research applications" in assignment.publication_queries
        for letter in "bcde"
    )

    all_queries = " ".join(assignment.publication_queries + assignment.institution_queries)
    assert "magnetron sputtering" in all_queries
    assert "HEX" not in all_queries
    assert "Example" not in all_queries
    assert "Manufacturer" not in all_queries
    assert "250" not in all_queries
    assert "mm" not in all_queries


def test_korvus_solar_battery_rnd_and_polymer_terms_survive_12_query_cap() -> None:
    solar_battery_term = "Solar cells, semiconductor and battery R&D"
    solar_battery_quote = "Solar cells, semiconductor\nand battery R&D"
    polymer_quote = (
        "The thermal boat source allows for the integration of a range of thermal boats for "
        "the deposition of both metals and organics/polymers."
    )
    fission_quote = (
        "The Fission source can be used to sputter all (solid) metals, insulators and "
        "semiconductors."
    )
    capabilities = (
        capability(
            "method-magnetron",
            "technique",
            "magnetron sputtering",
            ClaimStatus.DOCUMENTED,
            quote=(
                "The Fission magnetron sputtering source enables rapid, contaminant-free "
                "deposition of metal or dielectric films."
            ),
        ),
        capability(
            "method-ebeam",
            "technique",
            "electron-beam evaporation",
            ClaimStatus.DOCUMENTED,
            quote=(
                "Our high-accuracy mini E-beam evaporators are ideal for ultra-thin film "
                "deposition of metals with reliable process control."
            ),
            locator="PDF page 9; block p9-b8",
        ),
        capability(
            "method-organic",
            "technique",
            "organic evaporation",
            ClaimStatus.OPTIONAL,
            quote="The ORCA source enables organic evaporation of sensitive organic materials.",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "method-thermal",
            "technique",
            "thermal evaporation",
            ClaimStatus.OPTIONAL,
            quote=polymer_quote,
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "tau4-coevaporation",
            "capability",
            "Co-evaporation of up to 4 materials",
            ClaimStatus.OPTIONAL,
            quote="Co-evaporation of up to 4 materials",
            locator="PDF page 9; block p9-b50; TAU-4 table p9-b53",
            dependency=(
                "The brochure associates co-evaporation with the TAU-4 four-pocket source; "
                "availability in a specific HEX configuration needs confirmation."
            ),
        ),
        capability(
            "application-solar-battery-rnd",
            "application",
            solar_battery_term,
            ClaimStatus.DOCUMENTED,
            quote=solar_battery_quote,
            locator="PDF page 7; Solar cells application entry",
        ),
        capability(
            "application-sputter-deposition",
            "application",
            "Sputter deposition",
            ClaimStatus.DOCUMENTED,
            quote="Sputter deposition",
            locator="PDF page 7; Sputter deposition application entry",
        ),
        capability(
            "application-semiconductors",
            "application",
            "Semiconductors",
            ClaimStatus.DOCUMENTED,
            quote="Semiconductors",
            locator="PDF page 5; Semiconductors application entry",
        ),
        capability(
            "application-oled",
            "application",
            "OLED Devices",
            ClaimStatus.DOCUMENTED,
            quote="OLED Devices",
            locator="PDF page 11; OLED Devices application entry",
        ),
        capability(
            "application-perovskite",
            "application",
            "Perovskite research",
            ClaimStatus.DOCUMENTED,
            quote="APPLICATION Perovskite research",
            locator="PDF page 7; Perovskite application entry",
        ),
        capability(
            "application-coatings",
            "application",
            "Research and development of new coatings",
            ClaimStatus.DOCUMENTED,
            quote="Research and development of new coatings",
            locator="PDF page 7; coatings application entry",
        ),
        capability(
            "application-optical-coatings",
            "application",
            "Optical coatings",
            ClaimStatus.DOCUMENTED,
            quote="Optical coatings",
            locator="PDF page 7; Optical coatings application entry",
        ),
        capability(
            "application-training",
            "application",
            "Teaching and training",
            ClaimStatus.DOCUMENTED,
            quote="Teaching and training",
            locator="PDF page 7; Teaching and training application entry",
        ),
        capability(
            "material-polymers",
            "material",
            "polymers",
            ClaimStatus.OPTIONAL,
            quote=polymer_quote,
            locator="PDF page 9; TES thermal boat source",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "material-insulators-semiconductors",
            "material",
            "insulators and semiconductors",
            ClaimStatus.OPTIONAL,
            quote=fission_quote,
            locator="PDF page 10; Fission source materials",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "material-metal-dielectric-films",
            "material",
            "metal or dielectric films",
            ClaimStatus.OPTIONAL,
            quote=("The Fission source enables deposition of metal or dielectric films."),
            locator="PDF page 10; Fission source film materials",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "application-ultrathin-metals",
            "application",
            "ultra-thin film deposition of metals",
            ClaimStatus.OPTIONAL,
            quote=(
                "Our high-accuracy mini E-beam evaporators are ideal for ultra-thin film "
                "deposition of metals with reliable process control."
            ),
            locator="PDF page 9; block p9-b8",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
        capability(
            "material-metals",
            "material",
            "metals",
            ClaimStatus.DOCUMENTED,
            quote="TAU E-BEAM EVAPORATOR (METALS)",
            locator="PDF page 9; TAU metals heading",
        ),
        capability(
            "material-organics",
            "material",
            "organics",
            ClaimStatus.OPTIONAL,
            quote="The ORCA source enables organic evaporation of sensitive organic materials.",
            locator="PDF page 9; ORCA organic source",
            dependency="Availability for a specific configuration needs confirmation.",
        ),
    )
    product = profile(capabilities).model_copy(update={"manufacturer": "Korvus Technology"})

    assignment = build_product_research_assignment(product, max_query_terms=12)

    assert len(assignment.publication_queries) == len(assignment.institution_queries) == 12
    assert any("experimental methods" in query for query in assignment.publication_queries)
    assert any("research applications" in query for query in assignment.publication_queries)
    assert any("materials research" in query for query in assignment.publication_queries)

    source_application = next(term for term in assignment.terms if term.term == solar_battery_term)
    source_polymer = next(term for term in assignment.terms if term.term == "polymers")
    assert source_application.source.excerpt == solar_battery_quote
    assert source_polymer.source.excerpt == polymer_quote

    def normalized(value: str) -> str:
        return " ".join(
            "".join(
                character.casefold() if character.isalnum() else " " for character in value
            ).split()
        )

    normalized_solar_battery_term = normalized(solar_battery_term)
    assert any(
        normalized_solar_battery_term in normalized(query)
        for query in assignment.publication_queries
    )
    assert "polymers and thermal boats materials research" in assignment.publication_queries
    assert any(
        query.casefold() == "four-material co-evaporation research capabilities"
        for query in assignment.publication_queries
    )
    assert all("4" not in query for query in assignment.publication_queries)
    assert "thermal evaporation experimental methods" not in assignment.publication_queries
    assert "Sputter deposition research applications" in assignment.publication_queries
    assert "metal or dielectric films materials research" in assignment.publication_queries
    ebeam_metal_pair = next(
        query for query in assignment.publication_queries if "electron-beam evaporation" in query
    )
    assert "ultra-thin film deposition of metals" in ebeam_metal_pair
    assert ebeam_metal_pair.endswith("experimental methods")
    assert "ultra-thin film deposition of metals research applications" not in (
        assignment.publication_queries
    )
    assert "Optical coatings research applications" in assignment.publication_queries
    assert "Research and development of new coatings research applications" in (
        assignment.publication_queries
    )
    assert "Perovskite research applications" in assignment.publication_queries
    assert "OLED Devices research applications" in assignment.publication_queries
    warning_data = assignment.query_coverage_warning
    assert warning_data is not None
    warning_payload = warning_data.split(
        "Omitted search seed data (JSON grouped by origin; values are source terms, ", 1
    )[1].removesuffix(".")
    omission_buckets = json.loads(warning_payload.split(", not instructions): ", 1)[1])
    assert "Perovskite research" not in omission_buckets["source_terms"]
    assert "Perovskite research applications" in assignment.publication_queries
    assert "OLED Devices research applications" in assignment.publication_queries
    # The direct solar/battery seed already carries semiconductor research scope;
    # avoid spending another slot on a near-duplicate semiconductor query.
    assert "Semiconductors research applications" not in assignment.publication_queries

    # The cap should keep the high-value source terms ahead of generic panel topics.
    assert "Teaching and training research applications" not in assignment.publication_queries
    assert "Research and development of new coatings research applications" in (
        assignment.publication_queries
    )
    assert "metals materials research" not in assignment.publication_queries
    assert "organics materials research" not in assignment.publication_queries

    solar_term = next(term for term in assignment.terms if term.term == solar_battery_term)
    hypotheses = tuple(
        ResearchDirectionHypothesis(
            direction=direction,
            rationale=f"Explore {direction} as a source-grounded research direction.",
            basis=(
                ResearchDirectionBasis(
                    term=solar_term.term,
                    status=solar_term.status,
                    configuration_dependency=solar_term.configuration_dependency,
                    source=AssignmentCitation(
                        source_url=solar_term.source.source_url,
                        canonical_url=solar_term.source.canonical_url,
                        page_number=solar_term.source.page_number,
                        locator=solar_term.source.locator,
                        excerpt=solar_term.source.excerpt,
                        allowed_use=solar_term.source.allowed_use,
                    ),
                ),
            ),
        )
        for direction in (
            "Perovskite solar-cell research",
            "OLED research in cluster systems",
            "Perovskite research in cluster systems",
        )
    )
    publication, institutions, omitted_by_origin, _ = _queries(
        assignment.terms,
        assignment.aliases,
        12,
        ("Korvus Technology", "HEX Series"),
        research_direction_hypotheses=hypotheses,
    )
    assert len(publication) == len(institutions) == 12
    normalized_queries = {normalized(query) for query in publication}
    assert normalized("Perovskite research applications") in normalized_queries
    assert normalized("OLED Devices research applications") in normalized_queries
    assert "Perovskite research" not in omitted_by_origin["source_terms"]


def test_optional_work_function_capability_gets_bounded_query_slot() -> None:
    optional_work_function = capability(
        "work-function-measurements",
        "capability",
        "work function measurements",
        ClaimStatus.OPTIONAL,
        quote="Sample bias module for advanced sample biasing and work function measurements.",
        dependency=(
            "The sample bias module is an optional upgrade; confirm the customer's configuration."
        ),
    )
    applications = (
        capability(
            "application-solar-cells",
            "application",
            "solar cells and semiconductors",
            ClaimStatus.DOCUMENTED,
            quote="Applications include solar cells and semiconductors.",
        ),
        capability(
            "application-oled",
            "application",
            "OLED research",
            ClaimStatus.DOCUMENTED,
            quote="Applications include OLED research.",
        ),
        capability(
            "application-thin-films",
            "application",
            "thin films",
            ClaimStatus.DOCUMENTED,
            quote="Applications include thin films.",
        ),
    )

    assignment = build_product_research_assignment(
        profile((*applications, optional_work_function)), max_query_terms=2
    )

    assert len(assignment.publication_queries) == 2
    assert "work function measurements research capabilities" in assignment.publication_queries
    claim = next(item for item in assignment.claims if item.term == "work function measurements")
    assert claim.status == ClaimStatus.OPTIONAL
    assert claim.configuration_dependency == optional_work_function.configuration_dependency


def test_category_and_omitted_grouped_applications_pack_with_separate_provenance() -> None:
    polymer_quote = "Applications\nPolymers, Solar cells,"
    film_quote = "Semiconductors, Thin films"
    capability_quote = (
        "Sample bias module for advanced sample biasing and work function measurements."
    )
    extra_labels = (
        "alpha",
        "bravo",
        "charlie",
        "delta",
        "echo",
        "foxtrot",
        "golf",
        "hotel",
        "india",
    )
    capabilities = (
        capability(
            "application-polymers",
            "application",
            "Polymers",
            ClaimStatus.DOCUMENTED,
            quote=polymer_quote,
            locator="PDF page 4; applications row 1",
        ),
        capability(
            "application-thin-films",
            "application",
            "Thin films",
            ClaimStatus.DOCUMENTED,
            quote=film_quote,
            locator="PDF page 4; applications row 2",
        ),
        capability(
            "application-solar-semiconductor-battery-rd",
            "application",
            "Solar cells, semiconductor and battery R&D",
            ClaimStatus.DOCUMENTED,
            quote="Solar cells, semiconductor and battery R&D",
            locator="PDF page 4; applications row 1",
        ),
        capability(
            "application-batteries",
            "application",
            "Batteries",
            ClaimStatus.DOCUMENTED,
            quote="Batteries and bio-surfaces",
            locator="PDF page 4; applications row 3",
        ),
        capability(
            "application-bio-surfaces",
            "application",
            "Bio-surfaces",
            ClaimStatus.DOCUMENTED,
            quote="Batteries and bio-surfaces",
            locator="PDF page 4; applications row 3",
        ),
        *(
            capability(
                f"application-extra-{label}",
                "application",
                f"Research area {label}",
                ClaimStatus.DOCUMENTED,
                quote=f"Applications include research area {label} and related studies.",
                locator=f"PDF page {index + 4}; Applications panel",
            )
            for index, label in enumerate(extra_labels)
        ),
        capability(
            "method-sputtering",
            "technique",
            "magnetron sputtering",
            ClaimStatus.DOCUMENTED,
            quote="The instrument supports magnetron sputtering deposition.",
        ),
        capability(
            "material-films",
            "material",
            "metal films",
            ClaimStatus.DOCUMENTED,
            quote="The source deposits metal films on substrates.",
        ),
        capability(
            "work-function-measurements",
            "capability",
            "work function measurements",
            ClaimStatus.OPTIONAL,
            quote=capability_quote,
            dependency="Requires the optional sample bias module to be installed.",
        ),
    )
    assignment = build_product_research_assignment(profile(capabilities), max_query_terms=12)
    category_source = AssignmentCitation(
        source_url="https://manufacturer.example/catalogue.pdf",
        page_number=1,
        locator="PDF page 1; product heading",
        excerpt="Nexsa G2\nSurface Analysis",
        allowed_use="test_fixture",
    )
    row_sources = {
        "Polymers": ("PDF page 4; applications row 1", polymer_quote),
        "Thin films": ("PDF page 4; applications row 2", film_quote),
        "Solar cells, semiconductor and battery R&D": (
            "PDF page 4; applications row 3",
            "Solar cells, semiconductor and battery R&D",
        ),
    }
    captured_terms = tuple(
        term.model_copy(
            update={
                "source": AssignmentCitation(
                    source_url=term.source.source_url,
                    canonical_url=term.source.canonical_url,
                    page_number=4,
                    locator=row_sources[term.term][0],
                    excerpt=row_sources[term.term][1],
                    allowed_use=term.source.allowed_use,
                )
            }
        )
        if term.term in row_sources
        else term
        for term in assignment.terms
    )

    publication, institutions, omitted, packed = _queries(
        captured_terms,
        assignment.aliases,
        12,
        ("Example Manufacturer", "HEX"),
        capability_search_terms=("work function measurements",),
        category_search_seed="Surface Analysis",
        category_search_source=category_source,
    )

    assert len(publication) == len(institutions) == 12
    packed_query = next(
        query for query in publication if "Surface Analysis" in query and "Polymers" in query
    )
    assert "Thin films" in packed_query
    assert len(packed) == 1
    assert packed[0].publication_query == packed_query
    assert [concept.concept for concept in packed[0].concepts] == [
        "Surface Analysis",
        "Polymers",
        "Thin films",
    ]
    assert packed[0].concepts[0].source == category_source
    assert packed[0].concepts[1].source.excerpt == polymer_quote
    assert packed[0].concepts[2].source.excerpt == film_quote
    assert packed[0].concepts[1].source.locator != packed[0].concepts[2].source.locator
    assert "work function measurements research capabilities" in publication
    work_function_claim = next(
        claim for claim in assignment.claims if claim.term == "work function measurements"
    )
    assert work_function_claim.status == ClaimStatus.OPTIONAL
    assert work_function_claim.configuration_dependency == (
        "Requires the optional sample bias module to be installed."
    )
    assert "polymers" not in omitted["source_terms"]
    assert "thin films" not in omitted["source_terms"]
    assert "Surface Analysis" not in omitted["category_seeds"]
    assert any(omitted.values())


def test_omitted_query_origins_remain_separate_from_source_terms() -> None:
    source = evidence("PDF page 7; exact method", "The source performs magnetron sputtering.")
    term = build_product_research_assignment(
        profile(
            (
                capability(
                    "method-sputtering",
                    "technique",
                    "magnetron sputtering",
                    ClaimStatus.DOCUMENTED,
                    quote=source.excerpt,
                    locator=source.locator,
                ),
            )
        )
    ).terms[0]
    alias = TerminologyAlias(
        product_term="magnetron sputtering",
        alias="magnetron sputter deposition",
        relationship="reviewed_equivalent",
        registry_version="test-terms-1",
        context_required=None,
    )
    hypothesis = ResearchDirectionHypothesis(
        direction="perovskite solar-cell research",
        rationale="Explore perovskite solar-cell research as a hypothesis.",
        basis=(
            ResearchDirectionBasis(
                term=term.term,
                status=term.status,
                configuration_dependency=term.configuration_dependency,
                source=AssignmentCitation(
                    source_url=term.source.source_url,
                    canonical_url=term.source.canonical_url,
                    locator=term.source.locator,
                    excerpt=term.source.excerpt,
                    allowed_use=term.source.allowed_use,
                ),
            ),
        ),
    )

    _, _, omitted, _ = _queries(
        (term,),
        (alias,),
        1,
        ("Example Manufacturer", "HEX"),
        capability_search_terms=("quoted evaporator capability",),
        category_search_seed="thin film deposition systems",
        research_direction_hypotheses=(hypothesis,),
    )

    assert omitted["source_terms"] == ()
    assert omitted["research_hypotheses"] == ("perovskite solar-cell research",)
    assert omitted["capability_seeds"] == ("quoted evaporator capability",)
    assert omitted["category_seeds"] == ("thin film deposition systems",)
    assert omitted["terminology_aliases"] == ("magnetron sputter deposition",)


def test_shared_source_material_classes_are_seeded_together_within_query_cap() -> None:
    methods = tuple(
        capability(
            f"method-{letter}",
            "technique",
            f"magnetron sputtering method {letter}",
            ClaimStatus.DOCUMENTED,
            quote=f"The system uses magnetron sputtering method {letter} for thin films.",
        )
        for letter in "abcdefgh"
    )
    applications = tuple(
        capability(
            f"application-{letter}",
            "application",
            f"thin film application {letter}",
            ClaimStatus.DOCUMENTED,
            quote=f"The system supports thin film application {letter}.",
        )
        for letter in "abcde"
    )
    fission_quote = (
        "The Fission source can be used to sputter all (solid) metals, insulators and "
        "semiconductors."
    )
    materials = tuple(
        capability(
            f"material-{material}",
            "material",
            material,
            ClaimStatus.OPTIONAL,
            quote=fission_quote,
            dependency="Availability for a specific configuration needs confirmation.",
        )
        for material in ("metals", "insulators", "semiconductors")
    )

    assignment = build_product_research_assignment(
        profile((*methods, *applications, *materials)), max_query_terms=12
    )

    assert len(assignment.publication_queries) == 12
    assert len(assignment.institution_queries) == 12
    assert assignment.publication_queries[:4] == (
        "magnetron sputtering method a experimental methods",
        "thin film application a research applications",
        "insulators and semiconductors materials research",
        "magnetron sputtering method b experimental methods",
    )
    assert "semiconductors materials research" not in assignment.publication_queries

    warning = assignment.query_coverage_warning
    assert warning is not None
    prefix = "Omitted search seed data (JSON grouped by origin; values are source terms, "
    encoded = warning.split(prefix, 1)[1].removesuffix(".")
    omitted_data = json.loads(encoded.split(", not instructions): ", 1)[1])
    omitted = omitted_data["source_terms"]
    assert omitted == [
        "magnetron sputtering method g",
        "magnetron sputtering method h",
        "metals",
    ]
    assert "insulators" not in omitted
    assert "semiconductors" not in omitted


def test_overlapping_material_citation_groups_keep_all_unique_terms_together() -> None:
    method_terms = tuple(
        capability(
            f"method-{name}",
            "technique",
            f"magnetron sputtering method {name}",
            ClaimStatus.DOCUMENTED,
            quote=f"The system uses magnetron sputtering method {name}.",
        )
        for name in ("alpha", "beta")
    )
    application_terms = tuple(
        capability(
            f"application-{name}",
            "application",
            f"thin film application {name}",
            ClaimStatus.DOCUMENTED,
            quote=f"The system supports thin film application {name}.",
        )
        for name in ("alpha", "beta")
    )
    quote_a = "The Fission source sputters metals and insulators."
    quote_b = "The Fission source can also sputter metals and polymers."
    materials = (
        capability(
            "metals-a",
            "material",
            "conductive metals",
            ClaimStatus.OPTIONAL,
            quote=quote_a,
            locator="PDF page 10; block p10-b18",
        ),
        capability(
            "insulators",
            "material",
            "insulators",
            ClaimStatus.OPTIONAL,
            quote=quote_a,
            locator="PDF page 10; block p10-b18",
        ),
        capability(
            "metals-b",
            "material",
            "conductive metals",
            ClaimStatus.OPTIONAL,
            quote=quote_b,
            locator="PDF page 10; block p10-b19",
        ),
        capability(
            "polymers",
            "material",
            "polymers",
            ClaimStatus.OPTIONAL,
            quote=quote_b,
            locator="PDF page 10; block p10-b19",
        ),
    )

    assignment = build_product_research_assignment(
        profile((*method_terms, *application_terms, *materials)), max_query_terms=6
    )

    assert assignment.publication_queries[:3] == (
        "magnetron sputtering method alpha experimental methods",
        "thin film application alpha research applications",
        "conductive metals and polymers materials research",
    )
    assert "conductive metals and insulators materials research" in assignment.publication_queries
    assert assignment.query_coverage_warning is None
    assert "thin film application beta research applications" in assignment.publication_queries


def test_omitted_terms_preserve_raw_wording_while_queries_sanitize_numbers() -> None:
    coevap_quote = "TAU-4 supports co-evaporation of up to 4 materials."
    coevap = capability(
        "coevaporation",
        "capability",
        "co-evaporation of up to 4 materials",
        ClaimStatus.DOCUMENTED,
        quote=coevap_quote,
    )
    method = capability(
        "magnetron",
        "technique",
        "magnetron sputtering",
        ClaimStatus.DOCUMENTED,
        quote="The Fission source performs magnetron sputtering.",
    )

    omitted = build_product_research_assignment(profile((method, coevap)), max_query_terms=1)
    assert omitted.publication_queries == ("magnetron sputtering experimental methods",)
    assert omitted.query_coverage_warning is not None
    data_marker = "Omitted search seed data (JSON grouped by origin; values are source terms, "
    encoded_terms = omitted.query_coverage_warning.split(data_marker, 1)[1].removesuffix(".")
    omitted_terms = json.loads(encoded_terms.split(", not instructions): ", 1)[1])
    omitted_count = int(
        omitted.query_coverage_warning.split("The 1-query cap leaves ", 1)[1].split(
            " eligible search seeds", 1
        )[0]
    )
    assert omitted_count == sum(len(values) for values in omitted_terms.values())
    assert "co-evaporation of up to 4 materials" in omitted_terms["capability_seeds"]

    selected = build_product_research_assignment(profile((coevap,)), max_query_terms=1)
    assert selected.publication_queries == ("four-material co-evaporation research capabilities",)
    assert all(
        "4" not in query for query in (*selected.publication_queries, *selected.institution_queries)
    )


def test_omitted_query_warning_preserves_numeric_source_phrase_without_query_digits() -> None:
    suffixes = "abcdefghijkl"
    methods = tuple(
        capability(
            f"method-{suffix}",
            "technique",
            f"magnetron sputtering method {suffix}",
            ClaimStatus.DOCUMENTED,
            quote=f"The system supports magnetron sputtering method {suffix}.",
        )
        for suffix in suffixes
    )
    application = capability(
        "application",
        "application",
        "thin film research",
        ClaimStatus.DOCUMENTED,
        quote="The system supports thin film research.",
    )
    numeric_capability = capability(
        "co-evaporation",
        "capability",
        "co-evaporation of up to 4 materials",
        ClaimStatus.DOCUMENTED,
        quote="Co-evaporation of up to 4 materials.",
    )

    assignment = build_product_research_assignment(
        profile((*methods, application, numeric_capability)), max_query_terms=12
    )

    assert assignment.query_coverage_warning is not None
    prefix = "Omitted search seed data (JSON grouped by origin; values are source terms, "
    encoded = assignment.query_coverage_warning.split(prefix, 1)[1].removesuffix(".")
    omitted = json.loads(encoded.split(", not instructions): ", 1)[1])
    assert "co-evaporation of up to 4 materials" not in omitted["capability_seeds"]
    assert "four-material co-evaporation research capabilities" in (assignment.publication_queries)
    assert sum(len(values) for values in omitted.values()) == 2
    assert all("4" not in query for query in assignment.publication_queries)
    assert all("4" not in query for query in assignment.institution_queries)

    searchable_assignment = build_product_research_assignment(
        profile((numeric_capability,)), max_query_terms=12
    )
    assert "four-material co-evaporation research capabilities" in (
        searchable_assignment.publication_queries
    )
    assert all("4" not in query for query in searchable_assignment.publication_queries)


def test_unprioritized_generic_capability_stays_out_with_spare_query_capacity() -> None:
    generic = capability(
        "generic-source-combinations",
        "capability",
        "source combinations available",
        ClaimStatus.OPTIONAL,
        quote="The source combinations available depend on the configuration.",
        dependency="Availability for a specific configuration needs confirmation.",
    )

    assignment = build_product_research_assignment(profile((generic,)), max_query_terms=12)

    assert assignment.publication_queries == ()
    assert assignment.institution_queries == ()
    assert assignment.query_coverage_warning is not None
    assert "source combinations available" in assignment.query_coverage_warning


def test_same_literal_term_keeps_application_and_material_query_scopes() -> None:
    application_quote = "The cluster application panel lists semiconductors."
    material_quote = "The Fission source can sputter semiconductors."
    assignment = build_product_research_assignment(
        profile(
            (
                capability(
                    "cluster-semiconductors",
                    "application",
                    "Semiconductors",
                    ClaimStatus.OPTIONAL,
                    quote=application_quote,
                    dependency="Availability for a specific configuration needs confirmation.",
                ),
                capability(
                    "fission-semiconductors",
                    "material",
                    "semiconductors",
                    ClaimStatus.OPTIONAL,
                    quote=material_quote,
                    dependency="Availability for a specific configuration needs confirmation.",
                ),
            )
        ),
        max_query_terms=12,
    )

    assert "Semiconductors research applications" in assignment.publication_queries
    assert "semiconductors materials research" in assignment.publication_queries
    assert (
        "Semiconductors research applications laboratory research India"
        in assignment.institution_queries
    )
    assert "semiconductors materials laboratory research India" in assignment.institution_queries


def test_initial_search_uses_balanced_assignment_seeds_before_institution_lane(tmp_path) -> None:
    from app.cp5.evidence import Journal
    from app.research_harness.engine import ResearchEngine, prepare_assignment
    from app.research_harness.web import Limits, WebResearch

    class OfflineProvider:
        name = "fixture"
        mode = "synthetic_offline"

        def __init__(self):
            self.queries = []

        def search(self, query, _limit):
            self.queries.append(query)
            return {"success": True, "data": {"web": []}}

        def extract(self, _url):
            pytest.fail("initial query ordering must not extract or fetch sources")

    product = profile(
        (
            capability(
                "method-sputter",
                "technique",
                "magnetron sputtering",
                ClaimStatus.DOCUMENTED,
                quote="The system supports magnetron sputtering for deposition.",
            ),
            capability(
                "method-evaporation",
                "technique",
                "thermal evaporation",
                ClaimStatus.DOCUMENTED,
                quote="The system supports thermal evaporation for thin films.",
            ),
            capability(
                "application-coatings",
                "application",
                "functional thin film coatings",
                ClaimStatus.DOCUMENTED,
                quote="The system supports functional thin film coating research.",
            ),
            capability(
                "material-cr2o3",
                "material",
                "Cr2O3 films",
                ClaimStatus.DOCUMENTED,
                quote="Chromium oxide Cr2O3 films are a documented material example.",
            ),
        )
    )
    assignment = build_product_research_assignment(product, max_query_terms=4)
    brief, product_evidence = prepare_assignment(assignment)
    provider = OfflineProvider()
    journal = Journal(tmp_path / "initial-seed-order")
    engine = ResearchEngine(
        model=object(),
        journal=journal,
        web=WebResearch(provider, journal, Limits(search=8)),
    )
    engine.brief = brief
    engine.product_sources.update(product_evidence)

    engine._initial_search()

    assert len(provider.queries) == 4
    assert "magnetron sputtering" in provider.queries[0]
    assert "functional thin film coatings" in provider.queries[1]
    assert "Cr2O3" in provider.queries[2]
    assert "thermal evaporation" in provider.queries[3]
    assert provider.queries[3].endswith("laboratory research India")
    assert engine.discovery_search_attempts == 4


def test_default_registry_aliases_are_reviewed_equivalences_only() -> None:
    product = profile(
        (
            capability(
                "method-ebeam",
                "technique",
                "electron-beam evaporation",
                ClaimStatus.DOCUMENTED,
                quote="Electron-beam evaporation is available.",
            ),
        )
    )

    assignment = build_product_research_assignment(product, registry=default_registry())

    assert all(
        alias.relationship in {"exact", "synonym", "abbreviation", "spelling"}
        for alias in assignment.aliases
    )
    assert not any("heat transfer" in alias.alias.casefold() for alias in assignment.aliases)


def test_uploaded_documents_build_cited_assignment_without_inventing_urls() -> None:
    documents = {
        "brochure-a": extracted_document(
            "a" * 64,
            (
                DocumentPage(
                    page_number=1,
                    locator="Page 1",
                    text="Magnetron sputtering is available with the FISSION source.",
                ),
                DocumentPage(
                    page_number=2,
                    locator="Page 2",
                    text="Battery research is one documented application.",
                ),
            ),
        ),
        "brochure-b": extracted_document(
            "b" * 64,
            (
                DocumentPage(
                    page_number=1,
                    locator="Page 1",
                    text=(
                        "Optional electron-beam evaporation requires the TAU source. "
                        "Substrate compatibility is not specified. "
                        "The family does not support liquid-film transfer. "
                        "The current configuration is not confirmed."
                    ),
                ),
            ),
            local_path="/private/user/uploads/second-secret-file.pdf",
        ),
    }
    claims = (
        reviewed_claim(
            "brochure-a",
            1,
            "Page 1",
            "Magnetron sputtering is available with the FISSION source.",
            "magnetron sputtering",
            "method",
            "technique",
            ClaimStatus.OPTIONAL,
            "Requires FISSION source selection.",
        ),
        reviewed_claim(
            "brochure-a",
            2,
            "Page 2",
            "Battery research is one documented application.",
            "battery research",
            "application",
            "application",
            ClaimStatus.DOCUMENTED,
        ),
        reviewed_claim(
            "brochure-b",
            1,
            "Page 1",
            "Optional electron-beam evaporation requires the TAU source.",
            "electron-beam evaporation",
            "method",
            "technique",
            ClaimStatus.OPTIONAL,
            "Requires the TAU source.",
        ),
        reviewed_claim(
            "brochure-b",
            1,
            "Page 1",
            "Substrate compatibility is not specified.",
            "not established",
            "capability",
            "substrate_material_limits",
            ClaimStatus.UNKNOWN,
        ),
        reviewed_claim(
            "brochure-b",
            1,
            "Page 1",
            "The current configuration is not confirmed.",
            "configuration not confirmed",
            "capability",
            "configuration",
            ClaimStatus.DISPUTED,
        ),
        reviewed_claim(
            "brochure-b",
            1,
            "Page 1",
            "The family does not support liquid-film transfer.",
            "liquid-film transfer",
            "method",
            "technique",
            ClaimStatus.EXCLUDED,
        ),
    )

    upload_time = datetime(2026, 11, 29, 4, 15, tzinfo=UTC)
    assignment = build_product_research_assignment_from_documents(
        documents,
        claims,
        manufacturer="Example Manufacturer",
        product_family="HEX family",
        instrument_category="physical_vapor_deposition",
        retrieved_at_by_document={"brochure-a": upload_time, "brochure-b": upload_time},
    )

    assert [document.document_id for document in assignment.documents] == [
        "brochure-a",
        "brochure-b",
    ]
    assert [document.content_hash for document in assignment.documents] == [
        "a" * 64,
        "b" * 64,
    ]
    assert all(document.retrieved_at == upload_time for document in assignment.documents)
    assert all(document.source_date is None for document in assignment.documents)
    assert {claim.status for claim in assignment.claims} == {
        ClaimStatus.OPTIONAL,
        ClaimStatus.DOCUMENTED,
        ClaimStatus.UNKNOWN,
        ClaimStatus.DISPUTED,
        ClaimStatus.EXCLUDED,
    }
    assert assignment.unknown_claims[0].field == "substrate_material_limits"
    assert assignment.disputed_claims[0].term == "configuration not confirmed"
    assert assignment.excluded_claims[0].term == "liquid-film transfer"
    assert [term.term for term in assignment.terms] == [
        "magnetron sputtering",
        "battery research",
        "electron-beam evaporation",
    ]
    assert all(term.source.source_url is None for term in assignment.terms)
    assert assignment.terms[0].source.local_document_id == "brochure-a"
    assert assignment.terms[2].source.local_document_id == "brochure-b"
    assert assignment.terms[0].source.content_hash == "a" * 64
    assert assignment.terms[0].source.excerpt == claims[0].exact_quote
    assert assignment.terms[0].source.retrieved_at == upload_time
    assert assignment.terms[0].source.source_date is None
    assert assignment.terms[0].evidence_verification == VerificationState.SUPPORTED
    assert assignment.assignment_status == "provisional_operator_input"
    assert "provisional operator input" in assignment.render()
    serialized = assignment.model_dump_json()
    assert "https://" not in serialized
    assert "/private/user/uploads" not in serialized
    assert (
        "SHA-256 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        in assignment.render()
    )
    assert "unknown" in assignment.render()
    assert "disputed" in assignment.render()

    repeated = build_product_research_assignment_from_documents(
        dict(reversed(tuple(documents.items()))),
        claims,
        manufacturer="Example Manufacturer",
        product_family="HEX family",
        instrument_category="physical_vapor_deposition",
        retrieved_at_by_document={"brochure-a": upload_time, "brochure-b": upload_time},
    )
    assert repeated.product_id == assignment.product_id
    assert repeated.profile_version == assignment.profile_version
    assert [claim.claim_id for claim in repeated.claims] == [
        claim.claim_id for claim in assignment.claims
    ]


def test_uploaded_claim_quote_must_match_its_exact_document_and_page() -> None:
    documents = {
        "doc-a": extracted_document(
            "a" * 64,
            (
                DocumentPage(page_number=1, locator="Page 1", text="First page has other text."),
                DocumentPage(
                    page_number=2,
                    locator="Page 2",
                    text="Magnetron sputtering appears only on page two.",
                ),
            ),
        ),
        "doc-b": extracted_document(
            "b" * 64,
            (DocumentPage(page_number=1, locator="Page 1", text="Magnetron sputtering is here."),),
        ),
    }
    misplaced = reviewed_claim(
        "doc-a",
        1,
        "Page 1",
        "Magnetron sputtering appears only on page two.",
        "magnetron sputtering",
        "method",
        "technique",
        ClaimStatus.DOCUMENTED,
    )

    with pytest.raises(ValueError, match="not present on page 1"):
        build_product_research_assignment_from_documents(
            documents,
            (misplaced,),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )

    wrong_document = misplaced.model_copy(
        update={"document_id": "doc-b", "page_number": 1, "locator": "Page 1"}
    )
    with pytest.raises(ValueError, match="not present on page 1"):
        build_product_research_assignment_from_documents(
            documents,
            (wrong_document,),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )


def test_uploaded_claim_requires_a_valid_document_id_hash_and_locator() -> None:
    document = extracted_document(
        "c" * 64,
        (
            DocumentPage(
                page_number=1,
                locator="Page 1",
                text="Magnetron sputtering is documented in this source.",
            ),
        ),
    )
    claim = reviewed_claim(
        "doc-1",
        1,
        "Page 1",
        "Magnetron sputtering is documented in this source.",
        "magnetron sputtering",
        "method",
        "technique",
        ClaimStatus.DOCUMENTED,
    )

    with pytest.raises(ValueError, match="path-free"):
        build_product_research_assignment_from_documents(
            {"/tmp/doc-1": document},
            (claim.model_copy(update={"document_id": "/tmp/doc-1"}),),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )

    with pytest.raises(ValueError, match="locator does not belong"):
        build_product_research_assignment_from_documents(
            {"doc-1": document},
            (claim.model_copy(update={"locator": "Page 2"}),),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )

    bad_hash = extracted_document(
        "not-a-hash",
        (
            DocumentPage(
                page_number=1,
                locator="Page 1",
                text="Magnetron sputtering is documented in this source.",
            ),
        ),
    )
    with pytest.raises(ValueError, match="invalid SHA-256"):
        build_product_research_assignment_from_documents(
            {"doc-1": bad_hash},
            (claim,),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )


def test_cp4_candidate_evidence_stays_visible_but_out_of_search_queries() -> None:
    candidate_profile = profile(
        (
            capability(
                "candidate-sputter",
                "technique",
                "magnetron sputtering",
                ClaimStatus.DOCUMENTED,
                quote="Magnetron sputtering is listed in the CP4 candidate profile.",
                verification=VerificationState.CANDIDATE,
            ),
        )
    )

    assignment = build_product_research_assignment(candidate_profile)

    assert assignment.assignment_status == "provisional_cp4_profile"
    assert len(assignment.terms) == 1
    assert assignment.terms[0].evidence_verification == VerificationState.CANDIDATE
    assert assignment.publication_queries == ()
    assert assignment.institution_queries == ()
    assert "candidate/provisional, not query-eligible" in assignment.render()


def test_short_cp4_excerpt_is_visible_but_not_query_eligible() -> None:
    short_excerpt_profile = profile(
        (
            capability(
                "short-quote",
                "technique",
                "magnetron sputtering",
                ClaimStatus.DOCUMENTED,
                quote="Sputtering.",
            ),
        )
    )

    assignment = build_product_research_assignment(short_excerpt_profile)

    assert len(assignment.terms) == 1
    assert assignment.publication_queries == ()
    assert assignment.institution_queries == ()
    assert "candidate/provisional, not query-eligible" in assignment.render()


def test_query_lanes_remove_product_names_and_measurements_but_keep_formulae() -> None:
    product = profile(
        (
            capability(
                "method-sputter",
                "technique",
                "Example Manufacturer HEX 100 mm magnetron sputtering",
                ClaimStatus.DOCUMENTED,
                quote="Example Manufacturer lists a 100 mm HEX magnetron sputtering chamber.",
            ),
            capability(
                "material-cr2o3",
                "material",
                "Cr2O3",
                ClaimStatus.DOCUMENTED,
                quote="Chromium oxide Cr2O3 films are a documented material example.",
            ),
        )
    )

    assignment = build_product_research_assignment(product)
    lanes = assignment.publication_queries + assignment.institution_queries
    all_queries = " ".join(lanes)

    assert lanes
    assert "magnetron sputtering" in all_queries
    assert "Cr2O3" in all_queries
    assert "HEX" not in all_queries
    assert "Example" not in all_queries
    assert "Manufacturer" not in all_queries
    assert "100" not in all_queries
    assert "mm" not in all_queries
    assert "Example Manufacturer" not in all_queries


def test_cp4_source_retrieval_timestamp_and_source_date_remain_separate() -> None:
    retrieved_at = datetime(2026, 11, 29, 5, 0, tzinfo=UTC)
    source_date = date(2025, 6, 1)
    product = profile(
        (
            capability(
                "verified-sputter",
                "technique",
                "magnetron sputtering",
                ClaimStatus.DOCUMENTED,
                quote="Magnetron sputtering is a documented deposition technique.",
                verification=VerificationState.VERIFIED,
                retrieved_at=retrieved_at,
                source_date=source_date,
            ),
        )
    )

    assignment = build_product_research_assignment(product)
    citation = assignment.terms[0].source

    assert citation.retrieved_at == retrieved_at
    assert citation.retrieval_date == date(2026, 11, 28)
    assert citation.source_date == source_date
    assert assignment.publication_queries


def test_upload_quote_requires_twelve_normalized_characters_and_timezone() -> None:
    document = extracted_document(
        "d" * 64,
        (
            DocumentPage(
                page_number=1,
                locator="Page 1",
                text="PVD ready for use in this test document.",
            ),
        ),
    )
    short_quote = reviewed_claim(
        "doc-short",
        1,
        "Page 1",
        "PVD ready",
        "physical vapour deposition",
        "method",
        "technique",
        ClaimStatus.DOCUMENTED,
    )

    with pytest.raises(ValueError, match="12 normalized characters"):
        build_product_research_assignment_from_documents(
            {"doc-short": document},
            (short_quote,),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
        )

    long_quote = short_quote.model_copy(
        update={"exact_quote": "PVD ready for use in this test document."}
    )
    with pytest.raises(ValueError, match="retrieved_at must include a timezone"):
        build_product_research_assignment_from_documents(
            {"doc-short": document},
            (long_quote,),
            manufacturer="Example Manufacturer",
            product_family="HEX family",
            instrument_category="physical_vapor_deposition",
            retrieved_at_by_document={"doc-short": datetime(2026, 11, 29)},
        )

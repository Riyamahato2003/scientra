# Publisher excerpts are kept as line-oriented source fixtures for parser tests.
# Preserve the original long lines rather than reflowing the captured text.
# ruff: noqa: E501
import json
from types import SimpleNamespace

import pytest

from app.appserver_chat import AppServerProtocolError
from app.cp5.evidence import Journal
from app.knowledge_graph.publication_evidence import (
    doi_url_identifies_work,
    publication_header_binds_byline,
)
from app.research_harness.engine import (
    Citation,
    Lead,
    LeadClaim,
    ProductCapability,
    PublicationReference,
    ResearchBrief,
    ResearchEngine,
    ResearchRound,
)
from app.research_harness.provisional_publications import (
    _publication_year,
    extract_numbered_byline_observations,
)
from app.research_harness.web import Limits, WebResearch

SOURCE_2021_URL = "https://link.springer.com/content/pdf/10.1007/s00339-021-04501-0.pdf"
SOURCE_2022_URL = "https://link.springer.com/content/pdf/10.1007/s10854-022-08910-6.pdf"
DOI_2021 = "10.1007/s00339-021-04501-0"

SOURCE_2021 = (
    """[PDF page 1]
Applied Physics A (2021) 127:390
https://doi.org/10.1007/s00339-021-04501-0
Structural, spectroscopic and electrical properties of dc magnetron
sputtered NiO thin films and an insight into different defect states
Parashurama Salunkhe1 · Muhammed Ali A.V1 · Dhananjaya Kekuda1
Received: 31 December 2020 / Accepted: 8 April 2021 / Published online: 29 April 2021
Abstract
In this article, we report a detailed study on the influence of sputter power on physical properties
of the NiO films grown by
DC magnetron sputtering. Structural studies carried out by Grazing Incidence X-ray diffraction.
"""
    + (
        "The abstract describes measured optical, structural, and electrical "
        "properties of the films. " * 30
    )
    + """\
* Dhananjaya Kekuda
dhaya.kekuda@manipal.edu
1
Department of Physics, Manipal Institute of Technology,
Manipal Academy of Higher Education, Manipal 576104,
India
"""
)

MDPI_2021_URL = "https://www.mdpi.com/1996-1944/14/12/3191"
MDPI_2021 = """[HTML document]
Journals
Materials
Volume 14
Issue 12
https://doi.org/10.3390/ma14123191
References
Article
9 June 2021
14 Pages

[Surface Stoichiometry and Depth Profile of Ti x -Cu y N z Thin Films Deposited by Magnetron Sputtering]
Arun Kumar Mukhopadhyay 1,2,
Avishek Roy 1,3,
Gourab Bhattacharjee 4,
Sadhan Chandra Das 5,
Abhijit Majumdar 1,6,
Harm Wulff 6 and
Rainer Hippler 6,7,*
1
Department of Physics, Indian Institute of Engineering Science and Technology, Shibpur, Howrah 711103, India
2
Department of Physics, Dinabandhu Andrews College, 54 Raja S.C. Mallick Road, Kolkata 700008, India
3
Department of Electronics, Vidyasagar College, 39 Sankar Ghosh Lane, Kolkata 700006, India
4
Surface Physics and Material Science Division, Saha Institute of Nuclear Physics, HBNI, 1/AF Bidhannagar, Kolkata 700064, India
Show more
Materials2021, 14(12), 3191;https://doi.org/10.3390/ma14123191
[#html-abstract-title]
We report the surface stoichiometry of Ti-Cu-N thin films. Films are deposited by high power impulse (HiPIMS) and DC magnetron sputtering (DCMS).
[1. Introduction]
"""

MDPI_2024_URL = "https://www.mdpi.com/1996-1944/17/21/5153"
MDPI_2024 = """[HTML document]
Journals
Materials
Volume 17
Issue 21
https://doi.org/10.3390/ma17215153
References
Article
23 October 2024
22 Pages

[Effect of Deposition Temperature on Zn Interstitials and Oxygen Vacancies in RF-Sputtered ZnO Thin Films and Thin Film-Transistors]
Sasikala Muthusamy,
Sudhakar Bharatan *,
Sinthamani Sivaprakasam and
Ranjithkumar Mohanam
Department of Electrical and Electronics Engineering, Sri Venkateswara College of Engineering, Sriperumbudur 602117, India
*
Author to whom correspondence should be addressed.
Materials2024, 17(21), 5153;https://doi.org/10.3390/ma17215153
[#html-abstract-title]
ZnO thin films were deposited using RF sputtering by varying the argon:oxygen gas flow rates and substrate temperatures.
[1. Introduction]
"""

MDPI_DUAL_AFFILIATION_URL = "https://www.mdpi.com/1996-1944/15/12/3210"
MDPI_DUAL_AFFILIATION = """[HTML document]
Article
20 June 2022
10 Pages

[Magnetron Sputtering in Thin Film Research]
Anika India Germany Researcher 1,2,
Bernd Germany Researcher 2
1 Department of Materials Science, Indian Institute of Technology Delhi, New Delhi, India
2 Max Planck Institute for Plasma Physics, Garching, Germany
Materials2022, 15(12), 3210;https://doi.org/10.3390/ma15123210
[#html-abstract-title]
Thin films were deposited using magnetron sputtering.
[1. Introduction]
"""

SOURCE_2022 = """[PDF page 1]
Effect of annealing temperature on the physical
properties of NiO thin films and ITO/NiO/Al Schottky
diodes
Parashurama Salunkhe1
and Dhananjaya Kekuda1,*
1Department of Physics, Manipal Institute of Technology,
Manipal Academy of Higher Education, Manipal 576104, India
Received: 10 May 2022
Accepted: 7 August 2022
Published online:
20 August 2022
ABSTRACT
Herein, fabrication and characterisation of p-NiO/Al Schottky barrier diodes
have been realised by dc reactive magnetron sputtering. In addition, effect of
post-annealing temperature was studied.
https://doi.org/10.1007/s10854-022-08910-6
"""


def test_extracts_exact_byline_affiliation_and_method_from_springer_header_shapes():
    first = extract_numbered_byline_observations(SOURCE_2021, SOURCE_2021_URL)
    second = extract_numbered_byline_observations(SOURCE_2022, SOURCE_2022_URL)

    assert [row.name for row in first] == [
        "Parashurama Salunkhe",
        "Muhammed Ali A.V",
        "Dhananjaya Kekuda",
    ]
    assert {row.name for row in second} == {"Parashurama Salunkhe", "Dhananjaya Kekuda"}
    for row in [*first, *second]:
        assert row.institution.startswith("Department of Physics, Manipal Institute of Technology")
        assert (row.doi in row.identity_quote) == (row.doi == DOI_2021)
        assert " ".join(row.title.split()) in " ".join(row.identity_quote.split())
        assert "magnetron sputter" in row.method.casefold()
        assert "magnetron sputter" in row.method_quote.casefold()
        assert row.source_year in {2021, 2022}


def test_extractor_rejects_author_to_affiliation_marker_mismatch():
    ambiguous = SOURCE_2022.replace("1Department of Physics", "2Department of Physics", 1)
    assert extract_numbered_byline_observations(ambiguous, SOURCE_2022_URL) == []


def test_extracts_multiline_mdpi_byline_and_numbered_affiliations():
    observations = extract_numbered_byline_observations(MDPI_2021, MDPI_2021_URL)

    assert {(row.name, row.affiliation_marker) for row in observations} == {
        ("Arun Kumar Mukhopadhyay", "1"),
        ("Arun Kumar Mukhopadhyay", "2"),
        ("Avishek Roy", "1"),
        ("Avishek Roy", "3"),
        ("Gourab Bhattacharjee", "4"),
    }
    assert all(row.doi == "10.3390/ma14123191" for row in observations)
    assert all(row.source_year == 2021 for row in observations)
    assert all(row.method == "DC magnetron sputtering" for row in observations)
    assert all("Show more" not in row.affiliation_quote for row in observations)


def test_extracts_multiline_mdpi_byline_with_one_unambiguous_shared_affiliation():
    observations = extract_numbered_byline_observations(MDPI_2024, MDPI_2024_URL)

    assert {row.name for row in observations} == {
        "Sasikala Muthusamy",
        "Sudhakar Bharatan",
        "Sinthamani Sivaprakasam",
        "Ranjithkumar Mohanam",
    }
    assert {row.affiliation_marker for row in observations} == {"shared"}
    assert all("Sri Venkateswara College of Engineering" in row.institution for row in observations)
    assert all(row.method == "RF sputtering" for row in observations)
    assert all(row.source_year == 2024 for row in observations)
    assert all(
        row.affiliation_quote
        == "Department of Electrical and Electronics Engineering, Sri Venkateswara College of Engineering, Sriperumbudur 602117, India"
        for row in observations
    )
    assert all("Sasikala Muthusamy" not in row.affiliation_quote for row in observations)
    assert all("Deposition Temperature" not in row.affiliation_quote for row in observations)


def test_mdpi_doi_binding_requires_exact_volume_issue_article_and_affiliation_mapping():
    assert doi_url_identifies_work("10.3390/ma14123191", MDPI_2021_URL)
    assert not doi_url_identifies_work(
        "10.3390/ma14123191", "https://www.mdpi.com/1996-1944/14/21/3191"
    )
    assert not doi_url_identifies_work(
        "10.3390/ma14123191", "https://notmdpi.com/1996-1944/14/12/3191"
    )

    wrong_affiliation = MDPI_2021.replace(
        "1\nDepartment of Physics, Indian Institute of Engineering Science and Technology",
        "9\nDepartment of Physics, Indian Institute of Engineering Science and Technology",
        1,
    )
    observations = extract_numbered_byline_observations(wrong_affiliation, MDPI_2021_URL)
    assert not any(
        row.name == "Arun Kumar Mukhopadhyay"
        and "Indian Institute of Engineering Science and Technology" in row.institution
        for row in observations
    )

    mismatched_doi = MDPI_2024.replace("10.3390/ma17215153", "10.3390/ma14123191")
    assert extract_numbered_byline_observations(mismatched_doi, MDPI_2024_URL) == []

    identity_start = MDPI_2021.index("[Surface Stoichiometry")
    identity_end = MDPI_2021.index("1\nDepartment of Physics", identity_start)
    reference_quote = MDPI_2021[identity_start:identity_end].strip()
    reference_only_page = (
        "[HTML document]\nArticle\n15 May 2024\n"
        "[Unrelated article title with several words]\nOther Author One 1\n"
        "1 Department of Physics, Example University, India\n"
        "[#html-abstract-title]\nThin films were deposited using magnetron sputtering.\n"
        "[1. Introduction]\nReferences\n"
        f"{reference_quote}\n"
    )
    assert not publication_header_binds_byline(
        reference_quote,
        "Arun Kumar Mukhopadhyay",
        (
            "Surface Stoichiometry and Depth Profile of Ti x -Cu y N z "
            "Thin Films Deposited by Magnetron Sputtering"
        ),
        "10.3390/ma14123191",
        source_url=MDPI_2021_URL,
        source_text=reference_only_page,
    )


def test_mdpi_unmarked_byline_requires_one_shared_affiliation():
    affiliation = (
        "Department of Electrical and Electronics Engineering, Sri Venkateswara College of "
        "Engineering, Sriperumbudur 602117, India"
    )
    ambiguous = MDPI_2024.replace(
        affiliation,
        f"{affiliation}\nDepartment of Physics, Another University, India",
        1,
    )

    assert extract_numbered_byline_observations(ambiguous, MDPI_2024_URL) == []


def test_mdpi_numbered_affiliation_must_appear_before_the_abstract():
    missing_header_affiliation = MDPI_2021.replace(
        "1\nDepartment of Physics, Indian Institute of Engineering Science and Technology, "
        "Shibpur, Howrah 711103, India\n",
        "",
        1,
    ).replace(
        "[1. Introduction]",
        "1\nDepartment of Physics, Fabricated Institute, India\n[1. Introduction]",
        1,
    )

    observations = extract_numbered_byline_observations(missing_header_affiliation, MDPI_2021_URL)

    assert not any(
        row.affiliation_marker == "1" or "Fabricated Institute" in row.institution
        for row in observations
    )
    assert not any(row.name == "Arun Kumar Mukhopadhyay" for row in observations)


def test_publication_year_uses_publication_metadata_not_received_year():
    assert (
        _publication_year(
            "Received: 10 May 2020\nAccepted: 7 August 2021\nPublished online:\n20 August 2022"
        )
        == 2022
    )
    assert _publication_year("Received: 10 May 2020\nAccepted: 7 August 2021") is None


def test_mdpi_publications_capture_only_provisional_method_and_identity_claims(tmp_path):
    journal = Journal(tmp_path / "mdpi-source-fallback")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:mdpi-source-fallback"
    engine.product_sources[product_source_id] = {
        "text": "HEX modular PVD magnetron sputtering systems"
    }
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration for thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective=(
            "Identify Indian researchers with source-documented thin-film sputtering "
            "research that may warrant independent follow-up."
        ),
        initial_queries=("Indian thin-film sputtering original research",),
        terminology=(),
        exclusions=(),
    )

    source_ids = []
    for url, text in ((MDPI_2021_URL, MDPI_2021), (MDPI_2024_URL, MDPI_2024)):
        receipt = web._capture(
            url,
            text,
            "direct_public_source",
            locator="retained MDPI text layout regression",
        )
        source_ids.append(receipt["source_id"])
    count, recovered_sources = engine._capture_provisional_source_fallback(source_ids)

    assert count == 7
    assert recovered_sources == set(source_ids)
    assert {lead.name for lead in engine.leads.values()} == {
        "Arun Kumar Mukhopadhyay",
        "Avishek Roy",
        "Gourab Bhattacharjee",
        "Sasikala Muthusamy",
        "Sudhakar Bharatan",
        "Sinthamani Sivaprakasam",
        "Ranjithkumar Mohanam",
    }
    rf_lead = next(
        lead
        for lead in engine.leads.values()
        if any(
            claim.publication and claim.publication.method == "RF sputtering"
            for claim in lead.claims
        )
    )
    method_claim = next(claim for claim in rf_lead.claims if claim.kind == "performed_method")
    assert method_claim.statement == "The study reports a performed method of RF sputtering."
    assert "captured article reports RF sputtering" in rf_lead.rationale
    assert "without explicitly naming magnetron sputtering" in " ".join(rf_lead.unresolved)
    assert "relation to the cited magnetron capability is unverified" in " ".join(
        rf_lead.unresolved
    )
    assert "technical compatibility is not inferred" in " ".join(rf_lead.unresolved).casefold()
    magnetron_lead = next(
        lead
        for lead in engine.leads.values()
        if any(
            claim.publication and claim.publication.method == "DC magnetron sputtering"
            for claim in lead.claims
        )
    )
    assert "without explicitly naming magnetron sputtering" not in " ".join(
        magnetron_lead.unresolved
    )
    assert not any(
        claim.kind in {"current_role", "commercial_intent", "equipment_ownership"}
        for lead in engine.leads.values()
        for claim in lead.claims
    )


def test_fallback_excludes_germany_only_authors_and_keeps_dual_affiliations_once(tmp_path):
    journal = Journal(tmp_path / "mdpi-affiliation-filter")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:mdpi-affiliation-filter"
    engine.product_sources[product_source_id] = {
        "text": "HEX modular PVD magnetron sputtering systems"
    }
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration for thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective="Identify Indian researchers with documented thin-film methods.",
        initial_queries=("Indian magnetron sputtering original research",),
        terminology=(),
        exclusions=(),
    )
    receipt = web._capture(
        MDPI_DUAL_AFFILIATION_URL,
        MDPI_DUAL_AFFILIATION,
        "direct_public_source",
        locator="synthetic affiliation-boundary regression",
    )

    count, recovered_sources = engine._capture_provisional_source_fallback([receipt["source_id"]])

    assert count == 1
    assert recovered_sources == {receipt["source_id"]}
    assert {lead.name for lead in engine.leads.values()} == {"Anika India Germany Researcher"}
    lead = next(iter(engine.leads.values()))
    affiliation_claims = [claim for claim in lead.claims if claim.kind == "publication_affiliation"]
    assert len(affiliation_claims) == 2
    assert any("India" in claim.statement for claim in affiliation_claims)
    assert any("Germany" in claim.statement for claim in affiliation_claims)


@pytest.mark.parametrize("failure_mode", ["schema_error", "empty_response"])
def test_failed_model_synthesis_recovers_only_cited_provisional_authors(tmp_path, failure_mode):
    journal = Journal(tmp_path / "source-fallback")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:source-fallback"
    engine.product_sources[product_source_id] = {
        "text": "HEX modular PVD magnetron sputtering systems"
    }
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration for thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective=(
            "Identify Indian researchers with directly documented magnetron sputtering "
            "research that may align with a modular thin film deposition product."
        ),
        initial_queries=("Indian magnetron sputtering original research",),
        terminology=(),
        exclusions=(),
    )

    source_ids = []
    for url, text in ((SOURCE_2021_URL, SOURCE_2021), (SOURCE_2022_URL, SOURCE_2022)):
        receipt = web._capture(
            url,
            text,
            "direct_public_source",
            locator="source-grounded fallback test",
        )
        source_ids.append(receipt["source_id"])
        engine.discovery_source_ids.add(receipt["source_id"])

    class FailedSynthesis:
        def invoke(self, _messages):
            if failure_mode == "schema_error":
                raise AppServerProtocolError(
                    "synthetic invalid research plan",
                    safe_summary={"category": "invalid_typed_research_plan"},
                )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="No leads were returned from synthesis.",
                    done=True,
                ).model_dump_json(),
            )

    engine.model = FailedSynthesis()
    receipts = [
        {"status": "ok", "source_id": source_id, "url": web.sources[source_id]["url"]}
        for source_id in source_ids
    ]
    engine._synthesize_final_receipts(
        challenge=False,
        receipts=receipts,
        round_index=1,
        discovery_recovery=True,
    )

    assert len(engine.leads) == 5
    assert all(lead.relevance == "potential_relevance" for lead in engine.leads.values())
    assert all(
        "Current institutional role is unverified." in lead.unresolved
        for lead in engine.leads.values()
    )
    assert all(
        {claim.kind for claim in lead.claims}
        == {"research_identity", "publication_affiliation", "performed_method"}
        for lead in engine.leads.values()
    )
    assert engine.synthesized_source_ids == set(source_ids)

    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    synthesis_failures = [
        event for event in events if event["kind"] == "research_synthesis_unavailable"
    ]
    if failure_mode == "schema_error":
        assert synthesis_failures[0]["data"]["error_category"] == "invalid_typed_research_plan"
    else:
        assert synthesis_failures == []
    fallback = next(
        event for event in events if event["kind"] == "research_source_proposal_fallback_completed"
    )
    assert fallback["data"]["candidate_count"] == 5
    assert fallback["data"].get("reason", "synthesis_failed") in {
        "synthesis_failed",
        "recovery_synthesis_returned_no_candidates",
    }
    assert fallback["data"]["current_roles_inferred"] is False
    assert fallback["data"]["commercial_claims_inferred"] is False


def test_discovery_recovery_rejects_method_from_a_different_publication(tmp_path):
    journal = Journal(tmp_path / "cross-publication-recovery")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:cross-publication-recovery"
    engine.product_sources[product_source_id] = {"text": "HEX magnetron sputtering system"}
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective="Retain only publication-bound Indian research leads.",
        initial_queries=("Indian magnetron sputtering original research",),
        terminology=(),
        exclusions=(),
    )
    identity_source = web._capture(
        MDPI_2021_URL, MDPI_2021, "direct_public_source", locator="article A"
    )
    method_source = web._capture(
        MDPI_2024_URL, MDPI_2024, "direct_public_source", locator="article B"
    )
    identity_source_id = identity_source["source_id"]
    method_source_id = method_source["source_id"]
    author = next(
        row
        for row in extract_numbered_byline_observations(MDPI_2021, MDPI_2021_URL)
        if row.name == "Arun Kumar Mukhopadhyay" and row.affiliation_marker == "1"
    )
    other_method = next(
        row for row in extract_numbered_byline_observations(MDPI_2024, MDPI_2024_URL)
    )
    lead = Lead(
        name=author.name,
        candidate_ref="cross-publication-method",
        institution=author.institution,
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement=f"{author.name} is listed as an author of {author.title}.",
                citation=Citation(source_id=identity_source_id, quote=author.identity_quote),
                publication=PublicationReference(title=author.title, doi=author.doi),
            ),
            LeadClaim(
                kind="publication_affiliation",
                statement=f"The publication lists {author.institution} for this author.",
                citation=Citation(source_id=identity_source_id, quote=author.affiliation_quote),
                publication=PublicationReference(title=author.title, doi=author.doi),
                institution=author.institution,
            ),
            LeadClaim(
                kind="performed_method",
                statement=f"The study reports {other_method.method}.",
                citation=Citation(source_id=method_source_id, quote=other_method.method_quote),
                publication=PublicationReference(
                    title=other_method.title,
                    doi=other_method.doi,
                    method=other_method.method,
                ),
            ),
        ),
        relevance="potential_relevance",
        rationale="The publication evidence requires independent review.",
        unresolved=("Current role and commercial need are unknown.",),
    )

    assert not engine._discovery_recovery_lead_has_exact_material(
        lead, {identity_source_id, method_source_id}
    )

    mirror_source = web._capture(
        f"{MDPI_2021_URL}?source=mirror",
        MDPI_2021,
        "direct_public_source",
        locator="same-work source mirror",
    )
    same_work_method = LeadClaim(
        kind="performed_method",
        statement=f"The study reports {author.method}.",
        citation=Citation(source_id=mirror_source["source_id"], quote=author.method_quote),
        publication=PublicationReference(
            title=author.title,
            doi=author.doi,
            method=author.method,
        ),
    )
    same_work_lead = lead.model_copy(update={"claims": (*lead.claims[:-1], same_work_method)})
    assert engine._discovery_recovery_lead_has_exact_material(
        same_work_lead, {identity_source_id, mirror_source["source_id"]}
    )


def test_doi_less_arxiv_recovery_requires_unambiguous_author_affiliation_mapping(tmp_path):
    journal = Journal(tmp_path / "arxiv-affiliation-mapping")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:arxiv-affiliation-mapping"
    engine.product_sources[product_source_id] = {"text": "magnetron sputtering"}
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective="Retain only author-affiliation mappings explicit in the paper.",
        initial_queries=("Indian magnetron sputtering research",),
        terminology=(),
        exclusions=(),
    )
    title = "Thin Films by Magnetron Sputtering"
    byline = "Authors: Alice Example1, Bob Example2"
    affiliation_alpha = "1 Department of Materials Science, Alpha Institute, India"
    affiliation_beta = "2 Department of Physics, Beta University, India"
    method_quote = "Methods: copper films were deposited by DC magnetron sputtering."
    source_text = "\n".join((title, byline, affiliation_alpha, affiliation_beta, method_quote))
    source = web._capture(
        "https://arxiv.org/abs/2601.12345v1",
        source_text,
        "direct_public_source",
        locator="structured arXiv byline and affiliations",
    )
    source_id = source["source_id"]
    identity_quote = f"{title}\n{byline}"

    def make_lead(
        institution: str,
        affiliation_quote: str,
        *,
        bound_source_id: str = source_id,
        bound_identity_quote: str = identity_quote,
        bound_method_quote: str = method_quote,
    ) -> Lead:
        return Lead(
            name="Alice Example",
            candidate_ref="arxiv-affiliation-case",
            institution=institution,
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement=f"Alice Example is an author of {title}.",
                    citation=Citation(source_id=bound_source_id, quote=bound_identity_quote),
                    publication=PublicationReference(title=title),
                ),
                LeadClaim(
                    kind="publication_affiliation",
                    statement=f"The paper lists Alice Example at {institution}.",
                    citation=Citation(source_id=bound_source_id, quote=affiliation_quote),
                    publication=PublicationReference(title=title),
                    institution=institution,
                ),
                LeadClaim(
                    kind="performed_method",
                    statement="The study deposited copper films by DC magnetron sputtering.",
                    citation=Citation(source_id=bound_source_id, quote=bound_method_quote),
                    publication=PublicationReference(title=title, method="DC magnetron sputtering"),
                ),
            ),
            relevance="potential_relevance",
            rationale="Publication evidence requires independent review.",
            unresolved=("Current role and commercial need are unknown.",),
        )

    mismapped = make_lead(affiliation_beta.removeprefix("2 "), affiliation_beta)
    assert not engine._discovery_recovery_lead_has_exact_material(mismapped, {source_id})

    ambiguous_byline = "Authors: Alice Example1,2, Bob Example3"
    ambiguous_text = "\n".join(
        (title, ambiguous_byline, affiliation_alpha, affiliation_beta, method_quote)
    )
    ambiguous_source = web._capture(
        "https://arxiv.org/abs/2601.12345v1",
        ambiguous_text,
        "direct_public_source",
        locator="multi-affiliation author marker regression",
    )
    ambiguous_identity_quote = f"{title}\n{ambiguous_byline}"
    ambiguous_lead = make_lead(
        affiliation_alpha.removeprefix("1 "),
        affiliation_alpha,
        bound_source_id=ambiguous_source["source_id"],
        bound_identity_quote=ambiguous_identity_quote,
    )
    assert not engine._discovery_recovery_lead_has_exact_material(
        ambiguous_lead, {ambiguous_source["source_id"]}
    )

    correctly_mapped = make_lead(affiliation_alpha.removeprefix("1 "), affiliation_alpha)
    assert engine._discovery_recovery_lead_has_exact_material(correctly_mapped, {source_id})


def test_deterministic_fallback_assesses_valid_source_after_six_unusable_sources(tmp_path):
    journal = Journal(tmp_path / "bounded-fallback-source-tail")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:bounded-fallback-source-tail"
    engine.product_sources[product_source_id] = {
        "text": "HEX modular PVD magnetron sputtering systems"
    }
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration for thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective="Assess all bounded captured article sources before stopping.",
        initial_queries=("Indian magnetron sputtering original research",),
        terminology=(),
        exclusions=(),
    )
    source_ids = []
    for index in range(6):
        receipt = web._capture(
            f"https://example.org/blocked/{index}",
            "Access denied. No source text was retained.",
            "direct_public_source",
            locator="blocked source",
        )
        source_ids.append(receipt["source_id"])
    valid = web._capture(
        MDPI_2021_URL,
        MDPI_2021,
        "direct_public_source",
        locator="valid seventh source",
    )
    source_ids.append(valid["source_id"])
    mirror = web._capture(
        f"{MDPI_2021_URL}?source=duplicate",
        MDPI_2021,
        "direct_public_source",
        locator="duplicate DOI source",
    )
    source_ids.append(mirror["source_id"])

    count, recovered = engine._capture_provisional_source_fallback(source_ids)

    assert count == 3
    assert recovered == {valid["source_id"]}
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assessed = [
        event["data"]["source_id"]
        for event in events
        if event["kind"] == "research_source_proposal_source_assessed"
    ]
    assert assessed == source_ids
    assert any(
        event["kind"] == "research_source_proposal_fallback_deduplicated"
        and event["data"]["source_id"] == mirror["source_id"]
        for event in events
    )


def test_terminal_reserve_skip_parses_sources_within_review_capacity(tmp_path):
    journal = Journal(tmp_path / "reserve-skip-provisional-fallback")
    web = WebResearch(
        provider=SimpleNamespace(name="parallel", mode="test"),
        journal=journal,
        limits=Limits(search=0, direct=0),
    )
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:reserve-skip-provisional-fallback"
    engine.product_sources[product_source_id] = {
        "text": "HEX modular PVD magnetron sputtering systems"
    }
    engine.brief = ResearchBrief(
        manufacturer="Korvus Technology",
        product_family="HEX Series",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional configuration for thin film deposition",
                availability="configuration_dependent",
                citation=Citation(source_id=product_source_id, quote="magnetron sputtering"),
            ),
        ),
        applications=(),
        research_objective="Preserve a source-bound provisional lead for independent review.",
        initial_queries=("Indian magnetron sputtering original research",),
        terminology=(),
        exclusions=(),
    )
    source = web._capture(
        MDPI_2021_URL,
        MDPI_2021,
        "direct_public_source",
        locator="terminal batch retained source",
    )
    engine.model_remaining = lambda: 1

    engine._synthesize_final_receipts(
        challenge=False,
        receipts=[{"status": "ok", "source_id": source["source_id"]}],
        round_index=5,
    )

    assert len(engine.leads) == 2
    assert all(lead.relevance == "potential_relevance" for lead in engine.leads.values())
    assert engine.model_remaining() == 1
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(event["kind"] == "research_synthesis_budget_reserved" for event in events)
    assert any(
        event["kind"] == "research_source_proposal_fallback_completed"
        and event["data"]["reason"] == "model_inference_skipped_to_preserve_review_reserve"
        for event in events
    )

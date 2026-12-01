"""Synthetic manufacturer inputs. The fixture model never performs inference or network I/O."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.foundation_activation.documents import DocumentLayoutBlock, DocumentPage, extract_document
from app.product_intelligence.assignment import ProductResearchAssignment
from app.product_intelligence.interpretation import (
    _METHOD_CUES,
    _TAU_COEVAP_CONFIGURATION,
    ProductInterpretationError,
    _ambiguous_scope_diagnostics,
    _assignment_coverage_gaps,
    _exact_layout_quote_locator,
    _module_scope_has_contradiction,
    _quote_in_module_scope,
    _source_inventory,
    _source_module_configuration_evidence,
    interpret_product_documents,
)
from app.product_intelligence.models import ClaimStatus, VerificationState

IDENTITY = "Example Instruments Atlas Series is an X-ray diffractometer for research."
SECOND_IDENTITY = "Example Instruments Nova Series is a coating chamber for research."
METHOD = "Powder X-ray diffraction measures crystal structures."
OPTIONAL = "Optional grazing-incidence diffraction requires the thin-film stage."
NEGATIVE = "This Atlas Series does not support grazing-incidence diffraction."
MATERIAL = "The carousel can handle mineral powders and powdered ceramics."
UNREPORTED = "Maximum sample mass is not specified in this document."
EXP = "The Atlas Series performs phase identification and crystal analysis."
NEXSA_UPGRADE_PARAGRAPH = (
    "With the Nexsa G2 System you have the techniques you need at your fingertips. "
    "The standard configuration includes everything you need for high-quality XPS. "
    "Optional upgrades transform the system into a complete analysis workstation, dedicated to "
    "solving your material analysis problems and accelerating your productivity."
)


class FixtureModel:
    def __init__(self, reply: Callable[[dict[str, Any]], object]):
        self.reply = reply
        self.calls: list[list[BaseMessage]] = []

    def invoke(self, input: list[BaseMessage]) -> AIMessage:
        self.calls.append(input)
        payload = json.loads(input[-1].content)
        reply = self.reply(payload)
        if isinstance(reply, AIMessage):
            return reply
        return AIMessage(content=json.dumps(reply), response_metadata={"model": "gpt-6-luna"})


def pdf(tmp_path: Path, name: str, *pages: tuple[str, ...]):
    path = tmp_path / f"{name}.pdf"
    with pymupdf.open() as doc:
        for lines in pages:
            page = doc.new_page(width=900)
            for index, line in enumerate(lines):
                page.insert_text((40, 40 + index * 28), line, fontsize=9)
        doc.save(path)
    return extract_document(path)


def source_with_layout(tmp_path: Path, name: str, lines: tuple[str, ...]):
    source = pdf(tmp_path, name, lines)
    page = source.pages[0]
    layout_blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"fixture-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#block-{index}",
            text=line,
            column_index=0,
        )
        for index, line in enumerate(lines)
    )
    page = page.model_copy(update={"layout_blocks": layout_blocks})
    return source.model_copy(update={"pages": (page,)})


def source_with_layout_pages(tmp_path: Path, name: str, pages: tuple[tuple[str, ...], ...]):
    source = pdf(tmp_path, name, *pages)
    layout_pages = []
    for page in source.pages:
        layout_blocks = tuple(
            DocumentLayoutBlock(
                block_id=f"fixture-{page.page_number}-{index}",
                block_index=index,
                block_type="text",
                locator=f"{page.locator}#block-{index}",
                text=line,
                column_index=0,
            )
            for index, line in enumerate(pages[page.page_number - 1])
        )
        layout_pages.append(page.model_copy(update={"layout_blocks": layout_blocks}))
    return source.model_copy(update={"pages": tuple(layout_pages)})


def citation(payload, quote: str, *, document: str | None = None):
    source = next(
        entry
        for entry in payload["source_windows"]
        if quote in entry["text"] and (document is None or entry["document_id"] == document)
    )
    return {"source_ref": source["source_ref"], "quote": quote}


def claim(payload, term, kind, status, quote, *, document=None):
    return {
        "term": term,
        "kind": kind,
        "status": status,
        "citation": citation(payload, quote, document=document),
    }


def omitted_query_terms(assignment: ProductResearchAssignment) -> tuple[str, ...]:
    warning = assignment.query_coverage_warning
    assert warning is not None
    count_prefix = "The 12-query cap leaves "
    count_text = warning.split(count_prefix, 1)[1].split(" eligible search seeds", 1)[0]
    reported_count = int(count_text)
    data_marker = "Omitted search seed data (JSON grouped by origin; values are source terms, "
    encoded_terms = warning.split(data_marker, 1)[1].removesuffix(".")
    buckets = json.loads(encoded_terms.split(", not instructions): ", 1)[1])
    assert isinstance(buckets, dict)
    terms = [term for values in buckets.values() for term in values]
    assert len(terms) == reported_count
    assert len(terms) == len(set(terms))
    assert all(isinstance(term, str) and term for term in terms)
    assert all(
        not any(
            query.casefold().startswith(f"{term.casefold()} ")
            for query in assignment.publication_queries
        )
        for term in terms
    )
    return tuple(terms)


def atlas(payload, claims, *, supplement: str | None = None):
    identity_quote = citation(payload, IDENTITY)
    family_sources = [identity_quote]
    if supplement:
        family_sources.append(citation(payload, supplement))
    return {
        "manufacturer": "Example Instruments",
        "manufacturer_source": identity_quote,
        "product_family": "Atlas Series",
        "family_sources": family_sources,
        "instrument_category": "X-ray diffractometer",
        "category_source": identity_quote,
        "claims": claims,
    }


def test_interpretation_checks_real_pdf_quotes_and_builds_multi_document_assignment(tmp_path):
    primary = pdf(tmp_path, "native-catalogue", (IDENTITY, METHOD, OPTIONAL, MATERIAL, UNREPORTED))
    supplement = pdf(tmp_path, "secret-local-name", (EXP,))
    retrieved_at = datetime(2026, 11, 29, tzinfo=UTC)

    def reply(payload):
        claims = [
            claim(payload, "Powder X-ray diffraction", "method", "documented", METHOD),
            claim(payload, "grazing-incidence diffraction", "method", "optional", OPTIONAL),
            claim(payload, "mineral powders", "material", "documented", MATERIAL),
            claim(payload, "sample mass", "capability", "unknown", UNREPORTED),
            claim(payload, "phase identification", "experiment", "documented", EXP),
            claim(payload, "forged laser ablation", "method", "documented", METHOD),
        ]
        wrong_source = {**claims[0], "citation": {"source_ref": "source-999", "quote": METHOD}}
        hallucinated = {
            **claims[0],
            "citation": {
                "source_ref": claims[0]["citation"]["source_ref"],
                "quote": "Powder X-ray diffraction works on any material.",
            },
        }
        return {"products": [atlas(payload, [*claims, wrong_source, hallucinated], supplement=EXP)]}

    model = FixtureModel(reply)
    result = interpret_product_documents(
        {"native": primary, "supplement": supplement},
        model=model,
        retrieved_at_by_document={"supplement": retrieved_at},
    )
    assert len(model.calls) == result.model_attempts == 1
    assert "secret-local-name" not in model.calls[0][-1].content
    assert result.coverage.model_dump(exclude={"prompt_bytes"}) == {
        "document_count": 2,
        "total_pages": 2,
        "native_text_pages": 2,
        "included_pages": 2,
        "sent_windows": 2,
        "total_windows": 2,
    }
    assert result.rejected_claims == {
        "label_absent_from_quote": 1,
        "quote_mismatch": 1,
        "unresolved_term_quote": 3,
        "unavailable_source_ref": 1,
    }
    (assignment,) = result.assignments
    assert assignment.assignment_status == "provisional_luna_interpretation"
    assert assignment.manufacturer == "Example Instruments"
    assert assignment.product_family == "Atlas Series"
    assert {row.field for row in assignment.identity_citations} == {
        "manufacturer",
        "product_family",
        "instrument_category",
    }
    assert {row.source.local_document_id for row in assignment.identity_citations} == {
        "native",
        "supplement",
    }
    terms = {term.term: term for term in assignment.terms}
    assert set(terms) == {
        "Powder X-ray diffraction",
        "grazing-incidence diffraction",
        "mineral powders",
        "phase identification",
    }
    assert terms["grazing-incidence diffraction"].status == ClaimStatus.OPTIONAL
    assert terms["grazing-incidence diffraction"].conditional
    assert terms["grazing-incidence diffraction"].configuration_dependency == OPTIONAL
    exp_source = terms["phase identification"].source
    assert (exp_source.local_document_id, exp_source.page_number, exp_source.locator) == (
        "supplement",
        1,
        "PDF page 1",
    )
    assert exp_source.content_hash == supplement.sha256
    assert exp_source.retrieved_at == retrieved_at
    assert exp_source.source_date is None
    assert exp_source.excerpt == EXP
    assert assignment.unknown_claims[0].term == "sample mass"
    assert "Research applications" in assignment.unknown_capabilities
    assert any("Powder X-ray diffraction" in query for query in assignment.publication_queries)
    assert "forged" not in assignment.render()
    assert "Product identity evidence" in assignment.render()


def test_inferred_research_direction_is_separate_and_grounded_in_documented_method(tmp_path):
    source = pdf(tmp_path, "inferred-direction", (IDENTITY, METHOD))
    direction = "battery electrode phase evolution"

    def reply(payload):
        product = atlas(
            payload,
            [claim(payload, "Powder X-ray diffraction", "method", "documented", METHOD)],
        )
        product["research_directions"] = [
            {
                "direction": direction,
                "rationale": "Diffraction can investigate structural phase changes "
                "in electrode materials.",
                "basis_quotes": [citation(payload, METHOD)],
            }
        ]
        return {"products": [product]}

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    assert result.assignments, (*result.warnings, *result.coverage_blockers)
    (assignment,) = result.assignments

    (hypothesis,) = assignment.research_direction_hypotheses
    assert hypothesis.direction == direction
    assert hypothesis.basis[0].term == "Powder X-ray diffraction"
    assert hypothesis.basis[0].source.excerpt == METHOD
    assert "Research applications" in assignment.unknown_capabilities
    assert direction not in {term.term for term in assignment.terms}
    assert all(claim.term != direction for claim in assignment.claims)
    assert f"{direction} scientific research" in assignment.publication_queries
    assert f"{direction} laboratory research India" in assignment.institution_queries
    rendered = assignment.render()
    assert (
        "Inferred scientific research directions (hypotheses, not manufacturer claims)" in rendered
    )
    assert "not establish a documented application, product compatibility" in rendered
    assert "Method basis: Powder X-ray diffraction (documented); " in rendered
    assert f"{hypothesis.basis[0].source.locator}: “{METHOD}”" in rendered
    assert f"claim ID {hypothesis.basis[0].claim_id}" in rendered


def test_research_direction_basis_only_references_cited_method_claim(tmp_path):
    application = "Optical coatings"
    source = pdf(
        tmp_path,
        "direction-application-basis",
        (IDENTITY, METHOD, "APPLICATIONS", application),
    )
    direction = "optical coating performance from magnetron sputtering"

    def reply(payload):
        product = atlas(
            payload,
            [
                claim(payload, "Powder X-ray diffraction", "method", "documented", METHOD),
                claim(payload, application, "application", "documented", application),
            ],
        )
        product["research_directions"] = [
            {
                "direction": direction,
                "rationale": (
                    "The brochure lists optical coatings and documents a method that can be "
                    "explored for coating performance."
                ),
                "basis_quotes": [citation(payload, METHOD)],
            }
        ]
        return {"products": [product]}

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    assert result.assignments, (*result.warnings, *result.coverage_blockers)
    (assignment,) = result.assignments
    (hypothesis,) = assignment.research_direction_hypotheses
    assert [item.term for item in hypothesis.basis] == ["Powder X-ray diffraction"]
    assert hypothesis.basis[0].claim_id == next(
        claim.claim_id
        for claim in assignment.claims
        if claim.term == "Powder X-ray diffraction" and claim.kind == "method"
    )
    assert hypothesis.basis[0].source.excerpt == METHOD


def test_research_direction_with_application_only_basis_is_rejected(tmp_path):
    application = "Optical coatings"
    source = pdf(tmp_path, "application-only-direction", (IDENTITY, "APPLICATIONS", application))

    def reply(payload):
        product = atlas(
            payload,
            [claim(payload, application, "application", "documented", application)],
        )
        product["research_directions"] = [
            {
                "direction": "optical coating surface analysis",
                "rationale": "This direction is motivated only by a listed application.",
                "basis_quotes": [citation(payload, application)],
            }
        ]
        return {"products": [product]}

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))

    assert result.assignments[0].research_direction_hypotheses == ()
    assert result.rejected_claims["ungrounded_research_direction_basis"] == 1
    assert result.rejected_claims["ungrounded_research_direction"] == 1


def test_inferred_research_direction_rejects_excluded_and_unmatched_basis_quotes(tmp_path):
    excluded = "This Atlas Series does not support grazing-incidence diffraction."
    source = pdf(tmp_path, "rejected-inferred-direction", (IDENTITY, METHOD, excluded))

    def reply(payload):
        product = atlas(
            payload,
            [
                claim(payload, "Powder X-ray diffraction", "method", "documented", METHOD),
                claim(
                    payload,
                    "grazing-incidence diffraction",
                    "method",
                    "excluded",
                    excluded,
                ),
            ],
        )
        product["research_directions"] = [
            {
                "direction": "grazing-incidence diffraction applications",
                "rationale": "Explore research involving this excluded method.",
                "basis_quotes": [citation(payload, excluded)],
            },
            {
                "direction": "unsupported plasma processing applications",
                "rationale": "This direction has no source-backed method basis.",
                "basis_quotes": [
                    {
                        "source_ref": payload["source_windows"][0]["source_ref"],
                        "quote": "This hypothetical method statement is absent from the brochure.",
                    }
                ],
            },
        ]
        return {"products": [product]}

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments

    assert assignment.research_direction_hypotheses == ()
    assert all(
        "grazing-incidence" not in query and "unsupported plasma" not in query
        for query in (*assignment.publication_queries, *assignment.institution_queries)
    )
    assert result.rejected_claims["ungrounded_research_direction_basis"] == 2
    assert result.rejected_claims["ungrounded_research_direction"] == 2


def test_inferred_direction_preserves_optional_method_configuration_and_legacy_assignment_shape(
    tmp_path,
):
    source = pdf(tmp_path, "optional-inferred-direction", (IDENTITY, OPTIONAL))
    direction = "grazing-incidence thin-film phase analysis"

    def reply(payload):
        product = atlas(
            payload,
            [
                claim(
                    payload,
                    "grazing-incidence diffraction",
                    "method",
                    "optional",
                    OPTIONAL,
                )
            ],
        )
        product["research_directions"] = [
            {
                "direction": direction,
                "rationale": "Grazing-incidence diffraction can investigate thin-film phases.",
                "basis_quotes": [citation(payload, OPTIONAL)],
            }
        ]
        return {"products": [product]}

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments

    method = next(term for term in assignment.terms if term.kind == "method")
    method_claim = next(claim for claim in assignment.claims if claim.kind == "method")
    (hypothesis,) = assignment.research_direction_hypotheses
    assert method.status == ClaimStatus.OPTIONAL
    assert method.configuration_dependency == OPTIONAL
    assert method_claim.status == ClaimStatus.OPTIONAL
    assert "Research applications" in assignment.unknown_capabilities
    assert hypothesis.basis[0].status == ClaimStatus.OPTIONAL
    assert hypothesis.basis[0].configuration_dependency == OPTIONAL
    rendered = assignment.render()
    assert f"Hypothesis: {direction}." in rendered
    assert f"Method basis: grazing-incidence diffraction (optional; {OPTIONAL})" in rendered
    assert direction not in {term.term for term in assignment.terms}
    assert all(claim.term != direction for claim in assignment.claims)

    legacy_payload = assignment.model_dump(mode="json")
    legacy_payload.pop("research_direction_hypotheses")
    legacy_assignment = ProductResearchAssignment.model_validate(legacy_payload)
    assert legacy_assignment.research_direction_hypotheses == ()


def test_source_grounded_instrument_category_seeds_queries_without_creating_a_claim(tmp_path):
    identity = "Example Instruments Atlas Series Sputtering Systems are PVD coating tools."
    source = pdf(tmp_path, "category-only", (identity,))

    def reply(payload):
        source_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": source_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [source_ref],
                    "instrument_category": "Sputtering Systems",
                    "category_source": source_ref,
                    "claims": [],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"category": source}, model=FixtureModel(reply)
    ).assignments

    assert assignment.identity_citations
    assert assignment.terms == ()
    assert assignment.claims == ()
    assert assignment.publication_queries[0] == "Sputtering instrument category research"
    assert assignment.institution_queries[0] == "Sputtering laboratory research India"
    assert (
        "source-quoted instrument category may be used as a broad search seed"
        in assignment.render()
    )


def test_instrument_category_stays_first_with_documented_application_terms(tmp_path):
    identity = "Example Instruments Atlas Series Sputtering Systems are PVD coating tools."
    source = pdf(tmp_path, "category-and-application", (identity,))

    def reply(payload):
        source_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": source_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [source_ref],
                    "instrument_category": "Sputtering Systems",
                    "category_source": source_ref,
                    "claims": [
                        claim(
                            payload,
                            "PVD coating",
                            "application",
                            "documented",
                            identity,
                        )
                    ],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"category-and-application": source}, model=FixtureModel(reply)
    ).assignments

    assert assignment.publication_queries[0] == "PVD coating research applications"
    assert assignment.institution_queries[0] == "PVD coating laboratory research India"
    assert "PVD coating research applications" in assignment.publication_queries
    assert all(term.term.casefold() != "sputtering" for term in assignment.terms)


def test_family_heading_category_seed_recovers_core_category_from_exact_quote(tmp_path):
    heading = "Atlas Series\nSputtering Systems"
    identity = "Example Instruments Atlas Series Sputtering Systems are PVD coating tools."
    source = pdf(tmp_path, "family-heading-category", (heading, identity))

    def reply(payload):
        family_source = citation(payload, heading)
        identity_source = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_source,
                    "product_family": "Atlas Series Sputtering Systems",
                    "family_sources": [family_source],
                    "instrument_category": "PVD coating tools",
                    "category_source": identity_source,
                    "claims": [
                        claim(
                            payload,
                            "PVD coating",
                            "application",
                            "documented",
                            identity,
                        )
                    ],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"family-heading-category": source}, model=FixtureModel(reply)
    ).assignments

    assert assignment.publication_queries[0] == "PVD coating research applications"
    assert assignment.institution_queries[0] == "PVD coating laboratory research India"
    assert "PVD coating research applications" in assignment.publication_queries
    assert all(term.term.casefold() != "sputtering" for term in assignment.terms)


def test_optional_qualifier_and_contradictory_sources_block_unqualified_search_terms(tmp_path):
    first = pdf(tmp_path, "catalogue", (IDENTITY, OPTIONAL, METHOD))
    second = pdf(tmp_path, "notice", (NEGATIVE,))
    truncated_quote = "grazing-incidence diffraction"

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(payload, truncated_quote, "method", "documented", truncated_quote),
                        claim(payload, truncated_quote, "method", "optional", OPTIONAL),
                        claim(payload, truncated_quote, "method", "excluded", NEGATIVE),
                        claim(payload, "Powder X-ray diffraction", "method", "documented", METHOD),
                    ],
                    supplement=NEGATIVE,
                )
            ]
        }

    result = interpret_product_documents(
        {"catalogue": first, "notice": second}, model=FixtureModel(reply)
    )
    (assignment,) = result.assignments
    assert result.rejected_claims == {"unresolved_capability_qualifier": 1}
    assert len(assignment.disputed_claims) == 2
    assert {row.source.excerpt for row in assignment.disputed_claims} == {OPTIONAL, NEGATIVE}
    assert all(
        row.evidence_verification == VerificationState.DISPUTED
        for row in assignment.disputed_claims
    )
    assert all(truncated_quote not in query for query in assignment.publication_queries)
    assert assignment.terms[0].term == "Powder X-ray diffraction"


def test_shared_document_requires_explicit_family_scope_in_claim_quote(tmp_path):
    unscoped = "Magnetron sputtering is described here without a family label."
    scoped = "The Nova Series supports thermal evaporation for deposition."
    source = pdf(tmp_path, "multi-catalogue", (IDENTITY, METHOD, SECOND_IDENTITY, unscoped, scoped))

    def reply(payload):
        nova_id = citation(payload, SECOND_IDENTITY)
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, "magnetron sputtering", "method", "documented", unscoped)],
                ),
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": nova_id,
                    "product_family": "Nova Series",
                    "family_sources": [nova_id],
                    "instrument_category": "coating chamber",
                    "category_source": nova_id,
                    "claims": [
                        claim(payload, "thermal evaporation", "method", "documented", scoped)
                    ],
                },
            ]
        }

    result = interpret_product_documents(
        {"mixed": source}, model=FixtureModel(reply), family_hint="Nova Series"
    )
    (assignment,) = result.assignments
    assert assignment.product_family == "Nova Series"
    assert "thermal evaporation" in assignment.publication_queries[0]
    assert result.rejected_claims == {"out_of_requested_scope": 1}
    no_hint = interpret_product_documents({"mixed": source}, model=FixtureModel(reply))
    assert len(no_hint.assignments) == 2
    assert no_hint.assignments[0].publication_queries == (
        "X-ray diffractometer instrument category research",
    )
    assert all(
        "magnetron sputtering" not in query for query in no_hint.assignments[0].publication_queries
    )
    assert no_hint.rejected_claims == {"ambiguous_product_scope": 1}


def test_search_directions_preserve_unconfirmed_configuration_and_filter_comparisons(tmp_path):
    comparison = "For comparison, laser ablation is a different sample treatment method."
    module = "The Nano-stage supports grazing-incidence diffraction on thin films."
    optional = "The Atlas can be also fitted with a neutron scattering stage."
    doc = pdf(tmp_path, "brochure", (IDENTITY, comparison, module, optional))

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(payload, "laser ablation", "method", "documented", comparison),
                        claim(
                            payload, "grazing-incidence diffraction", "method", "optional", module
                        ),
                        claim(payload, "neutron scattering", "method", "optional", optional),
                    ],
                )
            ]
        }

    result = interpret_product_documents({"brochure": doc}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    assert result.rejected_claims == {"comparison_or_background_only": 1}
    by_term = {term.term: term for term in assignment.terms}
    assert set(by_term) == {"grazing-incidence diffraction", "neutron scattering"}
    assert by_term["grazing-incidence diffraction"].status == ClaimStatus.DOCUMENTED
    assert "needs confirmation" in by_term["grazing-incidence diffraction"].configuration_dependency
    assert by_term["neutron scattering"].status == ClaimStatus.OPTIONAL
    assert by_term["neutron scattering"].configuration_dependency == optional
    assert all(term.conditional for term in by_term.values())


@pytest.mark.parametrize("include_heading", [False, True])
def test_application_heading_prevents_method_claim_and_contextual_method_is_withheld(
    tmp_path, include_heading
):
    application_quote = "Sputter deposition"
    application_source = pdf(
        tmp_path,
        "application-list",
        (IDENTITY, *(("APPLICATION",) if include_heading else ()), "Sputter deposition"),
    )
    orientation = (
        "Sputter up can be useful for evaporative\n"
        "methods and reducing dust, while sputter down eliminates shadowing."
    )
    orientation_source = pdf(tmp_path, "orientation", (IDENTITY, orientation))

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "Sputter deposition",
                            "method",
                            "documented",
                            application_quote,
                        )
                    ],
                    supplement=None,
                ),
            ]
        }

    result = interpret_product_documents(
        {"application": application_source}, model=FixtureModel(reply)
    )
    (assignment,) = result.assignments
    (term,) = assignment.terms
    assert term.term == "Sputter deposition"
    expected_kind = "application" if include_heading else "method"
    assert term.kind == expected_kind
    assert term.field == expected_kind
    assert term.source.excerpt == application_quote

    def orientation_reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, "evaporative methods", "method", "documented", orientation)],
                )
            ]
        }

    contextual = interpret_product_documents(
        {"orientation": orientation_source}, model=FixtureModel(orientation_reply)
    )
    (assignment,) = contextual.assignments
    assert not assignment.terms
    assert contextual.rejected_claims == {"contextual_method_reference": 1}


def test_application_heading_downgrades_method_when_citation_spans_layout_blocks(tmp_path):
    application_quote = (
        "APPLICATION\nPerovskite research\nSputter deposition\nTeaching and training"
    )
    source = pdf(
        tmp_path,
        "multi-block-application-list",
        (
            IDENTITY,
            "APPLICATION",
            "Perovskite research",
            "Sputter deposition",
            "Teaching and training",
        ),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "Perovskite research",
                            "application",
                            "documented",
                            application_quote,
                        ),
                        claim(
                            payload,
                            "Sputter deposition",
                            "method",
                            "documented",
                            application_quote,
                        ),
                        claim(
                            payload,
                            "Teaching and training",
                            "application",
                            "documented",
                            application_quote,
                        ),
                    ],
                )
            ]
        }

    result = interpret_product_documents({"application": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    term = next(term for term in assignment.terms if term.term == "Sputter deposition")
    assert term.kind == "application"
    assert term.field == "application"


def test_korvus_style_applications_heading_downgrades_process_like_term_without_column_metadata(
    tmp_path,
):
    application_quote = "Sputter deposition"
    source = source_with_layout(
        tmp_path,
        "korvus-hex-application-list",
        (IDENTITY, "APPLICATIONS", "Sputter deposition"),
    )
    page = source.pages[0]
    unassigned_blocks = tuple(
        block.model_copy(update={"column_index": None}) for block in page.layout_blocks
    )
    source = source.model_copy(
        update={"pages": (page.model_copy(update={"layout_blocks": unassigned_blocks}),)}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "Sputter deposition",
                            "method",
                            "documented",
                            application_quote,
                        )
                    ],
                )
            ]
        }

    result = interpret_product_documents({"brochure": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    (term,) = assignment.terms

    assert term.term == "Sputter deposition"
    assert term.kind == "application"
    assert term.field == "application"
    assert term.source.excerpt == application_quote
    assert term.source.locator == page.locator


def test_uppercase_application_entry_is_not_mistaken_for_a_section_heading(tmp_path):
    term_text = "SPUTTER DEPOSITION"
    source = source_with_layout(
        tmp_path,
        "uppercase-application-entry",
        (IDENTITY, "APPLICATIONS", term_text),
    )
    page = source.pages[0]
    unassigned_blocks = tuple(
        block.model_copy(update={"column_index": None}) for block in page.layout_blocks
    )
    source = source.model_copy(
        update={"pages": (page.model_copy(update={"layout_blocks": unassigned_blocks}),)}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, term_text, "method", "documented", term_text)],
                )
            ]
        }

    result = interpret_product_documents({"brochure": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    (term,) = assignment.terms

    assert term.kind == "application"
    assert term.source.excerpt == term_text
    assert term.source.locator == page.locator


@pytest.mark.parametrize("technical_heading", ["TECHNICAL DETAILS", "Technical details"])
def test_title_case_application_entry_keeps_scope_but_later_method_evidence_survives(
    tmp_path, technical_heading
):
    application_term = "Sputter deposition"
    method_statement = "The HEX system performs sputter deposition using the Fission source."
    source = source_with_layout(
        tmp_path,
        "uppercase-application-and-technical-method",
        (
            IDENTITY,
            "APPLICATIONS",
            application_term,
            technical_heading,
            method_statement,
        ),
    )
    page = source.pages[0]
    unassigned_blocks = tuple(
        block.model_copy(update={"column_index": None}) for block in page.layout_blocks
    )
    source = source.model_copy(
        update={"pages": (page.model_copy(update={"layout_blocks": unassigned_blocks}),)}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "sputter deposition",
                            "method",
                            "documented",
                            method_statement,
                        )
                    ],
                )
            ]
        }

    result = interpret_product_documents({"brochure": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    (term,) = assignment.terms

    assert term.kind == "method"
    assert term.source.excerpt == method_statement


def test_same_term_citations_keep_their_own_section_scope_without_column_metadata(tmp_path):
    application_quote = "Sputter deposition"
    method_quote = "The FISSION source performs sputter deposition."
    source = source_with_layout(
        tmp_path,
        "application-and-method-citations",
        (IDENTITY, "APPLICATIONS", application_quote, "Technical details", method_quote),
    )
    page = source.pages[0]
    unassigned_blocks = tuple(
        block.model_copy(update={"column_index": None}) for block in page.layout_blocks
    )
    source = source.model_copy(
        update={"pages": (page.model_copy(update={"layout_blocks": unassigned_blocks}),)}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload, "sputter deposition", "method", "documented", application_quote
                        ),
                        claim(payload, "sputter deposition", "method", "documented", method_quote),
                    ],
                )
            ]
        }

    result = interpret_product_documents({"brochure": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    claims = [item for item in assignment.claims if item.term == "sputter deposition"]

    assert len(claims) == 2
    application_claim = next(item for item in claims if item.source.excerpt == application_quote)
    method_claim = next(item for item in claims if item.source.excerpt == method_quote)
    assert application_claim.kind == "application"
    assert application_claim.source.locator == page.locator
    assert method_claim.kind == "method"
    assert method_claim.source.locator == page.locator


@pytest.mark.parametrize(
    ("source_term", "citation_quote", "expected_source_excerpt"),
    [
        ("Sputter\u00addeposition", "Sputter deposition", "Sputter\u00addeposition"),
        ("Sputter deposition", "Sputter\u00addeposition", "Sputter deposition"),
    ],
)
def test_application_heading_soft_hyphen_normalization_preserves_source_quote(
    tmp_path, source_term, citation_quote, expected_source_excerpt
):
    source = source_with_layout(
        tmp_path,
        "soft-hyphen-application-heading",
        (IDENTITY, "APPLICATIONS", source_term),
    )
    page = source.pages[0]
    page = page.model_copy(update={"text": "\n".join((IDENTITY, "APPLICATIONS", source_term))})
    unassigned_blocks = tuple(
        block.model_copy(update={"column_index": None}) for block in page.layout_blocks
    )
    page = page.model_copy(update={"layout_blocks": unassigned_blocks})
    source = source.model_copy(update={"pages": (page,)})

    def reply(payload):
        application_window = next(
            item for item in payload["source_windows"] if "APPLICATIONS" in item["text"]
        )
        return {
            "products": [
                atlas(
                    payload,
                    [
                        {
                            "term": "Sputter deposition",
                            "kind": "method",
                            "status": "documented",
                            "citation": {
                                "source_ref": application_window["source_ref"],
                                "quote": citation_quote,
                            },
                        }
                    ],
                )
            ]
        }

    result = interpret_product_documents({"brochure": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    (term,) = assignment.terms

    assert term.kind == "application"
    assert term.source.excerpt == expected_source_excerpt
    assert term.source.locator == page.locator


def test_layout_prompt_keeps_compact_heading_and_column_scope(tmp_path):
    magnetron = "FISSION MAGNETRON SPUTTERING SOURCE"
    power_menu = "The sources can be used with DC, RF, pulsed DC or HIPIMS power supplies."
    ebeam = "TAU E-BEAM EVAPORATOR (METALS)"
    metal_scope = "Mini E-beam evaporators are ideal for deposition of metals."
    thermal = "THERMAL EVAPORATION SOURCE"
    thermal_scope = "Thermal evaporation sources are used for basic thin film deposition."
    path = tmp_path / "multi-column-catalogue.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=900, height=600)
        left_column = (
            (40, IDENTITY),
            (100, magnetron),
            (125, power_menu),
            (175, ebeam),
            (200, metal_scope),
        )
        for y, line in left_column:
            page.insert_text((40, y), line, fontsize=9)
        for y, line in ((100, thermal), (125, thermal_scope)):
            page.insert_text((500, y), line, fontsize=9)
        document.save(path)
    source = extract_document(path)

    def reply(payload):
        rows = payload["source_windows"]
        text_rows = [row for row in rows if magnetron in row["text"]]
        assert text_rows
        row = text_rows[0]
        assert all(
            text in row["text"] for text in (power_menu, ebeam, metal_scope, thermal, thermal_scope)
        )
        headings = {column: values for column, values in row["layout_columns"]}
        assert magnetron in headings[0]
        assert ebeam in headings[0]
        assert thermal in headings[1]
        assert row["text"].count(power_menu) == 1
        assert row["text"].count(thermal_scope) == 1
        power_column = next(
            column for column, values in row["layout_columns"] if magnetron in values
        )
        thermal_column = next(
            column for column, values in row["layout_columns"] if thermal in values
        )
        assert power_column != thermal_column
        return {"products": [atlas(payload, [])]}

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    assert result.coverage.prompt_bytes <= 60_000
    assert result.coverage.included_pages == 1
    assert result.coverage.sent_windows == result.coverage.total_windows

    flat_source = source.model_copy(
        update={
            "pages": tuple(page.model_copy(update={"layout_blocks": ()}) for page in source.pages)
        }
    )
    flat_model = FixtureModel(lambda payload: {"products": [atlas(payload, [])]})
    interpret_product_documents({"flat": flat_source}, model=flat_model)
    flat_rows = json.loads(flat_model.calls[0][-1].content)["source_windows"]
    assert all("layout_columns" not in row for row in flat_rows)
    assert any(magnetron in row["text"] and power_menu in row["text"] for row in flat_rows)


def test_method_definitions_are_not_performed_work_and_source_menu_is_not_core(tmp_path):
    performed = "The Atlas Series performs powder X-ray diffraction on crystalline samples."
    attributed = "Magnetron sputtering is a method the Atlas Series performs on coated samples."
    optional = "The Atlas Series can be fitted with an optional electron-beam evaporation module."
    fission = "FISSION MAGNETRON SPUTTERING SOURCE"
    magnetron = "The Fission magnetron sputtering source deposits thin films on substrates."
    tau = "TAU E-BEAM EVAPORATOR (METALS)"
    generic_definition = "Electron-beam evaporation is a direct heating evaporation method"
    generic_thermal_definition = (
        "Thermal evaporation sources are used for basic thin film deposition processes."
    )
    source = pdf(
        tmp_path,
        "source-menu",
        (IDENTITY, performed, attributed, optional),
        (fission, magnetron, tau, generic_definition, generic_thermal_definition),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "powder X-ray diffraction",
                            "method",
                            "documented",
                            performed,
                        ),
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            attributed,
                        ),
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            magnetron,
                        ),
                        claim(
                            payload,
                            "electron-beam evaporation",
                            "method",
                            "documented",
                            generic_definition,
                        ),
                        claim(
                            payload,
                            "electron-beam evaporation",
                            "method",
                            "optional",
                            optional,
                        ),
                        claim(
                            payload,
                            "thermal evaporation",
                            "method",
                            "documented",
                            generic_thermal_definition,
                        ),
                        claim(payload, "metals", "material", "documented", tau),
                    ],
                )
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    methods = {claim.term: claim for claim in assignment.claims}
    assert methods["powder X-ray diffraction"].status == ClaimStatus.DOCUMENTED
    assert methods["powder X-ray diffraction"].configuration_dependency is None
    magnetron_claims = [
        claim for claim in assignment.claims if claim.term == "magnetron sputtering"
    ]
    assert len(magnetron_claims) == 2
    assert any(
        claim.source.excerpt == attributed and claim.configuration_dependency is None
        for claim in magnetron_claims
    )
    assert any(
        claim.source.excerpt == magnetron
        and "specific configuration needs confirmation" in claim.configuration_dependency
        for claim in magnetron_claims
    )
    assert methods["electron-beam evaporation"].status == ClaimStatus.OPTIONAL
    assert methods["electron-beam evaporation"].configuration_dependency == optional
    assert not any(
        claim.kind == "method" and claim.source.excerpt == generic_definition
        for claim in assignment.claims
    )
    assert not any(
        claim.kind == "method" and claim.source.excerpt == generic_thermal_definition
        for claim in assignment.claims
    )
    assert result.rejected_claims["generic_method_definition"] == 2


def test_tau_and_orca_tables_scope_capabilities_to_configuration(tmp_path):
    identity = "Korvus Technology HEX Series is a physical vapour deposition system."
    base_capability = "The HEX Series has an open-frame architecture."
    generic_definition = "Electron-beam evaporation is a direct heating evaporation method."
    tau_caption = "Co-evaporation of up to 4 materials"
    sibling_tau_caption = (
        "TAU co-evaporation of up to 4 materials may require another source configuration."
    )
    unknown_tau_caption = "Co-evaporation of up to 4 materials was not reported."
    excluded_tau_caption = (
        "Co-evaporation of up to 4 materials is not supported on this configuration."
    )
    orca_temperature_quote = "Temperature Range\n50-600o C"
    orca_table_quote = "Crucible Volume\n5cc-15cc\nTemperature Range\n50-600o C"
    orca_table_block_text = "Crucible Volume | 5cc-15cc\nTemperature Range | 50-600o C"
    pages = tuple(
        (identity, base_capability)
        if index == 0
        else (
            generic_definition,
            tau_caption,
            sibling_tau_caption,
            unknown_tau_caption,
            excluded_tau_caption,
        )
        if index == 8
        else (orca_temperature_quote, orca_table_quote)
        if index == 10
        else ("brochure page",)
        for index in range(11)
    )
    source = source_with_layout_pages(tmp_path, "module-table-configuration", pages)
    p9 = source.pages[8].model_copy(
        update={
            "page_width": 1190.55,
            "page_height": 841.89,
            "layout_blocks": (
                DocumentLayoutBlock(
                    block_id="tau-heading",
                    block_index=0,
                    block_type="text",
                    locator="p9-b4",
                    text="TAU E-BEAM EVAPORATOR (METALS)",
                    bbox=(211.7, 138.8, 368.7, 171.2),
                    column_index=1,
                ),
                DocumentLayoutBlock(
                    block_id="tau-caption",
                    block_index=1,
                    block_type="text",
                    locator="p9-b50",
                    text=tau_caption,
                    bbox=(669.3, 744.2, 737.7, 763.1),
                    column_index=1,
                ),
                DocumentLayoutBlock(
                    block_id="tau-table",
                    block_index=2,
                    block_type="table_candidate",
                    locator="p9-b53",
                    text="TAU-4 | Pockets | 4 | Co-evaporation | Yes",
                    bbox=(989.8, 642.5, 1160.6, 758.3),
                    table_rows=((None, "TAU-4"), ("Pockets", "4"), ("Co-evaporation", "Yes")),
                ),
                DocumentLayoutBlock(
                    block_id="tau-definition",
                    block_index=3,
                    block_type="text",
                    locator="p9-definition",
                    text=generic_definition,
                    bbox=(626.5, 140.4, 789.4, 243.0),
                    column_index=3,
                ),
                DocumentLayoutBlock(
                    block_id="tau-body-prose",
                    block_index=4,
                    block_type="text",
                    locator="p9-b21",
                    text=(
                        "The TAU evaporator is a mini source, which places the evaporation "
                        "material at a high voltage relative to the heated emission filament."
                    ),
                    bbox=(626.5, 385.7, 789.3, 475.3),
                    column_index=3,
                ),
                DocumentLayoutBlock(
                    block_id="tau-sibling-callout",
                    block_index=5,
                    block_type="text",
                    locator="p9-sibling-callout",
                    text=sibling_tau_caption,
                    bbox=(626.5, 500.0, 789.3, 530.0),
                    column_index=3,
                ),
                DocumentLayoutBlock(
                    block_id="tau-excluded-callout",
                    block_index=6,
                    block_type="text",
                    locator="p9-excluded-callout",
                    text=excluded_tau_caption,
                    bbox=(669.3, 744.2, 737.7, 780.0),
                    column_index=1,
                ),
                DocumentLayoutBlock(
                    block_id="tau-unknown-callout",
                    block_index=7,
                    block_type="text",
                    locator="p9-unknown-callout",
                    text=unknown_tau_caption,
                    bbox=(669.3, 690.0, 737.7, 725.0),
                    column_index=1,
                ),
            ),
        }
    )
    assert _source_module_configuration_evidence(
        p9, "co-evaporation of up to 4 materials", tau_caption, "capability"
    ) == (
        _TAU_COEVAP_CONFIGURATION,
        "p9-b50; TAU-4 table p9-b53 (Pockets: 4; Co-evaporation: Yes)",
    )
    missing_tau_callout = p9.model_copy(
        update={
            "layout_blocks": tuple(
                block
                for block in p9.layout_blocks
                if block.locator not in {"p9-b50", "p9-excluded-callout", "p9-unknown-callout"}
            )
        }
    )
    assert (
        _source_module_configuration_evidence(
            missing_tau_callout,
            "co-evaporation of up to 4 materials",
            tau_caption,
            "capability",
        )
        is None
    )
    duplicate_tau_table = DocumentLayoutBlock(
        block_id="tau-table-duplicate",
        block_index=4,
        block_type="table_candidate",
        locator="p9-b54",
        text="TAU-4 | Pockets | 4 | Co-evaporation | Yes",
        bbox=(1000.0, 642.5, 1165.0, 758.3),
        table_rows=((None, "TAU-4"), ("Pockets", "4"), ("Co-evaporation", "Yes")),
    )
    duplicate_tau_page = p9.model_copy(
        update={"layout_blocks": (*p9.layout_blocks, duplicate_tau_table)}
    )
    assert (
        _source_module_configuration_evidence(
            duplicate_tau_page,
            "co-evaporation of up to 4 materials",
            tau_caption,
            "capability",
        )
        is None
    )
    unrelated_tau_table = DocumentLayoutBlock(
        block_id="tau-table-unrelated",
        block_index=4,
        block_type="table_candidate",
        locator="p9-unrelated-table",
        text="TAU-4 | Pockets | 4 | Co-evaporation | Yes",
        bbox=(989.8, 300.0, 1160.6, 400.0),
        table_rows=((None, "TAU-4"), ("Pockets", "4"), ("Co-evaporation", "Yes")),
    )
    unrelated_tau_page = p9.model_copy(
        update={
            "layout_blocks": tuple(block for block in p9.layout_blocks if block.locator != "p9-b53")
            + (unrelated_tau_table,)
        }
    )
    assert (
        _source_module_configuration_evidence(
            unrelated_tau_page,
            "co-evaporation of up to 4 materials",
            tau_caption,
            "capability",
        )
        is None
    )
    wrong_column_callout = p9.model_copy(
        update={
            "layout_blocks": tuple(
                block.model_copy(update={"column_index": 2}) if block.locator == "p9-b50" else block
                for block in p9.layout_blocks
            )
        }
    )
    assert (
        _source_module_configuration_evidence(
            wrong_column_callout,
            "co-evaporation of up to 4 materials",
            tau_caption,
            "capability",
        )
        is None
    )
    p11 = source.pages[10].model_copy(
        update={
            "page_width": 1190.55,
            "page_height": 841.89,
            "layout_blocks": (
                DocumentLayoutBlock(
                    block_id="orca-label",
                    block_index=0,
                    block_type="text",
                    locator="p11-b1",
                    text="ORCA",
                    bbox=(31.4, 51.8, 233.6, 131.8),
                    column_index=0,
                ),
                DocumentLayoutBlock(
                    block_id="orca-title",
                    block_index=1,
                    block_type="text",
                    locator="p11-b2",
                    text="ORGANIC EVAPORATION SOURCE",
                    bbox=(264.4, 65.2, 543.6, 121.8),
                    column_index=1,
                ),
                DocumentLayoutBlock(
                    block_id="orca-temperature-row",
                    block_index=2,
                    block_type="text",
                    locator="p11-b36",
                    text=orca_temperature_quote,
                    bbox=(292.7, 639.9, 419.3, 650.4),
                    column_index=1,
                ),
                DocumentLayoutBlock(
                    block_id="orca-table",
                    block_index=3,
                    block_type="table_candidate",
                    locator="p11-b47",
                    text=orca_table_block_text,
                    bbox=(288.5, 621.9, 473.0, 698.4),
                    table_rows=(
                        ("Crucible Volume", "5cc-15cc"),
                        ("Temperature Range", "50-600o C"),
                    ),
                ),
            ),
        }
    )
    sample_stage_table = DocumentLayoutBlock(
        block_id="sample-stage-table",
        block_index=2,
        block_type="table_candidate",
        locator="p11-sample-stage-table",
        text=orca_table_block_text,
        bbox=(680.0, 621.9, 865.0, 698.4),
        table_rows=(
            ("Crucible Volume", "5cc-15cc"),
            ("Temperature Range", "50-600o C"),
        ),
    )
    sample_stage_page = p11.model_copy(
        update={"layout_blocks": (*p11.layout_blocks[:2], sample_stage_table)}
    )
    assert (
        _source_module_configuration_evidence(
            sample_stage_page, "50-600o C", orca_table_quote, "capability"
        )
        is None
    )
    source = source.model_copy(update={"pages": (*source.pages[:8], p9, source.pages[9], p11)})

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(
                            payload,
                            "open-frame architecture",
                            "capability",
                            "documented",
                            base_capability,
                        ),
                        claim(
                            payload,
                            "electron-beam evaporation",
                            "method",
                            "documented",
                            generic_definition,
                        ),
                        claim(
                            payload,
                            "co-evaporation of up to 4 materials",
                            "capability",
                            "documented",
                            tau_caption,
                        ),
                        claim(
                            payload,
                            "co-evaporation of up to 4 materials",
                            "capability",
                            "documented",
                            sibling_tau_caption,
                        ),
                        claim(
                            payload,
                            "50-600o C",
                            "capability",
                            "documented",
                            orca_table_quote,
                        ),
                    ],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    tau_claims = [
        item for item in assignment.claims if item.term == "co-evaporation of up to 4 materials"
    ]
    matching_tau_claim = next(item for item in tau_claims if item.source.excerpt == tau_caption)
    sibling_tau_claim = next(
        item for item in tau_claims if item.source.excerpt == sibling_tau_caption
    )
    claims = {item.term: item for item in assignment.claims if item.term != tau_claims[0].term}
    assert "electron-beam evaporation" not in claims
    assert result.rejected_claims["generic_method_definition"] == 1
    assert "p9-b50" in matching_tau_claim.source.locator
    assert matching_tau_claim.status == ClaimStatus.OPTIONAL
    assert matching_tau_claim.configuration_dependency == _TAU_COEVAP_CONFIGURATION
    assert sibling_tau_claim.status == ClaimStatus.DISPUTED
    assert "p9-b50" not in sibling_tau_claim.source.locator
    tau_source_locator = matching_tau_claim.source.locator
    assert "p9-b50" in tau_source_locator
    assert "p9-b53" in tau_source_locator
    assert "Pockets: 4" in tau_source_locator
    assert "Co-evaporation: Yes" in tau_source_locator
    assert "four-material co-evaporation research capabilities" in (assignment.publication_queries)
    assert all("tau-4" not in query.casefold() for query in assignment.publication_queries)
    assert claims["50-600o C"].source.locator == "p11-b47"
    assert claims["50-600o C"].configuration_dependency == (
        "Availability for a specific configuration needs confirmation."
    )
    assert claims["open-frame architecture"].configuration_dependency is None

    def excluded_reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(
                            payload,
                            "co-evaporation of up to 4 materials",
                            "capability",
                            "excluded",
                            excluded_tau_caption,
                        )
                    ],
                }
            ]
        }

    excluded_result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(excluded_reply)
    )
    (excluded_assignment,) = excluded_result.assignments
    excluded_claim = next(
        claim
        for claim in excluded_assignment.claims
        if claim.term == "co-evaporation of up to 4 materials"
    )
    assert excluded_claim.status == ClaimStatus.EXCLUDED
    assert excluded_claim.source.excerpt == excluded_tau_caption
    assert "p9-b53" not in excluded_claim.source.locator

    def unknown_reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(
                            payload,
                            "co-evaporation of up to 4 materials",
                            "capability",
                            "unknown",
                            unknown_tau_caption,
                        )
                    ],
                }
            ]
        }

    unknown_result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(unknown_reply)
    )
    (unknown_assignment,) = unknown_result.assignments
    unknown_claim = next(
        claim
        for claim in unknown_assignment.claims
        if claim.term == "co-evaporation of up to 4 materials"
    )
    assert unknown_claim.status == ClaimStatus.UNKNOWN
    assert unknown_claim.source.excerpt == unknown_tau_caption
    assert "p9-b53" not in unknown_claim.source.locator


def test_orca_temperature_table_quote_resolves_through_production_extraction(tmp_path):
    path = tmp_path / "orca-production-table.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=1190.55, height=841.89)
        page.insert_text((31, 90), "ORCA", fontsize=70)
        page.insert_text((264, 72), "ORGANIC EVAPORATION SOURCE", fontsize=12)

        def draw_table(left, right):
            verticals = (left, left + (right - left) / 2, right)
            horizontals = (621.9, 641.0, 660.0, 679.0, 698.4)
            for x in verticals:
                page.draw_line((x, horizontals[0]), (x, horizontals[-1]), width=1)
            for y in horizontals:
                page.draw_line((left, y), (right, y), width=1)
            rows = (
                ("Crucible Volume", "5cc-15cc"),
                ("Temperature Range", "50-600o C"),
                ("Thermocouple", "type K"),
                ("Power Supply", "DC"),
            )
            for index, (label, value) in enumerate(rows):
                page.insert_text((verticals[0] + 2, horizontals[index] + 14), label, fontsize=9)
                page.insert_text((verticals[1] + 2, horizontals[index] + 14), value, fontsize=9)

        draw_table(288.5, 473.0)
        draw_table(680.0, 865.0)
        document.save(path)

    extraction = extract_document(path)
    source_page = extraction.pages[0]
    quote = "Crucible Volume 5cc-15cc Temperature Range 50-600o C"
    table = next(
        block
        for block in source_page.layout_blocks
        if block.block_type == "table_candidate"
        and block.bbox is not None
        and (block.bbox[0] + block.bbox[2]) / 2 < source_page.page_width / 2
    )
    expected = "Availability for a specific configuration needs confirmation."

    assert _exact_layout_quote_locator(source_page, quote) == table.locator
    assert _source_module_configuration_evidence(source_page, "50-600o C", quote, "capability") == (
        expected,
        table.locator,
    )

    sample_stage_only = source_page.model_copy(
        update={
            "layout_blocks": tuple(
                block for block in source_page.layout_blocks if block.locator != table.locator
            )
        }
    )
    assert (
        _source_module_configuration_evidence(sample_stage_only, "50-600o C", quote, "capability")
        is None
    )


def test_module_scoped_numeric_capabilities_keep_configuration_uncertainty(tmp_path):
    identity = IDENTITY
    co_evaporation = "Co-evaporation\nof up to 4 materials"
    orca_temperature = "Temperature Range\n50-600o C"
    global_capability = "The HEX system supports high-vacuum operation."
    source = source_with_layout_pages(
        tmp_path,
        "module-scoped-capability-ranges",
        (
            (identity,),
            (
                "TAU E-BEAM EVAPORATOR (METALS)",
                "Co-evaporation",
                "of up to 4 materials",
            ),
            (
                "ORCA ORGANIC MATERIAL DEPOSITION SOURCE",
                "Temperature Range",
                "50-600o C",
            ),
            (global_capability,),
        ),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "co-evaporation of up to 4 materials",
                            "capability",
                            "documented",
                            co_evaporation,
                        ),
                        claim(
                            payload,
                            "50-600o C",
                            "capability",
                            "documented",
                            orca_temperature,
                        ),
                        claim(
                            payload,
                            "high-vacuum operation",
                            "capability",
                            "documented",
                            global_capability,
                        ),
                    ],
                )
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    claims_by_term = {item.term: item for item in assignment.claims}

    assert claims_by_term["co-evaporation of up to 4 materials"].source.excerpt == co_evaporation
    assert (
        claims_by_term["co-evaporation of up to 4 materials"].configuration_dependency
        == "Availability for a specific configuration needs confirmation."
    )
    assert claims_by_term["50-600o C"].source.excerpt == orca_temperature
    assert (
        claims_by_term["50-600o C"].configuration_dependency
        == "Availability for a specific configuration needs confirmation."
    )
    assert claims_by_term["high-vacuum operation"].configuration_dependency is None


def test_named_deposition_module_emits_scoped_method_and_material_claims(tmp_path):
    module_statement = (
        "The named sputtering module deposits dielectric films on substrates by "
        "magnetron sputtering."
    )
    source = pdf(
        tmp_path,
        "module-method-material",
        (IDENTITY,),
        ("ALPHA SPUTTERING SOURCE", module_statement, "BETA EVAPORATION MODULE"),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            module_statement,
                        ),
                        claim(
                            payload,
                            "dielectric films",
                            "material",
                            "documented",
                            module_statement,
                        ),
                    ],
                )
            ]
        }

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model)
    (assignment,) = result.assignments
    terms = {term.term: term for term in assignment.terms}

    assert terms["magnetron sputtering"].kind == "method"
    assert terms["magnetron sputtering"].source.excerpt == module_statement
    assert (
        "specific configuration needs confirmation"
        in terms["magnetron sputtering"].configuration_dependency
    )
    assert terms["dielectric films"].kind == "material"
    assert terms["dielectric films"].source.excerpt == module_statement
    assert "separate method and material claims" in model.calls[0][0].content


def test_catalogue_assignment_covers_applications_methods_materials_and_scope(tmp_path):
    identity = "Example Instruments Atlas Series is a thin-film deposition system."
    application_quote = "APPLICATION\nPerovskite research\nSputter deposition"
    magnetron_statement = "The Alpha source deposits dielectric films by magnetron sputtering."
    independent_magnetron_statement = (
        "The Atlas chamber also performs magnetron sputtering on coated substrates."
    )
    thermal_statement = (
        "The optional TES thermal boat source deposits metals and polymers by thermal evaporation."
    )
    plasma_statement = "A plasma pre-cleaning treatment prepares substrates before coating."
    source = pdf(
        tmp_path,
        "catalogue-coverage",
        (identity,),
        (
            *application_quote.splitlines(),
            "ALPHA SOURCE",
            magnetron_statement,
            "TES THERMAL BOAT SOURCE",
            thermal_statement,
            "PLATFORM METHOD",
            independent_magnetron_statement,
            "PLASMA PRE-CLEANING",
            plasma_statement,
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "thin-film deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(
                            payload,
                            "Perovskite research",
                            "application",
                            "documented",
                            application_quote,
                        ),
                        claim(
                            payload,
                            "Sputter deposition",
                            "method",
                            "documented",
                            application_quote,
                        ),
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            magnetron_statement,
                        ),
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            independent_magnetron_statement,
                        ),
                        claim(
                            payload,
                            "dielectric films",
                            "material",
                            "documented",
                            magnetron_statement,
                        ),
                        claim(
                            payload,
                            "thermal evaporation",
                            "method",
                            "optional",
                            thermal_statement,
                        ),
                        claim(
                            payload,
                            "metals and polymers",
                            "material",
                            "optional",
                            thermal_statement,
                        ),
                        claim(
                            payload,
                            "plasma pre-cleaning",
                            "method",
                            "documented",
                            plasma_statement,
                        ),
                    ],
                }
            ]
        }

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model)
    (assignment,) = result.assignments
    terms = {term.term: term for term in assignment.terms}

    assert terms["Sputter deposition"].kind == "application"
    assert terms["Perovskite research"].kind == "application"
    assert terms["magnetron sputtering"].kind == "method"
    magnetron_claims = [
        claim for claim in assignment.claims if claim.term == "magnetron sputtering"
    ]
    assert len(magnetron_claims) == 2
    assert any(
        claim.source.excerpt == magnetron_statement
        and "specific configuration needs confirmation" in (claim.configuration_dependency or "")
        for claim in magnetron_claims
    )
    assert any(
        claim.source.excerpt == independent_magnetron_statement
        and claim.configuration_dependency is None
        for claim in magnetron_claims
    )
    assert terms["dielectric films"].kind == "material"
    assert terms["dielectric films"].source.excerpt == magnetron_statement
    assert "specific configuration needs confirmation" in (
        terms["dielectric films"].configuration_dependency or ""
    )
    assert terms["thermal evaporation"].status == ClaimStatus.OPTIONAL
    assert terms["thermal evaporation"].configuration_dependency == thermal_statement
    assert terms["metals and polymers"].kind == "material"
    assert terms["metals and polymers"].status == ClaimStatus.OPTIONAL
    assert terms["plasma pre-cleaning"].kind == "method"
    assert terms["plasma pre-cleaning"].configuration_dependency is None
    assert "Scientific techniques" not in assignment.unknown_capabilities
    assert "Relevant materials" not in assignment.unknown_capabilities
    assert "magnetron sputtering experimental methods" in assignment.publication_queries
    assert "thermal evaporation experimental methods" in assignment.publication_queries
    assert "plasma pre-cleaning experimental methods" in assignment.publication_queries
    instructions = model.calls[0][0].content
    assert "Partial coverage is acceptable" in instructions
    assert "scientifically useful research scope" in instructions
    assert "APPLICATION or APPLICATIONS heading" in instructions


def test_korvus_method_and_module_claims_get_bounded_publication_and_institution_queries(tmp_path):
    identity = "Korvus Technology HEX is a physical vapour deposition system."
    fission_heading = "FISSION MAGNETRON SPUTTERING SOURCE"
    fission_method = (
        "The Fission magnetron sputtering source enables magnetron sputtering of metal, "
        "dielectric and semiconductor films."
    )
    tau_heading = "TAU E-BEAM EVAPORATOR (METALS)"
    tau_e_beam_quote = (
        "Our high-accuracy mini E-beam evaporators are ideal for ultra-thin film deposition "
        "of metals with reliable process control."
    )
    thermal_method = (
        "The optional TES thermal boat source deposits metals and polymers by thermal evaporation."
    )
    applications = (
        "Perovskite research",
        "Solar cell research",
        "Battery research",
        "Optical coatings",
        "Semiconductor research",
        "Thin film development",
        "Research and development of new coatings",
        "Teaching and training",
        "Display technology research",
        "Materials science research",
    )
    source = source_with_layout(
        tmp_path,
        "korvus-query-coverage",
        (
            identity,
            fission_heading,
            fission_method,
            tau_heading,
            tau_e_beam_quote,
            thermal_method,
            "APPLICATIONS",
            *applications,
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(
                            payload,
                            "magnetron sputtering",
                            "method",
                            "documented",
                            fission_method,
                        ),
                        claim(
                            payload,
                            "FISSION magnetron sputtering source",
                            "capability",
                            "documented",
                            fission_heading,
                        ),
                        claim(
                            payload,
                            "TAU E-BEAM EVAPORATOR",
                            "capability",
                            "documented",
                            tau_heading,
                        ),
                        claim(
                            payload,
                            "thermal evaporation",
                            "method",
                            "optional",
                            thermal_method,
                        ),
                        *(
                            claim(payload, term, "application", "documented", term)
                            for term in applications
                        ),
                    ],
                }
            ]
        }

    result = interpret_product_documents({"korvus": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments

    ultra_thin_application = next(
        claim for claim in assignment.claims if claim.term == "ultra-thin film deposition of metals"
    )
    assert ultra_thin_application.kind == "application"
    assert ultra_thin_application.status == ClaimStatus.OPTIONAL
    assert ultra_thin_application.source.excerpt == tau_e_beam_quote
    e_beam_metal_query = next(
        query for query in assignment.publication_queries if "electron-beam evaporation" in query
    )
    assert "ultra-thin film deposition of metals" in e_beam_metal_query
    assert e_beam_metal_query.endswith("experimental methods")
    assert any(
        "electron-beam evaporation ultra-thin film deposition of metals" in query
        for query in assignment.institution_queries
    )

    assert len(assignment.publication_queries) == len(assignment.institution_queries) == 12
    assert assignment.publication_queries[0] == "magnetron sputtering experimental methods"
    assert "Perovskite research applications" in assignment.publication_queries
    assert "Battery research applications" in assignment.publication_queries
    assert "dielectrics and semiconductors materials research" in assignment.publication_queries
    assert "magnetron sputtering laboratory research India" in assignment.institution_queries
    assert "Solar cell laboratory research India" in assignment.institution_queries
    assert "TAU E-BEAM EVAPORATOR research capabilities" not in assignment.publication_queries
    thermal_claim = next(
        claim for claim in assignment.claims if claim.term == "thermal evaporation"
    )
    assert thermal_claim.status == ClaimStatus.OPTIONAL
    assert thermal_claim.configuration_dependency == thermal_method


def test_omitted_application_heading_entries_are_added_as_cited_applications(tmp_path):
    identity = "Korvus Technology HEX is a physical vapour deposition system."
    method = (
        "The system uses electron-beam evaporation to deposit metals, insulators, and "
        "semiconductors."
    )
    application = "Metallisation of optical components"
    source = source_with_layout(
        tmp_path,
        "omitted-application-coverage",
        (identity, "TAU E-BEAM EVAPORATOR", method, "APPLICATIONS", application),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(payload, "electron-beam evaporation", "method", "documented", method)
                    ],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    app_claim = next(claim for claim in assignment.claims if claim.term == application)
    assert app_claim.kind == "application"
    assert app_claim.status == ClaimStatus.DOCUMENTED
    assert app_claim.source.excerpt == application
    assert app_claim.source.page_number == 1
    assert app_claim.verification_basis == "source_inventory_exact_quote"
    assert f"{application} research applications" in assignment.publication_queries
    assert f"{application} experimental methods" not in assignment.publication_queries
    material_claims = {claim.term: claim for claim in assignment.claims if claim.kind == "material"}
    assert set(material_claims) == {"metals", "insulators", "semiconductors"}
    for material, material_claim in material_claims.items():
        assert material_claim.status == ClaimStatus.OPTIONAL
        assert material_claim.configuration_dependency == (
            "Availability for a specific configuration needs confirmation."
        )
        assert material_claim.source.excerpt == method
        if material == "metals":
            assert f"{material} materials research" not in assignment.publication_queries
        elif material == "semiconductors":
            assert any(
                "insulators and semiconductors materials research" == query
                for query in assignment.publication_queries
            )
        elif material == "insulators":
            assert any(
                "insulators and semiconductors materials research" == query
                for query in assignment.publication_queries
            )
        else:
            assert f"{material} materials research" in assignment.publication_queries
        assert f"{material} experimental methods" not in assignment.publication_queries


def test_repeated_module_methods_and_all_caps_application_entries_keep_module_scope(tmp_path):
    identity = "Korvus Technology HEX is a physical vapour deposition system."
    fission_a = (
        "The Fission source deposits dielectric films by magnetron sputtering and allows "
        "source combinations for metallisation."
    )
    fission_b = "The optional Fission source deposits semiconducting films by magnetron sputtering."
    tau = "The TAU source deposits metals using electron-beam evaporation."
    tes = (
        "The optional TES source enables thermal evaporation of low-temperature organic materials."
    )
    orca = "The optional ORCA source deposits organic materials through organic evaporation."
    applications = (
        "OPTICAL COATINGS",
        "AR COATINGS",
        "OLED DEVICES",
        "TEACHING AND TRAINING",
        "THIN FILM DEVELOPMENT",
        "BATTERY RESEARCH",
        "SOLAR CELLS",
    )
    source = source_with_layout_pages(
        tmp_path,
        "korvus-pages-8-10-layout",
        (
            (
                identity,
                "FISSION MAGNETRON SPUTTERING SOURCE",
                fission_a,
                "FISSION MAGNETRON SPUTTERING SOURCE",
                fission_b,
            ),
            (
                "TAU E-BEAM EVAPORATOR (METALS)",
                tau,
                "TES THERMAL EVAPORATOR (LOW TEMPERATURE)",
                tes,
                "ORCA ORGANIC MATERIAL DEPOSITION SOURCE",
                orca,
            ),
            ("APPLICATIONS", *applications),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(payload, "magnetron sputtering", "method", "documented", fission_a),
                        claim(
                            payload, "source combinations", "capability", "documented", fission_a
                        ),
                    ],
                    "research_directions": [
                        {
                            "direction": "optical dielectric coating stacks",
                            "rationale": "Sputter methods support an exploratory coating "
                            "research query.",
                            "basis_quotes": [citation(payload, fission_a)],
                        }
                    ],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    module_methods = [
        claim
        for claim in assignment.claims
        if claim.kind == "method"
        and claim.term
        in {
            "magnetron sputtering",
            "electron-beam evaporation",
            "thermal evaporation",
            "organic evaporation",
        }
    ]
    assert {claim.term for claim in module_methods} == {
        "magnetron sputtering",
        "electron-beam evaporation",
        "thermal evaporation",
        "organic evaporation",
    }
    magnetron_quotes = {
        claim.source.excerpt for claim in module_methods if claim.term == "magnetron sputtering"
    }
    assert magnetron_quotes == {fission_a, fission_b}
    assert all(
        claim.configuration_dependency
        and (
            "configuration needs confirmation" in claim.configuration_dependency
            or claim.configuration_dependency in {fission_b, tes, orca}
        )
        for claim in module_methods
    )
    assert set(applications) <= {
        claim.term for claim in assignment.claims if claim.kind == "application"
    }
    assert len(assignment.publication_queries) == len(assignment.institution_queries) == 12
    assert assignment.publication_queries[0] == "magnetron sputtering experimental methods"
    assert "OPTICAL COATINGS research applications" in assignment.publication_queries
    assert "OLED DEVICES research applications" in assignment.publication_queries
    assert "metals materials research" not in assignment.publication_queries
    assert any(
        query.casefold() == "battery research applications"
        for query in assignment.publication_queries
    )
    assert not any(
        "research research applications" in query for query in assignment.publication_queries
    )
    assert "dielectrics materials research" in assignment.publication_queries
    assert assignment.research_direction_hypotheses[0].direction == (
        "optical dielectric coating stacks"
    )
    assert "optical dielectric coating stacks scientific research" in (
        assignment.publication_queries
    )
    assert "source combinations research capabilities" not in assignment.publication_queries
    assert "optical dielectric coating stacks" not in omitted_query_terms(assignment)
    assert not any("partial brochure coverage" in warning for warning in result.warnings)
    assert not any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_orca_panel_recovers_optional_oled_application_label_from_layout(tmp_path):
    identity = "Korvus Technology HEX Series is a thin film deposition system."
    lines = (
        identity,
        "ORCA",
        "ORGANIC EVAPORATION SOURCE",
        "The ORCA low-temperature source enables organic evaporation.",
        "SAMPLE STAGE",
        "OLED Devices",
        "Organics\nDeposition\nOLED Devices",
    )
    source = source_with_layout_pages(
        tmp_path,
        "korvus-orca-oled-panel",
        (*(("brochure page",) for _ in range(10)), lines),
    )
    page = source.pages[10]
    blocks = (
        DocumentLayoutBlock(
            block_id="korvus-p11-orca-label",
            block_index=0,
            block_type="text",
            locator="p11-b1",
            text="ORCA",
            bbox=(31, 52, 234, 132),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="korvus-p11-orca-subtitle",
            block_index=1,
            block_type="text",
            locator="p11-b2",
            text="ORGANIC\nEVAPORATION SOURCE",
            bbox=(264, 65, 544, 122),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="korvus-p11-orca-description",
            block_index=2,
            block_type="text",
            locator="p11-b15",
            text="The ORCA low-temperature evaporation source employs active cooling.",
            bbox=(31, 276, 204, 353),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="korvus-p11-sample-stage-heading",
            block_index=3,
            block_type="text",
            locator="p11-b3",
            text="SAMPLE STAGE",
            bbox=(626, 79, 932, 127),
            column_index=2,
        ),
        DocumentLayoutBlock(
            block_id="korvus-p11-sample-stage-oled-decoy",
            block_index=4,
            block_type="text",
            locator="p11-b39",
            text="OLED Devices",
            bbox=(626, 656, 730, 684),
            column_index=2,
        ),
        DocumentLayoutBlock(
            block_id="korvus-p11-orca-oled-caption",
            block_index=5,
            block_type="text",
            locator="p11-b38",
            text="Organics\nDeposition\nOLED Devices",
            bbox=(57, 656, 105, 684),
            column_index=0,
        ),
    )
    source = source.model_copy(
        update={
            "pages": (
                *source.pages[:10],
                page.model_copy(
                    update={
                        "page_width": 900,
                        "page_height": 500,
                        "layout_blocks": blocks,
                    }
                ),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "thin film deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    oled_claims = [
        claim
        for claim in assignment.claims
        if claim.kind == "application" and claim.term.casefold() == "oled devices"
    ]

    assert len(oled_claims) == 1
    (oled_claim,) = oled_claims
    assert oled_claim.source.page_number == 11
    assert oled_claim.source.locator == "p11-b38"
    assert oled_claim.source.excerpt == "Organics\nDeposition\nOLED Devices"
    assert oled_claim.status == ClaimStatus.OPTIONAL
    assert oled_claim.configuration_dependency == (
        "Availability for a specific configuration needs confirmation."
    )
    assert "OLED Devices experimental methods" not in assignment.publication_queries
    assert "OLED Devices research applications" in assignment.publication_queries
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_cluster_application_panel_recovers_bounded_literal_labels(tmp_path):
    identity = "Korvus Technology HEX Series is a thin film deposition system."
    source = source_with_layout_pages(
        tmp_path,
        "korvus-cluster-application-panel",
        (*(("brochure page",) for _ in range(4)), (identity,)),
    )
    page = source.pages[4]
    blocks = (
        DocumentLayoutBlock(
            block_id="cluster-title",
            block_index=0,
            block_type="text",
            locator="p5-b0",
            text="CLUSTER SYSTEMS",
            bbox=(28, 58, 403, 106),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="cluster-application-heading",
            block_index=1,
            block_type="text",
            locator="p5-b1",
            text="Application",
            bbox=(899, 138, 976, 154),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="cluster-application-prose",
            block_index=2,
            block_type="text",
            locator="p5-b4",
            text=(
                "Cluster systems are vital where contamination between material classes "
                "must be avoided."
            ),
            bbox=(899, 164, 1147, 202),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="cluster-perovskite-label",
            block_index=3,
            block_type="text",
            locator="p5-b12",
            text="Perovskite",
            bbox=(993, 291, 1029, 301),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="cluster-semiconductor-label",
            block_index=4,
            block_type="text",
            locator="p5-b14",
            text="Semiconductors",
            bbox=(1098, 375, 1155, 385),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="cluster-oled-label",
            block_index=5,
            block_type="text",
            locator="p5-b16",
            text="OLED",
            bbox=(1007, 466, 1025, 476),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="cluster-caption-outside-application-panel",
            block_index=6,
            block_type="text",
            locator="p5-b17",
            text="Robotic Transfer Arm in Antechamber",
            bbox=(899, 559, 1115, 575),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="unrelated-left-oled-label",
            block_index=7,
            block_type="text",
            locator="p5-b18",
            text="OLED",
            bbox=(100, 291, 118, 301),
            column_index=0,
        ),
    )
    source = source.model_copy(
        update={
            "pages": (
                *source.pages[:4],
                page.model_copy(
                    update={"page_width": 1190, "page_height": 842, "layout_blocks": blocks}
                ),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "thin film deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    applications = {
        claim.term: claim
        for claim in assignment.claims
        if claim.kind == "application" and claim.source.page_number == 5
    }

    assert set(applications) == {"Semiconductors"}
    assert applications["Semiconductors"].source.locator == "p5-b14"
    assert applications["Semiconductors"].source.excerpt == "Semiconductors"
    assert applications["Semiconductors"].status == ClaimStatus.OPTIONAL
    assert applications["Semiconductors"].configuration_dependency == (
        "Availability for a specific configuration needs confirmation."
    )
    hypotheses = {item.direction: item for item in assignment.research_direction_hypotheses}
    assert {"Perovskite research in cluster systems", "OLED research in cluster systems"} <= {
        direction for direction in hypotheses
    }
    oled_basis = hypotheses["OLED research in cluster systems"].basis
    assert [item.source.locator for item in oled_basis] == ["p5-b0", "p5-b16"]
    assert [item.source.excerpt for item in oled_basis] == ["CLUSTER SYSTEMS", "OLED"]
    assert [item.basis_type for item in oled_basis] == ["context", "application"]
    rendered = assignment.render()
    assert "These are exploratory research queries inferred from cited source evidence." in rendered
    assert "Application basis: OLED" in rendered
    assert "Method basis: OLED" not in rendered
    assert "Context basis: cluster systems" in rendered
    assert "Semiconductors research applications" in assignment.publication_queries
    assert "Robotic Transfer Arm in Antechamber" not in hypotheses


def test_fission_panel_recovers_long_distance_material_quote_and_queries(tmp_path):
    identity = "Korvus Technology HEX Series is a thin film deposition system."
    method_quote = (
        "The Fission magnetron sputtering source enables rapid, contaminant-free deposition "
        "of metal or dielectric films."
    )
    material_quote = (
        "The Fission source can be used to sputter all (solid) metals, insulators and "
        "semiconductors."
    )
    source = source_with_layout_pages(
        tmp_path,
        "korvus-fission-material-panel",
        (
            (identity,),
            *(("brochure page",) for _ in range(8)),
            (
                "FISSION",
                "MAGNETRON SPUTTERING SOURCE",
                method_quote,
                material_quote,
            ),
        ),
    )
    page = source.pages[9]
    blocks = (
        DocumentLayoutBlock(
            block_id="fission-label",
            block_index=1,
            block_type="text",
            locator="p10-b1",
            text="FISSION",
            bbox=(621.5, 57.6, 788.5, 107.2),
            column_index=2,
        ),
        DocumentLayoutBlock(
            block_id="sputter-heading",
            block_index=3,
            block_type="text",
            locator="p10-b3",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(807.9, 64.7, 1133.1, 121.3),
            column_index=3,
        ),
        DocumentLayoutBlock(
            block_id="fission-method",
            block_index=9,
            block_type="text",
            locator="p10-b9",
            text=method_quote,
            bbox=(626.5, 302.0, 792.9, 417.6),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="fission-materials",
            block_index=18,
            block_type="text",
            locator="p10-b18",
            text=(
                material_quote
                + " Multiple sources may be used in one system to grow multilayer films."
            ),
            bbox=(626.5, 521.3, 791.4, 585.0),
            column_index=0,
        ),
    )
    source = source.model_copy(
        update={
            "pages": (
                *source.pages[:9],
                page.model_copy(
                    update={
                        "page_width": 1190.55,
                        "page_height": 841.89,
                        "layout_blocks": blocks,
                    }
                ),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "thin film deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    material_claims = {
        claim.term: claim
        for claim in assignment.claims
        if claim.kind == "material" and claim.term in {"metals", "insulators", "semiconductors"}
    }

    assert set(material_claims) == {"metals", "insulators", "semiconductors"}
    for material in ("insulators", "semiconductors"):
        material_claim = material_claims[material]
        assert material_claim.source.page_number == 10
        assert material_claim.source.locator == "p10-b18"
        assert material_quote in " ".join(material_claim.source.excerpt.split())
        assert material_claim.status == ClaimStatus.OPTIONAL
        assert material_claim.configuration_dependency == (
            "Availability for a specific configuration needs confirmation."
        )
        assert material_claim.verification_basis == "source_inventory_exact_quote"
        if material in {"insulators", "semiconductors"}:
            assert any(
                "insulators and semiconductors materials research" == query
                for query in assignment.publication_queries
            )
        else:
            assert f"{material} materials research" in assignment.publication_queries
    assert len(assignment.publication_queries) <= 12
    assert assignment.publication_queries[0].startswith("magnetron sputtering ")
    assert result.coverage_blockers == ()
    assert not any("partial brochure coverage" in warning for warning in result.warnings)


def test_fission_material_quote_does_not_cross_attribute_from_another_panel(tmp_path):
    identity = "Korvus Technology HEX Series is a thin film deposition system."
    method_quote = (
        "The Fission magnetron sputtering source enables rapid deposition of metal films."
    )
    unrelated_quote = (
        "The sample stage can be used to sputter all (solid) metals, insulators and semiconductors."
    )
    source = source_with_layout_pages(
        tmp_path,
        "korvus-fission-material-other-panel",
        (
            (identity,),
            *(("brochure page",) for _ in range(8)),
            (
                "FISSION",
                "MAGNETRON SPUTTERING SOURCE",
                method_quote,
                unrelated_quote,
            ),
        ),
    )
    page = source.pages[9]
    blocks = (
        DocumentLayoutBlock(
            block_id="fission-label",
            block_index=1,
            block_type="text",
            locator="p10-b1",
            text="FISSION",
            bbox=(621.5, 57.6, 788.5, 107.2),
            column_index=2,
        ),
        DocumentLayoutBlock(
            block_id="sputter-heading",
            block_index=3,
            block_type="text",
            locator="p10-b3",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(807.9, 64.7, 1133.1, 121.3),
            column_index=3,
        ),
        DocumentLayoutBlock(
            block_id="fission-method",
            block_index=9,
            block_type="text",
            locator="p10-b9",
            text=method_quote,
            bbox=(626.5, 302.0, 792.9, 417.6),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="other-panel-materials",
            block_index=18,
            block_type="text",
            locator="p10-b18-other-panel",
            text=unrelated_quote,
            bbox=(20.0, 521.3, 190.0, 585.0),
            column_index=0,
        ),
    )
    source = source.model_copy(
        update={
            "pages": (
                *source.pages[:9],
                page.model_copy(
                    update={
                        "page_width": 1190.55,
                        "page_height": 841.89,
                        "layout_blocks": blocks,
                    }
                ),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "thin film deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments

    assert not any(
        claim.kind == "material" and claim.term in {"insulators", "semiconductors"}
        for claim in assignment.claims
    )


def test_multi_product_inventory_with_shared_document_warns_on_ambiguous_scope(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    nova_identity = "Example Instruments Nova Series is an evaporation system."
    module = "GENERAL DEPOSITION SOURCE"
    source = source_with_layout_pages(
        tmp_path,
        "ambiguous-multi-product-inventory",
        (
            (atlas_identity, nova_identity, module, "The source supports sputtering."),
            ("APPLICATIONS", "OPTICAL COATINGS", "OLED DEVICES"),
        ),
    )

    def product(payload, identity, family, category):
        identity_ref = citation(payload, identity)
        return {
            "manufacturer": "Example Instruments",
            "manufacturer_source": identity_ref,
            "product_family": family,
            "family_sources": [identity_ref],
            "instrument_category": category,
            "category_source": identity_ref,
            "claims": [],
        }

    def reply(payload):
        return {
            "products": [
                product(payload, atlas_identity, "Atlas Series", "coating system"),
                product(payload, nova_identity, "Nova Series", "evaporation system"),
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    assert {item.product_family for item in result.assignments} == {"Atlas Series", "Nova Series"}
    assert any("partial brochure coverage" in warning for warning in result.warnings)
    assert any("could not be mapped to one product" in warning for warning in result.warnings)
    blocker = next(
        blocker
        for blocker in result.coverage_blockers
        if "cannot be mapped to one product" in blocker
    )
    optical_locator = next(
        block.locator for block in source.pages[1].layout_blocks if block.text == "OPTICAL COATINGS"
    )
    assert "OPTICAL COATINGS" in blocker
    assert "OLED DEVICES" in blocker
    assert f'p.2, locator "{optical_locator}"' in blocker


@pytest.mark.parametrize(
    ("sibling_column", "should_scope"),
    (
        ("Thermo Scientific iXR Raman Spectrometer", True),
        ("Ideal X-ray photoelectron spectrometer applications", True),
        ("Nova H1 Surface Analysis System", False),
        ("K-Alpha X-ray photoelectron spectrometer", False),
        ("K Alpha X-ray photoelectron spectrometer", False),
    ),
)
def test_unqualified_application_scope_uses_unique_product_page_header(
    tmp_path, sibling_column, should_scope
):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    application_quote = "Applications include polymers and thin films."
    source = source_with_layout_pages(
        tmp_path,
        f"nexsa-page-scope-{should_scope}",
        (
            (identity, manufacturer),
            (
                "Why the Nexsa G2 System",
                "APPLICATIONS",
                "Polymers",
                "Thin films",
                sibling_column,
                application_quote,
            ),
        ),
    )
    page = source.pages[1]
    page_lines = (
        ("Why the Nexsa G2 System", -1),
        ("APPLICATIONS", 4),
        ("Polymers", 4),
        ("Thin films", 4),
        (sibling_column, 1),
    )
    layout_blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"page-scope-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#page-scope-{index}",
            text=text,
            column_index=column,
        )
        for index, (text, column) in enumerate(page_lines)
    )
    source = source.model_copy(
        update={
            "pages": (
                source.pages[0],
                page.model_copy(update={"layout_blocks": layout_blocks}),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        application_ref = citation(payload, application_quote)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [
                        {
                            "term": term,
                            "kind": "application",
                            "status": "documented",
                            "citation": application_ref,
                        }
                        for term in ("Polymers", "Thin films")
                    ],
                }
            ]
        }

    result = interpret_product_documents(
        {"brochure": source}, model=FixtureModel(reply), max_attempts=1
    )

    if should_scope:
        assert not any(
            "cannot be mapped to one product family" in item for item in result.coverage_blockers
        )
        assert not any(
            "could not be mapped to one product" in warning for warning in result.warnings
        )
    else:
        assert any(
            "cannot be mapped to one product family" in item for item in result.coverage_blockers
        )


def test_grouped_application_rows_require_all_labels_but_keep_compound_labels(tmp_path):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    application_quote = (
        "Applications\n"
        "Polymers, Solar cells,\n"
        "Semiconductors, Thin films\n"
        "Solar cells, semiconductor and battery R&D"
    )
    source = source_with_layout_pages(
        tmp_path,
        "nexsa-grouped-applications",
        (
            (identity, manufacturer),
            (*application_quote.splitlines(), "Polymers are used in general research."),
        ),
    )
    page = source.pages[1]
    page_lines = (
        ("Why the Nexsa G2 System", -1),
        ("APPLICATIONS", 4),
        ("Polymers, Solar cells,", 4),
        ("Semiconductors, Thin films", 4),
        ("Solar cells, semiconductor and battery R&D", 4),
        ("Polymers are used in general research.", 1),
    )
    layout_blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-grouped-app-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-grouped-app-{index}",
            text=text,
            column_index=column,
        )
        for index, (text, column) in enumerate(page_lines)
    )
    source = source.model_copy(
        update={
            "pages": (
                source.pages[0],
                page.model_copy(update={"layout_blocks": layout_blocks}),
            )
        }
    )
    application_terms = [
        "Polymers",
        "Solar cells",
        "Semiconductors",
        "Solar cells, semiconductor and battery R&D",
        "Thin films",
    ]

    def reply(payload):
        identity_ref = citation(payload, identity)
        application_ref = citation(payload, application_quote)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [
                        {
                            "term": term,
                            "kind": "application",
                            "status": "documented",
                            "citation": application_ref,
                        }
                        for term in application_terms
                    ],
                }
            ]
        }

    result = interpret_product_documents(
        {"brochure": source}, model=FixtureModel(reply), max_attempts=1
    )
    inventory = _source_inventory({"brochure": source})
    gaps = _assignment_coverage_gaps(result.assignments, inventory, {"brochure": source})

    grouped_rows = [
        item
        for item in inventory["applications"]
        if item["term"]
        in {
            "Polymers, Solar cells,",
            "Semiconductors, Thin films",
        }
    ]
    assert len(grouped_rows) == 2
    compound = next(
        item
        for item in inventory["applications"]
        if item["term"] == "Solar cells, semiconductor and battery R&D"
    )
    assert compound["term"] == "Solar cells, semiconductor and battery R&D"
    assert gaps["applications"] == []

    assignment = result.assignments[0]
    assert not any(
        claim.term in {"Polymers, Solar cells,", "Semiconductors, Thin films"}
        for claim in assignment.claims
    )
    partial_assignment = assignment.model_copy(
        update={
            "claims": tuple(
                claim
                for claim in assignment.claims
                if claim.term not in {"Thin films", "Semiconductors, Thin films"}
            )
        }
    )
    assert not any(claim.term == "Thin films" for claim in partial_assignment.claims)
    partial_gaps = _assignment_coverage_gaps((partial_assignment,), inventory, {"brochure": source})
    assert partial_gaps["applications"] == [
        {
            "document_id": "brochure",
            "page": 2,
            "term": "Semiconductors, Thin films",
            "locator": next(
                item["locator"]
                for item in grouped_rows
                if item["term"] == "Semiconductors, Thin films"
            ),
            "uncovered_terms": ["Thin films"],
        }
    ]
    compound_partial_assignment = assignment.model_copy(
        update={
            "claims": tuple(
                claim
                for claim in assignment.claims
                if claim.term != "Solar cells, semiconductor and battery R&D"
            )
        }
    )
    compound_partial_gaps = _assignment_coverage_gaps(
        (compound_partial_assignment,), inventory, {"brochure": source}
    )
    assert any(
        gap["term"] == "Solar cells, semiconductor and battery R&D"
        and gap["uncovered_terms"] == ["Solar cells, semiconductor and battery R&D"]
        for gap in compound_partial_gaps["applications"]
    )

    duplicate_elsewhere = next(
        block
        for block in source.pages[1].layout_blocks
        if block.text == "Polymers are used in general research."
    )
    polymers_claim = next(claim for claim in assignment.claims if claim.term == "Polymers")
    duplicate_only_claim = polymers_claim.model_copy(
        update={
            "source": polymers_claim.source.model_copy(
                update={
                    "excerpt": duplicate_elsewhere.text,
                    "locator": duplicate_elsewhere.locator,
                }
            )
        }
    )
    duplicate_only_assignment = assignment.model_copy(update={"claims": (duplicate_only_claim,)})
    duplicate_only_gaps = _assignment_coverage_gaps(
        (duplicate_only_assignment,), inventory, {"brochure": source}
    )
    first_group_gap = next(
        gap
        for gap in duplicate_only_gaps["applications"]
        if gap["term"] == "Polymers, Solar cells,"
    )
    assert first_group_gap["uncovered_terms"] == ["Polymers", "Solar cells"]

    claim_builder = globals()["claim"]

    def duplicate_elsewhere_reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [
                        claim_builder(
                            payload,
                            "Polymers",
                            "application",
                            "documented",
                            "Polymers are used in general research.",
                        ),
                        claim_builder(
                            payload,
                            "Solar cells",
                            "application",
                            "documented",
                            application_quote,
                        ),
                    ],
                }
            ]
        }

    duplicate_elsewhere_result = interpret_product_documents(
        {"brochure": source}, model=FixtureModel(duplicate_elsewhere_reply), max_attempts=1
    )
    duplicate_elsewhere_row = next(
        claim
        for claim in duplicate_elsewhere_result.assignments[0].claims
        if claim.term == "Polymers, Solar cells,"
    )
    assert duplicate_elsewhere_row.source.locator == next(
        item["locator"] for item in grouped_rows if item["term"] == "Polymers, Solar cells,"
    )
    assert "Polymers, Solar cells," in (duplicate_elsewhere_row.source.excerpt or "")

    for claim in result.assignments[0].claims:
        if claim.kind == "application":
            assert claim.source.excerpt
            assert claim.term in claim.source.excerpt or claim.source.excerpt in application_quote
            assert claim.source.locator


@pytest.mark.parametrize(
    ("layout", "expected_optional"),
    [
        (
            (
                (
                    "Standard configuration Upgrade options",
                    0,
                    (55.0, 90.0, 410.0, 108.0),
                ),
                (
                    "Sample bias module for advanced sample biasing and work function measurements",
                    0,
                    (310.0, 130.0, 400.0, 150.0),
                ),
            ),
            True,
        ),
        (
            (
                ("Upgrade options", 1, (430.0, 90.0, 540.0, 108.0)),
                (
                    "Sample bias module for advanced sample biasing and work function measurements",
                    0,
                    (60.0, 130.0, 400.0, 150.0),
                ),
            ),
            False,
        ),
        (
            (
                ("Upgrade options", 0, (55.0, 90.0, 160.0, 108.0)),
                ("Standard configuration", 0, (55.0, 118.0, 210.0, 136.0)),
                (
                    "Sample bias module for advanced sample biasing and work function measurements",
                    0,
                    (60.0, 155.0, 400.0, 175.0),
                ),
            ),
            False,
        ),
    ],
    ids=("same-column-upgrade", "cross-column-upgrade", "superseded-heading"),
)
def test_upgrade_options_heading_scopes_work_function_optional_status(
    tmp_path, layout, expected_optional
):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    quote = "Sample bias module for advanced sample biasing and work function measurements"
    source = source_with_layout_pages(
        tmp_path,
        f"nexsa-work-function-{expected_optional}-{len(layout)}",
        ((identity, manufacturer), ("Upgrade options", quote)),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-work-function-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-work-function-{index}",
            text=text,
            column_index=column,
            bbox=bbox,
        )
        for index, (text, column, bbox) in enumerate(layout)
    )
    source = source.model_copy(
        update={
            "pages": (
                source.pages[0],
                page.model_copy(update={"layout_blocks": blocks}),
            )
        }
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [
                        {
                            "term": "work function measurements",
                            "kind": "capability",
                            "status": "documented",
                            "citation": citation(payload, quote),
                        }
                    ],
                }
            ]
        }

    result = interpret_product_documents(
        {"brochure": source}, model=FixtureModel(reply), max_attempts=1
    )
    work_function = next(
        claim
        for claim in result.assignments[0].claims
        if claim.term == "work function measurements"
    )
    assert work_function.status == (
        ClaimStatus.OPTIONAL if expected_optional else ClaimStatus.DOCUMENTED
    )
    assert work_function.source.excerpt == quote
    if expected_optional:
        assert "Upgrade options" in work_function.configuration_dependency
        assert "specific configuration" in work_function.configuration_dependency
        assert "section heading" in work_function.source.locator
        assert "nexsa-work-function-0" in work_function.source.locator
    else:
        assert "Upgrade options" not in (work_function.configuration_dependency or "")


@pytest.mark.parametrize(
    ("term", "quote"),
    (
        (
            "Raman spectroscopy",
            "Raman spectroscopy provides molecular bonding and structural information.",
        ),
        (
            "ISS",
            "ISS (ion scattering spectroscopy) provides elemental composition information "
            "from the top atomic layer.",
        ),
    ),
    ids=("raman", "iss"),
)
def test_multi_technique_integration_options_heading_marks_methods_optional(tmp_path, term, quote):
    heading = "Multi-technique integration options"
    source = source_with_layout_pages(
        tmp_path,
        "multi-technique-options",
        ((IDENTITY, heading, quote),),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, term, "method", "documented", quote)],
                )
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    method = next(claim for claim in assignment.claims if claim.term == term)

    assert method.status == ClaimStatus.OPTIONAL
    assert method.configuration_dependency == (
        "Listed under the source “Multi-technique integration options” section; "
        "availability for a specific configuration needs confirmation."
    )
    assert "section heading PDF page 1#block-1" in method.source.locator


@pytest.mark.parametrize(
    ("term", "quote"),
    (
        ("Raman spectroscopy", "Raman spectroscopy provides molecular bonding information."),
        ("ISS", "ISS provides elemental composition information from the top atomic layer."),
        (
            "REELS",
            "REELS provides information on electronic structure and can measure hydrogen.",
        ),
        ("UPS", "UPS provides information from valence electrons."),
    ),
    ids=("raman", "iss", "reels", "ups"),
)
def test_page_local_optional_upgrade_paragraph_scopes_adjacent_techniques(tmp_path, term, quote):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    option_paragraph = NEXSA_UPGRADE_PARAGRAPH
    source = source_with_layout_pages(
        tmp_path,
        f"nexsa-upgrade-{term.lower()}",
        (
            (identity, manufacturer),
            ("One system for all your samples", option_paragraph, term.split()[0], quote),
        ),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-page-local-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-page-local-{index}",
            text=text,
            column_index=0 if index < 2 else 1,
            bbox=bbox,
        )
        for index, (text, bbox) in enumerate(
            (
                ("One system for all your samples", (56.0, 50.0, 400.0, 90.0)),
                (option_paragraph, (56.0, 108.0, 330.0, 250.0)),
                (term.split()[0], (456.0, 220.0, 545.0, 245.0)),
                (quote, (456.0, 246.0, 545.0, 290.0)),
            )
        )
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [claim(payload, term, "method", "documented", quote)],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    method = next(item for item in assignment.claims if item.term == term)
    assert method.status == ClaimStatus.OPTIONAL
    assert method.configuration_dependency == (
        "The adjacent source introduction presents this technique among optional upgrades; "
        "availability for a specific configuration needs confirmation."
    )
    assert "option paragraph PDF page 2#nexsa-page-local-1" in method.source.locator
    assert "technique header PDF page 2#nexsa-page-local-2" in method.source.locator


def test_page_local_nexsa_upgrade_scope_does_not_apply_to_other_product(tmp_path):
    identity = "Example Instruments Atlas System is a research analysis platform."
    quote = "Raman spectroscopy provides molecular bonding information."
    source = source_with_layout_pages(
        tmp_path,
        "nexsa-page-does-not-scope-atlas",
        ((identity,), ("One system for all your samples", NEXSA_UPGRADE_PARAGRAPH, quote)),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"other-product-scope-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#other-product-scope-{index}",
            text=text,
            column_index=0 if index < 2 else 1,
            bbox=bbox,
        )
        for index, (text, bbox) in enumerate(
            (
                ("One system for all your samples", (56.0, 50.0, 400.0, 90.0)),
                (NEXSA_UPGRADE_PARAGRAPH, (56.0, 108.0, 330.0, 250.0)),
                (quote, (456.0, 220.0, 545.0, 280.0)),
            )
        )
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas System",
                    "family_sources": [identity_ref],
                    "instrument_category": "research analysis platform",
                    "category_source": identity_ref,
                    "claims": [claim(payload, "Raman spectroscopy", "method", "documented", quote)],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    method = next(item for item in assignment.claims if item.term == "Raman spectroscopy")
    assert method.status == ClaimStatus.DOCUMENTED


@pytest.mark.parametrize(
    ("term", "quote", "technique", "optional"),
    (
        (
            "Molecular bonding and structural information",
            "Raman spectroscopy provides molecular bonding and structural information.",
            "Raman",
            True,
        ),
        (
            "Elemental composition information from the top atomic layer",
            "ISS Ion scattering spectroscopy provides elemental composition information from "
            "the top atomic layer of the surface.",
            "ISS",
            True,
        ),
        (
            "Quantified chemical state information from the surface",
            "XPS X-ray photoelectron spectroscopy provides quantified chemical state "
            "information from the surface of the sample.",
            "XPS",
            False,
        ),
    ),
    ids=("raman-description", "iss-description", "standard-xps-description"),
)
def test_nexsa_descriptive_claims_resolve_whitelist_from_exact_excerpt(
    tmp_path, term, quote, technique, optional
):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    source = source_with_layout_pages(
        tmp_path,
        f"nexsa-descriptive-{technique.lower()}",
        (
            (identity, manufacturer),
            ("One system for all your samples", NEXSA_UPGRADE_PARAGRAPH, technique, quote),
        ),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-descriptive-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-descriptive-{index}",
            text=text,
            column_index=0 if index < 2 else 1,
            bbox=bbox,
        )
        for index, (text, bbox) in enumerate(
            (
                ("One system for all your samples", (56.0, 50.0, 400.0, 90.0)),
                (NEXSA_UPGRADE_PARAGRAPH, (56.0, 108.0, 330.0, 250.0)),
                (technique, (456.0, 220.0, 545.0, 245.0)),
                (quote, (456.0, 246.0, 545.0, 290.0)),
            )
        )
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [claim(payload, term, "capability", "documented", quote)],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))
    assert result.assignments, (*result.warnings, *result.coverage_blockers)
    (assignment,) = result.assignments
    capability = next(item for item in assignment.claims if item.term == term)
    assert capability.status == (ClaimStatus.OPTIONAL if optional else ClaimStatus.DOCUMENTED)
    if optional:
        assert "optional upgrades" in (capability.configuration_dependency or "")
        assert "specific configuration" in (capability.configuration_dependency or "")
        assert "option paragraph PDF page 2#nexsa-descriptive-1" in capability.source.locator
        assert "technique header PDF page 2#nexsa-descriptive-2" in capability.source.locator


def test_page_local_upgrade_scope_excludes_standard_xps_and_unrelated_claims(tmp_path):
    option_paragraph = NEXSA_UPGRADE_PARAGRAPH
    xps_quote = "XPS provides quantified chemical state information from the sample surface."
    unrelated_quote = "Electron microscopy provides an image of the sample."
    source = source_with_layout_pages(
        tmp_path,
        "nexsa-standard-xps-and-unrelated",
        (
            (IDENTITY,),
            ("One system for all your samples", option_paragraph, xps_quote, unrelated_quote),
        ),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-scope-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-scope-{index}",
            text=text,
            column_index=0 if index < 2 else 1,
            bbox=bbox,
        )
        for index, (text, bbox) in enumerate(
            (
                ("One system for all your samples", (56.0, 50.0, 400.0, 90.0)),
                (option_paragraph, (56.0, 108.0, 330.0, 250.0)),
                (xps_quote, (126.0, 497.0, 240.0, 565.0)),
                (unrelated_quote, (450.0, 230.0, 555.0, 280.0)),
            )
        )
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(payload, "XPS", "method", "documented", xps_quote),
                        claim(
                            payload,
                            "electron microscopy",
                            "method",
                            "documented",
                            unrelated_quote,
                        ),
                    ],
                )
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    statuses = {item.term: item.status for item in assignment.claims if item.kind == "method"}
    assert statuses["XPS"] == ClaimStatus.DOCUMENTED
    assert statuses["electron microscopy"] == ClaimStatus.DOCUMENTED


def test_ambiguous_page_local_upgrade_paragraph_does_not_scope_technique(tmp_path):
    option_paragraph = NEXSA_UPGRADE_PARAGRAPH
    quote = "Raman spectroscopy provides molecular bonding information."
    source = source_with_layout_pages(
        tmp_path,
        "nexsa-ambiguous-upgrade-paragraphs",
        (
            (IDENTITY,),
            ("One system for all your samples", option_paragraph, option_paragraph, quote),
        ),
    )
    page = source.pages[1]
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-ambiguous-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-ambiguous-{index}",
            text=text,
            column_index=0 if index < 3 else 1,
            bbox=bbox,
        )
        for index, (text, bbox) in enumerate(
            (
                ("One system for all your samples", (56.0, 50.0, 400.0, 90.0)),
                (option_paragraph, (56.0, 108.0, 330.0, 200.0)),
                (option_paragraph, (56.0, 205.0, 330.0, 280.0)),
                (quote, (456.0, 220.0, 545.0, 280.0)),
            )
        )
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, "Raman spectroscopy", "method", "documented", quote)],
                )
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply)
    ).assignments
    method = next(item for item in assignment.claims if item.term == "Raman spectroscopy")
    assert method.status == ClaimStatus.DOCUMENTED


def test_omitted_upgrade_work_function_is_recovered_and_kept_in_capped_queries(tmp_path):
    identity = (
        "Thermo Scientific Nexsa G2 Surface Analysis System is a high-performance "
        "X-ray photoelectron spectrometer."
    )
    manufacturer = "Thermo Fisher Scientific Inc. All rights reserved."
    work_function_quote = (
        "Sample bias module for advanced sample biasing and work function measurements."
    )
    applications = tuple(f"Applications include research area {index}." for index in range(12))
    source = source_with_layout_pages(
        tmp_path,
        "nexsa-omitted-work-function",
        ((identity, manufacturer), (*applications, "Upgrade options", work_function_quote)),
    )
    page = source.pages[1]
    lines = (*applications, "Standard configuration Upgrade options", work_function_quote)
    blocks = tuple(
        DocumentLayoutBlock(
            block_id=f"nexsa-omitted-{index}",
            block_index=index,
            block_type="text",
            locator=f"{page.locator}#nexsa-omitted-{index}",
            text=text,
            column_index=0,
            bbox=(55.0, 90.0, 410.0, 108.0)
            if text.startswith("Standard configuration")
            else (310.0, 130.0, 400.0, 150.0)
            if text == work_function_quote
            else (55.0, 30.0 + index * 18, 400.0, 46.0 + index * 18),
        )
        for index, text in enumerate(lines)
    )
    source = source.model_copy(
        update={"pages": (source.pages[0], page.model_copy(update={"layout_blocks": blocks}))}
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Thermo Fisher Scientific",
                    "manufacturer_source": citation(payload, manufacturer),
                    "product_family": "Nexsa G2 Surface Analysis System",
                    "family_sources": [identity_ref],
                    "instrument_category": "X-ray photoelectron spectrometer",
                    "category_source": identity_ref,
                    "claims": [
                        claim(payload, f"research area {index}", "application", "documented", quote)
                        for index, quote in enumerate(applications)
                    ],
                }
            ]
        }

    result = interpret_product_documents(
        {"brochure": source}, model=FixtureModel(reply), max_attempts=1
    )
    (assignment,) = result.assignments
    work_function = next(
        item for item in assignment.claims if item.term == "work function measurements"
    )
    assert work_function.status == ClaimStatus.OPTIONAL
    assert work_function.verification_basis == "source_inventory_exact_quote"
    assert work_function.source.excerpt == work_function_quote
    assert "Upgrade options" in work_function.configuration_dependency
    assert "section heading" in work_function.source.locator
    assert "work function measurements research capabilities" in assignment.publication_queries


def test_ambiguous_scope_diagnostics_escape_and_bound_untrusted_text():
    ambiguous_scope = [
        {
            "item": {
                "term": f'topic {index} "<unsafe>"\n' + "x" * 160,
                "page": 1,
                "locator": "locator\n" + "y" * 180,
            }
        }
        for index in range(8)
    ]

    diagnostics = _ambiguous_scope_diagnostics(ambiguous_scope)

    assert "&lt;unsafe&gt;" in diagnostics
    assert '\\"' in diagnostics
    assert "\n" not in diagnostics
    assert "x" * 160 not in diagnostics
    assert "y" * 180 not in diagnostics
    assert "(+2 more)" in diagnostics
    assert len(diagnostics) < 1600


def test_multi_product_inventory_maps_entries_with_explicit_family_scope(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    nova_identity = "Example Instruments Nova Series is an evaporation system."
    source = source_with_layout_pages(
        tmp_path,
        "scoped-multi-product-inventory",
        (
            (
                atlas_identity,
                nova_identity,
                "ATLAS SERIES MAGNETRON SPUTTERING SOURCE",
                "The Atlas Series source enables magnetron sputtering.",
                "NOVA SERIES ELECTRON-BEAM EVAPORATOR",
                "The Nova Series source enables electron-beam evaporation.",
            ),
            (
                "APPLICATIONS",
                "ATLAS SERIES OPTICAL COATINGS",
                "NOVA SERIES THIN FILM DEVELOPMENT",
            ),
        ),
    )

    def reply(payload):
        def product(identity, family, category):
            identity_ref = citation(payload, identity)
            return {
                "manufacturer": "Example Instruments",
                "manufacturer_source": identity_ref,
                "product_family": family,
                "family_sources": [identity_ref],
                "instrument_category": category,
                "category_source": identity_ref,
                "claims": [],
            }

        return {
            "products": [
                product(atlas_identity, "Atlas Series", "coating system"),
                product(nova_identity, "Nova Series", "evaporation system"),
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    assert {item.product_family for item in result.assignments} == {"Atlas Series", "Nova Series"}
    assert any("partial brochure coverage" in warning for warning in result.warnings)
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)
    assert not any("could not be mapped to one product" in warning for warning in result.warnings)
    assert any("applications are missing" in blocker for blocker in result.coverage_blockers)
    assert not any("cannot be mapped" in blocker for blocker in result.coverage_blockers)


def test_multi_product_contradiction_disputes_only_the_scoped_assignment_claim(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    nova_identity = "Example Instruments Nova Series is an evaporation system."
    atlas_quote = "The Atlas Series source enables magnetron sputtering for thin film growth."
    atlas_contradiction = "The Atlas Series source does not support magnetron sputtering."
    nova_quote = "The Nova Series source enables electron-beam evaporation of metals."
    source = source_with_layout_pages(
        tmp_path,
        "multi-product-module-contradiction",
        (
            (
                atlas_identity,
                nova_identity,
                "ATLAS SERIES MAGNETRON SPUTTERING SOURCE",
                atlas_quote,
                atlas_contradiction,
                "NOVA SERIES ELECTRON-BEAM EVAPORATOR",
                nova_quote,
            ),
        ),
    )

    def reply(payload):
        def product(identity, family, category, claims):
            identity_ref = citation(payload, identity)
            return {
                "manufacturer": "Example Instruments",
                "manufacturer_source": identity_ref,
                "product_family": family,
                "family_sources": [identity_ref],
                "instrument_category": category,
                "category_source": identity_ref,
                "claims": claims,
            }

        return {
            "products": [
                product(
                    atlas_identity,
                    "Atlas Series",
                    "coating system",
                    [claim(payload, "magnetron sputtering", "method", "documented", atlas_quote)],
                ),
                product(
                    nova_identity,
                    "Nova Series",
                    "evaporation system",
                    [
                        claim(
                            payload, "electron-beam evaporation", "method", "documented", nova_quote
                        )
                    ],
                ),
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))

    assignments = {assignment.product_family: assignment for assignment in result.assignments}
    atlas_claim = next(
        claim for claim in assignments["Atlas Series"].claims if claim.kind == "method"
    )
    nova_claim = next(
        claim for claim in assignments["Nova Series"].claims if claim.kind == "method"
    )
    assert atlas_claim.status == ClaimStatus.DISPUTED
    assert nova_claim.status == ClaimStatus.DOCUMENTED
    assert any(
        claim.status == ClaimStatus.DISPUTED
        for claim in assignments["Atlas Series"].disputed_claims
    )
    assert not any(
        term.term == "magnetron sputtering" and term.query_eligible
        for term in assignments["Atlas Series"].terms
    )
    assert not any(
        "magnetron sputtering" in query for query in assignments["Atlas Series"].publication_queries
    )
    assert any(
        term.term == "electron-beam evaporation" and term.query_eligible
        for term in assignments["Nova Series"].terms
    )
    assert any(
        "electron-beam evaporation" in query
        for query in assignments["Nova Series"].publication_queries
    )
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_single_returned_product_does_not_receive_other_family_inventory(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    nova_identity = "Example Instruments Nova Series is an evaporation system."
    nova_method = "The Nova Series source enables electron-beam evaporation."
    source = source_with_layout_pages(
        tmp_path,
        "single-product-multifamily-scope",
        (
            (
                atlas_identity,
                nova_identity,
                "ATLAS SERIES MODEL X100 MAGNETRON SPUTTERING SOURCE",
                "The Atlas Series source enables magnetron sputtering.",
                "NOVA SERIES ELECTRON-BEAM EVAPORATOR",
                nova_method,
            ),
            (
                "APPLICATIONS",
                "ATLAS SERIES OPTICAL COATINGS",
                "NOVA SERIES THIN FILM DEVELOPMENT",
            ),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, atlas_identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "coating system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    (assignment,) = result.assignments
    assert "magnetron sputtering" in {claim.term for claim in assignment.claims}
    assert "electron-beam evaporation" not in {claim.term for claim in assignment.claims}
    assert "ATLAS SERIES OPTICAL COATINGS" in {
        claim.term for claim in assignment.claims if claim.kind == "application"
    }
    assert "NOVA SERIES THIN FILM DEVELOPMENT" not in {
        claim.term for claim in assignment.claims if claim.kind == "application"
    }
    assert any(
        "cannot be mapped to one product family" in blocker for blocker in result.coverage_blockers
    )


def test_single_returned_product_keeps_mixed_family_inventory_ambiguous(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    source = source_with_layout_pages(
        tmp_path,
        "single-product-mixed-family-scope",
        (
            (
                atlas_identity,
                "ATLAS SERIES MAGNETRON SPUTTERING SOURCE",
                "Atlas Series source enables magnetron sputtering.",
                "ATLAS SERIES / NOVA SERIES COMBINED ELECTRON-BEAM EVAPORATOR SOURCE",
                "The combined source enables electron-beam evaporation.",
            ),
            ("APPLICATIONS", "ATLAS SERIES OPTICAL COATINGS", "NOVA SERIES THIN FILM"),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, atlas_identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "coating system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    (assignment,) = result.assignments
    assert "magnetron sputtering" in {claim.term for claim in assignment.claims}
    assert "electron-beam evaporation" not in {claim.term for claim in assignment.claims}
    assert any(
        "cannot be mapped to one product family" in blocker for blocker in result.coverage_blockers
    )


def test_single_family_inference_does_not_absorb_unknown_model_labeled_module(tmp_path):
    atlas_identity = "Example Instruments Atlas Series is a coating system."
    source = source_with_layout_pages(
        tmp_path,
        "single-product-unknown-model-scope",
        (
            (
                atlas_identity,
                "ATLAS SERIES MAGNETRON SPUTTERING SOURCE",
                "Atlas Series source enables magnetron sputtering.",
                "NOVA Y200 ELECTRON-BEAM EVAPORATOR SOURCE",
                "The source enables electron-beam evaporation.",
            ),
            ("APPLICATIONS", "ATLAS SERIES OPTICAL COATINGS"),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, atlas_identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "coating system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    (assignment,) = result.assignments
    assert "magnetron sputtering" in {claim.term for claim in assignment.claims}
    assert "electron-beam evaporation" not in {claim.term for claim in assignment.claims}
    assert any(
        "cannot be mapped to one product family" in blocker for blocker in result.coverage_blockers
    )


def test_non_module_heading_ends_module_evidence_scope(tmp_path):
    identity = IDENTITY
    out_of_scope = "The source supports magnetron sputtering."
    source = source_with_layout_pages(
        tmp_path,
        "module-evidence-section-boundary",
        (
            (
                identity,
                "MAGNETRON SPUTTERING SOURCE",
                "APPLICATIONS",
                out_of_scope,
            ),
        ),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [],
                )
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    assert not any(
        claim.kind == "method" and claim.term == "magnetron sputtering"
        for claim in result.assignments[0].claims
    )
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_module_evidence_scope_uses_brochure_panel_when_columns_disagree(tmp_path):
    quote = "The thermal source supports magnetron sputtering research."
    source = pdf(tmp_path, "module-panel-scope", (IDENTITY, "MAGNETRON SPUTTERING SOURCE", quote))
    page = source.pages[0]
    blocks = (
        DocumentLayoutBlock(
            block_id="panel-heading",
            block_index=0,
            block_type="text",
            locator="panel-heading",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(300, 10, 500, 28),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="panel-body",
            block_index=1,
            block_type="text",
            locator="panel-body",
            text=quote,
            bbox=(80, 40, 280, 65),
            column_index=0,
        ),
    )
    page = page.model_copy(update={"page_width": 900, "layout_blocks": blocks})

    assert _quote_in_module_scope(page, "panel-heading", quote)


def test_module_evidence_scope_rejects_distant_cross_panel_quote(tmp_path):
    quote = "The source supports magnetron sputtering research."
    source = pdf(tmp_path, "cross-panel-scope", (IDENTITY, "MAGNETRON SPUTTERING SOURCE", quote))
    page = source.pages[0]
    blocks = (
        DocumentLayoutBlock(
            block_id="panel-heading",
            block_index=0,
            block_type="text",
            locator="panel-heading",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(40, 10, 220, 28),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="other-panel-body",
            block_index=1,
            block_type="text",
            locator="other-panel-body",
            text=quote,
            bbox=(650, 40, 850, 65),
            column_index=1,
        ),
    )
    page = page.model_copy(update={"page_width": 900, "layout_blocks": blocks})

    assert not _quote_in_module_scope(page, "panel-heading", quote)


def test_module_evidence_scope_rejects_quote_beyond_vertical_panel_boundary(tmp_path):
    quote = "The source supports magnetron sputtering research."
    source = pdf(tmp_path, "vertical-scope", (IDENTITY, quote))
    page = source.pages[0]
    blocks = (
        DocumentLayoutBlock(
            block_id="panel-heading",
            block_index=0,
            block_type="text",
            locator="panel-heading",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(40, 10, 220, 28),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="other-section-body",
            block_index=1,
            block_type="text",
            locator="other-section-body",
            text=quote,
            bbox=(45, 420, 220, 450),
            column_index=0,
        ),
    )
    page = page.model_copy(update={"page_width": 900, "page_height": 500, "layout_blocks": blocks})

    assert not _quote_in_module_scope(page, "panel-heading", quote)


def test_korvus_p9_tau_layout_keeps_adjacent_panel_heading_out_of_tau_scope(tmp_path):
    heading = "TAU E-BEAM EVAPORATOR (METALS)"
    sample_exchange = "EFFICIENT SAMPLE EXCHANGE"
    tau_method = (
        "Our high-accuracy mini E-beam evaporators are ideal for ultra-thin film deposition "
        "of metals with reliable process control."
    )
    tau_confirmation = "The TAU is a four-pocket source, providing multi-deposition options in one."
    generic_definition = "Electron beam evaporation is a generic physical vapour deposition method."
    blocks = (
        DocumentLayoutBlock(
            block_id="tau-heading",
            block_index=4,
            block_type="text",
            locator="p9-b4",
            text=heading,
            bbox=(211.7, 138.8, 368.7, 171.2),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="sample-exchange-heading",
            block_index=5,
            block_type="text",
            locator="p9-b5",
            text=sample_exchange,
            bbox=(394.4, 139.4, 532.2, 171.7),
            column_index=2,
        ),
        DocumentLayoutBlock(
            block_id="generic-definition",
            block_index=7,
            block_type="text",
            locator="p9-b7",
            text=generic_definition,
            bbox=(626.5, 140.4, 789.4, 243.0),
            column_index=3,
        ),
        DocumentLayoutBlock(
            block_id="tau-method-copy",
            block_index=8,
            block_type="text",
            locator="p9-b8",
            text=tau_method,
            bbox=(211.7, 177.3, 369.0, 211.7),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="tau-source-copy",
            block_index=11,
            block_type="text",
            locator="p9-b11",
            text=tau_confirmation,
            bbox=(211.7, 218.9, 368.6, 241.4),
            column_index=1,
        ),
    )
    page = DocumentPage(
        page_number=9,
        locator="p9",
        text="\n".join(block.text for block in blocks),
        page_width=1190.55,
        page_height=841.89,
        layout_blocks=blocks,
    )

    assert _quote_in_module_scope(page, "p9-b4", tau_method)
    assert _quote_in_module_scope(page, "p9-b4", tau_confirmation)
    assert not _quote_in_module_scope(page, "p9-b4", sample_exchange)
    assert not _quote_in_module_scope(page, "p9-b4", generic_definition)

    identity = "Korvus Technology HEX is a physical vapour deposition system."
    source = pdf(
        tmp_path,
        "korvus-p9-tau-supplement",
        (identity, heading, sample_exchange, generic_definition, tau_method, tau_confirmation),
    )
    source_page = source.pages[0].model_copy(
        update={
            "locator": "p9",
            "text": f"{identity}\n{page.text}",
            "page_width": page.page_width,
            "page_height": page.page_height,
            "layout_blocks": blocks,
        }
    )
    source = source.model_copy(update={"pages": (source_page,)})

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents({"korvus": source}, model=FixtureModel(reply))
    (assignment,) = result.assignments
    tau_method_claim = next(
        claim
        for claim in assignment.claims
        if claim.kind == "method" and claim.term == "electron-beam evaporation"
    )
    assert tau_method_claim.source.excerpt == tau_method
    assert tau_method_claim.source.locator == "p9-b8"
    assert tau_method_claim.status == ClaimStatus.OPTIONAL
    assert not any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_module_supplementation_rejects_cross_block_contradiction(tmp_path):
    supported = "The module enables magnetron sputtering for controlled film growth."
    contradiction = "Magnetron sputtering is not supported for this configuration."
    source = pdf(tmp_path, "cross-block-contradiction", (IDENTITY, supported, contradiction))
    page = source.pages[0]
    blocks = (
        DocumentLayoutBlock(
            block_id="identity",
            block_index=0,
            block_type="text",
            locator="identity",
            text=IDENTITY,
            bbox=(40, 10, 220, 28),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="module-heading",
            block_index=1,
            block_type="text",
            locator="module-heading",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(40, 40, 220, 58),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="supporting-copy",
            block_index=2,
            block_type="text",
            locator="supporting-copy",
            text=supported,
            bbox=(40, 70, 300, 92),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="contradictory-copy",
            block_index=3,
            block_type="text",
            locator="contradictory-copy",
            text=contradiction,
            bbox=(40, 100, 300, 122),
            column_index=0,
        ),
    )
    page = page.model_copy(update={"page_width": 900, "page_height": 500, "layout_blocks": blocks})
    source = source.model_copy(update={"pages": (page,)})
    assert _module_scope_has_contradiction(
        page, "module-heading", _METHOD_CUES["magnetron_sputtering"][1]
    )
    assert _quote_in_module_scope(page, "module-heading", supported)

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, "magnetron sputtering", "method", "documented", supported)],
                )
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))

    assert any(
        claim.kind == "method" and claim.status == ClaimStatus.DISPUTED
        for claim in result.assignments[0].claims
    )
    assert not any(
        claim.kind == "method"
        and claim.status in {ClaimStatus.DOCUMENTED, ClaimStatus.OPTIONAL}
        and claim.evidence_verification in {VerificationState.SUPPORTED, VerificationState.VERIFIED}
        for claim in result.assignments[0].claims
    )
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_module_supplementation_recovers_method_from_nearby_mismatched_column(tmp_path):
    quote = "The module supports magnetron sputtering for controlled film growth."
    source = pdf(tmp_path, "module-supplement-panel-scope", (IDENTITY, quote))
    page = source.pages[0]
    blocks = (
        DocumentLayoutBlock(
            block_id="identity",
            block_index=0,
            block_type="text",
            locator="identity",
            text=IDENTITY,
            bbox=(40, 10, 220, 28),
            column_index=0,
        ),
        DocumentLayoutBlock(
            block_id="panel-heading",
            block_index=1,
            block_type="text",
            locator="panel-heading",
            text="MAGNETRON SPUTTERING SOURCE",
            bbox=(300, 40, 500, 58),
            column_index=1,
        ),
        DocumentLayoutBlock(
            block_id="panel-body",
            block_index=2,
            block_type="text",
            locator="panel-body",
            text=quote,
            bbox=(80, 70, 280, 92),
            column_index=0,
        ),
    )
    page = page.model_copy(update={"page_width": 900, "layout_blocks": blocks})
    source = source.model_copy(update={"pages": (page,)})

    result = interpret_product_documents(
        {"catalogue": source},
        model=FixtureModel(lambda payload: {"products": [atlas(payload, [])]}),
    )

    (assignment,) = result.assignments
    recovered = next(claim for claim in assignment.claims if claim.term == "magnetron sputtering")
    assert recovered.source.excerpt == quote
    assert recovered.verification_basis == "source_inventory_exact_quote"
    assert not any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_module_supplementation_can_use_method_named_module_heading(tmp_path):
    heading = "ATLAS SERIES MAGNETRON SPUTTERING SOURCE"
    quote = "The Atlas Series magnetron sputtering source enables controlled film deposition."
    source = source_with_layout_pages(
        tmp_path, "module-heading-method", ((IDENTITY, heading, quote),)
    )

    result = interpret_product_documents(
        {"catalogue": source},
        model=FixtureModel(lambda payload: {"products": [atlas(payload, [])]}),
    )

    (assignment,) = result.assignments
    recovered = next(claim for claim in assignment.claims if claim.term == "magnetron sputtering")
    assert recovered.source.excerpt == quote
    assert recovered.verification_basis == "source_inventory_exact_quote"
    assert not any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_model_cannot_propose_method_from_module_heading_alone(tmp_path):
    heading = "ATLAS SERIES MAGNETRON SPUTTERING SOURCE"
    source = source_with_layout_pages(tmp_path, "model-heading-only-method", ((IDENTITY, heading),))

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [claim(payload, "magnetron sputtering", "method", "documented", heading)],
                )
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))

    assert not any(claim.kind == "method" for claim in result.assignments[0].claims)
    assert any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_repeated_same_method_module_can_be_covered_by_scoped_quote_on_another_page(tmp_path):
    identity = "Example Instruments Atlas Series is a physical vapour deposition system."
    quote = "The Fission source deposits dielectric films by magnetron sputtering."
    source = source_with_layout_pages(
        tmp_path,
        "same-method-across-pages",
        (
            (identity, "FISSION MAGNETRON SPUTTERING SOURCE"),
            ("MAGNETRON SPUTTERING SOURCE", quote),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas Series",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(payload, "magnetron sputtering", "method", "documented", quote)
                    ],
                }
            ]
        }

    result = interpret_product_documents({"catalogue": source}, model=FixtureModel(reply))

    assert len(result.assignments) == 1
    assert not any("module methods are missing" in blocker for blocker in result.coverage_blockers)


def test_single_returned_product_fails_closed_for_no_series_family_names(tmp_path):
    atlas_identity = "Example Instruments Atlas X100 is a coating system."
    nova_identity = "Example Instruments Nova Y200 is an evaporation system."
    nova_method = "The Nova Y200 source enables electron-beam evaporation."
    source = source_with_layout_pages(
        tmp_path,
        "single-product-no-series-scope",
        (
            (
                atlas_identity,
                nova_identity,
                "ATLAS X100 MAGNETRON SPUTTERING SOURCE",
                "The Atlas X100 source enables magnetron sputtering.",
                "NOVA Y200 ELECTRON-BEAM EVAPORATOR",
                nova_method,
            ),
            (
                "APPLICATIONS",
                "ATLAS X100 OPTICAL COATINGS",
                "NOVA Y200 THIN FILM DEVELOPMENT",
            ),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, atlas_identity)
        return {
            "products": [
                {
                    "manufacturer": "Example Instruments",
                    "manufacturer_source": identity_ref,
                    "product_family": "Atlas X100",
                    "family_sources": [identity_ref],
                    "instrument_category": "coating system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    )
    (assignment,) = result.assignments
    assert "magnetron sputtering" in {claim.term for claim in assignment.claims}
    assert "electron-beam evaporation" not in {claim.term for claim in assignment.claims}
    assert "ATLAS X100 OPTICAL COATINGS" in {
        claim.term for claim in assignment.claims if claim.kind == "application"
    }
    assert "NOVA Y200 THIN FILM DEVELOPMENT" not in {
        claim.term for claim in assignment.claims if claim.kind == "application"
    }
    assert any(
        "cannot be mapped to one product family" in blocker for blocker in result.coverage_blockers
    )


def test_duplicate_application_labels_keep_distinct_source_locators(tmp_path):
    identity = "Korvus Technology HEX is a physical vapour deposition system."
    application = "Optical coating research"
    source = source_with_layout_pages(
        tmp_path,
        "duplicate-application-locators",
        (
            (
                identity,
                "APPLICATIONS",
                application,
                "TECHNICAL DETAILS",
                "APPLICATIONS",
                application,
            ),
        ),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [],
                }
            ]
        }

    (assignment,) = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=1
    ).assignments
    application_claims = [
        claim
        for claim in assignment.claims
        if claim.kind == "application" and claim.term == application
    ]
    assert len(application_claims) == 2
    assert len({claim.source.locator for claim in application_claims}) == 2


def test_unverified_product_name_is_never_filled_by_hint(tmp_path):
    source = pdf(tmp_path, "catalogue", (IDENTITY, METHOD))

    def reply(payload):
        return {"products": [{**atlas(payload, []), "manufacturer": "Unmentioned Brand"}]}

    model = FixtureModel(reply)
    result = interpret_product_documents(
        {"source": source},
        model=model,
        manufacturer_hint="Unmentioned Brand",
        max_attempts=2,
    )
    assert not result.assignments
    assert result.model_attempts == len(model.calls) == 2
    retry_payload = json.loads(model.calls[1][-1].content)
    assert "manufacturer" in retry_payload["validation_feedback"]
    assert result.rejected_claims == {
        "identity_label_absent_manufacturer": 2,
        "unresolved_product_identity": 2,
    }
    assert "No product family" in result.warnings[0]


def test_empty_native_text_uses_zero_model_attempts_and_large_input_is_bounded(tmp_path):
    blank = pdf(tmp_path, "no-text", ())
    model = FixtureModel(lambda payload: pytest.fail("blank PDF cannot reach the model"))
    empty = interpret_product_documents({"blank": blank}, model=model)
    assert empty.model_attempts == 0
    assert not empty.assignments
    assert "no extracted text" in empty.warnings[0]
    lines = ("Long source context " + "abcde " * 100,) * 20
    big = pdf(tmp_path, "big", *(lines for _ in range(20)))
    small = pdf(tmp_path, "small", (IDENTITY, METHOD))

    def bounded_reply(payload):
        assert {row["document_id"] for row in payload["source_windows"]} == {"a-big", "z-small"}
        return {"products": [atlas(payload, [])]}

    limited = interpret_product_documents(
        {"a-big": big, "z-small": small}, model=FixtureModel(bounded_reply)
    )
    assert limited.coverage.prompt_bytes <= 60_000
    assert limited.coverage.sent_windows < limited.coverage.total_windows
    assert any("outside" in warning for warning in limited.warnings)


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            AIMessage(content='{"products":[]}', response_metadata={"model": "gpt-6-sol"}),
            "identity",
        ),
        (AIMessage(content="broken", response_metadata={"model": "gpt-6-luna"}), "structured"),
        ({"products": [], "command": "wrong shape"}, "structured"),
        (
            AIMessage(
                content='{"products":[]}',
                tool_calls=[{"name": "unexpected", "args": {}, "id": "call-1"}],
                response_metadata={"model": "gpt-6-luna"},
            ),
            "shape",
        ),
    ],
)
def test_model_boundaries_reject_invalid_output_without_retry(tmp_path, reply, message):
    source = pdf(tmp_path, "catalogue", (IDENTITY, METHOD))
    model = FixtureModel(lambda payload: reply)
    with pytest.raises(ProductInterpretationError, match=message):
        interpret_product_documents({"source": source}, model=model)
    assert len(model.calls) == 1


def test_identity_validation_uses_only_the_authorized_bounded_retry(tmp_path):
    source = pdf(tmp_path, "catalogue", (IDENTITY, METHOD))
    model = None

    def reply(payload):
        if len(model.calls) == 1:
            unresolved = atlas(payload, [])
            unresolved["product_family"] = "Unmentioned Series"
            return {"products": [unresolved]}
        return {"products": [atlas(payload, [])]}

    model = FixtureModel(reply)
    result = interpret_product_documents({"source": source}, model=model, max_attempts=2)

    assert result.model_attempts == 2
    assert len(model.calls) == 2
    assert "validation_feedback" not in json.loads(model.calls[0][-1].content)
    assert "validation_feedback" in json.loads(model.calls[1][-1].content)
    assert len(result.assignments) == 1


def test_identity_retry_targets_manufacturer_and_accepts_exact_page_15_quote(tmp_path):
    family_quote = "HIGHLY MODULAR PVD SYSTEMS HEX Series PVD systems"
    website_quote = "WWW.KORVUSTECH.COM"
    manufacturer_quote = (
        "Korvus Technology has over 20 years experience in the high and ultra-high vacuum sector."
    )
    family_context_quote = (
        "With over 150 HEX Series systems installed worldwide, Korvus Technology remains at the "
        "forefront of the PVD industry."
    )
    pages = [
        (family_quote, website_quote),
        ("Welcome to the HEX Series", "The HEX series of thin film deposition systems."),
        *((f"Technical brochure page {page_number}.",) for page_number in range(3, 15)),
        (manufacturer_quote, family_context_quote),
    ]
    source = pdf(tmp_path, "korvus-identity-retry", *pages)
    model = None

    def reply(payload):
        manufacturer_source = citation(
            payload,
            website_quote if len(model.calls) == 1 else manufacturer_quote,
        )
        identity_source = citation(payload, family_quote)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": manufacturer_source,
                    "product_family": "HEX Series",
                    "family_sources": [identity_source],
                    "instrument_category": "PVD systems",
                    "category_source": identity_source,
                    "claims": [],
                }
            ]
        }

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model, max_attempts=2)

    assert result.model_attempts == len(model.calls) == 2
    retry_payload = json.loads(model.calls[1][-1].content)
    assert "manufacturer" in retry_payload["validation_feedback"]
    assert "exact label" in retry_payload["validation_feedback"]
    assert "Korvus Technology" not in retry_payload["validation_feedback"]
    (assignment,) = result.assignments
    manufacturer_citation = next(
        citation for citation in assignment.identity_citations if citation.field == "manufacturer"
    )
    assert manufacturer_citation.source.page_number == 15
    assert manufacturer_citation.source.excerpt == family_context_quote
    assert "150 HEX Series systems installed worldwide" in manufacturer_citation.source.excerpt
    assert result.rejected_claims == {
        "identity_label_absent_manufacturer": 1,
        "unresolved_product_identity": 1,
    }


def test_empty_product_response_remains_retryable_with_bounded_attempts(tmp_path):
    source = pdf(tmp_path, "empty-products-retry", (IDENTITY, METHOD))
    model = None

    def reply(payload):
        if len(model.calls) == 1:
            return {"products": []}
        return {"products": [atlas(payload, [])]}

    model = FixtureModel(reply)
    result = interpret_product_documents({"source": source}, model=model, max_attempts=2)

    assert result.model_attempts == len(model.calls) == 2
    retry_payload = json.loads(model.calls[1][-1].content)
    assert "no product records" in retry_payload["validation_feedback"]
    assert len(result.assignments) == 1


def test_invalid_structured_output_uses_only_the_authorized_bounded_retry(tmp_path):
    source = pdf(tmp_path, "catalogue", (IDENTITY, METHOD))
    model = FixtureModel(
        lambda payload: (
            "broken"
            if not payload.get("validation_feedback")
            else {"products": [atlas(payload, [])]}
        )
    )

    result = interpret_product_documents({"source": source}, model=model, max_attempts=2)

    assert result.model_attempts == 2
    assert len(model.calls) == 2
    assert "validation_feedback" in json.loads(model.calls[1][-1].content)
    assert len(result.assignments) == 1


def test_source_inventory_coverage_gaps_use_bounded_correction_retry(tmp_path):
    fission = (
        "The Fission magnetron sputtering source enables magnetron sputtering of metal, "
        "dielectric, insulator and semiconductor films."
    )
    ebeam = (
        "The TAU e-beam evaporator provides electron-beam evaporation of "
        "metals with precise control."
    )
    thermal = "The thermal boat source enables thermal evaporation of metals and polymers."
    organic = "The ORCA source provides organic evaporation of sensitive organic materials."
    applications = (
        "Perovskite research",
        "Research and development of new coatings",
        "Solar cells, semiconductor and battery R&D",
        "Optical coatings",
        "Sputter deposition",
        "Teaching and training",
    )
    source = source_with_layout(
        tmp_path,
        "complete-coverage",
        (
            IDENTITY,
            "FISSION MAGNETRON SPUTTERING SOURCE",
            fission,
            "TAU E-BEAM EVAPORATOR (METALS)",
            ebeam,
            "TES THERMAL BOAT SOURCE",
            thermal,
            "ORCA ORGANIC MATERIAL DEPOSITION SOURCE",
            organic,
            "APPLICATION",
            *applications,
        ),
    )
    omission = {
        "magnetron sputtering",
        "electron-beam evaporation",
        "thermal evaporation",
        "organic evaporation",
        "Perovskite research",
        "Research and development of new coatings",
        "Solar cells, semiconductor and battery R&D",
        "Optical coatings",
        "Sputter deposition",
        "Teaching and training",
        "insulator",
    }
    model = None

    def reply(payload):
        claims = [
            claim(payload, "magnetron sputtering", "method", "documented", fission),
            claim(payload, "electron-beam evaporation", "method", "documented", ebeam),
            claim(payload, "thermal evaporation", "method", "documented", thermal),
            claim(payload, "organic evaporation", "method", "documented", organic),
        ]
        material_quotes = {
            "metal": fission,
            "dielectric": fission,
            "insulator": fission,
            "semiconductor": fission,
            "organic": organic,
            "polymers": thermal,
        }
        claims.extend(
            claim(payload, term, "material", "documented", quote)
            for term, quote in material_quotes.items()
        )
        claims.extend(
            claim(payload, term, "application", "documented", term) for term in applications
        )
        if not payload.get("validation_feedback"):
            claims = [item for item in claims if item["term"] not in omission]
        return {"products": [atlas(payload, claims)]}

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model, max_attempts=2)

    assert result.model_attempts == len(model.calls) == 1
    assert len(result.assignments) == 1
    assignment = result.assignments[0]
    assert not any("partial brochure coverage" in warning for warning in result.warnings)
    assert {"electron-beam evaporation", "thermal evaporation", "organic evaporation"} <= {
        term.term for term in assignment.terms
    }
    assert {"Perovskite research", "Optical coatings", "Teaching and training"} <= {
        term.term for term in assignment.terms
    }
    assert not result.rejected_claims


def test_source_inventory_recovers_omitted_module_method_from_exact_quote(tmp_path):
    identity = "Korvus Technology HEX is a physical vapour deposition system."
    heading = "FISSION MAGNETRON SPUTTERING SOURCE"
    fission = (
        "The Fission magnetron sputtering source enables magnetron sputtering of metals, "
        "dielectric films, insulators, and semiconductors."
    )
    application = "Perovskite research"
    source = source_with_layout(
        tmp_path,
        "korvus-module-method",
        (identity, heading, fission, "APPLICATION", application),
    )

    def reply(payload):
        identity_ref = citation(payload, identity)
        return {
            "products": [
                {
                    "manufacturer": "Korvus Technology",
                    "manufacturer_source": identity_ref,
                    "product_family": "HEX",
                    "family_sources": [identity_ref],
                    "instrument_category": "physical vapour deposition system",
                    "category_source": identity_ref,
                    "claims": [
                        claim(payload, "metals", "material", "documented", fission),
                        claim(payload, "dielectric films", "material", "documented", fission),
                        claim(payload, "insulators", "material", "documented", fission),
                        claim(payload, "semiconductors", "material", "documented", fission),
                        claim(payload, application, "application", "documented", application),
                    ],
                }
            ]
        }

    result = interpret_product_documents(
        {"catalogue": source}, model=FixtureModel(reply), max_attempts=2
    )

    (assignment,) = result.assignments
    method = next(
        claim
        for claim in assignment.claims
        if claim.kind == "method" and claim.term == "magnetron sputtering"
    )
    assert result.model_attempts == 1
    assert method.source.excerpt == fission
    assert method.verification_basis == "source_inventory_exact_quote"
    assert method.evidence_verification == VerificationState.SUPPORTED
    assert method.status == ClaimStatus.OPTIONAL
    assert "configuration needs confirmation" in (method.configuration_dependency or "")
    assert "magnetron sputtering experimental methods" in assignment.publication_queries
    assert "magnetron sputtering laboratory research India" in assignment.institution_queries
    assert "Scientific techniques" not in assignment.unknown_capabilities
    assert not any("partial brochure coverage" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("module_text", "heading_is_supportable"),
    (
        (("APPLICATION", "Magnetron sputtering research"), False),
        (("Applications", "Magnetron sputtering research"), False),
        (
            (
                "Technical details",
                "The Fission magnetron sputtering source deposits thin films on substrates.",
            ),
            True,
        ),
        (
            (
                "Research applications",
                "The Fission magnetron sputtering source deposits thin films.",
            ),
            False,
        ),
        (("Materials", "The Fission magnetron sputtering source deposits thin films."), False),
        (
            (
                "Experimental methods",
                "The Fission magnetron sputtering source deposits thin films.",
            ),
            False,
        ),
        (("The Fission magnetron sputtering source is not supported.",), False),
        (("The Fission magnetron sputtering source availability is not specified.",), False),
    ),
)
def test_source_inventory_method_recovery_rejects_out_of_scope_or_negative_text(
    tmp_path, module_text, heading_is_supportable
):
    source = source_with_layout(
        tmp_path,
        "unsafe-module-method",
        (IDENTITY, "FISSION MAGNETRON SPUTTERING SOURCE", *module_text),
    )
    result = interpret_product_documents(
        {"catalogue": source},
        model=FixtureModel(lambda payload: {"products": [atlas(payload, [])]}),
    )

    (assignment,) = result.assignments
    method_claims = [
        claim.kind == "method" and claim.term == "magnetron sputtering"
        for claim in assignment.claims
    ]
    assert any(method_claims) is heading_is_supportable
    if heading_is_supportable:
        method = next(
            claim
            for claim in assignment.claims
            if claim.kind == "method" and claim.term == "magnetron sputtering"
        )
        assert "Fission magnetron sputtering source" in method.source.excerpt


def test_source_inventory_method_recovery_does_not_override_disputed_claim(tmp_path):
    method_quote = "The Fission magnetron sputtering source deposits thin films on substrates."
    source = source_with_layout(
        tmp_path,
        "disputed-module-method",
        (IDENTITY, "FISSION MAGNETRON SPUTTERING SOURCE", method_quote),
    )
    result = interpret_product_documents(
        {"catalogue": source},
        model=FixtureModel(
            lambda payload: {
                "products": [
                    atlas(
                        payload,
                        [
                            claim(
                                payload, "magnetron sputtering", "method", "disputed", method_quote
                            )
                        ],
                    )
                ]
            }
        ),
    )

    (assignment,) = result.assignments
    method_claims = [
        claim
        for claim in assignment.claims
        if claim.kind == "method" and claim.term == "magnetron sputtering"
    ]
    assert len(method_claims) == 1
    assert method_claims[0].status == ClaimStatus.DISPUTED
    assert method_claims[0].verification_basis == "luna_exact_source_quote"


def test_inventory_omissions_do_not_withhold_supported_product_identity(tmp_path):
    fission = (
        "The Fission magnetron sputtering source enables magnetron sputtering of metal, "
        "dielectric, insulator and semiconductor films."
    )
    ebeam = (
        "The TAU e-beam evaporator provides electron-beam evaporation of "
        "metals with precise control."
    )
    thermal = "The thermal boat source enables thermal evaporation of metals and polymers."
    organic = "The ORCA source provides organic evaporation of sensitive organic materials."
    applications = ("Perovskite research", "Sputter deposition")
    source = source_with_layout(
        tmp_path,
        "incomplete-coverage",
        (
            IDENTITY,
            "FISSION MAGNETRON SPUTTERING SOURCE",
            fission,
            "TAU E-BEAM EVAPORATOR (METALS)",
            ebeam,
            "TES THERMAL BOAT SOURCE",
            thermal,
            "ORCA ORGANIC MATERIAL DEPOSITION SOURCE",
            organic,
            "APPLICATION",
            *applications,
        ),
    )

    def reply(payload):
        claims = [
            claim(payload, "metal", "material", "documented", fission),
            claim(payload, "dielectric", "material", "documented", fission),
            claim(payload, "semiconductor", "material", "documented", fission),
            claim(payload, "organic", "material", "documented", organic),
            claim(payload, "polymers", "material", "documented", thermal),
        ]
        return {"products": [atlas(payload, claims)]}

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model, max_attempts=1)

    assert result.model_attempts == len(model.calls) == 1
    assert len(result.assignments) == 1
    assignment = result.assignments[0]
    assert not any("partial brochure coverage" in warning for warning in result.warnings)
    assert {"Perovskite research", "Sputter deposition"} <= {term.term for term in assignment.terms}
    assert {"metal", "dielectric", "insulators", "semiconductor", "organic", "polymers"} <= {
        term.term for term in assignment.terms
    }
    assert not result.rejected_claims


def test_partial_inventory_coverage_keeps_research_assignment(tmp_path):
    fission = (
        "The Fission magnetron sputtering source enables magnetron sputtering of metal and "
        "semiconductor films."
    )
    application = "Perovskite research"
    source = source_with_layout(
        tmp_path,
        "partial-coverage",
        (
            IDENTITY,
            "FISSION MAGNETRON SPUTTERING SOURCE",
            fission,
            "APPLICATIONS",
            application,
            "Optical coatings",
            "Teaching and training",
        ),
    )

    def reply(payload):
        return {
            "products": [
                atlas(
                    payload,
                    [
                        claim(payload, "magnetron sputtering", "method", "documented", fission),
                        claim(payload, application, "application", "documented", application),
                    ],
                )
            ]
        }

    model = FixtureModel(reply)
    result = interpret_product_documents({"catalogue": source}, model=model, max_attempts=1)

    assert result.model_attempts == 1
    assert len(result.assignments) == 1
    assert any(
        "Perovskite research" in query for query in result.assignments[0].publication_queries
    )
    assert not any("partial brochure coverage" in warning for warning in result.warnings)
    assert {"Optical coatings", "Teaching and training"} <= {
        term.term for term in result.assignments[0].terms
    }
    assert not result.rejected_claims

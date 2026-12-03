"""Offline contract tests; no model, provider or network calls."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.cp5.evidence import Journal
from app.discovery.fetch import FetchResult
from app.knowledge_graph.publication_evidence import publication_header_binds_byline
from app.research_harness.engine import (
    REVIEW_INSTRUCTIONS,
    Action,
    Citation,
    Lead,
    LeadClaim,
    LeadVerdict,
    ProductCapability,
    PublicationReference,
    ResearchBrief,
    ResearchEngine,
    ResearcherIdentifier,
    ResearchRound,
    ReviewBatch,
    UnresolvedSource,
    _exact_quote_span,
    _mentions,
    _source_url_identifies_doi,
)
from app.research_harness.web import (
    Limits,
    WebResearch,
    public_url,
    source_links,
    verify_provider_route,
)

ARTICLE = "https://example.org/article"
RESTRICTED_ARTICLE = "https://example.org/restricted-paper"
PROFILE = "https://example.org/faculty"
PRODUCT = "https://example.org/product.pdf"
METHOD = "Experimental methods: the film was deposited by radio frequency magnetron sputtering."
IDENTITY = "Authors: Researcher Example, Example Institute, India."
PROFILE_TEXT = (
    "Faculty profile: Researcher Example, Example Institute, India. Last updated November 2026."
)
PROD = "The instrument supports optional radio frequency magnetron sputtering sources."


class FakeProvider:
    name = "fixture"
    mode = "synthetic_offline"

    def __init__(self):
        self.calls = []

    def search(self, q, limit):
        self.calls.append(("search", q))
        return {
            "success": True,
            "data": {
                "web": [
                    {"url": ARTICLE, "title": "Synthetic study", "description": METHOD},
                    {"url": PROFILE, "title": "Synthetic profile", "description": PROFILE_TEXT},
                ]
            },
        }

    def extract(self, url):
        self.calls.append(("extract", url))
        return [{"url": url, "content": METHOD}]


class FakeDirect:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        text = IDENTITY + " " + METHOD if url == ARTICLE else PROFILE_TEXT
        body = ("<html><body><p>" + text + "</p></body></html>").encode()
        return FetchResult(
            url, url, 200, {"Content-Type": "text/html"}, body, True, "accepted_candidate"
        )


def _candidate_for_independent_gate(tmp_path, provider):
    journal = Journal(tmp_path / "independent-gate")
    web = WebResearch(provider, journal, Limits(search=4, direct=4), direct=FakeDirect())
    web.discovered.add(ARTICLE)
    captured = web._capture(
        ARTICLE,
        f"Synthetic sputtered thin films study. {IDENTITY} DOI: 10.5555/synthetic-study. {METHOD}",
        "direct_public_source",
        locator="synthetic original paper",
    )
    source_id = captured["source_id"]
    web.seen_urls[(ARTICLE, "direct")] = {
        "status": "ok",
        "source_id": source_id,
        "url": ARTICLE,
        "route": "direct_public_source",
    }
    engine = ResearchEngine(model=provider, journal=journal, web=web)
    engine._started = True
    product_source_id = "product:independent-gate"
    capability = ProductCapability(
        technique="RF magnetron sputtering",
        scope="optional source",
        availability="optional",
        citation=Citation(source_id=product_source_id, quote=PROD),
    )
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(capability,),
        applications=("thin films",),
        research_objective=(
            "Verify a candidate with a distinct direct publication or affiliation source."
        ),
        initial_queries=("Indian RF magnetron sputtering research",),
        terminology=(),
        exclusions=(),
    )
    engine.product_sources[product_source_id] = {"text": PROD}
    lead = Lead(
        name="Researcher Example",
        candidate_ref="researcher-example-gate",
        institution="Example Institute",
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="Named author of the paper.",
                citation=Citation(
                    source_id=source_id,
                    quote=(
                        f"Synthetic sputtered thin films study. {IDENTITY} "
                        "DOI: 10.5555/synthetic-study."
                    ),
                ),
                identity_basis="publication_byline",
                publication=PublicationReference(
                    title="Synthetic sputtered thin films study",
                    doi="10.5555/synthetic-study",
                ),
            ),
            LeadClaim(
                kind="publication_affiliation",
                statement="Institution is attached to the author byline.",
                citation=Citation(source_id=source_id, quote=IDENTITY),
            ),
            LeadClaim(
                kind="performed_method",
                statement="The paper reports the performed deposition method.",
                citation=Citation(source_id=source_id, quote=METHOD),
            ),
        ),
        relevance="direct_relevance",
        rationale="The paper reports a matching performed method.",
        unresolved=(),
    )
    lead_id = engine._capture(lead)
    return engine, lead_id


class _PositiveOfflineReviewer:
    def invoke(self, messages):
        packet = json.loads(messages[1].content)[0]
        lead_id = packet["lead_id"]
        lead = packet["lead"]
        result = ReviewBatch(
            verdicts=(
                LeadVerdict(
                    lead_id=lead_id,
                    claim_verdicts=tuple("supported" for _ in lead["claims"]),
                    identity_supported=True,
                    institution_supported=True,
                    capability_supported=True,
                    scientific_relevance_supported=True,
                    researcher_identity="supported",
                    scientific_relevance="supported",
                    current_affiliation="unresolved",
                    research_currency="unresolved",
                    commercial_demand="unresolved",
                    rationale="Synthetic offline adjudication.",
                ),
            )
        )
        return SimpleNamespace(
            content=result.model_dump_json(),
            tool_calls=[],
            response_metadata={"model": "gpt-6-luna"},
        )


def test_search_cache_and_source_membership(tmp_path):
    p = FakeProvider()
    web = WebResearch(p, Journal(tmp_path / "r"), Limits(search=1), direct=FakeDirect())
    assert web.fetch(ARTICLE)["status"] == "url_not_discovered"
    assert web.search("Indian magnetron sputtering")["status"] == "ok"
    assert web.search(" Indian MAGNETRON sputtering ")["cached"]
    assert web.search("other research method")["status"] == "search_budget_or_provider_stopped"
    r = web.fetch(ARTICLE)
    assert r["status"] == "ok" and r["route"] == "direct_public_source"
    assert web.fetch(ARTICLE)["cached"]
    assert METHOD in web.read(r["source_id"])["text"]
    assert len(p.calls) == 1


def test_source_links_discovers_visible_urls_but_not_hidden_or_unsafe_urls():
    navigation = "".join(f'<a href="/nav/{i}">Navigation</a>' for i in range(50))
    html = (
        "<html><body>"
        + """
    <a href="/related">Related article</a>
    """
        + navigation
        + """
    <p>Article DOI: https://doi.org/10.1116/6.0005309.</p>
    <a href="https://doi.org/10.1116/6.0005309">DOI</a>
    <script>https://hidden.example/script</script>
    <p>https://127.0.0.1/private</p>
    <p>https://example.org/?access_token=secret</p>
    </body></html>"""
    ).encode()

    links = source_links(html, "https://example.org/source")

    assert links[0] == "https://doi.org/10.1116/6.0005309"
    assert len(links) == 40
    assert "https://example.org/related" in links
    assert "https://hidden.example/script" not in links
    assert "https://127.0.0.1/private" not in links
    assert not any("access_token" in link for link in links)


def test_review_prompt_bounds_rationale_to_declared_schema():
    assert "at most 350 characters" in REVIEW_INSTRUCTIONS


def test_research_strategy_prompts_are_generic_and_cover_distinct_source_lanes():
    from app.research_harness.engine import FOLLOWUP_INSTRUCTIONS, RESEARCH_INSTRUCTIONS

    prompts = RESEARCH_INSTRUCTIONS + FOLLOWUP_INSTRUCTIONS
    for source_lane in (
        "conference proceedings",
        "institutional research reports",
        "faculty/lab directories",
        "dated events",
    ):
        assert source_lane in prompts
    assert "never retry that source through another" in prompts
    assert "unresolved_sources" in prompts
    assert "Mahendran" not in prompts
    assert "10.1116/6.0005309" not in prompts
    assert "original studies" in prompts
    assert "author bylines" in prompts
    normalized_prompts = " ".join(prompts.split())
    assert (
        "Use the OpenAlex route selectively for publication-first, method-led searches"
        in normalized_prompts
    )
    assert "Do not repeat an equivalent query through another route" in normalized_prompts
    assert (
        "fetch a selected public source directly before using any of its contents as evidence"
        in normalized_prompts
    )


def test_source_date_must_be_explicit_in_its_cited_quote():
    assert not ResearchEngine._date_is_explicit_in_quote(
        date(2026, 1, 1), "Paper title, Journal volume 44, issue 4 (2026)."
    )
    assert ResearchEngine._date_is_explicit_in_quote(
        date(2026, 6, 5), "Published June 5, 2026; RF magnetron sputtering."
    )
    assert ResearchEngine._date_is_explicit_in_quote(
        date(2026, 6, 5), "Published 2026-06-05; RF magnetron sputtering."
    )


def test_year_only_activity_keeps_year_precision_without_inventing_a_day():
    engine = ResearchEngine.__new__(ResearchEngine)
    engine.as_of = date(2026, 11, 29)
    year_only_quote = "Electrodes fabricated by RF magnetron sputtering (2026)."
    claim = LeadClaim(
        kind="recent_activity",
        statement="A 2026 experimental paper reports RF sputtering.",
        citation=Citation(source_id="source:paper", quote=year_only_quote),
        source_date=date(2026, 1, 1),
        source_year=2026,
    )
    assert not ResearchEngine._date_is_explicit_in_quote(claim.source_date, claim.citation.quote)
    assert ResearchEngine._year_is_explicit_in_quote(claim.source_year, claim.citation.quote)
    assert engine._claim_date_is_recent(claim)
    assert not engine._claim_date_is_recent(claim.model_copy(update={"source_year": 2023}))


def test_year_alone_does_not_establish_a_current_affiliation():
    engine = ResearchEngine.__new__(ResearchEngine)
    engine.as_of = date(2026, 11, 29)
    claim = LeadClaim(
        kind="current_affiliation",
        statement="Official profile lists a current role.",
        citation=Citation(source_id="source:profile", quote="Professor, Example Institute (2026)."),
        source_year=2026,
    )
    assert not engine._claim_date_is_recent(claim)


def test_historical_activity_requires_an_explicit_old_year_or_date():
    engine = ResearchEngine.__new__(ResearchEngine)
    engine.as_of = date(2026, 11, 29)
    historical = LeadClaim(
        kind="historical_activity",
        statement="An earlier paper reports the method.",
        citation=Citation(
            source_id="source:old-paper", quote="Experimental method reported in 2023."
        ),
        source_year=2023,
    )
    recent = historical.model_copy(
        update={
            "citation": Citation(
                source_id="source:recent-paper",
                quote="Experimental method reported in 2025.",
            ),
            "source_year": 2025,
        }
    )

    assert engine._claim_date_is_historical(historical)
    assert not engine._claim_date_is_historical(recent)


def test_commercial_demand_requires_recent_day_level_evidence():
    engine = ResearchEngine.__new__(ResearchEngine)
    engine.as_of = date(2026, 11, 29)
    dated_requirement = LeadClaim(
        kind="equipment_requirement",
        statement="An official record describes a current equipment requirement.",
        citation=Citation(
            source_id="source:requirement",
            quote="Equipment requirement published November 10, 2026.",
        ),
        source_date=date(2026, 11, 10),
    )
    year_only_requirement = dated_requirement.model_copy(
        update={
            "citation": Citation(
                source_id="source:year-only-requirement",
                quote="Equipment requirement published in 2026.",
            ),
            "source_date": None,
            "source_year": 2026,
        }
    )

    assert engine._claim_date_is_recent(dated_requirement)
    assert not engine._claim_date_is_recent(year_only_requirement)


def test_claim_date_and_year_cannot_conflict():
    with pytest.raises(ValidationError, match="source_date and source_year"):
        LeadClaim(
            kind="recent_activity",
            statement="A paper reports RF sputtering.",
            citation=Citation(source_id="source:paper", quote="Published June 5, 2026."),
            source_date=date(2026, 6, 5),
            source_year=2025,
        )


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/",
        "http://example.org/",
        "https://example.org/?access_token=abc",
        "https://a:b@example.org/",
        "https://example.org:444/",
    ],
)
def test_unsafe_urls(url):
    with pytest.raises(ValueError):
        public_url(url)


def test_provider_failure_does_not_rotate(tmp_path):
    class Broken(FakeProvider):
        def search(self, q, limit):
            self.calls.append(q)
            return {"success": False, "error": "429"}

    p = Broken()
    w = WebResearch(p, Journal(tmp_path / "r"), Limits())
    first = w.search("Indian thin films")
    assert first["status"] == "provider_transient_error"
    assert first["error_class"] == "rate_limited"
    assert w.search("Indian vacuum coating")["status"] == "provider_transient_error"
    assert w.search("Indian PVD systems")["status"] == "provider_stopped"
    assert w.search("Indian MBE labs")["status"] == "search_budget_or_provider_stopped"
    assert len(p.calls) == 3


def test_provider_route_check_counts_one_discovered_extract(tmp_path):
    provider = FakeProvider()
    web = WebResearch(provider, Journal(tmp_path / "route-check"), Limits(search=1, extract=1))

    result = verify_provider_route(web, "Korvus Technology HEX PVD system")

    assert result["status"] == "ok"
    assert result["provider"] == "fixture"
    assert result["url"] == ARTICLE
    assert web.summary()["search_attempts"] == 1
    assert web.summary()["extract_url_attempts"] == 1
    assert provider.calls == [
        ("search", "Korvus Technology HEX PVD system"),
        ("extract", ARTICLE),
    ]


def test_product_citation_rebinds_only_to_unique_exact_page(tmp_path):
    journal = Journal(tmp_path / "citation-rebind")
    engine = ResearchEngine(
        model=object(), journal=journal, web=WebResearch(FakeProvider(), journal, Limits())
    )
    expected_id = "product-source:correct-page"
    wrong_id = "product-source:truncated-id"
    quote = "The source supports optional thermal evaporation for thin films."
    engine.product_sources = {
        expected_id: {"text": "Brochure page: " + quote},
        "product-source:other-page": {"text": "A different manufacturer statement."},
    }
    capability = ProductCapability(
        technique="thermal evaporation",
        scope="Optional source configuration",
        availability="optional",
        citation=Citation(source_id=wrong_id, quote=quote),
    )
    brief = ResearchBrief(
        manufacturer="Example manufacturer",
        product_family="Example family",
        capabilities=(capability,),
        applications=(),
        research_objective=(
            "Investigate relevant experimental methods with exact evidence citations."
        ),
        terminology=(),
        initial_queries=("thin film thermal evaporation research",),
        exclusions=(),
    )

    corrected = engine._bind_product_citations(brief)

    assert corrected.capabilities[0].citation.source_id == expected_id
    assert corrected.capabilities[0].citation.quote == quote
    event = json.loads((journal.path / "events.jsonl").read_text().splitlines()[-1])
    assert event["kind"] == "product_citation_rebound"
    assert event["data"]["previous_source_id"] == wrong_id
    assert event["data"]["corrected_source_id"] == expected_id


def test_product_citation_rejects_ambiguous_quote_and_keeps_valid_capability(tmp_path):
    journal = Journal(tmp_path / "citation-ambiguous")
    engine = ResearchEngine(
        model=object(), journal=journal, web=WebResearch(FakeProvider(), journal, Limits())
    )
    quote = "The source supports optional thermal evaporation for thin films."
    valid_quote = "The manufacturer documents a separate magnetron source option."
    engine.product_sources = {
        "product-source:one": {"text": quote},
        "product-source:two": {"text": quote},
        "product-source:valid": {"text": valid_quote},
    }
    brief = ResearchBrief(
        manufacturer="Example manufacturer",
        product_family="Example family",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="Separate source option",
                availability="optional",
                citation=Citation(source_id="product-source:valid", quote=valid_quote),
            ),
            ProductCapability(
                technique="thermal evaporation",
                scope="Optional source configuration",
                availability="optional",
                citation=Citation(source_id="product-source:wrong", quote=quote),
            ),
        ),
        applications=(),
        research_objective=(
            "Investigate relevant experimental methods with exact evidence citations."
        ),
        terminology=(),
        initial_queries=("thin film thermal evaporation research",),
        exclusions=(),
    )

    corrected = engine._bind_product_citations(brief)

    assert len(corrected.capabilities) == 1
    assert corrected.capabilities[0].technique == "magnetron sputtering"
    assert engine.rejected_product_capabilities == [
        {
            "technique": "thermal evaporation",
            "source_id": "product-source:wrong",
            "quote_length": len(quote),
            "reason": "no_unique_exact_source",
        }
    ]
    event = json.loads((journal.path / "events.jsonl").read_text().splitlines()[-1])
    assert event["kind"] == "product_capability_rejected"


def test_invalid_model_schema_output_is_preserved(tmp_path):
    journal = Journal(tmp_path / "schema-rejection")

    class InvalidOutput:
        def invoke(self, messages):
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content='{"invalid":true}',
            )

    engine = ResearchEngine(
        model=InvalidOutput(), journal=journal, web=WebResearch(FakeProvider(), journal, Limits())
    )

    with pytest.raises(ValidationError):
        engine._call(ResearchBrief, "test structured response capture", {})

    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    rejected = next(event for event in events if event["kind"] == "model_schema_rejected")
    assert rejected["data"]["schema"] == "ResearchBrief"
    assert rejected["data"]["raw_output"] == '{"invalid":true}'
    assert rejected["data"]["errors"]


def test_search_only_done_is_deferred_until_direct_source_inspected(tmp_path):
    journal = Journal(tmp_path / "direct-source-required")
    provider = FakeProvider()
    web = WebResearch(provider, journal, Limits(), direct=FakeDirect())
    initial_receipt = web.search("Indian magnetron sputtering")
    quote = "The instrument supports optional radio frequency magnetron sputtering sources."
    brief = ResearchBrief(
        manufacturer="Example manufacturer",
        product_family="Example family",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="Optional source configuration",
                availability="optional",
                citation=Citation(source_id="product-source:example", quote=quote),
            ),
        ),
        applications=(),
        research_objective=(
            "Investigate relevant experimental methods with exact evidence citations."
        ),
        terminology=(),
        initial_queries=("Indian magnetron sputtering thin film research",),
        exclusions=(),
    )
    outputs = [
        ResearchRound(
            actions=(),
            leads=(),
            investigation_summary="Search snippets look inconclusive.",
            done=True,
        ),
        ResearchRound(
            actions=(Action(operation="fetch", url=ARTICLE),),
            leads=(),
            investigation_summary="Retrieved a direct source.",
            done=True,
        ),
        ResearchRound(
            actions=(),
            leads=(),
            investigation_summary="The source did not support a retained candidate.",
            done=True,
        ),
        ResearchRound(
            actions=(),
            leads=(),
            investigation_summary="Bounded recovery found no supported candidate.",
            done=True,
        ),
    ]

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            state = json.loads(messages[1].content)
            if self.calls == 1:
                assert "Fresh direct source text is still missing" in messages[0].content
            self.calls += 1
            if self.calls <= 3:
                assert state["latest_receipts"]
            else:
                assert self.calls == 4
                assert state["discovery_proposal_recovery"] is True
                assert state["latest_receipts"] == []
                assert any(
                    source["route"] == "direct_public_source"
                    for source in state["synthesis_sources"]
                )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=outputs[self.calls - 1].model_dump_json(),
            )

    script = Script()
    engine = ResearchEngine(model=script, journal=journal, web=web)
    engine.brief = brief
    engine.recent_receipts = [initial_receipt]

    engine._investigate(challenge=False, count=2)

    assert script.calls == 4
    assert any(source["route"] == "direct_public_source" for source in web.sources.values())
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(event["kind"] == "research_completion_deferred" for event in events)


def test_restricted_direct_source_never_rescued(tmp_path):
    class Denied:
        def fetch(self, url):
            return FetchResult(url, url, 403, {}, b"", False, "restricted_or_challenge")

    p = FakeProvider()
    w = WebResearch(p, Journal(tmp_path / "r"), Limits(), direct=Denied())
    w.search("Indian thin films")
    assert w.fetch(ARTICLE)["status"] == "restricted_or_challenge"
    assert w.fetch(ARTICLE, "provider")["status"] == "source_restricted"
    assert len(p.calls) == 1


def test_source_denial_is_terminal_for_that_url_but_not_the_research_batch(tmp_path):
    class Denied:
        def __init__(self):
            self.calls = []

        def fetch(self, url):
            self.calls.append(url)
            if url == ARTICLE:
                return FetchResult(url, url, 403, {}, b"", False, "restricted_or_challenge")
            return FakeDirect().fetch(url)

    class Script:
        def invoke(self, messages):
            assert "Every string value must be a JSON string literal" in messages[0].content
            output = ResearchRound(
                actions=(
                    Action(operation="fetch", url=ARTICLE, route="direct"),
                    Action(operation="fetch", url=ARTICLE, route="provider"),
                    Action(operation="search", query="distinct institutional research evidence"),
                    Action(operation="fetch", url=PROFILE, route="direct"),
                ),
                leads=(),
                investigation_summary="Inspect an official source before searching further.",
                done=False,
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=output.model_dump_json(),
            )

    provider = FakeProvider()
    direct = Denied()
    journal = Journal(tmp_path / "run")
    web = WebResearch(provider, journal, Limits(search=2, extract=1, direct=2), direct=direct)
    web.discovered.update({ARTICLE, PROFILE})
    engine = ResearchEngine(model=Script(), journal=journal, web=web, rounds=1)
    engine.brief = ResearchBrief(
        manufacturer="Example",
        product_family="Example PVD",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id="product:one", quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Verify relevant experimental methods from original public sources.",
        terminology=(),
        initial_queries=("Indian thin film sputtering research",),
        exclusions=(),
    )

    engine._investigate(challenge=False, count=1)

    assert direct.calls == [ARTICLE, PROFILE]
    assert provider.calls == [("search", "distinct institutional research evidence")]
    assert web.sources[next(iter(web.sources))]["url"] == PROFILE
    assert engine.source_unavailable_count == 2
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    unavailable = [event for event in events if event["kind"] == "research_source_unavailable"]
    assert len(unavailable) == 2
    assert all(event["data"]["access_terminated_for_source"] for event in unavailable)
    assert not any(event["kind"] == "research_stopped_on_source_restriction" for event in events)


def test_restricted_doi_equivalent_url_is_not_fetched_again(tmp_path):
    publisher_url = "https://pubs.acs.org/doi/pdf/10.1021/acsaem.4c02450?ref=article_openPDF"
    doi_url = "https://doi.org/10.1021/acsaem.4c02450"

    class Denied:
        def __init__(self):
            self.calls = []

        def fetch(self, url):
            self.calls.append(url)
            return FetchResult(url, url, 403, {}, b"", False, "restricted_or_challenge")

    direct = Denied()
    web = WebResearch(
        FakeProvider(),
        Journal(tmp_path / "doi-denied"),
        Limits(direct=1),
        direct=direct,
    )
    web.discovered.update({publisher_url, doi_url})

    first = web.fetch(publisher_url)
    equivalent = web.fetch(doi_url)

    assert first["status"] == "restricted_or_challenge"
    assert equivalent["status"] == "restricted_or_challenge"
    assert equivalent["cached"] is True
    assert direct.calls == [publisher_url]
    assert web.direct_count == 1


def test_successful_doi_equivalent_url_reuses_direct_capture(tmp_path):
    publisher_url = "https://link.springer.com/content/pdf/10.1007/s00339-021-04501-0.pdf"
    doi_url = "https://doi.org/10.1007/s00339-021-04501-0"
    direct = FakeDirect()
    web = WebResearch(
        FakeProvider(),
        Journal(tmp_path / "doi-success"),
        Limits(direct=1),
        direct=direct,
    )
    web.discovered.update({publisher_url, doi_url})

    first = web.fetch(publisher_url)
    equivalent = web.fetch(doi_url)

    assert first["status"] == "ok"
    assert equivalent["status"] == "ok"
    assert equivalent["source_id"] == first["source_id"]
    assert equivalent["cached"] is True
    assert direct.calls == [publisher_url]
    assert web.direct_count == 1


def test_seeded_source_denial_blocks_direct_and_provider_routes(tmp_path):
    provider = FakeProvider()
    direct = FakeDirect()
    web = WebResearch(
        provider,
        Journal(tmp_path / "run"),
        Limits(search=1, extract=1, direct=1),
        direct=direct,
    )
    web.discovered.add(ARTICLE)

    assert web.seed_denial(ARTICLE) == ARTICLE
    assert web.fetch(ARTICLE, "direct")["status"] == "source_restricted"
    assert web.fetch(ARTICLE, "provider")["status"] == "source_restricted"
    assert provider.calls == []
    assert direct.calls == []
    assert web.summary()["direct_source_attempts"] == 0


def test_tce_reference_combines_independent_sources_while_denied_paper_stays_unresolved(
    tmp_path,
):
    # Synthetic TCE-shaped regression fixture; it contains no copied TCE source text.
    journal = Journal(tmp_path / "tce-shaped-regression")
    provider = FakeProvider()
    direct = FakeDirect()
    web = WebResearch(provider, journal, Limits(search=4, extract=2, direct=6), direct=direct)
    denied_url = "https://journals.example/restricted-methods"
    web.discovered.add(denied_url)
    web.seed_denial(denied_url)
    assert web.fetch(denied_url, "direct")["status"] == "source_restricted"
    assert web.fetch(denied_url, "provider")["status"] == "source_restricted"
    assert direct.calls == []
    assert provider.calls == []

    proceedings = (
        "Authors: Researcher Example and Collaborator Example, Example Institute. "
        "Affiliation: Example Materials Laboratory, Example Institute. "
        "Experimental methods: reactive DC magnetron sputtering deposited tin nitride films. "
        "The 2025 proceedings report this experimental thin-film study."
    )
    directory = (
        "Faculty directory updated November 10, 2026: Researcher Example is Professor and "
        "Department Head at Example Institute."
    )
    event = "On March 12, 2026, Researcher Example chaired the institutional research event."
    facility = "The laboratory equipment register lists an existing 12-inch DC magnetron unit."
    source_ids = {
        "proceedings": web._capture(
            "https://example.org/proceedings/2025",
            proceedings,
            "direct_public_source",
            locator="synthetic proceedings pages",
        )["source_id"],
        "directory": web._capture(
            "https://example.org/physics/faculty",
            directory,
            "direct_public_source",
            locator="synthetic faculty directory",
        )["source_id"],
        "event": web._capture(
            "https://example.org/events/2026",
            event,
            "direct_public_source",
            locator="synthetic dated event page",
        )["source_id"],
        "facility": web._capture(
            "https://example.org/research/facilities",
            facility,
            "direct_public_source",
            locator="synthetic facility listing",
        )["source_id"],
    }
    product_source_id = "product:synthetic"
    quote = "The instrument supports optional radio frequency magnetron sputtering sources."
    capability = ProductCapability(
        technique="magnetron sputtering",
        scope="optional RF source",
        availability="optional",
        citation=Citation(source_id=product_source_id, quote=quote),
    )

    class Reviewer:
        def __init__(self):
            self.packet = None

        def invoke(self, messages):
            self.packet = json.loads(messages[1].content)
            packet = self.packet[0]
            claim_contexts = packet["claim_contexts"]
            assert (
                len(
                    {row["url"] for row in claim_contexts if row["route"] == "direct_public_source"}
                )
                == 4
            )
            assert {row["source_id"] for row in claim_contexts} >= set(source_ids.values())
            assert packet["unresolved_sources"] == [
                {
                    "url": denied_url,
                    "question": "The detailed method remains unverified.",
                    "status": "source_denied",
                }
            ]
            lead_id = packet["lead_id"]
            verdict = LeadVerdict(
                lead_id=lead_id,
                claim_verdicts=tuple("supported" for _ in packet["lead"]["claims"]),
                identity_supported=True,
                institution_supported=True,
                capability_supported=True,
                scientific_relevance_supported=True,
                researcher_identity="supported",
                scientific_relevance="supported",
                current_affiliation="supported",
                research_currency="current_or_recent",
                # Adversarial overclaim: no direct demand evidence is supplied.
                commercial_demand="supported",
                rationale="Synthetic independent source adjudication.",
            )
            result = ReviewBatch(verdicts=(verdict,))
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=result.model_dump_json(),
            )

    reviewer = Reviewer()
    engine = ResearchEngine(model=reviewer, journal=journal, web=web)
    engine.as_of = date(2026, 11, 29)
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(capability,),
        applications=("thin films",),
        research_objective=(
            "Investigate relevant experimental methods and separate science from demand."
        ),
        terminology=(),
        initial_queries=("thin film magnetron sputtering",),
        exclusions=(),
    )
    engine.product_sources[product_source_id] = {"text": quote}

    first_version = Lead(
        name="Researcher Example",
        candidate_ref="researcher-example-initial",
        institution="Example Institute",
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="Named experimental paper author.",
                citation=Citation(
                    source_id=source_ids["proceedings"],
                    quote=(
                        "Authors: Researcher Example and Collaborator Example, Example Institute."
                    ),
                ),
            ),
            LeadClaim(
                kind="publication_affiliation",
                statement="Affiliation listed with the proceedings paper.",
                citation=Citation(
                    source_id=source_ids["proceedings"],
                    quote="Affiliation: Example Materials Laboratory, Example Institute.",
                ),
            ),
            LeadClaim(
                kind="performed_method",
                statement="The experimental section reports the method.",
                citation=Citation(
                    source_id=source_ids["proceedings"],
                    quote=(
                        "Experimental methods: reactive DC magnetron sputtering deposited "
                        "tin nitride films."
                    ),
                ),
            ),
            LeadClaim(
                kind="recent_activity",
                statement="Recent proceedings report the study.",
                citation=Citation(
                    source_id=source_ids["proceedings"],
                    quote="The 2025 proceedings report this experimental thin-film study.",
                ),
                source_year=2025,
            ),
        ),
        relevance="direct_relevance",
        rationale="The synthetic experiment reports a matching performed method.",
        unresolved=(),
    )
    second_version = Lead(
        name="Researcher Example",
        candidate_ref="researcher-example-followup",
        institution="Example Institute",
        capability_index=0,
        claims=(
            first_version.claims[0],
            LeadClaim(
                kind="current_affiliation",
                statement="The dated official directory lists the current role.",
                citation=Citation(
                    source_id=source_ids["directory"],
                    quote=(
                        "Faculty directory updated November 10, 2026: Researcher Example is "
                        "Professor and Department Head at Example Institute."
                    ),
                ),
                source_date=date(2026, 11, 10),
            ),
            LeadClaim(
                kind="dated_event_role",
                statement="The candidate chaired a dated institutional event.",
                citation=Citation(
                    source_id=source_ids["event"],
                    quote=(
                        "On March 12, 2026, Researcher Example chaired the institutional "
                        "research event."
                    ),
                ),
                source_date=date(2026, 3, 12),
            ),
            LeadClaim(
                kind="facility",
                statement="A facility page lists existing equipment.",
                citation=Citation(
                    source_id=source_ids["facility"],
                    quote=(
                        "The laboratory equipment register lists an existing 12-inch DC "
                        "magnetron unit."
                    ),
                ),
            ),
        ),
        relevance="direct_relevance",
        rationale="More institutional evidence is available for the same candidate.",
        unresolved=("A separate detailed paper was denied.",),
        unresolved_sources=(
            UnresolvedSource(
                url=denied_url,
                question="The detailed method remains unverified.",
            ),
        ),
    )
    primary_id = first_version.lead_id
    engine._capture(first_version)
    engine._capture(second_version)

    supported, withheld = engine._review()

    assert len(engine.leads) == 1
    assert engine.candidate_aliases[second_version.lead_id] == primary_id
    assert supported and not withheld
    row = supported[0]
    assert row["lead_id"] == primary_id
    assert row["independent_direct_document_count"] == 0
    assert row["supported_direct_document_count"] == 4
    assert row["independent_validation_satisfied"] is False
    assert row["researcher_identity"] == "supported"
    assert row["scientific_relevance"] == "supported"
    assert row["publication_affiliation"] == "supported"
    assert row["current_affiliation"] == "supported_in_retrieved_source"
    assert row["research_currency"] == "current_or_recent"
    assert row["commercial_demand"] == "unresolved"
    assert row["commercial_qualification"] == "unknown"
    assert row["unresolved_sources"][0]["status"] == "source_denied"
    assert row["unresolved_sources"][0]["url"] == denied_url
    assert all(
        claim["citation"]["source_id"] in set(source_ids.values()) for claim in row["claims"]
    )
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(event["kind"] == "lead_candidate_merged" for event in events)
    assert not any(event["kind"] == "lead_rejected" for event in events)


def test_candidate_scoped_actions_are_bounded_and_do_not_starve_other_candidates(tmp_path):
    journal = Journal(tmp_path / "candidate-action-budget")
    provider = FakeProvider()
    web = WebResearch(provider, journal, Limits(search=4), direct=FakeDirect())
    source_id = web._capture(
        ARTICLE,
        IDENTITY,
        "direct_public_source",
        locator="synthetic source",
    )["source_id"]
    quote = "Authors: Researcher Example, Example Institute, India."

    def candidate(name):
        return Lead(
            name=name,
            candidate_ref=name.lower().replace(" ", "-"),
            institution="Example Institute",
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Named in the synthetic source.",
                    citation=Citation(source_id=source_id, quote=quote),
                ),
            ),
            relevance="potential_relevance",
            rationale="Candidate-specific investigation is bounded in the host.",
            unresolved=(),
        )

    first = candidate("Researcher Example")
    second = candidate("Researcher Two")
    same_round_version = first.model_copy(update={"candidate_ref": "researcher-example-round-one"})
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic family",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id="product:one", quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Test a candidate-scoped action budget without network access.",
        terminology=(),
        initial_queries=("synthetic query",),
        exclusions=(),
    )
    engine._capture(first)
    engine._capture(second)
    first_id = first.lead_id
    second_id = second.lead_id

    def read_action(lead_id):
        return Action(operation="read", source_id=source_id, lead_id=lead_id)

    scripted_rounds = [
        ResearchRound(
            actions=(
                Action(
                    operation="search",
                    query="Researcher Example faculty directory",
                ),
                Action(
                    operation="read",
                    source_id=source_id,
                    candidate_ref=same_round_version.candidate_ref,
                ),
            ),
            leads=(same_round_version,),
            investigation_summary="A candidate-targeted query must identify its candidate.",
            done=False,
        ),
        ResearchRound(
            actions=(
                read_action(first_id),
                read_action(first_id),
                read_action(first_id),
                read_action(first_id),
                read_action(second_id),
            ),
            leads=(),
            investigation_summary="Round one tests the per-round quota.",
            done=False,
        ),
        ResearchRound(
            actions=(read_action(first_id), read_action(first_id), read_action(first_id)),
            leads=(),
            investigation_summary="Round two reaches the candidate total cap.",
            done=False,
        ),
        ResearchRound(
            actions=(read_action(first_id),),
            leads=(),
            investigation_summary="Round three must stop at the candidate total cap.",
            done=False,
        ),
    ]

    class Script:
        def __init__(self):
            self.index = 0

        def invoke(self, messages):
            state = json.loads(messages[1].content)
            assert state["candidate_action_limits"]["per_candidate_total"] == 6
            result = scripted_rounds[self.index]
            self.index += 1
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=result.model_dump_json(),
            )

    engine.model = Script()
    engine._investigate(challenge=False, count=1)
    assert provider.calls == []
    engine._investigate(challenge=True, count=3)

    assert engine.candidate_action_counts == {first_id: 6, second_id: 1}
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    rejected = [
        event["data"]["reason"] for event in events if event["kind"] == "research_action_rejected"
    ]
    assert "candidate_action_requires_lead_id" in rejected
    assert "candidate_round_action_limit" in rejected
    assert "candidate_total_action_limit" in rejected


def test_ambiguous_candidate_reference_is_rejected_without_dispatch(tmp_path):
    journal = Journal(tmp_path / "ambiguous-candidate-reference")
    provider = FakeProvider()
    direct = FakeDirect()
    web = WebResearch(provider, journal, Limits(), direct=direct)
    source_id = web._capture(
        ARTICLE,
        IDENTITY,
        "direct_public_source",
        locator="synthetic source",
    )["source_id"]
    citation = Citation(source_id=source_id, quote=IDENTITY)

    def candidate(name):
        return Lead(
            name=name,
            candidate_ref="ambiguous-ref",
            institution="Example Institute",
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Named in the synthetic source.",
                    citation=citation,
                ),
            ),
            relevance="potential_relevance",
            rationale="This fixture tests fail-closed candidate reference resolution.",
            unresolved=(),
        )

    engine = ResearchEngine(model=object(), journal=journal, web=web)
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic family",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id="product:one", quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Test ambiguous same-round candidate references deterministically.",
        terminology=(),
        initial_queries=("synthetic query",),
        exclusions=(),
    )
    engine._capture(candidate("Researcher Example"))
    engine._capture(candidate("Researcher Two"))
    assert "ambiguous-ref" in engine.ambiguous_candidate_refs

    class Script:
        def invoke(self, messages):
            output = ResearchRound(
                actions=(
                    Action(
                        operation="read",
                        source_id=source_id,
                        candidate_ref="ambiguous-ref",
                    ),
                ),
                leads=(),
                investigation_summary="An ambiguous reference must not select a candidate.",
                done=False,
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=output.model_dump_json(),
            )

    engine.model = Script()
    engine._investigate(challenge=True, count=1)

    # The ambiguous planner reference is rejected; the host's candidate-ID
    # tagged follow-up searches still run for both distinct candidate records.
    assert set(engine.candidate_action_counts) == set(engine.leads)
    assert set(engine.followup_search_coverage) == set(engine.leads)
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(
        event["kind"] == "research_action_rejected"
        and event["data"]["reason"] == "ambiguous_candidate_ref"
        for event in events
    )


def test_iterative_research_continues_after_denial_and_independent_followup(tmp_path):
    journal = Journal(tmp_path / "run")
    provider = FakeProvider()

    class SelectiveDenied(FakeDirect):
        def fetch(self, url):
            self.calls.append(url)
            if url == RESTRICTED_ARTICLE:
                return FetchResult(url, url, 403, {}, b"", False, "restricted_or_challenge")
            text = IDENTITY + " " + METHOD if url == ARTICLE else PROFILE_TEXT
            body = ("<html><body><p>" + text + "</p></body></html>").encode()
            return FetchResult(
                url, url, 200, {"Content-Type": "text/html"}, body, True, "accepted_candidate"
            )

    direct = SelectiveDenied()
    web = WebResearch(provider, journal, Limits(), direct=direct)
    web.discovered.add(RESTRICTED_ARTICLE)
    path = tmp_path / "brochure.html"
    path.write_text("<html><body><p>" + PROD + "</p></body></html>")
    calls = []
    engine = None

    class Script:
        def invoke(self, messages):
            assert len(messages) == 2
            state = json.loads(messages[1].content)
            calls.append(messages[0].content)
            if len(calls) == 1:
                sid = state[0]["source_id"]
                value = ResearchBrief(
                    manufacturer="Synthetic manufacturer",
                    product_family="Synthetic PVD",
                    capabilities=(
                        {
                            "technique": "RF magnetron sputtering",
                            "scope": "optional source",
                            "availability": "optional",
                            "citation": {"source_id": sid, "quote": PROD},
                        },
                    ),
                    applications=("thin films",),
                    research_objective=(
                        "Investigate Indian researchers working on relevant experimental methods."
                    ),
                    terminology=("RF sputtering",),
                    initial_queries=("Indian magnetron sputtering",),
                    exclusions=(),
                )
            elif len(calls) == 2:
                value = ResearchRound(
                    actions=(
                        Action(operation="fetch", url=RESTRICTED_ARTICLE),
                        Action(operation="fetch", url=ARTICLE),
                    ),
                    leads=(),
                    investigation_summary="A denied article is recorded; inspect a distinct work.",
                    done=False,
                )
            elif len(calls) == 3:
                sid = next(s for s, e in web.sources.items() if e["url"] == ARTICLE)
                lead = Lead(
                    name="Researcher Example",
                    candidate_ref="researcher-example-main",
                    institution="Example Institute",
                    capability_index=0,
                    claims=(
                        LeadClaim(
                            kind="research_identity",
                            statement="Named paper author",
                            citation=Citation(source_id=sid, quote=IDENTITY),
                        ),
                        LeadClaim(
                            kind="publication_affiliation",
                            statement="Publication affiliation",
                            citation=Citation(source_id=sid, quote=IDENTITY),
                        ),
                        LeadClaim(
                            kind="performed_method",
                            statement="RF magnetron sputtering",
                            citation=Citation(source_id=sid, quote=METHOD),
                        ),
                    ),
                    relevance="direct_relevance",
                    rationale="Reported performed method matches optional source.",
                    unresolved=("current affiliation",),
                )
                value = ResearchRound(
                    actions=(), leads=(lead,), investigation_summary="Candidate found.", done=True
                )
            elif len(calls) == 4:
                assert "challenge" in messages[0].content
                lead_id = state["candidates"][0]["lead_id"]
                value = ResearchRound(
                    actions=(
                        Action(
                            operation="search",
                            query="Researcher Example faculty profile",
                            lead_id=lead_id,
                        ),
                        Action(operation="fetch", url=PROFILE, lead_id=lead_id),
                    ),
                    leads=(),
                    investigation_summary="Check current profile.",
                    done=False,
                )
            elif len(calls) == 5:
                lead_id = state["candidates"][0]["lead_id"]
                prior = engine.leads[lead_id]
                profile_id = next(s for s, e in web.sources.items() if e["url"] == PROFILE)
                independently_linked = prior.model_copy(
                    update={
                        "candidate_ref": "researcher-example-followup",
                        "claims": (
                            *prior.claims,
                            LeadClaim(
                                kind="research_identity",
                                statement="The separate faculty page identifies the researcher.",
                                citation=Citation(source_id=profile_id, quote=PROFILE_TEXT),
                            ),
                        ),
                    }
                )
                value = ResearchRound(
                    actions=(),
                    leads=(independently_linked,),
                    investigation_summary="Current status left unknown.",
                    done=True,
                )
            else:
                lead_id = state[0]["lead_id"]
                value = ReviewBatch(
                    verdicts=(
                        LeadVerdict(
                            lead_id=lead_id,
                            claim_verdicts=("supported", "supported", "supported", "supported"),
                            identity_supported=True,
                            institution_supported=True,
                            capability_supported=True,
                            scientific_relevance_supported=True,
                            researcher_identity="supported",
                            scientific_relevance="supported",
                            current_affiliation="unresolved",
                            research_currency="unresolved",
                            commercial_demand="unresolved",
                            rationale="Synthetic scripted adjudication, not scientific evaluation.",
                        ),
                    )
                )
            return SimpleNamespace(
                content=value.model_dump_json(),
                tool_calls=[],
                response_metadata={"model": "gpt-6-luna"},
            )

    engine = ResearchEngine(model=Script(), journal=journal, web=web, rounds=2, followup_rounds=2)
    result = engine.run(((path, PRODUCT),))
    assert result["status"] == "partial_supported", result
    assert len(result["supported"]) == 1
    assert result["supported"][0]["current_affiliation"] == "unknown"
    assert result["supported"][0]["commercial_qualification"] == "unknown"
    assert result["supported"][0]["independent_validation_satisfied"] is True
    assert result["supported"][0]["independent_direct_document_count"] == 1
    independent_claim_ids = result["supported"][0]["independently_supported_claim_ids"]
    assert len(independent_claim_ids) == 1
    assert set(independent_claim_ids) <= set(result["supported"][0]["claim_ids"])
    assert result["supported"][0]["independent_validation_policy"] == (
        "fresh-direct-distinct-work-material-claim-v2"
    )
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    independent_events = [
        event for event in events if event["kind"] == "independent_candidate_source"
    ]
    assert len(independent_events) == 1
    assert independent_events[0]["data"] == {
        "lead_id": result["supported"][0]["lead_id"],
        "source_id": result["supported"][0]["independent_followup_source_ids"][0],
        "validation_round": 1,
        "url": PROFILE,
    }
    assert direct.calls == [RESTRICTED_ARTICLE, ARTICLE, PROFILE]
    assert result["source_unavailable_count"] == 1
    assert len(calls) == 6
    assert len(provider.calls) == 2
    assert result["mode"] == "synthetic_offline"


def _run_offline_review_after_followup(engine, lead_id, action):
    class Planner:
        def invoke(self, messages):
            plan = ResearchRound(
                actions=(action,),
                leads=(),
                investigation_summary="Run one candidate-scoped follow-up action.",
                done=False,
            )
            return SimpleNamespace(
                content=plan.model_dump_json(),
                tool_calls=[],
                response_metadata={"model": "gpt-6-luna"},
            )

    engine.model = Planner()
    engine._investigate(challenge=True, count=1)
    engine.model = _PositiveOfflineReviewer()
    return engine._review()


def test_empty_candidate_search_does_not_count_as_independent_publication_validation(tmp_path):
    class EmptySearchProvider(FakeProvider):
        def search(self, query, limit):
            self.calls.append(("search", query))
            return {"success": True, "data": {"web": []}}

    provider = EmptySearchProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    supported, withheld = _run_offline_review_after_followup(
        engine,
        lead_id,
        Action(
            operation="search",
            query="Researcher Example faculty profile",
            lead_id=lead_id,
        ),
    )

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert withheld[0]["researcher_identity"] == "supported"
    assert withheld[0]["scientific_relevance"] == "supported"
    assert withheld[0]["current_affiliation"] == "unknown"
    assert withheld[0]["commercial_demand"] == "unresolved"
    assert withheld[0]["commercial_qualification"] == "unknown"
    assert withheld[0]["evidence_attribution"] == {
        "publication_authorship": "unknown",
        "study_method": "study_level_only",
        "individual_instrument_operation": "unknown",
    }
    assert withheld[0]["independent_followup_attempts"] == 1
    assert withheld[0]["independent_followup_source_ids"] == []
    assert withheld[0]["independent_validation_satisfied"] is False
    assert len(provider.calls) == 1
    assert provider.calls[0][0] == "search"
    assert "Example Institute" in provider.calls[0][1]
    assert "RF magnetron sputtering" in provider.calls[0][1]


def test_profile_identity_with_unrelated_publication_metadata_is_not_byline_authorship(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    source_id = engine.web._capture(
        PROFILE,
        PROFILE_TEXT,
        "direct_public_source",
        locator="synthetic official faculty profile",
    )["source_id"]
    lead = Lead(
        name="Researcher Example",
        candidate_ref="profile-identity",
        institution="Example Institute",
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="The official profile identifies Researcher Example.",
                citation=Citation(source_id=source_id, quote=PROFILE_TEXT),
                publication=PublicationReference(
                    title="Unrelated synthetic publication metadata",
                    doi="10.5555/unrelated",
                ),
            ),
        ),
        relevance="potential_relevance",
        rationale="An official profile provides identity context.",
        unresolved=(),
    )
    unsupported_byline_claim = lead.claims[0].model_copy(
        update={
            "statement": "Researcher Example is listed as an author of the unrelated publication.",
            "citation": Citation(
                source_id=source_id,
                quote=PROFILE_TEXT,
            ),
            "identity_basis": "publication_byline",
        }
    )
    name_missing_byline_claim = unsupported_byline_claim.model_copy(
        update={"citation": Citation(source_id=source_id, quote="Last updated November 2026.")}
    )
    attacker_doi = "10.1038/s41598-024-62192-y"
    attacker_title = "Synthetic Publisher Study"
    profile_sentence = "Faculty profile for Researcher Example: studies fixture spectroscopy."
    attacker_source_id = engine.web._capture(
        f"https://attacker.example/articles/{attacker_doi.split('/', 1)[1]}",
        f"{attacker_title}. DOI: {attacker_doi}. Authors: {profile_sentence}",
        "direct_public_source",
        locator="synthetic adversarial profile page",
    )["source_id"]
    nearby_author_heading_profile_claim = LeadClaim(
        kind="research_identity",
        statement="Researcher Example is listed as an author of the study.",
        citation=Citation(source_id=attacker_source_id, quote=profile_sentence),
        identity_basis="publication_byline",
        publication=PublicationReference(title=attacker_title, doi=attacker_doi),
    )
    suffix = attacker_doi.split("/", 1)[1]
    wrong_doi_source_id = engine.web._capture(
        f"https://www.nature.com/articles/{suffix}",
        f"{attacker_title}. DOI: 10.9999/{suffix}. "
        "Authors: Researcher Example and S. Collaborator.",
        "direct_public_source",
        locator="synthetic mismatched publisher DOI page",
    )["source_id"]
    wrong_doi_roster_claim = LeadClaim(
        kind="research_identity",
        statement="Researcher Example is listed as an author of the study.",
        citation=Citation(
            source_id=wrong_doi_source_id,
            quote="Authors: Researcher Example and S. Collaborator.",
        ),
        identity_basis="publication_byline",
        publication=PublicationReference(title=attacker_title, doi=attacker_doi),
    )
    engine._capture(
        lead.model_copy(
            update={
                "claims": (
                    *lead.claims,
                    unsupported_byline_claim,
                    name_missing_byline_claim,
                    nearby_author_heading_profile_claim,
                    wrong_doi_roster_claim,
                )
            }
        )
    )
    engine.model = _PositiveOfflineReviewer()

    _supported, withheld = engine._review()

    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert all(row["researcher_identity"] == "supported" for row in withheld)
    assert all(
        row["evidence_attribution"]["publication_authorship"] == "unknown" for row in withheld
    )
    assert all(
        row["evidence_attribution"]["individual_instrument_operation"] == "unknown"
        for row in withheld
    )
    assert not _source_url_identifies_doi(
        attacker_doi,
        f"https://attacker.example/articles/{attacker_doi.split('/', 1)[1]}",
    )
    assert _source_url_identifies_doi(attacker_doi, f"https://www.nature.com/articles/{suffix}")
    assert not _source_url_identifies_doi(
        f"10.9999/{suffix}", f"https://www.nature.com/articles/{suffix}"
    )
    assert _source_url_identifies_doi(attacker_doi, f"https://doi.org/{attacker_doi}")


def test_publication_byline_attribution_needs_doi_url_author_context_and_claim_statement(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    doi = "10.1038/s41598-024-62192-y"
    byline = "Authors: Researcher Example, S. Collaborator."
    source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        f"Synthetic Publisher Study. {byline} DOI: {doi}.",
        "direct_public_source",
        locator="publisher article header",
    )["source_id"]
    lead = Lead(
        name="Researcher Example",
        candidate_ref="publisher-byline",
        institution="Example Institute",
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="Researcher Example is listed as an author of the publisher study.",
                citation=Citation(
                    source_id=source_id,
                    quote=f"Synthetic Publisher Study. {byline} DOI: {doi}.",
                ),
                identity_basis="publication_byline",
                publication=PublicationReference(
                    title="Synthetic Publisher Study",
                    doi=doi,
                ),
            ),
        ),
        relevance="potential_relevance",
        rationale="The cited publisher record lists the candidate as an author.",
        unresolved=(),
    )
    unbound_claim = lead.claims[0].model_copy(
        update={"citation": Citation(source_id=source_id, quote=byline)}
    )
    assert not engine._publication_byline_supported(lead, unbound_claim, "supported")
    affiliation_doi_quote = (
        "Synthetic Publisher Study\n"
        "Researcher Example, Collaborator Example\n"
        f"Affiliations: Department of Physics, Example University, {doi}"
    )
    affiliation_doi_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        affiliation_doi_quote,
        "direct_public_source",
        locator="synthetic DOI embedded in affiliation value",
    )["source_id"]
    affiliation_doi_claim = lead.claims[0].model_copy(
        update={
            "citation": Citation(
                source_id=affiliation_doi_source_id,
                quote=affiliation_doi_quote,
            )
        }
    )
    affiliation_doi_lead = lead.model_copy(update={"claims": (affiliation_doi_claim,)})
    assert not engine._publication_byline_supported(
        affiliation_doi_lead, affiliation_doi_claim, "supported"
    )
    affiliation_label_quote = (
        "Synthetic Publisher Study\n"
        "Researcher Example, Collaborator Example\n"
        f"Affiliations: Department of Physics, DOI: {doi}"
    )
    assert not publication_header_binds_byline(
        affiliation_label_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        doi,
        source_text=affiliation_label_quote,
    )
    second_paper_quote = (
        "Synthetic Publisher Study\n"
        "Researcher Example, Collaborator Example\n"
        "Affiliations: Example University\n"
        f"Other paper title.\nDOI: {doi}"
    )
    assert not publication_header_binds_byline(
        second_paper_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        doi,
        source_text=second_paper_quote,
    )
    doi_header_quote = (
        "Synthetic Publisher Study\n"
        "Researcher Example, Collaborator Example.\n"
        f"DOI: https://doi.org/{doi}"
    )
    assert publication_header_binds_byline(
        doi_header_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        doi,
        source_text=doi_header_quote,
    )
    arxiv_quote = "Synthetic Publisher Study\nAuthors: Researcher Example, Collaborator Example."
    arxiv_url = "https://arxiv.org/pdf/2001.08974"
    arxiv_text = f"{arxiv_quote}\nMethods: copper was deposited using DC magnetron sputtering."
    arxiv_source_id = engine.web._capture(
        arxiv_url,
        arxiv_text,
        "direct_public_source",
        locator="synthetic arXiv article header",
    )["source_id"]
    arxiv_claim = lead.claims[0].model_copy(
        update={
            "citation": Citation(source_id=arxiv_source_id, quote=arxiv_quote),
            "publication": PublicationReference(title="Synthetic Publisher Study"),
        }
    )
    arxiv_lead = lead.model_copy(update={"claims": (arxiv_claim,)})
    assert engine._publication_byline_supported(arxiv_lead, arxiv_claim, "supported")
    assert publication_header_binds_byline(
        arxiv_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        None,
        source_url=arxiv_url,
        source_text=arxiv_text,
    )
    assert not publication_header_binds_byline(
        arxiv_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        None,
        source_url="https://arxiv.org.evil/pdf/2001.08974",
        source_text=arxiv_text,
    )
    assert not publication_header_binds_byline(
        arxiv_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        None,
        source_url="https://example.org/pdf/2001.08974",
        source_text=arxiv_text,
    )
    reference_quote = (
        f"Authors: Researcher Example and Collaborator Example.\n"
        f"References: Synthetic Publisher Study. DOI: {doi}"
    )
    reference_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        reference_quote,
        "direct_public_source",
        locator="synthetic separated reference block",
    )["source_id"]
    reference_claim = lead.claims[0].model_copy(
        update={"citation": Citation(source_id=reference_source_id, quote=reference_quote)}
    )
    reference_lead = lead.model_copy(update={"claims": (reference_claim,)})
    assert not engine._publication_byline_supported(reference_lead, reference_claim, "supported")
    cropped_doi_quote = (
        f"Synthetic Publisher Study\nAuthors: Researcher Example, Collaborator Example.\nDOI: {doi}"
    )
    cropped_doi_source = f"References\n{cropped_doi_quote}"
    cropped_doi_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        cropped_doi_source,
        "direct_public_source",
        locator="synthetic cropped reference entry",
    )["source_id"]
    cropped_doi_claim = lead.claims[0].model_copy(
        update={"citation": Citation(source_id=cropped_doi_source_id, quote=cropped_doi_quote)}
    )
    cropped_doi_lead = lead.model_copy(update={"claims": (cropped_doi_claim,)})
    assert not engine._publication_byline_supported(
        cropped_doi_lead, cropped_doi_claim, "supported"
    )
    cropped_arxiv_quote = (
        "Synthetic Publisher Study\nAuthors: Researcher Example, Collaborator Example."
    )
    cropped_arxiv_text = f"References\n{cropped_arxiv_quote}"
    cropped_arxiv_source_id = engine.web._capture(
        arxiv_url,
        cropped_arxiv_text,
        "direct_public_source",
        locator="synthetic cropped arXiv reference entry",
    )["source_id"]
    cropped_arxiv_claim = arxiv_claim.model_copy(
        update={"citation": Citation(source_id=cropped_arxiv_source_id, quote=cropped_arxiv_quote)}
    )
    cropped_arxiv_lead = arxiv_lead.model_copy(update={"claims": (cropped_arxiv_claim,)})
    assert not engine._publication_byline_supported(
        cropped_arxiv_lead, cropped_arxiv_claim, "supported"
    )
    for heading in (
        "Citations",
        "Cited by",
        "References (continued)",
        "I. References",
        "II. References",
        "A. References",
        "References list",
        "List of References",
        "Cited References",
        "Works consulted",
        "Cited literature",
        "Literature",
        "Related work",
        "Selected works",
    ):
        heading_source = f"{heading}\n{arxiv_quote}"
        assert not publication_header_binds_byline(
            arxiv_quote,
            "Researcher Example",
            "Synthetic Publisher Study",
            None,
            source_url=arxiv_url,
            source_text=heading_source,
        )
        heading_doi_quote = (
            "Synthetic Publisher Study\n"
            "Authors: Researcher Example, Collaborator Example.\n"
            f"DOI: {doi}"
        )
        heading_doi_source = f"{heading}\n{heading_doi_quote}"
        heading_doi_source_id = engine.web._capture(
            "https://www.nature.com/articles/s41598-024-62192-y",
            heading_doi_source,
            "direct_public_source",
            locator=f"synthetic cropped entry below {heading}",
        )["source_id"]
        heading_doi_claim = lead.claims[0].model_copy(
            update={
                "citation": Citation(
                    source_id=heading_doi_source_id,
                    quote=heading_doi_quote,
                )
            }
        )
        heading_doi_lead = lead.model_copy(update={"claims": (heading_doi_claim,)})
        assert not engine._publication_byline_supported(
            heading_doi_lead, heading_doi_claim, "supported"
        )
    for heading in (
        "Related articles",
        "Similar articles",
        "Related content",
        "Recommended reading",
        "Suggested reading",
        "Related publications",
    ):
        cropped_card_text = f"{heading}\nOther paper title\n{arxiv_quote}"
        assert not publication_header_binds_byline(
            arxiv_quote,
            "Researcher Example",
            "Synthetic Publisher Study",
            None,
            source_url=arxiv_url,
            source_text=cropped_card_text,
        )
        for card_summary in (
            "The Methods section describes sample preparation.",
            "Methods: used sputtering.",
            "The paper discusses Methods and results.",
        ):
            prose_card_text = f"{heading}\nOther paper title\n{arxiv_quote}\n{card_summary}"
            assert not publication_header_binds_byline(
                arxiv_quote,
                "Researcher Example",
                "Synthetic Publisher Study",
                None,
                source_url=arxiv_url,
                source_text=prose_card_text,
            )
        structured_card_text = (
            f"{heading}\nOther paper title\n{arxiv_quote}\nAbstract\nA card summary.\n"
            "Methods\nSputtering. " + "The film method was applied to several samples. " * 8
        )
        assert not publication_header_binds_byline(
            arxiv_quote,
            "Researcher Example",
            "Synthetic Publisher Study",
            None,
            source_url=arxiv_url,
            source_text=structured_card_text,
        )
        navigation_text = (
            f"{heading}\nOther paper title\n{arxiv_quote}\nAbstract\nCopper deposition.\n"
            "Introduction\n" + "Copper was deposited on glass and silicon under argon. " * 8
        )
        assert not publication_header_binds_byline(
            arxiv_quote,
            "Researcher Example",
            "Synthetic Publisher Study",
            None,
            source_url=arxiv_url,
            source_text=navigation_text,
        )
        doi_navigation_text = f"{heading}\nOther paper title\n{heading_doi_quote}"
        assert publication_header_binds_byline(
            heading_doi_quote,
            "Researcher Example",
            "Synthetic Publisher Study",
            doi,
            source_url="https://www.nature.com/articles/s41598-024-62192-y",
            source_text=doi_navigation_text,
        )
    card_then_article = (
        f"Related articles\n{arxiv_quote}\n{arxiv_quote}\nAbstract\nCopper deposition."
    )
    assert not publication_header_binds_byline(
        arxiv_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        None,
        source_url=arxiv_url,
        source_text=card_then_article,
    )
    card_before_unlabelled_parent = (
        f"Related articles\n{arxiv_quote}\nMain article title\n"
        "Parent Author, Another Person.\nAbstract\nUnrelated parent article text."
    )
    assert not publication_header_binds_byline(
        arxiv_quote,
        "Researcher Example",
        "Synthetic Publisher Study",
        None,
        source_url=arxiv_url,
        source_text=card_before_unlabelled_parent,
    )
    card_before_parent = (
        f"Related articles\nOther paper title\n{heading_doi_quote}\n"
        "Main page article title\nParent Author, Another Person.\n"
        "Abstract\nUnrelated parent article text."
    )
    card_source_id = engine.web._capture(
        "https://www.nature.com/articles/parent-article-2025",
        card_before_parent,
        "direct_public_source",
        locator="synthetic recommendation card followed by parent article",
    )["source_id"]
    card_claim = lead.claims[0].model_copy(
        update={
            "citation": Citation(source_id=card_source_id, quote=heading_doi_quote),
            "publication": PublicationReference(
                title="Synthetic Publisher Study",
                doi=doi,
            ),
        }
    )
    card_lead = lead.model_copy(update={"claims": (card_claim,)})
    assert not engine._publication_byline_supported(card_lead, card_claim, "supported")
    duplicate_card_text = (
        f"Related articles\n{heading_doi_quote}\n{heading_doi_quote}\nAbstract\nCopper deposition."
    )
    duplicate_card_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        duplicate_card_text,
        "direct_public_source",
        locator="synthetic duplicate recommendation and article header",
    )["source_id"]
    duplicate_card_claim = card_claim.model_copy(
        update={
            "citation": Citation(
                source_id=duplicate_card_source_id,
                quote=heading_doi_quote,
            )
        }
    )
    duplicate_card_lead = lead.model_copy(update={"claims": (duplicate_card_claim,)})
    assert not engine._publication_byline_supported(
        duplicate_card_lead, duplicate_card_claim, "supported"
    )
    abstract_card_text = (
        f"Related articles\n{heading_doi_quote}\nAbstract\nA recommended work summary."
    )
    abstract_card_source_id = engine.web._capture(
        "https://www.nature.com/articles/parent-article-2025",
        abstract_card_text,
        "direct_public_source",
        locator="synthetic recommendation card with abstract",
    )["source_id"]
    abstract_card_claim = card_claim.model_copy(
        update={
            "citation": Citation(
                source_id=abstract_card_source_id,
                quote=heading_doi_quote,
            )
        }
    )
    abstract_card_lead = lead.model_copy(update={"claims": (abstract_card_claim,)})
    assert not engine._publication_byline_supported(
        abstract_card_lead, abstract_card_claim, "supported"
    )
    structured_card_text = (
        f"Related articles\n{heading_doi_quote}\nAbstract\nA card summary.\nMethods\n"
        + "Sputtering was applied across glass and silicon samples. " * 8
    )
    structured_card_source_id = engine.web._capture(
        "https://www.nature.com/articles/parent-article-2025",
        structured_card_text,
        "direct_public_source",
        locator="synthetic recommendation card with structured abstract",
    )["source_id"]
    structured_card_claim = card_claim.model_copy(
        update={
            "citation": Citation(
                source_id=structured_card_source_id,
                quote=heading_doi_quote,
            )
        }
    )
    structured_card_lead = lead.model_copy(update={"claims": (structured_card_claim,)})
    assert not engine._publication_byline_supported(
        structured_card_lead, structured_card_claim, "supported"
    )
    prose_card_text = (
        f"Related articles\n{heading_doi_quote}\nThe Methods section describes sample preparation."
    )
    prose_card_source_id = engine.web._capture(
        "https://www.nature.com/articles/parent-article-2025",
        prose_card_text,
        "direct_public_source",
        locator="synthetic recommendation card with methods prose",
    )["source_id"]
    prose_card_claim = card_claim.model_copy(
        update={
            "citation": Citation(
                source_id=prose_card_source_id,
                quote=heading_doi_quote,
            )
        }
    )
    prose_card_lead = lead.model_copy(update={"claims": (prose_card_claim,)})
    assert not engine._publication_byline_supported(prose_card_lead, prose_card_claim, "supported")
    recommended_quote = (
        "Authors: Researcher Example and Collaborator Example.\n"
        f"Recommended reading: Synthetic Publisher Study. DOI: {doi}"
    )
    recommended_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        recommended_quote,
        "direct_public_source",
        locator="synthetic recommended reading card",
    )["source_id"]
    recommended_claim = lead.claims[0].model_copy(
        update={"citation": Citation(source_id=recommended_source_id, quote=recommended_quote)}
    )
    recommended_lead = lead.model_copy(update={"claims": (recommended_claim,)})
    assert not engine._publication_byline_supported(
        recommended_lead, recommended_claim, "supported"
    )
    prose_quote = (
        "Synthetic Publisher Study was cited in an unrelated article. "
        "Authors: Researcher Example and Collaborator Example. "
        f"This page also discusses other studies. DOI: {doi}"
    )
    prose_source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y",
        prose_quote,
        "direct_public_source",
        locator="synthetic unrelated article prose",
    )["source_id"]
    prose_claim = lead.claims[0].model_copy(
        update={"citation": Citation(source_id=prose_source_id, quote=prose_quote)}
    )
    prose_lead = lead.model_copy(update={"claims": (prose_claim,)})
    assert not engine._publication_byline_supported(prose_lead, prose_claim, "supported")
    engine._capture(lead)
    engine.model = _PositiveOfflineReviewer()

    supported, withheld = engine._review()

    assert len(supported) + len(withheld) == 1
    row = (supported or withheld)[0]
    assert row["evidence_attribution"]["publication_authorship"] == "publication_byline_supported"
    assert row["disposition"] == "provisional"
    assert _source_url_identifies_doi(doi, "https://www.nature.com/articles/s41598-024-62192-y")
    assert _source_url_identifies_doi(doi, f"https://dx.doi.org/{doi}")
    assert _source_url_identifies_doi(f"https://dx.doi.org/{doi}", f"https://dx.doi.org/{doi}")
    assert not _source_url_identifies_doi(
        doi, "https://www.nature.com/articles/s41598-024-62192-y-extra"
    )


def test_supported_byline_and_study_method_stay_separate_from_personal_operation(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    doi = "10.1038/s41598-024-62192-y"
    byline = "Authors: Researcher Example and S. Collaborator."
    method = "Methods: the study deposited the film by RF sputtering."
    source_id = engine.web._capture(
        f"https://doi.org/{doi}",
        f"Synthetic Publisher Study. {byline} DOI: {doi}. {method}",
        "direct_public_source",
        locator="publisher article header and methods",
    )["source_id"]
    publication = PublicationReference(
        title="Synthetic Publisher Study", doi=doi, method="RF sputtering"
    )
    lead = Lead(
        name="Researcher Example",
        candidate_ref="study-author",
        institution="Example Institute",
        capability_index=0,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="Researcher Example is listed as an author of the study.",
                citation=Citation(
                    source_id=source_id,
                    quote=f"Synthetic Publisher Study. {byline} DOI: {doi}.",
                ),
                identity_basis="publication_byline",
                publication=publication,
            ),
            LeadClaim(
                kind="performed_method",
                statement="The study reports RF sputtering.",
                citation=Citation(source_id=source_id, quote=method),
                publication=publication,
            ),
        ),
        relevance="potential_relevance",
        rationale="The original study reports a method relevant to the product area.",
        unresolved=("Individual operation and current appointment are unknown.",),
    )

    class Reviewer:
        def invoke(self, messages):
            instruction = " ".join(messages[0].content.split())
            assert "not which coauthor personally operated an instrument" in instruction
            assert (
                "Unknown personal operation or current appointment does not downgrade"
                in instruction
            )
            packet = json.loads(messages[1].content)[0]
            verdict = LeadVerdict(
                lead_id=packet["lead_id"],
                claim_verdicts=("supported", "supported"),
                identity_supported=True,
                institution_supported=False,
                capability_supported=False,
                scientific_relevance_supported=True,
                researcher_identity="supported",
                scientific_relevance="supported",
                current_affiliation="unresolved",
                research_currency="unresolved",
                commercial_demand="unresolved",
                rationale=(
                    "Byline and method support the study; individual operation remains unknown."
                ),
            )
            return SimpleNamespace(
                content=ReviewBatch(verdicts=(verdict,)).model_dump_json(),
                tool_calls=[],
                response_metadata={"model": "gpt-6-luna"},
            )

    engine._capture(lead)
    engine.model = Reviewer()
    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    row = withheld[0]
    assert row["disposition"] == "provisional"
    assert row["researcher_identity"] == "supported"
    assert row["scientific_relevance"] == "supported"
    assert row["evidence_attribution"] == {
        "publication_authorship": "publication_byline_supported",
        "study_method": "study_level_only",
        "individual_instrument_operation": "unknown",
    }
    assert row["current_affiliation"] == "unknown"
    assert row["commercial_demand"] == "unresolved"
    assert row["commercial_qualification"] == "unknown"


def test_retained_nature_byline_quote_supports_one_grouped_study_author(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    doi = "10.1038/s41598-024-62192-y"
    title = (
        "Sputtered thin film deposited laser induced graphene based novel micro-supercapacitor "
        "device for energy storage application"
    )
    byline = (
        "Sourav Sain\u200a1, Suman Chowdhury\u200a2, Sayantan Maity\u200a3, "
        "Gurupada Maity\u200a1 & Susanta Sinha Roy\u200a1*"
    )
    method = "The \u00adHfO2 was deposited on LIG using RF sputtering at 80 W."
    source_id = engine.web._capture(
        "https://www.nature.com/articles/s41598-024-62192-y.pdf?code=fixture",
        f"{title}.\n{byline}\nDOI: {doi}.\n{method}",
        "direct_public_source",
        locator="PDF page 1",
    )["source_id"]
    publication = PublicationReference(title=title, doi=doi, method="RF sputtering")
    identity_quote = f"{title}.\n{byline}\nDOI: {doi}"
    identity = LeadClaim(
        kind="research_identity",
        statement="Sourav Sain is listed as an author of the study.",
        citation=Citation(source_id=source_id, quote=identity_quote),
        publication=publication,
    )
    performed = LeadClaim(
        kind="performed_method",
        statement="The study reports RF sputtering.",
        citation=Citation(source_id=source_id, quote=method),
        publication=publication,
    )

    def lead(institution, cited_identity_quote=identity_quote):
        identity_claim = identity.model_copy(
            update={"citation": Citation(source_id=source_id, quote=cited_identity_quote)}
        )
        return Lead(
            name="Sourav Sain",
            candidate_ref="sourav_sain",
            institution=institution,
            capability_index=1,
            claims=(identity_claim, performed),
            relevance="potential_relevance",
            rationale="The retained article lists the author and reports sputtering.",
            unresolved=("Individual operation and current role remain unknown.",),
        )

    first = lead("Institution unverified")
    second = lead(
        "Institution unverified",
        identity_quote.replace("Sourav Sain", "Sourav\u00ad Sain"),
    )
    primary_id = engine._capture(first)
    assert primary_id is not None
    assert engine._capture(second) == primary_id
    assert len(engine.leads) == 1
    assert engine._publication_byline_supported(engine.leads[primary_id], identity, "supported")
    assert not _source_url_identifies_doi(
        doi, "https://www.nature.com/articles/s41598-024-62192-y-extra.pdf"
    )


def test_byline_roster_requires_exact_candidate_name(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    doi = "10.1038/s41598-024-62192-y"
    title = "Synthetic Publisher Study"
    byline = "Authors: Sourav Sain-Chowdhury and Collaborator Example."
    source_id = engine.web._capture(
        f"https://www.nature.com/articles/{doi.split('/', 1)[1]}",
        f"{title}. {byline} DOI: {doi}.",
        "direct_public_source",
        locator="publisher article header",
    )["source_id"]
    publication = PublicationReference(title=title, doi=doi)
    claim = LeadClaim(
        kind="research_identity",
        statement="Sourav Sain is listed as an author of the study.",
        citation=Citation(source_id=source_id, quote=f"{title}. {byline} DOI: {doi}."),
        publication=publication,
    )
    lead = Lead(
        name="Sourav Sain",
        candidate_ref="sourav_sain",
        institution="Example Institute",
        capability_index=1,
        claims=(claim,),
        relevance="potential_relevance",
        rationale="Adversarial name-prefix fixture.",
        unresolved=(),
    )

    engine._capture(lead)

    assert not engine._publication_byline_supported(lead, claim, "supported")


@pytest.mark.parametrize(
    ("candidate_name", "roster_name"),
    [
        ("Masse Person", "Maße Person"),
        ("J. Smith", "J. Smith"),
    ],
)
def test_byline_roster_rejects_homoglyph_and_initial_only_candidates(
    tmp_path, candidate_name: str, roster_name: str
):
    engine = _capture_fixture_engine(tmp_path)
    doi = "10.1038/s41598-024-62192-y"
    title = "Synthetic Publisher Study"
    byline = f"Authors: {roster_name} and Collaborator Example."
    source_id = engine.web._capture(
        f"https://www.nature.com/articles/{doi.split('/', 1)[1]}",
        f"{title}. {byline} DOI: {doi}.",
        "direct_public_source",
        locator="publisher article header",
    )["source_id"]
    publication = PublicationReference(title=title, doi=doi)
    claim = LeadClaim(
        kind="research_identity",
        statement=f"{candidate_name} is listed as an author of the study.",
        citation=Citation(source_id=source_id, quote=f"{title}. {byline} DOI: {doi}."),
        publication=publication,
    )
    lead = Lead(
        name=candidate_name,
        candidate_ref="ambiguous-name",
        institution="Example Institute",
        capability_index=1,
        claims=(claim,),
        relevance="potential_relevance",
        rationale="Adversarial name identity fixture.",
        unresolved=(),
    )

    engine._capture(lead)

    assert not engine._publication_byline_supported(lead, claim, "supported")


def test_mentions_does_not_fold_sharp_s_into_ss():
    assert _mentions("Maße Person", "Maße Person")
    assert not _mentions("Maße Person", "Masse Person")


def test_review_context_accepts_exact_quote_with_soft_hyphen_removed():
    excerpt = (
        "Prefix. The \u00adHfO2 was deposited on LIG using an Ar flow rate of 40 SCCM. Suffix."
    )
    quote = "The HfO2 was deposited on LIG using an Ar flow rate of 40 SCCM."

    context = ResearchEngine._context(excerpt, quote, margin=7)
    span = _exact_quote_span(quote, excerpt)
    assert span is not None
    assert excerpt[span[0] : span[1]] == excerpt.split("Prefix. ", 1)[1].split(" Suffix.", 1)[0]
    assert "\u00ad" in context


def test_recycled_discovery_source_does_not_count_as_independent_validation(tmp_path):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    supported, withheld = _run_offline_review_after_followup(
        engine,
        lead_id,
        Action(operation="fetch", url=ARTICLE, lead_id=lead_id),
    )

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert withheld[0]["independent_followup_attempts"] == 1
    assert withheld[0]["independent_followup_source_ids"] == []
    assert withheld[0]["independent_validation_satisfied"] is False
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    assert not any(event["kind"] == "independent_candidate_source" for event in events)


def test_same_url_direct_route_upgrade_is_not_a_distinct_independent_source(tmp_path):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    engine.web.seen_urls.pop((ARTICLE, "direct"))
    engine.web._capture(
        ARTICLE,
        f"{IDENTITY} {METHOD}",
        "fixture_provider_text",
        locator="synthetic provider preview of the same publication",
    )

    supported, withheld = _run_offline_review_after_followup(
        engine,
        lead_id,
        Action(operation="fetch", url=ARTICLE, lead_id=lead_id),
    )

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["independent_followup_attempts"] == 2
    assert withheld[0]["independent_followup_source_ids"] == []
    assert withheld[0]["independent_validation_satisfied"] is False


def test_mirror_of_same_doi_cannot_satisfy_independent_publication_validation(tmp_path):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    lead = engine.leads[lead_id]
    publication = lead.claims[0].publication
    mirror_url = "https://mirror.example/paper-copy"
    mirror_text = (
        "Mirror copy of a publisher article.\n"
        "Synthetic sputtered thin films study.\n"
        f"{IDENTITY}\n"
        f"DOI: {publication.doi}.\n"
        f"{METHOD}\n"
        "The archive records a different retrieval wrapper."
    )
    mirror_id = engine.web._capture(
        mirror_url,
        mirror_text,
        "direct_public_source",
        locator="synthetic alternate-URL copy of the same DOI work",
    )["source_id"]
    original_source = engine.web.sources[lead.claims[0].citation.source_id]
    mirror_source = engine.web.sources[mirror_id]
    assert mirror_source["retained_sha256"] != original_source["retained_sha256"]
    assert publication.doi in mirror_source["text"]

    mirror_method_claim = LeadClaim(
        kind="performed_method",
        statement="The mirrored study reports the performed method.",
        citation=Citation(source_id=mirror_id, quote=METHOD),
        publication=publication,
    )
    engine._capture(lead.model_copy(update={"claims": (*lead.claims, mirror_method_claim)}))
    engine.independent_sources[lead_id] = {mirror_id}
    engine.independent_attempts[lead_id] = 1
    engine.model = _PositiveOfflineReviewer()

    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert withheld[0]["independent_validation_satisfied"] is False
    assert withheld[0]["independently_supported_claim_ids"] == []
    assert withheld[0]["independent_direct_document_count"] == 0


def test_mirror_of_same_doi_cannot_validate_current_affiliation(tmp_path):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    lead = engine.leads[lead_id]
    publication = lead.claims[0].publication
    mirror_text = (
        "Mirror copy of Synthetic sputtered thin films study.\n"
        f"{IDENTITY}\n"
        f"DOI: {publication.doi}.\n"
        f"{METHOD}\n"
        "Researcher Example, Example Institute, India. Last updated November 10, 2026."
    )
    mirror_id = engine.web._capture(
        "https://mirror.example/current-copy",
        mirror_text,
        "direct_public_source",
        locator="synthetic alternate-URL copy of the seed DOI work",
    )["source_id"]
    current_affiliation = LeadClaim(
        kind="current_affiliation",
        statement="The duplicate article reports a current affiliation for the researcher.",
        citation=Citation(
            source_id=mirror_id,
            quote="Researcher Example, Example Institute, India. Last updated November 10, 2026.",
        ),
        source_date=date(2026, 11, 10),
    )
    engine._capture(lead.model_copy(update={"claims": (*lead.claims, current_affiliation)}))
    engine.independent_sources[lead_id] = {mirror_id}
    engine.independent_attempts[lead_id] = 1
    engine.model = _PositiveOfflineReviewer()

    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["independent_validation_satisfied"] is False
    assert withheld[0]["independently_supported_claim_ids"] == []
    assert withheld[0]["independent_direct_document_count"] == 0


def test_independent_profile_mentioning_seed_doi_can_validate_current_affiliation(tmp_path):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    lead = engine.leads[lead_id]
    publication = lead.claims[0].publication
    profile_text = (
        "Faculty profile: Researcher Example is a current faculty member at Example Institute, "
        f"India. Last updated November 10, 2026. Selected publication DOI: {publication.doi}."
    )
    profile_id = engine.web._capture(
        "https://example.edu/people/researcher-example",
        profile_text,
        "direct_public_source",
        locator="synthetic official current faculty profile",
    )["source_id"]
    current_affiliation = LeadClaim(
        kind="current_affiliation",
        statement="The official faculty profile lists a current role at Example Institute.",
        citation=Citation(source_id=profile_id, quote=profile_text),
        source_date=date(2026, 11, 10),
    )
    engine._capture(lead.model_copy(update={"claims": (*lead.claims, current_affiliation)}))
    engine.independent_sources[lead_id] = {profile_id}
    engine.independent_attempts[lead_id] = 1
    engine.model = _PositiveOfflineReviewer()

    supported, withheld = engine._review()

    assert not withheld
    assert len(supported) == 1
    assert supported[0]["independent_validation_satisfied"] is True
    assert len(supported[0]["independently_supported_claim_ids"]) == 1
    assert supported[0]["independent_direct_document_count"] == 1


def test_search_reserve_protects_followup_and_leaves_fetch_available(tmp_path):
    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.web.limits = Limits(search=8, direct=4)
    engine.brief = engine.brief.model_copy(
        update={"initial_queries": tuple(f"initial query {index}" for index in range(4))}
    )
    engine._initial_search()
    assert engine.discovery_search_attempts == 4

    discovery_rounds = [
        ResearchRound(
            actions=tuple(
                Action(operation="search", query=f"distinct discovery query {index}")
                for index in range(6)
            ),
            leads=(),
            investigation_summary="Use the discovery allocation.",
            done=False,
        ),
        ResearchRound(
            actions=tuple(
                Action(operation="search", query=f"extra discovery query {index}")
                for index in range(5)
            )
            + (Action(operation="fetch", url=PROFILE),),
            leads=(),
            investigation_summary="Searches must stop at the reserve; fetch remains available.",
            done=False,
        ),
    ]

    class Script:
        def __init__(self, plans):
            self.plans = iter(plans)

        def invoke(self, messages):
            state = json.loads(messages[1].content)
            allocation = state["search_allocation"]
            if allocation["phase"] == "discovery":
                assert allocation["total_cap"] == 8
                assert allocation["followup_reserve"] == 1
                assert allocation["discovery_cap"] == 7
                if allocation["discovery_used"] == 4:
                    assert allocation["discovery_remaining"] == 3
            plan = next(self.plans)
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=plan.model_dump_json(),
            )

    engine.model = Script(discovery_rounds)
    engine._investigate(challenge=False, count=2)

    assert len([call for call in provider.calls if call[0] == "search"]) == 7
    assert engine.discovery_search_attempts == 7
    assert (PROFILE, "direct") in engine.web.seen_urls
    allocation = engine._state(challenge=True)["search_allocation"]
    assert allocation["phase"] == "followup"
    assert allocation["shared_remaining"] == 1
    assert allocation["followup_reserve_remaining"] == 1

    engine.model = Script(
        [
            ResearchRound(
                actions=(
                    Action(
                        operation="search",
                        query="Researcher Example independent follow-up",
                        lead_id=lead_id,
                    ),
                ),
                leads=(),
                investigation_summary="Spend one reserved follow-up search.",
                done=False,
            )
        ]
    )
    engine._investigate(challenge=True, count=1)

    assert len([call for call in provider.calls if call[0] == "search"]) == 8
    assert engine.web.summary()["search_remaining"] == 0
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    reserve_rejections = [
        event
        for event in events
        if event["kind"] == "research_action_rejected"
        and event["data"]["reason"] == "independent_followup_search_reserve"
    ]
    assert len(reserve_rejections) == 8
    assert reserve_rejections[0]["data"]["followup_reserve"] == 1


def _add_candidate_variants(engine, lead_id, count):
    original = engine.leads[lead_id]
    candidate_ids = [lead_id]
    for index in range(1, count):
        candidate = original.model_copy(
            update={
                "name": f"Researcher Example {index}",
                "candidate_ref": f"researcher-example-{index}",
                "institution": f"Example Institute {index}",
            }
        )
        candidate_ids.append(engine._capture(candidate))
    return candidate_ids


def test_mandatory_followup_searches_cover_every_candidate_before_early_done(tmp_path):
    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    candidate_ids = _add_candidate_variants(engine, lead_id, 7)
    engine.web.limits = Limits(search=12, direct=8)

    class EarlyDone:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            state = json.loads(messages[1].content)
            if self.calls == 1:
                assert {item["lead_id"] for item in state["mandatory_followup_searches"]} == set(
                    candidate_ids
                )
            else:
                assert len(state["mandatory_followup_searches"]) == 1
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="Planner ends early; host coverage remains mandatory.",
                    done=True,
                ).model_dump_json(),
            )

    script = EarlyDone()
    engine.model = script
    engine.followup_rounds = 2
    engine._investigate(challenge=True, count=2)

    assert script.calls == 2
    assert set(engine.followup_search_coverage) == set(candidate_ids)
    for lead_id in candidate_ids:
        query = engine.followup_search_coverage[lead_id]["query"]
        candidate = engine.leads[lead_id]
        assert candidate.name in query
        assert candidate.institution in query
        assert "RF magnetron sputtering" in query
        assert engine.followup_search_coverage[lead_id]["mandatory"] is True
    assert engine.followup_coverage_summary["complete"] is True
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    assert any(
        event["kind"] == "research_completion_deferred"
        and event["data"]["reason"] == "candidate_followup_coverage_pending"
        for event in events
    )


def test_followup_coverage_groups_same_byline_work_without_merging_people_or_studies(tmp_path):
    provider = FakeProvider()
    engine, _lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.leads.clear()
    engine.web.limits = Limits(search=8, direct=4)
    title = "Synthetic sputtered thin films study"
    byline = "Authors: Researcher Example and S. Collaborator."
    method = "Methods: the study deposited films by RF sputtering."
    publications = (
        ("10.5555/same-study", "https://doi.org/10.5555/same-study", "Same Study Lab"),
        ("10.5555/same-study", "https://doi.org/10.5555/same-study", "Same Study Lab"),
        ("10.5555/same-study", "https://doi.org/10.5555/same-study", "Other Study Lab"),
        ("10.5555/other-study", "https://doi.org/10.5555/other-study", "Same Study Lab"),
        ("10.5555/same-study", "https://doi.org/10.5555/same-study", "Unknown"),
        (
            "10.5555/same-study",
            "https://doi.org/10.5555/same-study",
            "Same Study Lab / Other Institute",
        ),
    )
    candidate_ids = []
    for index, (doi, url, institution) in enumerate(publications):
        source_url = f"{url}?copy={index}" if index else url
        source_id = engine.web._capture(
            source_url,
            f"{title}. {byline} DOI: {doi}. {method}",
            "direct_public_source",
            locator=f"synthetic publication {index}",
        )["source_id"]
        lead = Lead(
            name="Researcher Example",
            candidate_ref=f"researcher-example-study-{index}",
            institution=institution,
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Researcher Example is listed as an author of the study.",
                    citation=Citation(
                        source_id=source_id,
                        quote=f"{title}. {byline} DOI: {doi}.",
                    ),
                    identity_basis="publication_byline",
                    publication=PublicationReference(title=title, doi=doi, method="RF sputtering"),
                ),
                LeadClaim(
                    kind="performed_method",
                    statement="The study reports RF sputtering.",
                    citation=Citation(source_id=source_id, quote=method),
                    publication=PublicationReference(title=title, doi=doi, method="RF sputtering"),
                ),
            ),
            relevance="direct_relevance",
            rationale="A synthetic same-name test candidate.",
            unresolved=(),
        )
        candidate_ids.append(engine._capture(lead))

    assert len(set(candidate_ids)) == 6
    groups = engine._pending_followup_search_groups()
    assert sorted(sorted(group["member_lead_ids"]) for group in groups) == sorted(
        [
            sorted(candidate_ids[:2]),
            [candidate_ids[2]],
            [candidate_ids[3]],
            [candidate_ids[4]],
            [candidate_ids[5]],
        ]
    )

    class EarlyDone:
        def invoke(self, _messages):
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="The host covers each same-study group once.",
                    done=True,
                ).model_dump_json(),
            )

    engine.model = EarlyDone()
    engine._investigate(challenge=True, count=1)

    assert set(engine.followup_search_coverage) == set(candidate_ids)
    assert engine.followup_coverage_summary["complete"] is True
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    coverage_events = [
        event["data"] for event in events if event["kind"] == "candidate_followup_search"
    ]
    assert len(coverage_events) == 5
    grouped_event = next(event for event in coverage_events if len(event["member_lead_ids"]) == 2)
    assert set(grouped_event["member_lead_ids"]) == set(candidate_ids[:2])
    singleton_members = {
        event["member_lead_ids"][0]
        for event in coverage_events
        if len(event["member_lead_ids"]) == 1
    }
    assert singleton_members == set(candidate_ids[2:])


def test_mandatory_followup_search_budget_records_exact_uncovered_candidates(tmp_path):
    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    candidate_ids = _add_candidate_variants(engine, lead_id, 4)
    engine.web.limits = Limits(search=2, direct=4)

    class EarlyDone:
        def invoke(self, messages):
            state = json.loads(messages[1].content)
            assert state["remaining_web_limits"]["search_remaining"] == 2
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="The remaining searches are reserved fairly.",
                    done=True,
                ).model_dump_json(),
            )

    engine.model = EarlyDone()
    engine._investigate(challenge=True, count=1)

    summary = engine.followup_coverage_summary
    assert summary["complete"] is False
    assert len(summary["searched_candidate_ids"]) == 2
    assert {row["lead_id"] for row in summary["uncovered"]} == set(candidate_ids) - set(
        summary["searched_candidate_ids"]
    )
    assert {row["reason"] for row in summary["uncovered"]} == {"search_budget_exhausted"}
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    incomplete = [
        event for event in events if event["kind"] == "candidate_followup_coverage_incomplete"
    ]
    assert len(incomplete) == 1
    assert incomplete[0]["data"] == summary


def test_appserver_safe_error_category_is_recorded_without_message(tmp_path):
    from app.appserver_chat import AppServerError

    journal = Journal(tmp_path / "safe-error-category")
    engine = ResearchEngine(
        model=FakeProvider(),
        journal=journal,
        web=WebResearch(FakeProvider(), journal, Limits()),
    )

    def fail_brief(_documents):
        raise AppServerError(
            "private raw provider detail",
            safe_summary={"category": "required_research_plan_tool_missing"},
        )

    engine.build_brief = fail_brief
    result = engine.run(documents=((tmp_path / "unused.pdf", None),))

    assert result["error_type"] == "AppServerError"
    assert result["error_category"] == "required_research_plan_tool_missing"
    blocked = [
        json.loads(line)
        for line in (journal.path / "events.jsonl").read_text().splitlines()
        if json.loads(line)["kind"] == "blocked"
    ][0]
    assert blocked["data"]["error_category"] == "required_research_plan_tool_missing"
    assert "private raw provider detail" not in (journal.path / "events.jsonl").read_text()


def test_final_discovery_fetch_is_synthesized_without_dispatching_synthesis_actions(tmp_path):
    journal = Journal(tmp_path / "terminal-discovery-synthesis")
    provider = FakeProvider()
    direct = FakeDirect()
    web = WebResearch(provider, journal, Limits(search=4, direct=4), direct=direct)
    web.discovered.add(ARTICLE)
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:terminal-synthesis"
    engine.product_sources[product_source_id] = {"text": PROD}
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(
            ProductCapability(
                technique="RF magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id=product_source_id, quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Retain exact source-backed researcher and performed-method evidence.",
        initial_queries=("synthetic researcher original study",),
        terminology=(),
        exclusions=(),
    )
    remaining = [4]

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            remaining[0] -= 1
            state = json.loads(messages[1].content)
            assert state["capability_index_map"][0]["capability_index"] == 0
            assert state["capability_index_map"][0]["technique"] == "RF magnetron sputtering"
            if self.calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="fetch", url=ARTICLE),),
                        leads=(),
                        investigation_summary="Fetch the original paper.",
                        done=True,
                    ).model_dump_json(),
                )
            assert "synthesis_sources" in state
            assert state["synthesis_sources"][0]["url"] == ARTICLE
            assert "[chars " in state["synthesis_sources"][0]["preview"]
            assert "Return no actions" in messages[0].content
            source_id = state["latest_receipts"][0]["source_id"]
            lead = Lead(
                name="Researcher Example",
                candidate_ref="researcher-example-synthesis",
                institution="Example Institute",
                capability_index=0,
                claims=(
                    LeadClaim(
                        kind="research_identity",
                        statement="The original byline names the researcher and institute.",
                        citation=Citation(source_id=source_id, quote=IDENTITY),
                    ),
                    LeadClaim(
                        kind="performed_method",
                        statement="The original paper reports the performed deposition method.",
                        citation=Citation(source_id=source_id, quote=METHOD),
                    ),
                ),
                relevance="potential_relevance",
                rationale="The original byline and methods support a provisional research lead.",
                unresolved=(),
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(Action(operation="search", query="must never dispatch"),),
                    leads=(lead,),
                    investigation_summary="Retain the byline and performed method provisionally.",
                    done=True,
                ).model_dump_json(),
            )

    script = Script()
    engine.model = script
    engine.model_remaining = lambda: remaining[0]
    engine._investigate(challenge=False, count=1)

    assert script.calls == 2
    assert remaining == [2]
    assert len(engine.leads) == 1
    retained = next(iter(engine.leads.values()))
    assert {claim.kind for claim in retained.claims} == {"research_identity", "performed_method"}
    assert all(claim.citation.source_id in web.sources for claim in retained.claims)
    assert direct.calls == [ARTICLE]
    assert provider.calls == []
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(event["kind"] == "research_receipt_synthesis" for event in events)
    assert any(
        event["kind"] == "research_action_rejected"
        and event["data"]["reason"] == "post_action_synthesis_no_dispatch"
        for event in events
    )


def test_final_followup_fetch_is_synthesized_into_candidate_evidence(tmp_path):
    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.web.discovered.add(PROFILE)
    existing = engine.leads[lead_id]
    method_source_id = next(
        claim.citation.source_id for claim in existing.claims if claim.kind == "performed_method"
    )
    method_start = engine.web.sources[method_source_id]["text"].index(METHOD)
    original = engine.leads[lead_id].model_copy(
        update={
            "claims": tuple(
                claim for claim in engine.leads[lead_id].claims if claim.kind != "performed_method"
            )
        }
    )
    engine.leads[lead_id] = original

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(
                            Action(operation="fetch", url=PROFILE, lead_id=lead_id),
                            Action(
                                operation="read",
                                source_id=method_source_id,
                                start=method_start,
                                length=len(METHOD),
                                lead_id=lead_id,
                            ),
                        ),
                        leads=(),
                        investigation_summary="Fetch a distinct current-profile source.",
                        done=True,
                    ).model_dump_json(),
                )
            state = json.loads(messages[1].content)
            assert state["challenge_existing_candidates"] is True
            assert {source["url"] for source in state["synthesis_sources"]} == {ARTICLE, PROFILE}
            assert any(
                source["url"] == ARTICLE and source["read_ranges"]
                for source in state["synthesis_sources"]
            )
            assert any(receipt.get("text") == METHOD for receipt in state["latest_receipts"])
            source_id = state["latest_receipts"][0]["source_id"]
            updated = original.model_copy(
                update={
                    "candidate_ref": "researcher-example-profile-update",
                    "claims": original.claims
                    + (
                        LeadClaim(
                            kind="current_affiliation",
                            statement="The official profile states the current institute.",
                            citation=Citation(source_id=source_id, quote=PROFILE_TEXT),
                        ),
                    ),
                }
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(Action(operation="search", query="must never dispatch in synthesis"),),
                    leads=(updated,),
                    investigation_summary="Attach exact profile evidence to the candidate.",
                    done=True,
                ).model_dump_json(),
            )

    script = Script()
    engine.model = script
    engine._investigate(challenge=True, count=1)

    assert script.calls == 2
    assert len(engine.leads) == 1
    updated_candidate = engine.leads[lead_id]
    profile_claims = [
        claim for claim in updated_candidate.claims if claim.citation.quote == PROFILE_TEXT
    ]
    assert len(profile_claims) == 1
    profile_source_id = profile_claims[0].citation.source_id
    assert profile_source_id in engine.independent_sources[lead_id]
    assert engine.web.sources[profile_source_id]["url"] == PROFILE
    mandatory_searches = [call for call in provider.calls if call[0] == "search"]
    assert len(mandatory_searches) == 1
    assert "Example Institute" in mandatory_searches[0][1]


def test_terminal_synthesis_keeps_prior_discovery_fetch_after_later_search_round(
    tmp_path,
):
    journal = Journal(tmp_path / "zero-lead-discovery-recovery")
    provider = FakeProvider()
    direct = FakeDirect()
    web = WebResearch(provider, journal, Limits(search=4, direct=4), direct=direct)
    web.discovered.add(ARTICLE)
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:discovery-recovery"
    engine.product_sources[product_source_id] = {"text": PROD}
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(
            ProductCapability(
                technique="RF magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id=product_source_id, quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Extract exact original byline and performed-method evidence.",
        initial_queries=("synthetic original study",),
        terminology=(),
        exclusions=(),
    )

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            state = json.loads(messages[1].content)
            assert state["capability_index_map"] == [
                {
                    "capability_index": 0,
                    "technique": "RF magnetron sputtering",
                    "scope": "optional source",
                    "availability": "optional",
                    "citation_source_id": product_source_id,
                }
            ]
            if self.calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="fetch", url=ARTICLE),),
                        leads=(),
                        investigation_summary="Fetch the original scholarly source.",
                        done=False,
                    ).model_dump_json(),
                )
            if self.calls == 2:
                assert state["latest_receipts"][0]["url"] == ARTICLE
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="search", query="later unrelated discovery"),),
                        leads=(),
                        investigation_summary="A later query did not propose a candidate.",
                        done=True,
                    ).model_dump_json(),
                )

            if self.calls == 3:
                assert state["discovery_proposal_recovery"] is False
                assert state["latest_receipts"][0]["url"] == ARTICLE
                assert len(state["synthesis_sources"]) == 1
                assert state["synthesis_sources"][0]["source_id"] in engine.discovery_source_ids
                summary = "No candidate was established from the receipt."
            else:
                assert self.calls == 4
                assert state["discovery_proposal_recovery"] is True
                assert state["synthesis_sources"][0]["url"] == ARTICLE
                summary = "The retained source still does not establish a candidate."
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary=summary,
                    done=True,
                ).model_dump_json(),
            )

    script = Script()
    engine.model = script
    engine._investigate(challenge=False, count=2)

    assert script.calls == 4
    assert not engine.leads
    assert direct.calls == [ARTICLE]
    assert [call for call in provider.calls if call[0] == "search"] == [
        ("search", "later unrelated discovery")
    ]
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    synthesis = next(
        event
        for event in events
        if event["kind"] == "research_receipt_synthesis"
        and event["data"]["mode"] == "terminal_receipts"
    )
    assert synthesis["data"]["lead_count"] == 0


def test_empty_terminal_synthesis_keeps_arxiv_source_for_kundu_recovery(tmp_path):
    article_url = "https://arxiv.org/abs/2601.01234v2"
    title = "Copper Thin Film Deposition by an Indigenous Sputtering System"
    byline = "Authors: Soumik Kumar Kundu, Samit Karmakar, and G. S. Taki"
    affiliation = "Soumik Kumar Kundu, Institute of Engineering & Management, Kolkata, India"
    method = "Experimental methods: copper thin films were deposited by DC magnetron sputtering."

    class Direct:
        def __init__(self):
            self.calls = []

        def fetch(self, url):
            self.calls.append(url)
            body = (
                "<html><body>"
                + "".join(f"<p>{line}</p>" for line in (title, byline, affiliation, method))
                + "</body></html>"
            ).encode()
            return FetchResult(
                url, url, 200, {"Content-Type": "text/html"}, body, True, "accepted_candidate"
            )

    journal = Journal(tmp_path / "empty-terminal-arxiv-recovery")
    provider = FakeProvider()
    direct = Direct()
    web = WebResearch(provider, journal, Limits(search=4, direct=4), direct=direct)
    web.discovered.add(article_url)
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:arxiv-recovery"
    engine.product_sources[product_source_id] = {"text": PROD}
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(
            ProductCapability(
                technique="magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id=product_source_id, quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Recover a candidate from a retained original arXiv paper.",
        initial_queries=("copper thin film sputtering India",),
        terminology=(),
        exclusions=(),
    )

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            state = json.loads(messages[1].content)
            if self.calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="fetch", url=article_url),),
                        leads=(),
                        investigation_summary="Fetch the original arXiv study.",
                        done=True,
                    ).model_dump_json(),
                )
            if self.calls == 2:
                assert state["discovery_proposal_recovery"] is False
                assert state["synthesis_sources"][0]["url"] == article_url
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(),
                        leads=(),
                        investigation_summary="No candidate was extracted on first synthesis.",
                        done=True,
                    ).model_dump_json(),
                )

            assert self.calls == 3
            assert state["discovery_proposal_recovery"] is True
            source_id = state["synthesis_sources"][0]["source_id"]
            assert source_id in engine.discovery_source_ids
            assert source_id not in engine.synthesized_source_ids
            lead = Lead(
                name="Soumik Kumar Kundu",
                candidate_ref="soumik-kumar-kundu",
                institution="Institute of Engineering & Management, Kolkata",
                capability_index=0,
                claims=(
                    LeadClaim(
                        kind="research_identity",
                        statement="Soumik Kumar Kundu is listed as an author of the paper.",
                        citation=Citation(source_id=source_id, quote=f"{title}\n{byline}"),
                        publication=PublicationReference(title=title),
                        identity_basis="publication_byline",
                    ),
                    LeadClaim(
                        kind="publication_affiliation",
                        statement="The paper lists Kundu's institutional affiliation.",
                        citation=Citation(source_id=source_id, quote=affiliation),
                        institution="Institute of Engineering & Management, Kolkata",
                    ),
                    LeadClaim(
                        kind="performed_method",
                        statement=(
                            "The paper reports copper films deposited by DC magnetron sputtering."
                        ),
                        citation=Citation(source_id=source_id, quote=method),
                        publication=PublicationReference(title=title),
                    ),
                ),
                relevance="direct_relevance",
                rationale="The original study reports a matching performed deposition method.",
                unresolved=("Individual instrument operation and current role are unknown.",),
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(lead,),
                    investigation_summary="Recover Kundu from the original byline and method.",
                    done=True,
                ).model_dump_json(),
            )

    script = Script()
    engine.model = script
    engine._investigate(challenge=False, count=1)

    assert script.calls == 3
    assert direct.calls == [article_url]
    assert provider.calls == []
    assert [lead.name for lead in engine.leads.values()] == ["Soumik Kumar Kundu"]
    candidate = next(iter(engine.leads.values()))
    assert {claim.kind for claim in candidate.claims} == {
        "research_identity",
        "publication_affiliation",
        "performed_method",
    }
    assert candidate.unresolved == (
        "Individual instrument operation and current role are unknown.",
    )
    assert engine.web.sources[next(iter(engine.discovery_source_ids))]["url"] == article_url
    engine._started = True
    engine.model = _PositiveOfflineReviewer()
    supported, withheld = engine._review()
    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert withheld[0]["independent_validation_satisfied"] is False


def test_terminal_synthesis_keeps_fetch_receipt_from_earlier_discovery_round(tmp_path):
    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.web.discovered.add(PROFILE)
    calls = 0

    class Script:
        def invoke(self, messages):
            nonlocal calls
            calls += 1
            state = json.loads(messages[1].content)
            if calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="fetch", url=PROFILE, lead_id=lead_id),),
                        leads=(),
                        investigation_summary="Fetch the official profile.",
                        done=False,
                    ).model_dump_json(),
                )
            if calls == 2:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(),
                        leads=(),
                        investigation_summary="No additional fetches are needed.",
                        done=True,
                    ).model_dump_json(),
                )

            assert calls == 3
            assert state["challenge_existing_candidates"] is False
            assert {row["url"] for row in state["synthesis_sources"]} == {PROFILE}
            assert any(row["url"] == PROFILE for row in state["latest_receipts"])
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="Profile evidence was reviewed.",
                    done=True,
                ).model_dump_json(),
            )

    engine.model = Script()
    engine._investigate(challenge=False, count=2)

    assert calls == 3
    assert [call for call in provider.calls if call[0] == "search"] == []


def test_failed_terminal_synthesis_leaves_source_for_zero_lead_recovery(tmp_path):
    journal = Journal(tmp_path / "failed-terminal-synthesis")
    provider = FakeProvider()
    article_url = "https://arxiv.org/abs/2601.01235v1"
    title = "Source-Bound Deposition of Example Thin Films"
    byline = "Authors: Researcher Example, Example Institute, India."
    identity_quote = f"{title}\n{byline}"
    affiliation = "Researcher Example, Example Institute, India."
    method = "Experimental methods: the film was deposited by radio frequency magnetron sputtering."

    class Direct:
        def fetch(self, url):
            body = (
                "<html><body>"
                + "".join(f"<p>{line}</p>" for line in (title, byline, affiliation, method))
                + "</body></html>"
            ).encode()
            return FetchResult(
                url, url, 200, {"Content-Type": "text/html"}, body, True, "accepted_candidate"
            )

    web = WebResearch(provider, journal, Limits(search=4, direct=4), direct=Direct())
    web.discovered.add(article_url)
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    product_source_id = "product:failed-terminal-synthesis"
    engine.product_sources[product_source_id] = {"text": PROD}
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(
            ProductCapability(
                technique="RF magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id=product_source_id, quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Recover a provisional lead after terminal synthesis fails.",
        initial_queries=("synthetic original study",),
        terminology=(),
        exclusions=(),
    )

    class Script:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            state = json.loads(messages[1].content)
            if self.calls == 1:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(Action(operation="fetch", url=article_url),),
                        leads=(),
                        investigation_summary="Fetch the original paper.",
                        done=True,
                    ).model_dump_json(),
                )
            if self.calls == 2:
                assert state["discovery_proposal_recovery"] is False
                raise ValueError("synthetic terminal synthesis failure")

            assert self.calls == 3
            assert state["discovery_proposal_recovery"] is True
            source_id = state["synthesis_sources"][0]["source_id"]
            assert source_id in engine.discovery_source_ids
            candidate = Lead(
                name="Researcher Example",
                candidate_ref="researcher-after-failed-synthesis",
                institution="Example Institute",
                capability_index=0,
                claims=(
                    LeadClaim(
                        kind="research_identity",
                        statement="The original author byline names Researcher Example.",
                        citation=Citation(source_id=source_id, quote=identity_quote),
                        publication=PublicationReference(title=title),
                        identity_basis="publication_byline",
                    ),
                    LeadClaim(
                        kind="publication_affiliation",
                        statement="The byline binds the researcher to the institute.",
                        citation=Citation(source_id=source_id, quote=affiliation),
                        institution="Example Institute",
                    ),
                    LeadClaim(
                        kind="performed_method",
                        statement="The paper reports radio frequency magnetron sputtering.",
                        citation=Citation(source_id=source_id, quote=method),
                        publication=PublicationReference(
                            title=title,
                            method="radio frequency magnetron sputtering",
                        ),
                    ),
                ),
                relevance="potential_relevance",
                rationale="The original source supports identity, affiliation, and method.",
                unresolved=("Current affiliation is unverified.",),
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(candidate,),
                    investigation_summary="Recovered a provisional source-backed lead.",
                    done=True,
                ).model_dump_json(),
            )

    script = Script()
    engine.model = script
    engine._investigate(challenge=False, count=1)

    assert script.calls == 3
    assert len(engine.leads) == 1
    assert engine.synthesized_source_ids == engine.discovery_source_ids
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(
        event["kind"] == "research_synthesis_unavailable"
        and event["data"]["error_type"] == "ValueError"
        for event in events
    )
    assert any(
        event["kind"] == "research_receipt_synthesis"
        and event["data"]["mode"] == "discovery_proposal_recovery"
        for event in events
    )


def test_unclassified_submitted_round_recovers_retained_source_without_replaying_actions(tmp_path):
    from app.appserver_chat import AppServerProtocolError

    provider = FakeProvider()
    engine, _initial_lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.leads.clear()
    article_url = "https://arxiv.org/abs/2601.01236v1"
    title = "Source-Bound Deposition of Example Thin Films"
    byline = "Authors: Researcher Example, Example Institute, India."
    identity_quote = f"{title}\n{byline}"
    affiliation = "Researcher Example, Example Institute, India."
    method = "Experimental methods: the film was deposited by radio frequency magnetron sputtering."
    receipt = engine.web._capture(
        article_url,
        f"{title}\n{byline}\n{affiliation}\n{method}",
        "direct_public_source",
        locator="retained arXiv source regression",
    )
    source_id = receipt["source_id"]
    engine.discovery_source_ids = {source_id}
    dispatches_before_recovery = list(provider.calls)

    class Planner:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            state = json.loads(messages[1].content)
            if self.calls == 1:
                raise AppServerProtocolError(
                    "private submitted failure details",
                    safe_summary={},
                )

            assert self.calls == 2
            assert state["discovery_proposal_recovery"] is True
            assert state["synthesis_sources"][0]["source_id"] == source_id
            lead = Lead(
                name="Researcher Example",
                candidate_ref="recovered-retained-source",
                institution="Example Institute",
                capability_index=0,
                claims=(
                    LeadClaim(
                        kind="research_identity",
                        statement="The original author byline names Researcher Example.",
                        citation=Citation(source_id=source_id, quote=identity_quote),
                        publication=PublicationReference(title=title),
                        identity_basis="publication_byline",
                    ),
                    LeadClaim(
                        kind="publication_affiliation",
                        statement="The author byline lists the institute.",
                        citation=Citation(source_id=source_id, quote=affiliation),
                        institution="Example Institute",
                    ),
                    LeadClaim(
                        kind="performed_method",
                        statement="The paper reports radio frequency magnetron sputtering.",
                        citation=Citation(source_id=source_id, quote=method),
                        publication=PublicationReference(
                            title=title,
                            method="radio frequency magnetron sputtering",
                        ),
                    ),
                ),
                relevance="potential_relevance",
                rationale="The retained original source supports a provisional lead.",
                unresolved=("Current affiliation is unverified.",),
            )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(lead,),
                    investigation_summary="Recovered a provisional lead from retained text.",
                    done=True,
                ).model_dump_json(),
            )

    planner = Planner()
    engine.model = planner
    engine._investigate(challenge=False, count=2)

    assert planner.calls == 2
    assert len(engine.leads) == 1
    assert source_id in engine.synthesized_source_ids
    assert engine.web.sources[source_id]["text"]
    assert provider.calls == dispatches_before_recovery
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    failure = next(
        event for event in events if event["kind"] == "research_round_unclassified_failure"
    )
    assert failure["data"]["error_category"] == "unclassified_app_server_failure"
    assert failure["data"]["model_call_replayed"] is False
    assert failure["data"]["web_actions_replayed"] is False
    assert any(
        event["kind"] == "research_receipt_synthesis"
        and event["data"]["mode"] == "discovery_proposal_recovery"
        for event in events
    )
    journal_text = (engine.journal.path / "events.jsonl").read_text()
    assert "private submitted failure details" not in journal_text


@pytest.mark.parametrize(
    "malformed_category",
    [
        "invalid_typed_research_plan",
        "invalid_required_tool_arguments",
        "invalid_required_tool_response_json",
        "invalid_required_tool_response_shape",
        "invalid_required_tool_response",
        "misbound_required_tool",
        "required_research_plan_tool_missing",
    ],
)
def test_malformed_final_followup_plan_preserves_lead_for_independent_review(
    tmp_path, malformed_category
):
    from app.appserver_chat import AppServerProtocolError

    provider = FakeProvider()
    engine, lead_id = _candidate_for_independent_gate(tmp_path, provider)

    class Planner:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                plan = ResearchRound(
                    actions=(
                        Action(
                            operation="search",
                            query="Researcher Example recent institutional research",
                            lead_id=lead_id,
                        ),
                    ),
                    leads=(),
                    investigation_summary="Attempt one candidate-scoped follow-up search.",
                    done=True,
                )
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=plan.model_dump_json(),
                )
            if self.calls == 2:
                raise AppServerProtocolError(
                    "raw malformed plan details are not safe for the journal",
                    safe_summary={
                        "category": malformed_category,
                        "issues": [
                            {"type": "extra_forbidden", "fields": ["actions", "[]", "query"]},
                            {"type": "untrusted_error", "fields": ["private_payload"]},
                        ],
                    },
                )
            return SimpleNamespace(
                response_metadata={"model": "gpt-6-luna"},
                tool_calls=[],
                content=ResearchRound(
                    actions=(),
                    leads=(),
                    investigation_summary="Finish the scheduled follow-up attempts.",
                    done=True,
                ).model_dump_json(),
            )

    planner = Planner()
    engine.model = planner
    engine._investigate(challenge=True, count=3)

    assert planner.calls == 3
    engine.model = _PositiveOfflineReviewer()
    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["disposition"] == "provisional"
    assert withheld[0]["independent_validation_satisfied"] is False
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    failure = next(event for event in events if event["kind"] == "research_round_planning_failed")
    assert failure["data"]["round_index"] == 2
    assert failure["data"]["error_category"] == malformed_category
    assert failure["data"]["issues"] == (
        [
            {"type": "extra_forbidden", "fields": ["actions", "[]", "query"]},
            {"type": "invalid_value", "fields": ["unknown_field"]},
        ]
        if malformed_category == "invalid_typed_research_plan"
        else []
    )
    assert any(event["kind"] == "independent_lead_review" for event in events)
    assert "raw malformed plan details" not in (engine.journal.path / "events.jsonl").read_text()


def test_malformed_followup_at_review_reserve_preserves_candidate_and_source(tmp_path):
    from app.appserver_chat import AppServerProtocolError

    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    source_ids = set(engine.web.sources)
    remaining = {"attempts": 2}

    def model_remaining():
        return remaining["attempts"]

    class MalformedPlanner:
        def invoke(self, _messages):
            remaining["attempts"] -= 1
            raise AppServerProtocolError(
                "malformed required tool arguments",
                safe_summary={"category": "invalid_required_tool_arguments"},
            )

    engine.model = MalformedPlanner()
    engine.model_remaining = model_remaining
    engine._investigate(challenge=True, count=1)

    assert remaining["attempts"] == 1
    assert lead_id in engine.leads
    assert set(engine.web.sources) == source_ids
    engine.model = _PositiveOfflineReviewer()
    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["independent_validation_satisfied"] is False
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    failure = next(event for event in events if event["kind"] == "research_round_planning_failed")
    assert failure["data"]["error_category"] == "invalid_required_tool_arguments"
    assert any(event["kind"] == "independent_lead_review" for event in events)


def test_all_recoverable_plan_failures_without_prior_round_fail_closed(tmp_path):
    from app.appserver_chat import AppServerProtocolError

    journal = Journal(tmp_path / "all-plan-failures")
    provider = FakeProvider()
    engine = ResearchEngine(
        model=object(),
        journal=journal,
        web=WebResearch(provider, journal, Limits(), direct=FakeDirect()),
        rounds=2,
    )
    product_source_id = "product:failed-planner"
    engine.product_sources[product_source_id] = {"text": PROD}
    brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic PVD",
        capabilities=(
            ProductCapability(
                technique="RF magnetron sputtering",
                scope="optional source",
                availability="optional",
                citation=Citation(source_id=product_source_id, quote=PROD),
            ),
        ),
        applications=(),
        research_objective="Test fail-closed status after all planning attempts fail.",
        initial_queries=("synthetic query",),
        terminology=(),
        exclusions=(),
    )

    def build_brief(_documents):
        engine.brief = brief
        return brief

    class BrokenPlanner:
        def invoke(self, _messages):
            raise AppServerProtocolError(
                "invalid plan details",
                safe_summary={"category": "invalid_typed_research_plan", "issues": []},
            )

    engine.build_brief = build_brief
    engine.model = BrokenPlanner()
    result = engine.run(documents=((tmp_path / "unused.pdf", None),))

    assert result["status"] == "blocked"
    assert result["blocked_stage"] == "adaptive_research"
    assert result["error_category"] == "invalid_typed_research_plan"
    assert engine.successful_research_rounds == 0
    events = [json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()]
    assert any(event["kind"] == "research_planning_phase_exhausted" for event in events)
    assert not any(event["kind"] == "independent_lead_review" for event in events)


def test_quota_appserver_error_is_not_recovered_as_a_planning_failure(tmp_path):
    from app.appserver_chat import AppServerProtocolError

    engine, _lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())

    class QuotaFailure:
        def invoke(self, _messages):
            raise AppServerProtocolError(
                "provider quota exceeded",
                safe_summary={"category": "quota_exhausted"},
            )

    engine.model = QuotaFailure()
    with pytest.raises(AppServerProtocolError):
        engine._investigate(challenge=True, count=1)
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    assert not any(event["kind"] == "research_round_planning_failed" for event in events)


def test_transient_no_action_failure_uses_retained_evidence_recovery_without_web_replay(
    tmp_path,
):
    from app.appserver_chat import AppServerProtocolError

    provider = FakeProvider()
    engine, _lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.leads.clear()
    engine._started = False
    source_id = next(iter(engine.web.sources))
    engine.discovery_source_ids = {source_id}
    captured_leads = []
    recovery_rounds = []
    web_attempts_at_recovery = []

    def recover_from_retained_sources(round_index):
        recovery_rounds.append(round_index)
        web_attempts_at_recovery.append(engine.web.summary()["web_attempts"])
        source = engine.web.sources[source_id]
        identity_quote = IDENTITY
        lead = Lead(
            name="Researcher Example",
            candidate_ref="retained-source-recovery",
            institution="Example Institute",
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Named author of the paper.",
                    citation=Citation(source_id=source_id, quote=identity_quote),
                ),
            ),
            relevance="potential_relevance",
            rationale="Offline recovery from a retained direct source.",
            unresolved=(),
        )
        engine._capture(lead)
        engine.synthesized_source_ids.add(source_id)
        captured_leads.append(lead)
        assert source["route"] == "direct_public_source"

    engine._recover_zero_lead_discovery = recover_from_retained_sources

    class Planner:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                raise AppServerProtocolError(
                    "private transport detail",
                    safe_summary={
                        "category": "transient_pre_turn_failure",
                        "phase": "pre_turn",
                        "retryable": True,
                    },
                )
            if self.calls == 2:
                return SimpleNamespace(
                    response_metadata={"model": "gpt-6-luna"},
                    tool_calls=[],
                    content=ResearchRound(
                        actions=(),
                        leads=(),
                        investigation_summary="Continue to candidate adjudication.",
                        done=True,
                    ).model_dump_json(),
                )
            return SimpleNamespace(
                **_PositiveOfflineReviewer().invoke(_messages).__dict__,
            )

    planner = Planner()
    engine.model = planner
    engine.rounds = 1
    engine.followup_rounds = 1
    brief = engine.brief
    engine.build_brief = lambda _documents: brief
    result = engine.run()

    assert planner.calls == 3
    assert recovery_rounds == [1]
    assert len(captured_leads) == 1
    assert len(engine.leads) == 1
    # The one new web attempt is the required candidate-ID-tagged follow-up
    # after retained-source recovery created an eligible candidate.
    assert engine.web.summary()["web_attempts"] == web_attempts_at_recovery[0] + 1
    assert result["status"] != "blocked", (
        result.get("blocked_stage"),
        result.get("error_type"),
        result.get("error_category"),
    )
    assert "blocked_stage" not in result
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    recovered = next(
        event for event in events if event["kind"] == "research_round_preflight_recovery_started"
    )
    assert recovered["data"]["no_action_confirmed"] is True
    assert recovered["data"]["web_actions_replayed"] is False
    assert not any(event["kind"] == "blocked" for event in events)
    assert any(event["kind"] == "independent_lead_review" for event in events)
    assert "private transport detail" not in (engine.journal.path / "events.jsonl").read_text()


def test_failed_retained_source_recovery_keeps_run_blocked_without_raw_error(tmp_path):
    from app.appserver_chat import AppServerProtocolError

    provider = FakeProvider()
    engine, _lead_id = _candidate_for_independent_gate(tmp_path, provider)
    engine.leads.clear()
    engine._started = False
    engine.rounds = 1
    source_id = next(iter(engine.web.sources))
    engine.discovery_source_ids = {source_id}

    def fail_recovery(_round_index):
        raise AppServerProtocolError(
            "private recovery synthesis payload",
            safe_summary={"category": "recovery_synthesis_failed"},
        )

    engine._recover_zero_lead_discovery = fail_recovery

    class Planner:
        def invoke(self, _messages):
            raise AppServerProtocolError(
                "private preflight payload",
                safe_summary={
                    "category": "transient_pre_turn_failure",
                    "phase": "pre_turn",
                    "retryable": True,
                },
            )

    engine.model = Planner()
    brief = engine.brief
    engine.build_brief = lambda _documents: brief
    result = engine.run()

    assert result["status"] == "blocked"
    assert result["blocked_stage"] == "adaptive_research"
    assert result["error_category"] == "recovery_synthesis_failed"
    events = [
        json.loads(line) for line in (engine.journal.path / "events.jsonl").read_text().splitlines()
    ]
    failure = next(
        event for event in events if event["kind"] == "research_round_preflight_recovery_failed"
    )
    assert failure["data"]["error_category"] == "recovery_synthesis_failed"
    serialized = (engine.journal.path / "events.jsonl").read_text()
    assert "private preflight payload" not in serialized
    assert "private recovery synthesis payload" not in serialized


def test_contradicted_publication_attribution_blocks_candidate_despite_current_affiliation(
    tmp_path,
):
    engine, lead_id = _candidate_for_independent_gate(tmp_path, FakeProvider())
    engine.as_of = date(2026, 11, 29)
    directory_quote = (
        "Faculty directory updated November 10, 2026: Researcher Example is Professor and "
        "Department Head at Example Institute."
    )
    directory_id = engine.web._capture(
        "https://example.org/faculty/researcher-example",
        directory_quote,
        "direct_public_source",
        locator="synthetic current faculty directory",
    )["source_id"]
    prior = engine.leads[lead_id]
    linked_version = prior.model_copy(
        update={
            "candidate_ref": "researcher-example-current-affiliation",
            "claims": (
                *prior.claims,
                LeadClaim(
                    kind="current_affiliation",
                    statement="The dated official directory lists the current affiliation.",
                    citation=Citation(source_id=directory_id, quote=directory_quote),
                    source_date=date(2026, 11, 10),
                ),
            ),
        }
    )
    primary_id = engine._capture(linked_version)
    engine.independent_sources[primary_id] = {directory_id}
    engine.independent_attempts[primary_id] = 1

    class ContradictoryPublicationReviewer:
        def invoke(self, messages):
            packet = json.loads(messages[1].content)[0]
            lead = packet["lead"]
            result = ReviewBatch(
                verdicts=(
                    LeadVerdict(
                        lead_id=packet["lead_id"],
                        claim_verdicts=("supported", "contradicted", "supported", "supported"),
                        identity_supported=True,
                        institution_supported=True,
                        capability_supported=True,
                        scientific_relevance_supported=True,
                        researcher_identity="supported",
                        scientific_relevance="supported",
                        current_affiliation="supported",
                        research_currency="unresolved",
                        commercial_demand="unresolved",
                        rationale=(
                            "Synthetic test: publication affiliation contradicts current directory."
                        ),
                    ),
                )
            )
            assert len(lead["claims"]) == 4
            return SimpleNamespace(
                content=result.model_dump_json(),
                tool_calls=[],
                response_metadata={"model": "gpt-6-luna"},
            )

    engine.model = ContradictoryPublicationReviewer()
    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 1
    assert withheld[0]["publication_affiliation"] == "contradicted"
    assert withheld[0]["current_affiliation_assessment"] == "supported"
    assert withheld[0]["disposition"] == "rejected"


def test_default_14_attempt_schedule_completes_three_reviews_for_five_candidates(tmp_path):
    journal = Journal(tmp_path / "fourteen-attempt-schedule")
    web = WebResearch(FakeProvider(), journal, Limits())
    product_source_id = "product:schedule"
    source_text = "\n".join(
        f"Authors: Researcher {index}, Institute {index}." for index in range(5)
    )
    source_id = web._capture(
        ARTICLE,
        source_text,
        "direct_public_source",
        locator="synthetic five-author source",
    )["source_id"]
    capability = ProductCapability(
        technique="thin-film research",
        scope="optional source",
        availability="optional",
        citation=Citation(source_id=product_source_id, quote=PROD),
    )
    candidates = tuple(
        Lead(
            name=f"Researcher {index}",
            candidate_ref=f"researcher-{index}",
            institution=f"Institute {index}",
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Named researcher in a synthetic paper byline.",
                    citation=Citation(
                        source_id=source_id,
                        quote=f"Authors: Researcher {index}, Institute {index}.",
                    ),
                ),
            ),
            relevance="potential_relevance",
            rationale="A synthetic candidate for testing bounded adjudication scheduling.",
            unresolved=(),
        )
        for index in range(5)
    )

    class BudgetedScript:
        def __init__(self):
            self.calls = 0
            self.research_calls = 0
            self.followup_calls = 0
            self.review_calls = 0

        def invoke(self, messages):
            self.calls += 1
            payload = json.loads(messages[1].content)
            if isinstance(payload, list):
                self.review_calls += 1
                verdicts = tuple(
                    LeadVerdict(
                        lead_id=item["lead_id"],
                        claim_verdicts=("unresolved",),
                        identity_supported=False,
                        institution_supported=False,
                        capability_supported=False,
                        scientific_relevance_supported=False,
                        researcher_identity="unresolved",
                        scientific_relevance="unresolved",
                        current_affiliation="unresolved",
                        research_currency="unresolved",
                        commercial_demand="unresolved",
                        rationale="Synthetic schedule-only review.",
                    )
                    for item in payload
                )
                value = ReviewBatch(verdicts=verdicts)
            else:
                challenge = payload["challenge_existing_candidates"]
                if challenge:
                    self.followup_calls += 1
                    leads = ()
                else:
                    self.research_calls += 1
                    leads = candidates if self.research_calls == 1 else ()
                value = ResearchRound(
                    actions=(),
                    leads=leads,
                    investigation_summary="Synthetic bounded schedule.",
                    done=False,
                )
            return SimpleNamespace(
                content=value.model_dump_json(),
                tool_calls=[],
                response_metadata={"model": "gpt-6-luna"},
            )

    script = BudgetedScript()
    engine = ResearchEngine(
        model=script,
        journal=journal,
        web=web,
        rounds=5,
        followup_rounds=2,
    )
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Synthetic system",
        capabilities=(capability,),
        applications=("thin films",),
        research_objective="Verify that five candidates receive all bounded review batches.",
        initial_queries=("synthetic materials research query",),
        terminology=(),
        exclusions=(),
    )
    engine.product_sources[product_source_id] = {"text": PROD}
    # One of the 14 attempts was the product brief, leaving 13 for research.
    engine.model_remaining = lambda: 13 - script.calls

    engine._investigate(challenge=False, count=5)
    engine._investigate(challenge=True, count=2)
    supported, withheld = engine._review()

    assert not supported
    assert len(withheld) == 5
    assert script.research_calls == 5
    assert script.followup_calls == 2
    assert script.review_calls == 3
    assert script.calls == 10
    assert engine.model_remaining() == 3


def test_model_identity_gate(tmp_path):
    class Wrong:
        def invoke(self, messages):
            assert "Every string value must be a JSON string literal" in messages[0].content
            return SimpleNamespace(
                content="{}", tool_calls=[], response_metadata={"model": "other"}
            )

    j = Journal(tmp_path / "r")
    w = WebResearch(FakeProvider(), j, Limits())
    engine = ResearchEngine(model=Wrong(), journal=j, web=w)
    with pytest.raises(RuntimeError):
        engine._call(ResearchRound, "test", {})


def test_publication_byline_basis_requires_research_identity_and_publication():
    citation = Citation(source_id="source:fixture", quote=IDENTITY)
    publication = PublicationReference(title="Synthetic study", doi="10.5555/study")

    with pytest.raises(ValidationError, match="publication_byline basis requires"):
        LeadClaim(
            kind="research_identity",
            statement="Named author in a synthetic byline.",
            citation=citation,
            identity_basis="publication_byline",
        )
    with pytest.raises(ValidationError, match="publication_byline basis requires"):
        LeadClaim(
            kind="performed_method",
            statement="The synthetic study reports sputtering.",
            citation=citation,
            publication=publication,
            identity_basis="publication_byline",
        )


def _capture_fixture_engine(tmp_path):
    journal = Journal(tmp_path / "identity-run")
    web = WebResearch(FakeProvider(), journal, Limits())
    engine = ResearchEngine(model=object(), journal=journal, web=web)
    engine.brief = ResearchBrief(
        manufacturer="Synthetic manufacturer",
        product_family="Scientific systems",
        capabilities=tuple(
            ProductCapability(
                technique=method,
                scope="Candidate discovery",
                availability="optional",
                citation=Citation(source_id="product", quote=PROD),
            )
            for method in ("magnetron sputtering", "electron beam evaporation")
        ),
        applications=("thin films",),
        research_objective=(
            "Investigate attributable original research and independently challenge claims."
        ),
        terminology=(),
        initial_queries=("India materials experimental methods",),
        exclusions=(),
    )
    engine.product_sources["product"] = {"text": PROD}
    return engine


def _candidate(engine, *, ref, institution="Example Institute", url=ARTICLE, cap=0):
    quote = f"Authors: Researcher Example, {institution}, India."
    source_id = engine.web._capture(
        url,
        quote,
        "direct_public_source",
        locator="synthetic author line",
    )["source_id"]
    return Lead(
        name="Researcher Example",
        candidate_ref=ref,
        institution=institution,
        capability_index=cap,
        claims=(
            LeadClaim(
                kind="research_identity",
                statement="Named author in synthetic study.",
                citation=Citation(source_id=source_id, quote=quote),
            ),
        ),
        relevance="direct_relevance",
        rationale="A synthetic relevant experimental method was reported.",
        unresolved=(),
    )


def test_same_name_institution_method_without_shared_identity_evidence_stay_separate(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    first = _candidate(engine, ref="first")
    second = _candidate(engine, ref="second", url=PROFILE)
    assert engine._capture(first) != engine._capture(second)
    assert len(engine.leads) == 2


def test_exact_direct_author_byline_and_doi_merge_without_resolved_affiliation(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    byline = "Authors: Sourav Sain and R. Kumar."
    doi = "10.1000/example-doi"
    title = "Synthetic sputtered thin films study"
    source_id = engine.web._capture(
        ARTICLE,
        f"{title}. {byline} DOI: {doi}. {METHOD}",
        "direct_public_source",
        locator="synthetic original publication",
    )["source_id"]

    def candidate(ref, institution):
        return Lead(
            name="Sourav Sain",
            candidate_ref=ref,
            institution=institution,
            capability_index=0,
            claims=(
                LeadClaim(
                    kind="research_identity",
                    statement="Named author of the publication.",
                    citation=Citation(source_id=source_id, quote=f"{title}. {byline} DOI: {doi}."),
                    identity_basis="publication_byline",
                    publication=PublicationReference(
                        title=title,
                        doi=doi,
                    ),
                ),
            ),
            relevance="direct_relevance",
            rationale="The same original publication reports relevant research.",
            unresolved=(),
        )

    resolved = candidate("sourav-resolved", "Example Institute")
    unresolved = candidate("sourav-unresolved", "Unresolved affiliation")

    primary_id = engine._capture(resolved)
    assert engine._capture(unresolved) == primary_id
    assert len(engine.leads) == 1
    assert engine.candidate_aliases[unresolved.lead_id] == primary_id


def test_korvus_same_capability_byline_and_method_versions_merge(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    byline = (
        "Sourav Sain 1, Suman Chowdhury 2, Sayantan Maity 3, Gurupada Maity 1 & "
        "Susanta Sinha Roy 1*"
    )
    affiliation = (
        "1Department of Physics, School of Natural Sciences, Shiv Nadar Institution of "
        "Eminence (SNIoE), Deemed to be University, Delhi-NCR, Greater Noida 201314, India."
    )
    method = (
        "The \u00adHfO2 was deposited on LIG using an Ar flow rate of 40 SCCM, varying the "
        "deposition time for optimization. The RF power was set at 80 W for all deposition "
        "purposes."
    )
    doi = "10.1038/s41598-024-62192-y"
    title = (
        "Sputtered thin film deposited laser induced graphene based novel "
        "micro-supercapacitor device for energy storage application"
    )
    captured_method = method.replace("\u00ad", "")
    source_id = engine.web._capture(
        f"https://doi.org/{doi}",
        f"{title}\nAuthors: {byline}\nAffiliation: {affiliation}\nDOI: {doi}. {captured_method}",
        "direct_public_source",
        locator="synthetic original publication",
    )["source_id"]
    publication = PublicationReference(
        title=title,
        doi=doi,
        method="RF sputtering",
    )
    identity_quote = f"{title}\nAuthors: {byline}\nAffiliation: {affiliation}\nDOI: {doi}"
    identity = LeadClaim(
        kind="research_identity",
        statement="Sourav Sain is listed as an author of the original publication.",
        citation=Citation(source_id=source_id, quote=identity_quote),
        identity_basis="publication_byline",
        publication=publication,
        source_year=2024,
    )
    performed_method = LeadClaim(
        kind="performed_method",
        statement="The study reports HfO2 deposition by RF sputtering.",
        citation=Citation(source_id=source_id, quote=method),
        publication=publication,
        source_year=2024,
    )

    soft_hyphen_identity = identity.model_copy(
        update={
            "citation": Citation(
                source_id=source_id,
                quote=identity_quote.replace("Sourav Sain", "Sourav\u00ad Sain"),
            )
        }
    )

    def candidate(institution, extra_claims=(), *, identity_claim=identity):
        return Lead(
            name="Sourav Sain",
            candidate_ref="sourav_sain",
            institution=institution,
            capability_index=1,
            claims=(identity_claim, performed_method, *extra_claims),
            relevance="potential_relevance",
            rationale="The same publication names the author and reports RF sputtering.",
            unresolved=("Individual operation and current role are unknown.",),
        )

    first = candidate("Institution unverified in retrieved source")
    publication_affiliation = LeadClaim(
        kind="publication_affiliation",
        statement="The paper lists affiliation 1 as Shiv Nadar Institution.",
        citation=Citation(source_id=source_id, quote=affiliation),
        publication=publication,
        institution="Shiv Nadar Institution of Eminence",
        source_year=2024,
    )
    second = candidate(
        "Shiv Nadar Institution of Eminence",
        (publication_affiliation,),
        identity_claim=soft_hyphen_identity,
    )

    primary_id = engine._capture(first)
    assert engine._capture(second) == primary_id
    assert len(engine.leads) == 1
    assert engine.candidate_aliases[second.lead_id] == primary_id
    assert [claim.kind for claim in engine.leads[primary_id].claims] == [
        "research_identity",
        "performed_method",
        "research_identity",
        "publication_affiliation",
    ]


def test_canonical_identifier_links_affiliation_changes_but_keeps_methods_distinct(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    first = _candidate(engine, ref="first")
    second = _candidate(engine, ref="second", institution="New Institute", url=PROFILE)
    first_quote = (
        "Researcher Example is a graduate of Example Institute and now works at New Institute."
    )
    orcid = "0000-0002-1825-0097"
    identifier_source = engine.web._capture(
        f"https://orcid.org/{orcid}",
        first_quote,
        "direct_public_source",
        locator="synthetic canonical ORCID profile",
    )["source_id"]
    record = ResearcherIdentifier(
        scheme="orcid",
        value=orcid,
        citation=Citation(source_id=identifier_source, quote=first_quote),
    )
    first = first.model_copy(update={"researcher_identifiers": (record,)})
    second = second.model_copy(update={"researcher_identifiers": (record,)})
    assert engine._capture(first) == engine._capture(second)
    assert len(engine.leads[first.lead_id].claims) == 2
    assert [
        item["institution"] for item in engine.candidate_relevance_observations[first.lead_id]
    ] == ["Example Institute", "New Institute"]
    other_method = second.model_copy(
        update={"candidate_ref": "other-method", "capability_index": 1}
    )
    assert engine._capture(other_method) != first.lead_id
    assert len(engine.leads) == 2


def test_disagreeing_candidate_relevance_does_not_select_more_favorable_version(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    first = _candidate(engine, ref="first")
    second = first.model_copy(update={"candidate_ref": "second", "relevance": "no_match"})
    assert engine._capture(first) == engine._capture(second)
    assert engine.leads[first.lead_id].relevance == "insufficient_evidence"
    assert [
        item["relevance"] for item in engine.candidate_relevance_observations[first.lead_id]
    ] == ["direct_relevance", "no_match"]


def test_model_named_identifier_cannot_merge_without_canonical_direct_source(tmp_path):
    engine = _capture_fixture_engine(tmp_path)
    first = _candidate(engine, ref="first")
    second = _candidate(engine, ref="second", institution="New Institute", url=PROFILE)
    metadata_quote = "Researcher Example, ORCID 0000-0002-1825-0097."
    identifier_source = engine.web._capture(
        "https://example.org/index",
        metadata_quote,
        "fixture_provider_text",
        locator="synthetic search index",
    )["source_id"]
    identifier = ResearcherIdentifier(
        scheme="orcid",
        value="0000-0002-1825-0097",
        citation=Citation(source_id=identifier_source, quote=metadata_quote),
    )
    first = first.model_copy(update={"researcher_identifiers": (identifier,)})
    second = second.model_copy(update={"researcher_identifiers": (identifier,)})
    assert engine._capture(first) != engine._capture(second)


def test_research_cancellation_stops_before_model_or_web_attempts(tmp_path):
    journal = Journal(tmp_path / "cancelled")
    provider = FakeProvider()
    engine = ResearchEngine(
        model=object(),
        journal=journal,
        web=WebResearch(provider, journal, Limits()),
        cancelled=lambda: True,
    )
    result = engine.run()
    assert result["status"] == "cancelled"
    assert result["web_attempts"] == 0
    assert provider.calls == []
    assert json.loads((journal.path / "result.json").read_text())["status"] == "cancelled"
    with pytest.raises(RuntimeError, match="already executed"):
        engine.run()

from __future__ import annotations

import json
import hashlib
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import app.research_harness.hermes_gateway as hermes_gateway
from app.commercial.adaptive_qualification import qualify_commercial_observations
from app.cp5.evidence import Journal
from app.discovery.models import ProviderResponse, SearchHit
from app.research_harness.hermes_gateway import (
    ObservationStore,
    ScientraRetrievalGateway,
    TaskStore,
    _candidate_key,
)
from app.research_harness.web import Limits, WebResearch


def _make_gateway(
    tmp_path,
    *,
    search_fn=None,
    openalex_fn=None,
    parallel_client=None,
    historical_availability_manifest_path=None,
):
    provider = SimpleNamespace(
        name="exa",
        mode="synthetic_offline",
        search=search_fn or (lambda q, limit: {"success": True, "data": {"web": []}}),
        extract=lambda url: [],
    )
    journal = Journal(tmp_path / "journal")
    web = WebResearch(
        provider,
        journal,
        Limits(search=10, extract=4, direct=10),
        openalex_search=openalex_fn,
        openalex_limit=5,
        provider_search_limit=5,
        historical_availability_manifest_path=historical_availability_manifest_path,
    )
    store = ObservationStore(tmp_path / "observations.json")
    return ScientraRetrievalGateway(
        web=web, journal=journal, observations=store, parallel_client=parallel_client
    )


def test_gateway_keeps_web_and_openalex_separate_and_retries_transient(tmp_path):
    calls = {"search": 0, "alex": 0}

    def flaky_search(q, limit):
        calls["search"] += 1
        if calls["search"] == 1:
            return {"success": False, "error": "503"}
        return {
            "success": True,
            "data": {"web": [{"url": "https://iitk.ac.in/lab", "title": "Lab", "description": "PVD"}]},
        }

    def alex_search(req):
        calls["alex"] += 1
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="fp",
            status_code=200,
            hits=(SearchHit(url="https://arxiv.org/abs/2501.00001", title="Study", excerpts=("ex",)),),
        )

    gw = _make_gateway(tmp_path, search_fn=flaky_search, openalex_fn=alex_search)
    res = gw.web_search("site:iitk.ac.in thin film lab")
    assert res["status"] == "ok"
    assert calls["search"] == 2
    assert calls["alex"] == 0

    alex_res = gw.openalex_search("perovskite sputtering India")
    assert alex_res["status"] == "ok"
    assert calls["alex"] == 1


def test_historical_openalex_quarantines_records_without_cutoff_safe_publication_date(tmp_path):
    def alex_search(request):
        rows = [
            ("exact_pre_cutoff", "2026-04-15", 2026),
            ("exact_post_cutoff", "2026-05-01", 2026),
            ("prior_year_only", "", 2025),
            ("cutoff_year_only", "", 2026),
            ("missing_date_and_year", "", 0),
        ]
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="historical-fp",
            status_code=200,
            hits=tuple(
                SearchHit(
                    url=f"https://openalex.org/{name}",
                    title=name,
                    excerpts=("abstract",),
                    published_at=published_at or None,
                    provider_metadata={"publication_year": year, "work_id": name},
                )
                for name, published_at, year in rows
            ),
        )

    gateway = _make_gateway(tmp_path)
    gateway.before_date = "2026-04-30"
    gateway.openalex_client = SimpleNamespace(search_works=alex_search)
    result = gateway.openalex_search("historical materials research")

    assert result["status"] == "ok"
    assert [work["work_id"] for work in result["works"]] == [
        "exact_pre_cutoff",
        "prior_year_only",
    ]

    fallback_gateway = _make_gateway(tmp_path / "fallback")
    fallback_gateway.before_date = "2026-04-30"
    fallback_gateway.web.search_openalex = lambda query: {
        "status": "ok",
        "works": [
            {"work_id": "safe_prior_year", "publication_year": 2025},
            {"work_id": "unknown_publication_year"},
        ],
    }
    fallback_result = fallback_gateway.openalex_search("historical materials research")
    assert [work["work_id"] for work in fallback_result["works"]] == [
        "safe_prior_year"
    ]

    author_gateway = _make_gateway(tmp_path / "author")
    author_gateway.before_date = "2026-04-30"
    author_gateway.openalex_client = SimpleNamespace(
        search_works=lambda request: ProviderResponse(
            provider="openalex",
            request_fingerprint="author-fp",
            status_code=200,
            hits=(
                SearchHit(
                    url="https://openalex.org/safe",
                    title="safe prior-year work",
                    provider_metadata={"publication_year": 2025, "work_id": "safe", "authorships": [{"author_id": "verified-author-id", "institutions": []}]},
                ),
                SearchHit(
                    url="https://openalex.org/unknown",
                    title="unknown-date work",
                    provider_metadata={"work_id": "unknown", "authorships": [{"author_id": "verified-author-id", "institutions": []}]},
                ),
            ),
        )
    )
    author_result = author_gateway.search_author_publications(
        author_name="Dr Example",
        institution="IIT Example",
        author_id="verified-author-id",
    )
    assert [work["work_id"] for work in author_result["works"]] == ["safe"]


def test_author_publication_tool_resolves_identity_and_filters_by_verified_author_id(tmp_path):
    seen = {}
    author_id = "https://openalex.org/A123456"

    def works(request):
        seen.update(request)
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="author-specific",
            status_code=200,
            hits=(
                SearchHit(
                    url="https://doi.org/10.1234/verified",
                    title="MBE-grown oxide films",
                    excerpts=("We report epitaxial growth by molecular beam epitaxy.",),
                    provider_metadata={
                        "work_id": "https://openalex.org/W123",
                        "doi": "https://doi.org/10.1234/verified",
                        "publication_year": 2024,
                        "authorships": [{
                            "author_id": author_id,
                            "author_name": "Ankush Bag",
                            "institutions": [{"display_name": "IIT Guwahati", "id": "https://openalex.org/I1"}],
                        }],
                    },
                ),
                SearchHit(
                    url="https://openalex.org/Wwrong",
                    title="Unattributed result",
                    provider_metadata={"work_id": "https://openalex.org/Wwrong", "authorships": []},
                ),
            ),
        )

    gateway = _make_gateway(tmp_path)
    gateway.openalex_client = SimpleNamespace(
        search_authors=lambda _name, per_page: ({
            "author_id": author_id,
            "display_name": "Ankush Bag",
            "works_count": 12,
            "affiliations": [{"display_name": "Indian Institute of Technology Guwahati", "country_code": "IN"}],
            "topics": ["molecular beam epitaxy"],
        },),
        search_works=works,
    )
    gateway.current_opportunity_id = "ankush-iitg"

    result = gateway.search_author_publications(
        author_name="Ankush Bag",
        institution="Indian Institute of Technology Guwahati",
        query="molecular beam epitaxy",
        per_page=10,
    )

    assert result["status"] == "ok"
    assert result["author_id"] == author_id
    assert seen["author_id"] == author_id
    assert len(result["works"]) == 1
    assert result["works"][0]["author_attribution_verified"] is True
    assert result["works"][0]["author_affiliations_at_publication"][0]["display_name"] == "IIT Guwahati"
    saved = gateway.observations.by_opportunity["ankush-iitg"]["scientific_publications"]
    assert gateway.observations.by_opportunity["ankush-iitg"]["candidate_key"] == _candidate_key("Ankush Bag", "Indian Institute of Technology Guwahati")
    assert saved[0]["verified_author_id"] == author_id
    assert saved[0]["publication_time_affiliations"][0]["display_name"] == "IIT Guwahati"
    assert saved[0]["abstract_or_full_text_passages"] == ["We report epitaxial growth by molecular beam epitaxy."]
    reopened = ObservationStore(tmp_path / "observations.json")
    assert reopened.by_opportunity["ankush-iitg"]["scientific_publications"] == saved


def test_historical_web_search_resolves_latest_pre_cutoff_snapshot(tmp_path, monkeypatch):
    captured_request = {}

    class Response(BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    def fake_urlopen(request, timeout):
        captured_request["url"] = request.full_url
        captured_request["timeout"] = timeout
        return Response(
            b'[["timestamp","original","mimetype","statuscode"],'
            b'["20260420120000","https://example.org/lab","text/html","200"]]'
        )

    monkeypatch.setattr(hermes_gateway, "urlopen", fake_urlopen)
    gateway = _make_gateway(
        tmp_path,
        search_fn=lambda query, limit: {
            "success": True,
            "data": {"web": [{"url": "https://example.org/lab", "title": "Lab"}]},
        },
    )
    gateway.before_date = "2026-04-30"
    result = gateway.web_search("example lab MBE facility")

    assert result["status"] == "ok"
    assert result["hits"][0]["url"] == (
        "https://web.archive.org/web/20260420120000id_/https://example.org/lab"
    )
    assert result["hits"][0]["title"] == ""
    assert result["hits"][0]["snippet"] == ""
    assert result["hits"][0]["published_at"] is None
    assert result["hits"][0]["result_type"] == "archived_snapshot_url_only"
    params = parse_qs(urlsplit(captured_request["url"]).query)
    assert params["url"] == ["https://example.org/lab"]
    assert params["to"] == ["20260430235959"]
    assert params["filter"] == ["statuscode:200"]
    assert captured_request["timeout"] == 10.0
    assert gateway.stats["archive_lookup_calls"] == 1


def test_historical_archive_budget_is_shared_across_gateway_instances(tmp_path, monkeypatch):
    calls = []

    class Response(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return Response(
            b'[["timestamp","original","mimetype","statuscode"],'
            b'["20260420120000","https://example.org/first","text/html","200"]]'
        )

    monkeypatch.setattr(hermes_gateway, "urlopen", fake_urlopen)
    budget_path = tmp_path / "archive_lookup_budget.json"
    first = _make_gateway(
        tmp_path / "worker-1",
        search_fn=lambda query, limit: {
            "success": True,
            "data": {"web": [{"url": "https://example.org/first", "title": "First"}]},
        },
    )
    second = _make_gateway(
        tmp_path / "worker-2",
        search_fn=lambda query, limit: {
            "success": True,
            "data": {"web": [{"url": "https://example.org/second", "title": "Second"}]},
        },
    )
    for gateway in (first, second):
        gateway.before_date = "2026-04-30"
        gateway.archive_budget_path = budget_path
        gateway.archive_lookup_limit = 1

    first_result = first.web_search("first MBE facility")
    second_result = second.web_search("second MBE facility")

    assert first_result["hits"][0]["url"].startswith("https://web.archive.org/web/")
    assert second_result["hits"] == []
    assert len(calls) == 1
    assert first.stats["archive_lookup_calls"] == 1
    assert second.stats["archive_lookup_calls"] == 0
    assert json.loads(budget_path.read_text(encoding="utf-8")) == {"reserved": 1, "limit": 1}


def test_parallel_payment_failure_opens_shared_per_run_circuit(tmp_path):
    class PaymentRequired:
        def __init__(self):
            self.calls = 0

        def search(self, request):
            self.calls += 1
            raise RuntimeError("HTTP 402: payment required")

    first_parallel = PaymentRequired()
    second_parallel = PaymentRequired()
    circuit_path = tmp_path / "provider_circuit_state.json"
    first = _make_gateway(
        tmp_path / "worker-1",
        search_fn=lambda query, limit: {"success": True, "data": {"web": []}},
        parallel_client=first_parallel,
    )
    second = _make_gateway(
        tmp_path / "worker-2",
        search_fn=lambda query, limit: {"success": True, "data": {"web": []}},
        parallel_client=second_parallel,
    )
    first.parallel_circuit_path = circuit_path
    second.parallel_circuit_path = circuit_path

    first_result = first.web_search("Indian MBE laboratory researchers")
    second_result = second.web_search("Indian MBE equipment facilities")

    assert first_result["parallel_error_class"] == "payment_required"
    assert second_result["parallel_error_class"] == "payment_required"
    assert first_parallel.calls == 1
    assert second_parallel.calls == 0
    assert second.stats["parallel_search_calls"] == 0
    state = json.loads(circuit_path.read_text(encoding="utf-8"))
    assert state["disabled_reason"] == "payment_required"
    assert state["providers"]["parallel_keyed"]["disabled_reason"] == "payment_required"


def test_gateway_returns_safe_class_for_failed_parallel_fallback(tmp_path):
    class RateLimitedParallel:
        def search(self, request):
            raise RuntimeError("HTTP 429: private response details")

    gw = _make_gateway(
        tmp_path,
        search_fn=lambda query, limit: {"success": True, "data": {"web": []}},
        parallel_client=RateLimitedParallel(),
    )
    progress_path = tmp_path / "worker.progress.json"
    gw.progress_path = progress_path
    result = gw.web_search("Indian MBE research facilities")
    assert result["status"] == "ok"
    assert result["parallel_error_class"] == "rate_limited"
    assert gw.stats["parallel_search_failures"] == 1
    assert gw.stats["rate_limit_errors"] == 1
    saved_progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert saved_progress["gateway_stats"]["parallel_search_failures"] == 1


def test_exa_rate_limit_opens_shared_run_circuit(tmp_path):
    calls = {"first": 0, "second": 0}

    def rate_limited(query, limit):
        calls["first"] += 1
        return {"success": False, "error": "HTTP 429: rate limited"}

    circuit_path = tmp_path / "provider_circuit_state.json"
    first = _make_gateway(tmp_path / "worker-1", search_fn=rate_limited)
    first.parallel_circuit_path = circuit_path

    def should_not_be_called(query, limit):
        calls["second"] += 1
        return {"success": True, "data": {"web": []}}

    second = _make_gateway(tmp_path / "worker-2", search_fn=should_not_be_called)
    second.parallel_circuit_path = circuit_path

    first_result = first.web_search("India thin film deposition researchers")
    second_result = second.web_search("India sputtering facility expansion")

    assert first_result["status"] == "provider_transient_error"
    assert first_result["error_class"] == "rate_limited"
    assert second_result["status"] == "provider_stopped"
    assert second_result["error_class"] == "rate_limited"
    assert calls == {"first": 1, "second": 0}
    state = json.loads(circuit_path.read_text(encoding="utf-8"))
    assert state["providers"]["exa"]["disabled_reason"] == "rate_limited"
    assert second.stats["provider_circuit_suppressions"] == 1


def test_gateway_batch_observations_and_task_store_persistence(tmp_path):
    gw = _make_gateway(tmp_path)
    cap = gw.web._capture(
        "https://iitj.ac.in/faculty/jk",
        "Dr. Jitendra Kumar is Assistant Professor working on Sb2S3 thin-film solar cells with ANRF-PMECRG 2025-2028.",
        "direct_public_source",
        locator="HTML",
    )
    sid = cap["source_id"]

    batch = gw.record_observations_batch(
        [
            {
                "candidate_name": "Jitendra Kumar",
                "institution": "IIT Jodhpur",
                "dimension": "funding",
                "status": "supported",
                "summary": "ANRF-PMECRG 2025-2028",
                "source_id": sid,
                "quote": "ANRF-PMECRG 2025-2028",
            },
            {
                "candidate_name": "Jitendra Kumar",
                "institution": "IIT Jodhpur",
                "dimension": "scientific_fit",
                "status": "supported",
                "summary": "Bad quote",
                "source_id": sid,
                "quote": "non-existent quote",
            },
        ]
    )
    assert batch["status"] == "ok"
    assert batch["results"][0]["status"] == "recorded"
    assert batch["results"][1]["status"] == "quote_not_found_in_source"

    tasks = TaskStore(tmp_path / "tasks.json")
    tasks.ensure_task("jk_iitj", "Jitendra Kumar", "IIT Jodhpur")
    tasks.mark_running("jk_iitj")
    tasks.mark_finished(
        "jk_iitj",
        status="completed",
        api_calls=5,
        total_tokens=1000,
        prompt_tokens=900,
        completion_tokens=100,
        elapsed_s=12.5,
        stop_reason="completed",
        finalization_status="already_completed",
    )
    reloaded = TaskStore(tmp_path / "tasks.json")
    assert reloaded.tasks["jk_iitj"]["status"] == "completed"
    assert reloaded.tasks["jk_iitj"]["total_tokens"] == 1000
    assert reloaded.tasks["jk_iitj"]["finalization_status"] == "already_completed"


def test_fetch_does_not_bypass_explicit_access_restriction(tmp_path):
    extract_calls = []

    class DirectBlocked:
        def fetch(self, url):
            return {"status": "restricted_or_challenge", "status_code": 403}

    provider = SimpleNamespace(
        name="parallel",
        mode="synthetic_offline",
        search=lambda q, limit: {"success": True, "data": {"web": []}},
        extract=lambda url: extract_calls.append(url) or [],
    )
    journal = Journal(tmp_path / "journal")
    web = WebResearch(provider, journal, Limits(search=5, extract=5, direct=5), direct=DirectBlocked())
    web.discovered.add("https://restricted.example.edu/paper")
    gw = ScientraRetrievalGateway(web=web, journal=journal, observations=ObservationStore(tmp_path / "o.json"))
    res = gw.fetch_source("https://restricted.example.edu/paper")
    assert res["status"] in ("restricted_or_challenge", "direct_fetch_failed")
    assert extract_calls == []


def test_qualification_separates_facts_inferences_promising_and_disqualified(tmp_path):
    gw = _make_gateway(tmp_path)
    cap = gw.web._capture(
        "https://example.ac.in/lab",
        "Dr. X is Assistant Professor working on thermal evaporation of perovskite solar cells with ANRF 2025-2028. June 2026- Table-top RF-DC sputtering system installed in the lab.",
        "direct_public_source",
        locator="HTML",
    )
    sid = cap["source_id"]

    # L3 promising prospect without tender (active experimental group + funding + clean disqualifier check)
    promising = qualify_commercial_observations(
        candidate_key="pi_promising",
        name="Dr. X",
        institution="Inst X",
        observations=[
            {"dimension": "scientific_fit", "status": "supported", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "Perovskite thermal evaporation", "quote": "thermal evaporation of perovskite solar cells"},
            {"dimension": "equipment_compatibility", "status": "supported", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "HEX thermal", "quote": "thermal evaporation of perovskite solar cells"},
            {"dimension": "role_activity", "status": "supported", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "Assistant Professor", "quote": "Dr. X is Assistant Professor"},
            {"dimension": "funding", "status": "supported", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "ANRF 2025-2028", "quote": "ANRF 2025-2028"},
            {"dimension": "unmet_need", "status": "partial", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "Needs dedicated thermal evaporator for new perovskite line", "quote": "thermal evaporation of perovskite solar cells"},
            {"dimension": "disqualifying_evidence", "status": "supported", "source_id": sid, "source_url": "https://example.ac.in/lab", "summary": "No recent purchase found", "quote": "Dr. X is Assistant Professor"},
        ],
        sources=gw.web.sources,
    )
    assert promising.disposition == "promising"
    assert promising.qualification_level == "L3"
    assert len(promising.verified_facts) == 6
    assert len(promising.inferences) >= 2

    # Computational mismatch -> disqualified
    comp = qualify_commercial_observations(
        candidate_key="pi_comp",
        name="Dr. Comp",
        institution="Inst C",
        observations=[
            {"dimension": "scientific_fit", "status": "contradicted", "source_id": sid, "summary": "Computational only", "quote": "Dr. X is Assistant Professor"},
        ],
        sources=gw.web.sources,
    )
    assert comp.disposition == "disqualified"

    # Explicit disqualifier overrides unmet_need=supported
    disq_override = qualify_commercial_observations(
        candidate_key="pi_disq",
        name="Dr. Disq",
        institution="Inst D",
        observations=[
            {"dimension": "role_activity", "status": "supported", "source_id": sid, "summary": "PI", "quote": "Dr. X is Assistant Professor"},
            {"dimension": "scientific_fit", "status": "supported", "source_id": sid, "summary": "Fit", "quote": "thin-film perovskite"},
            {"dimension": "equipment_compatibility", "status": "supported", "source_id": sid, "summary": "Compat", "quote": "thin-film perovskite"},
            {"dimension": "unmet_need", "status": "supported", "source_id": sid, "summary": "Need", "quote": "lacks in-house thermal evaporator"},
            {"dimension": "disqualifying_evidence", "status": "disqualified", "source_id": sid, "summary": "Recent award", "quote": "Dr. X is Assistant Professor"},
        ],
        sources=gw.web.sources,
    )
    assert disq_override.disposition == "disqualified"
    assert disq_override.qualification_level == "disqualified"

    # Funding + scientific_fit + clean disq WITHOUT a specific buying reason (unmet_need=unresolved) must NOT be promising
    no_reason = qualify_commercial_observations(
        candidate_key="pi_noreason",
        name="Dr. Funded Only",
        institution="Inst E",
        observations=[
            {"dimension": "role_activity", "status": "supported", "source_id": sid, "summary": "PI", "quote": "Dr. X is Assistant Professor"},
            {"dimension": "scientific_fit", "status": "supported", "source_id": sid, "summary": "Fit", "quote": "thermal evaporation of perovskite solar cells"},
            {"dimension": "equipment_compatibility", "status": "supported", "source_id": sid, "summary": "Compat", "quote": "thermal evaporation of perovskite solar cells"},
            {"dimension": "funding", "status": "supported", "source_id": sid, "summary": "ANRF grant", "quote": "ANRF 2025-2028"},
            {"dimension": "disqualifying_evidence", "status": "supported", "source_id": sid, "summary": "Clean", "quote": "Dr. X is Assistant Professor"},
        ],
        sources=gw.web.sources,
    )
    assert no_reason.qualification_level == "L3"
    assert no_reason.disposition == "unresolved"


def test_task_store_resume_persistence(tmp_path):
    store = TaskStore(tmp_path / "tasks.json")
    t1 = store.ensure_task("c1", "Cand One", "Inst A")
    store.ensure_task("c2", "Cand Two", "Inst B")
    assert t1["status"] == "pending"
    store.mark_running("c1")
    store.mark_finished("c1", status="completed", api_calls=5, total_tokens=1000, prompt_tokens=900, completion_tokens=100, elapsed_s=10.0, stop_reason="completed")
    store2 = TaskStore(tmp_path / "tasks.json")
    assert store2.ensure_task("c1", "Cand One", "Inst A")["status"] == "completed"
    assert store2.ensure_task("c2", "Cand Two", "Inst B")["status"] == "pending"


def test_gateway_before_date_cutoff_and_keyword_read(tmp_path):
    gw = _make_gateway(tmp_path)
    gw.before_date = "2023-06-01"
    # Only structured source-date metadata drives temporal exclusion. Years in
    # project descriptions or future research plans are not publication dates.
    assert gw._allows_date("2022-11-15") is True
    assert gw._allows_date("2023-08-01") is False
    assert gw._allows_date("GeM tender December 2025 awarded") is False
    assert gw._allows_date("Recruitment published 2023-04-12; project ends in 2031") is False

    # Verify keyword-focused read_source returns compact relevant excerpts
    gw.before_date = None
    long_text = ("Navigation menu header boilerplate. " * 60) + "Active SERB grant CRG/2023/001234 for thermal evaporator procurement. " + ("Footer copyright text. " * 60)
    cap = gw.web._capture("https://example.ac.in/lab-page", long_text, "direct_public_source", locator="HTML")
    res = gw.read_source(cap["source_id"], keywords="SERB,thermal evaporator")
    assert res["status"] == "ok"
    assert res["mode"] == "keyword_excerpts"
    assert "CRG/2023/001234" in res["text"]
    assert len(res["text"]) < 1000


def test_historical_source_requires_cutoff_safe_archived_snapshot(tmp_path):
    gw = _make_gateway(tmp_path)
    gw.before_date = "2026-04-30"
    current = gw.web._capture(
        "https://example.ac.in/lab",
        "Equipment installed after the historical cutoff.",
        "direct_public_source",
        locator="HTML",
    )
    assert gw.read_source(current["source_id"]) == {
        "status": "quarantine_availability_or_snapshot_unverified",
        "before_date": "2026-04-30",
    }

    archived = gw.web._capture(
        "https://web.archive.org/web/20260420120000id_/https://example.ac.in/lab",
        "The laboratory planned experiments through 2031.",
        "direct_public_source",
        locator="HTML",
    )
    source = gw.web.sources[archived["source_id"]]
    assert source["historical_snapshot_date"] == "2026-04-20"
    assert source["historical_snapshot_verified"] is True
    assert gw.read_source(archived["source_id"])["status"] == "ok"
    accepted = gw.record_observation(
        candidate_name="Dr Example",
        institution="IIT Example",
        dimension="scientific_fit",
        status="supported",
        summary="Historical source includes planned future experiments.",
        source_id=archived["source_id"],
        quote="The laboratory planned experiments through 2031.",
        event_date="2031-12-31",
        opportunity_id="project-2031",
    )
    assert accepted["status"] == "recorded"


def test_verified_primary_source_manifest_allows_historical_replay_without_archive(tmp_path):
    source_url = "https://example.ac.in/notices/mbe-recruitment.html"
    source_text = "Official recruitment notice for an MBE experimental programme."
    proof_url = "https://example.ac.in/notices/index-2026.html"
    proof_text = "The institutional notice index lists this recruitment notice as published on 2026-04-20."
    proof_quote = "lists this recruitment notice as published on 2026-04-20"
    manifest_path = tmp_path / "historical_availability_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "source_url": source_url,
                        "source_hash_kind": "retained_text",
                        "source_sha256": hashlib.sha256(source_text.encode()).hexdigest(),
                        "public_availability_date": "2026-04-20",
                        "proof_type": "independent_public_availability_record",
                        "proof_url": proof_url,
                        "proof_text": proof_text,
                        "proof_sha256": hashlib.sha256(proof_text.encode()).hexdigest(),
                        "proof_quote": proof_quote,
                        "verified_by": "independent-reviewer",
                        "verified_at": "2026-12-03T10:00:00+00:00",
                        "review_status": "verified",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    gw = _make_gateway(
        tmp_path,
        search_fn=lambda query, limit: {
            "success": True,
            "data": {
                "web": [
                    {
                        "url": source_url,
                        "title": "Current index title must not leak",
                        "description": "Current search excerpt must not leak",
                    }
                ]
            },
        },
        historical_availability_manifest_path=manifest_path,
    )
    gw.before_date = "2026-04-30"

    search = gw.web_search("India MBE recruitment experimental programme")
    assert search["status"] == "ok"
    assert search["hits"] == [
        {
            "url": source_url,
            "original_url": source_url,
            "title": "",
            "snippet": "",
            "published_at": None,
            "result_type": "verified_primary_source_url_only",
        }
    ]
    assert gw.stats["archive_lookup_calls"] == 0

    captured = gw.web._capture(source_url, source_text, "direct_public_source", locator="HTML")
    assert captured["status"] == "ok"
    source = gw.web.sources[captured["source_id"]]
    assert source["historical_snapshot_verified"] is False
    assert source["public_availability_verified"] is True
    assert gw.read_source(captured["source_id"])["status"] == "ok"
    observed = gw.record_observation(
        candidate_name="Dr Example",
        institution="IIT Example",
        dimension="role_activity",
        status="supported",
        summary="Official notice advertises an MBE experimental programme.",
        source_id=captured["source_id"],
        quote="recruitment notice for an MBE experimental programme",
        opportunity_id="mbe-recruitment-opportunity",
    )
    assert observed["status"] == "recorded"
    observation = gw.observations.by_opportunity["mbe-recruitment-opportunity"]["observations"][0]
    assert observation["public_availability_verified"] is True
    assert observation["availability_proof"]["proof_url"] == proof_url

    updated = gw.web._capture(
        source_url,
        source_text + " Updated after the cutoff.",
        "direct_public_source",
        locator="HTML",
    )
    assert gw.read_source(updated["source_id"])["status"] == "quarantine_availability_or_snapshot_unverified"


def test_relocation_is_a_quote_validated_observation_dimension(tmp_path):
    gw = _make_gateway(tmp_path)
    captured = gw.web._capture(
        "https://example.ac.in/faculty",
        "Dr Example moved from IIT Bhilai to IIT Dharwad in March 2023.",
        "direct_public_source",
        locator="HTML",
    )
    result = gw.record_observation(
        candidate_name="Dr Example",
        institution="IIT Dharwad",
        dimension="relocation",
        status="supported",
        summary="The faculty page identifies IIT Bhilai as the prior institution.",
        source_id=captured["source_id"],
        quote="moved from IIT Bhilai to IIT Dharwad in March 2023",
        opportunity_id="relocation-project",
        event_date="2023-03-01",
    )
    assert result["status"] == "recorded"


def test_subprocess_worker_termination_and_progress_reconciliation(tmp_path):
    import json
    import os
    import subprocess
    import sys
    import time

    prog = tmp_path / "worker.progress.json"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import json, pathlib, time; "
                f"pathlib.Path({str(prog)!r}).write_text(json.dumps({{'api_calls': 3, 'total_tokens': 12345, 'prompt_tokens': 12000, 'completion_tokens': 345}})); "
                "time.sleep(60)"
            ),
        ]
    )
    time.sleep(0.3)
    assert proc.poll() is None
    proc.terminate()
    proc.wait(timeout=3.0)
    assert proc.returncode is not None
    # Verify OS PID is genuinely gone
    try:
        os.kill(proc.pid, 0)
        alive = True
    except OSError:
        alive = False
    assert alive is False
    reconciled = json.loads(prog.read_text(encoding="utf-8"))
    assert reconciled["api_calls"] == 3
    assert reconciled["total_tokens"] == 12345


def test_commercial_validation_report_scoring_and_invariants():
    from app.commercial.adaptive_qualification import parse_validation_report

    base_bd = {
        "scientific_product_compatibility": 18,
        "emerging_equipment_requirement": 28,
        "future_buying_potential_and_timing": 32,
        "financial_institutional_capacity": 14,
    }
    # Raw sum = 92; uncapped high-confidence clean -> pursue_now >= 80
    clean = parse_validation_report(
        candidate_key="cand_clean",
        name="Dr. Future",
        institution="Inst A",
        product_key="korvus",
        raw={
            "breakdown": base_bd,
            "opportunity_stage_flags": {},
            "evidence_confidence": "high",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "pursue_now",
            "why_future_purchase": "New 2025 lab + ANRF grant without in-house PVD.",
            "why_not_higher": "Equipment budget line item not publicly itemized.",
            "why_pursue_or_not": "Strong future pre-procurement fit.",
            "recommended_sales_action": "Reach out now.",
        },
    )
    assert clean.buying_potential_score == 92
    assert clean.raw_score == 92
    assert clean.applied_cap is None
    assert clean.score_is_probability is False
    assert clean.commercial_disposition == "pursue_now"

    # Mandatory opportunity-level caps:
    for flag, expected_cap, expected_disp in [
        ("equipment_already_purchased", 20, "disqualify"),
        ("supplier_already_selected", 25, "disqualify"),
        ("formal_tender_published_or_underway", 39, "hold"),
        ("existing_equivalent_without_expansion", 39, "hold"),
        ("scientific_relevance_without_buying_rationale", 49, "hold"),
        ("uncertain_financial_capacity", 69, "reinvestigate"),
    ]:
        rep = parse_validation_report(
            candidate_key=f"cand_{flag}",
            name="Dr. Test",
            institution="Inst X",
            product_key="korvus",
            raw={
                "breakdown": base_bd,
                "opportunity_stage_flags": {flag: True},
                "evidence_confidence": "high",
                "disqualifying_evidence_status": "clean",
                "commercial_disposition": "pursue_now",
            },
        )
        assert rep.raw_score == 92
        assert rep.buying_potential_score == expected_cap
        assert rep.applied_cap == expected_cap
        assert flag in rep.applied_cap_reasons
        assert rep.commercial_disposition == expected_disp

    # Low confidence / unresolved disqualifier downgrades pursue_now -> reinvestigate, bounded after reinvestigation
    uncertain = parse_validation_report(
        candidate_key="cand_unc",
        name="Dr. Unc",
        institution="Inst Y",
        product_key="korvus",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 16,
                "emerging_equipment_requirement": 22,
                "future_buying_potential_and_timing": 20,
                "financial_institutional_capacity": 12,
            },
            "evidence_confidence": "low",
            "disqualifying_evidence_status": "unresolved",
            "commercial_disposition": "pursue_now",
            "reinvestigation_instructions": "Check 2025-2026 GeM tenders.",
        },
        reinvestigated=False,
    )
    assert uncertain.buying_potential_score == 70
    assert uncertain.commercial_disposition == "reinvestigate"

    reassessed = parse_validation_report(
        candidate_key="cand_unc",
        name="Dr. Unc",
        institution="Inst Y",
        product_key="korvus",
        raw={
            "breakdown": {
                "scientific_product_compatibility": 16,
                "emerging_equipment_requirement": 22,
                "future_buying_potential_and_timing": 20,
                "financial_institutional_capacity": 12,
            },
            "evidence_confidence": "medium",
            "disqualifying_evidence_status": "clean",
            "commercial_disposition": "reinvestigate",
        },
        reinvestigated=True,
    )
    assert reassessed.commercial_disposition == "qualify_further"

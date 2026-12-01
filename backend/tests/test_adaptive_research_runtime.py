"""Offline checks of real LangGraph, Deep Agents and App Server adapter boundaries."""

from __future__ import annotations

import json

import pytest

from app.appserver_chat import AppServerProtocolError, CodexAppServerChatModel, InferenceRecord
from app.research_harness.engine import ResearchRound
from app.research_harness.orchestration import (
    ROUND_TOOL,
    DeepAgentRoundPlanner,
    run_research_stages,
)


def _fake_record() -> InferenceRecord:
    return InferenceRecord(
        model="gpt-6-luna",
        provider="openai",
        effort="medium",
        thread_id="offline-runtime-thread",
        turn_id="offline-runtime-turn",
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        content_tokens=5,
    )


def test_deep_agents_executes_only_typed_capture_tool_with_one_luna_attempt(monkeypatch):
    calls = []

    def offline_transport(self, **kwargs):
        calls.append(kwargs)
        assert kwargs["output_schema"]["properties"]["kind"]["enum"] == ["tool_call"]
        assert kwargs["output_schema"]["properties"]["name"]["enum"] == [ROUND_TOOL]
        assert "independent source evidence packet" in kwargs["prompt_text"]
        return json.dumps(
            {
                "kind": "tool_call",
                "name": ROUND_TOOL,
                "arguments_json": json.dumps(
                    {
                        "round_plan": {
                            "actions": [
                                {
                                    "operation": "search",
                                    "query": "Indian experimental thin film work",
                                }
                            ],
                            "leads": [],
                            "investigation_summary": "Synthetic decision before dispatch.",
                            "done": False,
                        }
                    }
                ),
                "content": "",
            }
        ), _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=8)
    decision = DeepAgentRoundPlanner(model)(
        "Find relevant studies.", "independent source evidence packet"
    )
    assert isinstance(decision, ResearchRound)
    assert decision.actions[0].operation == "search"
    assert len(calls) == 1
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert model.usage_ledger.max_turns == 8


def test_bound_round_planner_classifies_final_response_as_missing_typed_plan(monkeypatch):
    calls = []

    def offline_transport(self, **kwargs):
        calls.append(kwargs)
        assert kwargs["output_schema"]["properties"]["kind"]["enum"] == ["tool_call"]
        return json.dumps(
            {
                "kind": "final",
                "name": "",
                "arguments_json": "{}",
                "content": "I found a researcher.",
            }
        ), _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=8)
    planner = DeepAgentRoundPlanner(model)

    with pytest.raises(AppServerProtocolError) as error:
        planner("Find relevant studies.", "synthetic evidence state")

    assert error.value.safe_summary == {"category": "required_research_plan_tool_missing"}
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert model.usage_ledger.max_turns == 8
    assert len(calls) == 1


def test_appserver_protocol_errors_get_safe_category_and_pre_turn_timeouts_are_retryable(
    monkeypatch,
):
    def generic_protocol_failure(self, **_kwargs):
        del self
        raise AppServerProtocolError("private transport payload")

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", generic_protocol_failure)
    model = CodexAppServerChatModel(max_inference_turns=2)
    with pytest.raises(AppServerProtocolError) as generic_error:
        model.invoke("synthetic offline prompt")

    assert generic_error.value.safe_summary == {"category": "appserver_protocol_error"}
    failed_attempt = model.usage_ledger.summary()["attempts"][0]
    assert failed_attempt["status"] == "preflight_failed"
    assert failed_attempt["error_category"] == "appserver_protocol_error"
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert "private transport payload" not in repr(generic_error.value.safe_summary)

    def pre_turn_timeout(self, **_kwargs):
        del self
        raise TimeoutError("private timeout payload")

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", pre_turn_timeout)
    timeout_model = CodexAppServerChatModel(max_inference_turns=2)
    with pytest.raises(AppServerProtocolError) as timeout_error:
        timeout_model.invoke("synthetic offline prompt")

    assert timeout_error.value.safe_summary == {
        "category": "transient_pre_turn_failure",
        "phase": "pre_turn",
        "retryable": True,
    }
    timeout_attempt = timeout_model.usage_ledger.summary()["attempts"][0]
    assert timeout_attempt["status"] == "preflight_failed"
    assert timeout_attempt["error_category"] == "transient_pre_turn_failure"
    assert timeout_model.usage_ledger.summary()["attempted_turns"] == 1
    assert "private timeout payload" not in repr(timeout_error.value.safe_summary)

    def submitted_timeout(self, **kwargs):
        del self
        kwargs["on_turn_submitted"]()
        raise TimeoutError("private submitted timeout")

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", submitted_timeout)
    submitted_model = CodexAppServerChatModel(max_inference_turns=2)
    with pytest.raises(TimeoutError):
        submitted_model.invoke("synthetic offline prompt")
    submitted_attempt = submitted_model.usage_ledger.summary()["attempts"][0]
    assert submitted_attempt["status"] == "submitted_failed"
    assert submitted_attempt["error_category"] == "timeout"
    assert submitted_model.usage_ledger.summary()["attempted_turns"] == 1


@pytest.mark.parametrize(
    ("round_plan", "expected_issue", "private_marker"),
    [
        (
            {
                "actions": [],
                "leads": [],
                "investigation_summary": "Synthetic typed plan.",
                "done": False,
                "api_token": "local-private-marker-for-test-only",
            },
            {"type": "extra_forbidden", "fields": ["round_plan", "unknown_field"]},
            "local-private-marker-for-test-only",
        ),
        (
            {
                "actions": [{"operation": "private-invalid-operation"}],
                "leads": [],
                "investigation_summary": "Synthetic typed plan.",
                "done": False,
            },
            {
                "type": "literal_error",
                "fields": ["round_plan", "actions", "[]", "operation"],
            },
            "private-invalid-operation",
        ),
    ],
)
def test_bound_round_planner_classifies_invalid_typed_arguments_safely(
    monkeypatch, round_plan, expected_issue, private_marker
):
    calls = []

    def offline_transport(self, **kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "kind": "tool_call",
                "name": ROUND_TOOL,
                "arguments_json": json.dumps({"round_plan": round_plan}),
                "content": "",
            }
        ), _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=8)
    planner = DeepAgentRoundPlanner(model)

    with pytest.raises(AppServerProtocolError) as error:
        planner("Find relevant studies.", "synthetic evidence state")

    summary = error.value.safe_summary
    assert summary["category"] == "invalid_typed_research_plan"
    assert summary["issues"] == [expected_issue]
    assert private_marker not in repr(summary)
    assert "api_token" not in repr(summary)
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert model.usage_ledger.max_turns == 8
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("response_text", "expected_category"),
    [
        ("not constrained JSON", "invalid_required_tool_response_json"),
        (
            json.dumps({"kind": "unexpected", "name": "", "arguments_json": "{}", "content": ""}),
            "invalid_required_tool_response",
        ),
        (
            json.dumps({"kind": "final", "name": "", "arguments_json": "{}", "content": "Done."}),
            "required_research_plan_tool_missing",
        ),
        (
            json.dumps({"kind": "tool_call", "name": ROUND_TOOL, "arguments_json": "{}"}),
            "invalid_required_tool_response_shape",
        ),
        (
            json.dumps(
                {
                    "kind": "tool_call",
                    "name": "unbound_tool",
                    "arguments_json": "{}",
                    "content": "",
                }
            ),
            "misbound_required_tool",
        ),
        (
            json.dumps(
                {
                    "kind": "tool_call",
                    "name": ROUND_TOOL,
                    "arguments_json": "{private malformed arguments",
                    "content": "",
                }
            ),
            "invalid_required_tool_arguments",
        ),
    ],
)
def test_bound_round_planner_classifies_malformed_required_tool_responses_safely(
    monkeypatch, response_text, expected_category
):
    calls = []

    def offline_transport(self, **kwargs):
        calls.append(kwargs)
        return response_text, _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=8)
    planner = DeepAgentRoundPlanner(model)

    with pytest.raises(AppServerProtocolError) as error:
        planner("Find relevant studies.", "synthetic evidence state")

    assert error.value.safe_summary == {"category": expected_category}
    attempt = model.usage_ledger.summary()["attempts"][0]
    assert attempt["status"] == "schema_parse_failed"
    assert attempt["error_category"] == expected_category
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert len(calls) == 1
    assert "private malformed arguments" not in repr(error.value.safe_summary)


def test_bound_round_planner_classifies_invalid_json_safely(monkeypatch):
    calls = []

    def offline_transport(self, **kwargs):
        calls.append(kwargs)
        return "not a constrained JSON object", _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=8)
    planner = DeepAgentRoundPlanner(model)

    with pytest.raises(AppServerProtocolError) as error:
        planner("Find relevant studies.", "synthetic evidence state")

    assert error.value.safe_summary == {"category": "invalid_required_tool_response_json"}
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert model.usage_ledger.max_turns == 8
    assert len(calls) == 1


def test_deep_agents_environment_tool_is_rejected_by_app_server_allowlist(monkeypatch):
    def offline_transport(self, **kwargs):
        assert "read_file" not in kwargs["output_schema"]["properties"]["name"]["enum"]
        return json.dumps(
            {
                "kind": "tool_call",
                "name": "read_file",
                "arguments_json": "{}",
                "content": "",
            }
        ), _fake_record()

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", offline_transport)
    model = CodexAppServerChatModel(allowed_tool_names=(ROUND_TOOL,), max_inference_turns=4)
    with pytest.raises(AppServerProtocolError, match="unbound tool") as error:
        DeepAgentRoundPlanner(model)("Find abstentions.", "synthetic input")
    assert error.value.safe_summary == {"category": "misbound_required_tool"}
    assert model.usage_ledger.summary()["attempted_turns"] == 1


def test_langgraph_preserves_stage_order_and_does_not_advance_on_failure():
    trace = []

    def fail():
        trace.append("followup")
        raise ValueError("synthetic abort")

    with pytest.raises(ValueError, match="synthetic abort"):
        run_research_stages(
            (
                ("discover", lambda: trace.append("discover")),
                ("followup", fail),
                ("review", lambda: trace.append("review")),
            ),
            enter_stage=lambda stage: trace.append(f"enter:{stage}"),
        )
    assert trace == ["enter:discover", "discover", "enter:followup", "followup"]


def test_openalex_lane_uses_shared_search_limit_and_only_discovery_evidence(tmp_path):
    from types import SimpleNamespace

    from app.cp5.evidence import Journal
    from app.discovery.models import ProviderResponse, SearchHit
    from app.research_harness.web import Limits, WebResearch

    calls = []
    url = "https://doi.org/10.5555/synthetic"
    oa_pdf = "https://repository.example.edu/handle/1234/5678.pdf"

    def academic_lookup(query):
        calls.append(query)
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="synthetic",
            status_code=200,
            hits=(
                SearchHit(
                    url=url,
                    title="Synthetic experimental study",
                    excerpts=("Abstract discovery hint",),
                    provider_metadata={
                        "work_id": "https://openalex.org/W1",
                        "doi": url,
                        "publication_year": 2025,
                        "authorships": [
                            {
                                "author_name": "Researcher Example",
                                "author_id": "https://openalex.org/A1",
                                "institutions": [
                                    {
                                        "display_name": "Example Institute",
                                        "id": "https://openalex.org/I1",
                                        "country_code": "IN",
                                    }
                                ],
                            }
                        ],
                        "open_access": {"is_oa": True},
                        "best_oa_location": {
                            "landing_page_url": "https://repository.example.edu/handle/1234/5678",
                            "pdf_url": oa_pdf,
                            "license": "cc-by",
                            "is_oa": True,
                            "version": "acceptedVersion",
                        },
                    },
                ),
            ),
        )

    web = WebResearch(
        SimpleNamespace(name="fake", mode="synthetic_offline"),
        Journal(tmp_path / "run"),
        Limits(search=1),
        openalex_search=academic_lookup,
        openalex_limit=1,
        openalex_institution_country_code="IN",
    )
    result = web.search_openalex("Indian experimental thin films")
    assert result["hits"][0]["url"] == oa_pdf
    assert result["hits"][0]["work_url"] == url
    discovery = result["hits"][0]["openalex_metadata_discovery_only"]
    assert (
        discovery["authors_and_publication_affiliations"][0]["author_name"] == "Researcher Example"
    )
    assert discovery["abstract_discovery_excerpt"] == "Abstract discovery hint"
    assert discovery["source"].endswith("not claim evidence")
    assert {row["url"] for row in discovery["public_locations"]} == {
        "https://repository.example.edu/handle/1234/5678",
        oa_pdf,
    }
    assert web.search_openalex("Indian experimental thin films")["cached"]
    assert (
        web.search("Thin films laboratory India")["status"] == "search_budget_or_provider_stopped"
    )
    assert len(calls) == 1
    assert web.summary()["web_attempts"] == 1
    assert {url, oa_pdf} <= web.discovered
    assert web.sources == {}
    assert calls == [
        {
            "search": "Indian experimental thin films",
            "per_page": 5,
            "institution_country_code": "IN",
        }
    ]


def test_openalex_search_keeps_non_oa_work_url_as_fetch_candidate(tmp_path):
    from types import SimpleNamespace

    from app.cp5.evidence import Journal
    from app.discovery.models import ProviderResponse, SearchHit
    from app.research_harness.web import Limits, WebResearch

    work_url = "https://doi.org/10.5555/restricted"
    publisher_pdf = "https://publisher.example/article.pdf"
    web = WebResearch(
        SimpleNamespace(name="fake", mode="synthetic_offline"),
        Journal(tmp_path / "run"),
        Limits(search=1),
        openalex_search=lambda request: ProviderResponse(
            provider="openalex",
            request_fingerprint="synthetic",
            status_code=200,
            hits=(
                SearchHit(
                    url=work_url,
                    title="Non-open-access work",
                    provider_metadata={
                        "open_access": {"is_oa": True},
                        "best_oa_location": {
                            "landing_page_url": None,
                            "pdf_url": publisher_pdf,
                            "is_oa": False,
                        },
                    },
                ),
            ),
        ),
        openalex_limit=1,
    )

    result = web.search_openalex("Indian experimental thin films")

    assert result["hits"][0]["url"] == work_url
    assert result["hits"][0]["work_url"] == work_url
    assert result["hits"][0]["openalex_metadata_discovery_only"]["public_locations"] == []
    assert web.discovered == {work_url}


def test_openalex_rate_limit_stop_receipt_keeps_only_safe_diagnostics(tmp_path):
    from types import SimpleNamespace

    from app.cp5.evidence import Journal
    from app.discovery.providers import ProviderError
    from app.research_harness.web import Limits, WebResearch

    def rate_limited(query):
        raise ProviderError(
            "rate_limited",
            "Provider rate limit reached.",
            retryable=False,
            reason="daily_budget",
        )

    web = WebResearch(
        SimpleNamespace(name="fake", mode="synthetic_offline"),
        Journal(tmp_path / "rate-limited"),
        Limits(search=2),
        openalex_search=rate_limited,
        openalex_limit=2,
    )

    result = web.search_openalex("Indian experimental thin films")

    assert result == {
        "status": "openalex_stopped",
        "error_type": "ProviderError",
        "error_code": "rate_limited",
        "error_reason": "daily_budget",
    }
    assert web.search_openalex("Indian experimental thin films")["status"] == (
        "openalex_budget_or_provider_stopped"
    )


def test_default_search_uses_openalex_when_public_provider_search_is_disabled(tmp_path):
    from types import SimpleNamespace

    from app.cp5.evidence import Journal
    from app.discovery.models import ProviderResponse, SearchHit
    from app.research_harness.engine import Action, ResearchEngine
    from app.research_harness.web import Limits, WebResearch

    provider_calls = []
    openalex_calls = []

    def blocked_provider(query, count):
        provider_calls.append((query, count))
        return {"success": False, "data": {}}

    def openalex(query):
        openalex_calls.append(query)
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="synthetic",
            status_code=200,
            hits=(
                SearchHit(
                    url="https://doi.org/10.5555/routed",
                    title="Routed synthetic study",
                    excerpts=("Discovery only.",),
                ),
            ),
        )

    web = WebResearch(
        SimpleNamespace(name="fake", mode="synthetic_offline", search=blocked_provider),
        Journal(tmp_path / "run"),
        Limits(search=2),
        openalex_search=openalex,
        openalex_limit=2,
        provider_search_limit=0,
    )
    engine = ResearchEngine(model=object(), journal=Journal(tmp_path / "engine"), web=web)

    result = engine._dispatch(
        Action(operation="search", query="Indian thin film experimental research")
    )

    assert result["status"] == "search_budget_or_provider_stopped"
    assert openalex_calls == []
    assert provider_calls == []
    assert web.summary()["web_attempts"] == 0


def test_provider_and_openalex_share_combined_search_cap(tmp_path):
    from app.cp5.evidence import Journal
    from app.discovery.budget import SharedSearchBudget
    from app.discovery.models import ProviderResponse
    from app.research_harness.web import Limits, WebResearch

    class Provider:
        name = "parallel"
        mode = "synthetic_offline"

        def __init__(self):
            self.calls = []

        def search(self, query, limit):
            self.calls.append((query, limit))
            return {"success": True, "data": {"web": []}}

        def extract(self, url):
            raise AssertionError("provider extraction is not authorized")

    provider = Provider()
    openalex_calls = []
    search_budget = SharedSearchBudget(8, openalex_limit=3, provider_limit=5)

    def openalex(request):
        openalex_calls.append(request)
        search_budget.reserve()
        return ProviderResponse(
            provider="openalex",
            request_fingerprint=f"fixture-{len(openalex_calls)}",
            status_code=200,
            hits=(),
        )

    web = WebResearch(
        provider,
        Journal(tmp_path / "combined-search-cap"),
        Limits(search=8, extract=0),
        openalex_search=openalex,
        openalex_limit=3,
        search_attempt_budget=search_budget,
        provider_search_limit=5,
    )

    for index in range(5):
        assert web.search(f"parallel synthetic topic {index}")["status"] == "ok"
    for index in range(3):
        assert web.search_openalex(f"openalex synthetic topic {index}")["status"] == "ok"

    assert web.search("parallel final synthetic topic")["status"] == (
        "search_budget_or_provider_stopped"
    )
    usage = web.summary()
    assert len(provider.calls) == 5
    assert len(openalex_calls) == 3
    assert usage["search_attempts"] + usage["openalex_search_attempts"] == 8
    assert usage["search_remaining"] == 0
    assert usage["provider_search_remaining"] == 0


def test_live_runtime_filters_openalex_works_by_indian_institution(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import app.research_harness.runtime as runtime
    from app.cp5.evidence import Journal
    from app.discovery.models import ProviderResponse

    received_requests = []

    class FakeModel:
        def __init__(self, **kwargs):
            self.usage_ledger = SimpleNamespace(summary=lambda: {"attempted_turns": 0})

    class FakeProvider:
        def __init__(self, *args, **kwargs):
            self.name = "fake"
            self.mode = "synthetic_offline"

        def close(self):
            pass

    class FakeOpenAlex:
        def __init__(self, **kwargs):
            self.budget = kwargs["budget"]

        def search_works(self, request):
            received_requests.append(request)
            self.budget.reserve()
            return ProviderResponse(
                provider="openalex",
                request_fingerprint="synthetic",
                status_code=200,
                hits=(),
            )

    class FakeEngine:
        def __init__(self, *, web, **kwargs):
            self.web = web

    monkeypatch.setattr(runtime, "CodexAppServerChatModel", FakeModel)
    monkeypatch.setattr(runtime, "HermesProvider", FakeProvider)
    monkeypatch.setattr(runtime, "OpenAlexClient", FakeOpenAlex)
    monkeypatch.setattr(runtime, "ResearchEngine", FakeEngine)
    monkeypatch.setattr(runtime, "DeepAgentRoundPlanner", lambda model: object())

    options = runtime.LiveResearchOptions(
        hermes_root=tmp_path,
        provider="parallel",
        inference_budget=object(),
        max_model_attempts=10,
        max_searches=5,
        max_source_fetches=8,
        max_provider_searches=0,
        max_openalex_searches=2,
    )
    with runtime.live_research_engine(journal=Journal(tmp_path / "run"), options=options) as engine:
        receipt = engine.web.search_openalex("Indian sputtering thin film research")

    assert receipt["status"] == "ok"
    assert received_requests == [
        {
            "search": "Indian sputtering thin film research",
            "per_page": 5,
            "institution_country_code": "IN",
        }
    ]


def test_openalex_receipts_stay_within_next_planner_context_limit(tmp_path):
    from types import SimpleNamespace

    from app.cp5.evidence import Journal, canonical
    from app.discovery.models import ProviderResponse, SearchHit
    from app.research_harness.engine import (
        RESEARCH_INSTRUCTIONS,
        Action,
        Citation,
        ProductCapability,
        ResearchBrief,
        ResearchEngine,
        ResearchRound,
    )
    from app.research_harness.web import Limits, WebResearch

    requests = []

    def openalex(request):
        requests.append(request)
        authorships = [
            {
                "author_name": f"Researcher {author_index} " + "N" * 150,
                "author_id": f"https://openalex.org/A{author_index}",
                "institutions": [
                    {
                        "display_name": f"Institute {institution_index} " + "I" * 150,
                        "id": f"https://openalex.org/I{institution_index}",
                        "country_code": "INDIA",
                    }
                    for institution_index in (1, 2, 3)
                ],
            }
            for author_index in range(1, 7)
        ]
        hits = tuple(
            SearchHit(
                url=f"https://doi.org/10.5555/{len(requests)}-{index}",
                title="Synthetic title " + "T" * 250,
                excerpts=("Abstract " + "A" * 1_000,),
                provider_metadata={
                    "work_id": f"https://openalex.org/W{index}",
                    "doi": f"https://doi.org/10.5555/{index}",
                    "publication_year": 2025,
                    "open_access": {"is_oa": True},
                    "authorships": authorships,
                    "best_oa_location": {
                        "landing_page_url": f"https://repository.example.edu/{index}",
                        "pdf_url": f"https://repository.example.edu/{index}.pdf",
                        "license": "cc-by",
                        "is_oa": True,
                        "version": "acceptedVersion",
                    },
                },
            )
            for index in range(1, 11)
        )
        return ProviderResponse(
            provider="openalex",
            request_fingerprint=f"synthetic-{len(requests)}",
            status_code=200,
            hits=hits,
        )

    web = WebResearch(
        SimpleNamespace(name="fake", mode="synthetic_offline"),
        Journal(tmp_path / "web"),
        Limits(search=20),
        openalex_search=openalex,
        openalex_limit=20,
        provider_search_limit=0,
    )
    engine = ResearchEngine(model=object(), journal=Journal(tmp_path / "engine"), web=web)
    engine.brief = ResearchBrief(
        manufacturer="Synthetic Instruments",
        product_family="Thin Film System",
        instrument_category="deposition system",
        capabilities=(
            ProductCapability(
                technique="thin-film deposition",
                scope="documented",
                availability="core",
                citation=Citation(
                    source_id="product:1", quote="Thin-film deposition is documented."
                ),
            ),
        ),
        applications=(),
        research_objective=(
            "Find original scientific evidence and identify the attributable authors."
        ),
        terminology=(),
        initial_queries=("India thin-film deposition research",),
        exclusions=(),
    )
    for index in range(6):
        receipt = engine._dispatch(
            Action(
                operation="search",
                route="openalex",
                query=f"India thin-film study query {index}",
            )
        )
        engine.recent_receipts.append(receipt)

    payload = engine._state(challenge=False)
    instructions = (
        RESEARCH_INSTRUCTIONS
        + "\nFresh direct source text is still missing for this investigation. Search snippets "
        "are hints only. Use a direct fetch on an original paper or official institution source "
        "before declaring this investigation complete.\n"
        "Return literal JSON only matching this schema. "
        "Every string value must be a JSON string literal; never use concatenation, variables, "
        "or expressions. "
        "Escape double quotes inside strings with JSON escapes.\n"
        + canonical(ResearchRound.model_json_schema())
    )
    prompt_bytes = len(canonical(payload).encode()) + len(instructions.encode())

    assert len(requests) == 6
    assert all(request["per_page"] == 5 for request in requests)
    assert all(len(receipt["hits"]) == 5 for receipt in engine.recent_receipts)
    assert (
        len(
            engine.recent_receipts[0]["hits"][0]["openalex_metadata_discovery_only"][
                "abstract_discovery_excerpt"
            ]
        )
        <= 400
    )
    assert (
        len(
            engine.recent_receipts[0]["hits"][0]["openalex_metadata_discovery_only"][
                "authors_and_publication_affiliations"
            ]
        )
        <= 3
    )
    assert prompt_bytes <= 100_000


def test_assignment_projection_keeps_exact_citation_and_optional_scope(tmp_path):
    from app.cp5.evidence import Journal
    from app.foundation_activation.documents import DocumentExtraction, DocumentPage
    from app.product_intelligence.assignment import (
        ReviewedProductClaim,
        build_product_research_assignment_from_documents,
    )
    from app.product_intelligence.models import ClaimStatus
    from app.research_harness.engine import ResearchEngine, prepare_assignment
    from app.research_harness.web import Limits, WebResearch

    document_id = "synthetic-doc"
    excerpt = "Optional source modules support magnetron sputtering."
    stored = DocumentExtraction(
        source_url=None,
        local_path="/test/doc.pdf",
        media_type="application/pdf",
        sha256="1" * 64,
        byte_length=4096,
        status="extracted",
        pages=(DocumentPage(page_number=1, locator="PDF page 1", text=excerpt),),
        page_count=1,
    )
    assignment = build_product_research_assignment_from_documents(
        {document_id: stored},
        [
            ReviewedProductClaim(
                document_id=document_id,
                page_number=1,
                locator="PDF page 1",
                term="magnetron sputtering",
                kind="method",
                field="scientific technique",
                status=ClaimStatus.OPTIONAL,
                configuration_dependency="requires optional source",
                exact_quote=excerpt,
            )
        ],
        manufacturer="Synthetic instruments",
        product_family="Thin film deposition system",
        instrument_category="PVD",
    )

    class NoCalls:
        mode, name = "synthetic_offline", "fake"

        def search(self, query, limit):
            pytest.fail("search should be blocked on the configured zero budget")

    phases = []
    journal = Journal(tmp_path / "run")
    engine = ResearchEngine(
        model=object(),
        journal=journal,
        web=WebResearch(NoCalls(), journal, Limits(search=0)),
        progress=lambda phase, _detail: phases.append(phase),
        rounds=1,
    )
    engine.round_planner = lambda *_: ResearchRound(
        actions=(), leads=(), investigation_summary="No evidence.", done=True
    )
    result = engine.run(assignment=assignment)
    assert result["status"] == "no_supported_leads"
    assert result["web_attempts"] == 0
    assert phases[:3] == ["assignment_generated", "research_running", "candidate_investigation"]
    capability = result["brief"]["capabilities"][0]
    assert capability["availability"] == "configuration_dependent"
    assert capability["capability_id"] == assignment.terms[0].capability_id
    product_evidence = result["product_evidence"][capability["citation"]["source_id"]]
    assert product_evidence["local_document_id"] == document_id
    assert product_evidence["original_sha256"] == stored.sha256
    assert product_evidence["url"] is None
    assert capability["citation"]["quote"] == excerpt

    proposed_method = assignment.terms[0].model_copy(
        update={
            "status": ClaimStatus.DOCUMENTED,
            "configuration_dependency": None,
            "verification_basis": "luna_exact_source_quote",
        }
    )
    provisional = assignment.model_copy(update={"terms": (proposed_method,)})
    brief, evidence = prepare_assignment(provisional)
    assert brief.capabilities[0].availability == "unknown"
    assert evidence[brief.capabilities[0].citation.source_id]["text"] == excerpt
    assert "India" in brief.initial_queries[0]
    assert brief.initial_queries[0].endswith("original research author affiliation")

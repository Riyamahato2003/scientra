"""Offline adversarial regressions for App Server budgets and quote retries."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import StructuredTool

from app.appserver_chat import (
    AppServerError,
    AppServerProtocolError,
    CodexAppServerChatModel,
    DurableInferenceBudget,
    InferenceRecord,
)
from app.cp5.evidence import Candidate, Capability, Evidence, FindingProposal
from app.cp5.workflow import CP5Workflow


def _record(turn: int, *, usage: bool = True) -> InferenceRecord:
    return InferenceRecord(
        model="gpt-6-luna",
        provider="openai",
        effort="medium",
        thread_id="thread-offline-test",
        turn_id=f"turn-{turn}",
        input_tokens=10 if usage else None,
        output_tokens=2 if usage else None,
        total_tokens=12 if usage else None,
        content_tokens=2 if usage else None,
    )


def _install_fake_transport(monkeypatch, *, fail: bool = False, usage: bool = True):
    lock = threading.Lock()
    calls = 0

    def fake_invoke(self, **kwargs):
        del self, kwargs
        nonlocal calls
        with lock:
            calls += 1
            current = calls
        if fail:
            raise AppServerProtocolError("synthetic offline transport failure")
        return (
            json.dumps(
                {
                    "kind": "final",
                    "name": "",
                    "arguments_json": "{}",
                    "content": "offline response",
                }
            ),
            _record(current, usage=usage),
        )

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)

    def call_count() -> int:
        with lock:
            return calls

    return call_count


def _invoke(model: CodexAppServerChatModel, text: str = "offline"):
    return model.invoke([HumanMessage(content=text)])


def _probe(payload: str) -> str:
    """Return a harmless offline probe value."""
    return payload


def test_constructor_budget_limits_direct_invocations(monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    model = CodexAppServerChatModel(max_inference_turns=1)

    _invoke(model, "first direct turn")
    with pytest.raises(AppServerError, match="inference limit reached"):
        _invoke(model, "second direct turn")

    assert calls() == 1
    assert model.usage_ledger.summary()["attempted_turns"] == 1


def test_bound_model_shares_constructor_budget_with_base_model(monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    model = CodexAppServerChatModel(allowed_tool_names=("probe",), max_inference_turns=1)
    bound = model.bind_tools([StructuredTool.from_function(_probe, name="probe")])

    _invoke(bound, "bound turn")
    with pytest.raises(AppServerError, match="inference limit reached"):
        _invoke(model, "base model must share the bound turn")

    assert calls() == 1
    assert model.usage_ledger.summary()["attempted_turns"] == 1


def test_cloned_model_cannot_reset_shared_budget(monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    model = CodexAppServerChatModel(max_inference_turns=1)
    clone = model.model_copy(deep=False)

    _invoke(model, "original turn")
    with pytest.raises(AppServerError, match="inference limit reached"):
        _invoke(clone, "clone must not reset the run-wide turn budget")

    assert calls() == 1
    assert model.usage_ledger.summary()["attempted_turns"] == 1


def test_concurrent_invocations_respect_one_shared_ceiling(monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    limit = 3
    model = CodexAppServerChatModel(max_inference_turns=limit)

    def invoke(index: int) -> str:
        try:
            _invoke(model, f"concurrent turn {index}")
        except AppServerError as exc:
            return f"blocked:{exc}"
        return "completed"

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(invoke, range(24)))

    assert outcomes.count("completed") == limit
    assert sum(outcome.startswith("blocked:") for outcome in outcomes) == 24 - limit
    assert calls() == limit
    summary = model.usage_ledger.summary()
    assert summary["attempted_turns"] == limit
    assert summary["inference_turns"] == limit


def test_failed_transport_reservation_is_charged_and_cannot_be_reused(monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch, fail=True)
    model = CodexAppServerChatModel(max_inference_turns=1)

    with pytest.raises(AppServerProtocolError, match="synthetic offline transport failure"):
        _invoke(model, "submitted turn fails")
    with pytest.raises(AppServerError, match="inference limit reached"):
        _invoke(model, "failed turn must still consume the only reservation")

    assert calls() == 1
    summary = model.usage_ledger.summary()
    assert summary["attempted_turns"] == 1
    assert summary["inference_turns"] == 0
    assert summary["failed_or_incomplete_attempts"] == 1


def test_completed_turn_with_missing_usage_is_recorded_as_usage_gap(monkeypatch) -> None:
    _install_fake_transport(monkeypatch, usage=False)
    model = CodexAppServerChatModel(max_inference_turns=1)

    response = _invoke(model, "completed response with no usage metadata")

    assert response.content == "offline response"
    summary = model.usage_ledger.summary()
    assert summary["attempted_turns"] == 1
    assert summary["inference_turns"] == 1
    assert summary["failed_or_incomplete_attempts"] == 0
    assert summary["usage_missing_turns"] == 1


def test_durable_budget_is_shared_across_variants_and_instances(tmp_path, monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    ledger_path = tmp_path / "run-wide-budget.json"

    for variant in range(2):
        model = CodexAppServerChatModel(max_inference_turns=8)
        model.usage_ledger.durable_budget = DurableInferenceBudget(
            ledger_path,
            maximum_attempts=2,
            prior_attempts=0,
            budget_id="offline-variants",
        )
        _invoke(model, f"variant {variant}")

    blocked_model = CodexAppServerChatModel(max_inference_turns=8)
    blocked_model.usage_ledger.durable_budget = DurableInferenceBudget(
        ledger_path,
        maximum_attempts=2,
        prior_attempts=0,
        budget_id="offline-variants",
    )
    with pytest.raises(AppServerError, match="Run-wide App Server inference limit reached"):
        _invoke(blocked_model, "third variant turn")

    assert calls() == 2
    assert blocked_model.usage_ledger.summary()["run_wide_budget"] == {
        "budget_id": "offline-variants",
        "maximum_attempts": 2,
        "prior_attempts": 0,
        "reserved_attempts": 2,
        "total_attempts_used": 2,
        "remaining_attempts": 0,
        "status_counts": {
            "completed": 2,
            "preflight_failed": 0,
            "reserved": 0,
            "response_received": 0,
            "schema_parse_failed": 0,
            "submitted": 0,
            "submitted_failed": 0,
        },
    }


def test_durable_budget_reserves_before_failed_transport(tmp_path, monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch, fail=True)
    ledger_path = tmp_path / "run-wide-budget.json"
    failed_model = CodexAppServerChatModel(max_inference_turns=8)
    failed_model.usage_ledger.durable_budget = DurableInferenceBudget(
        ledger_path,
        maximum_attempts=1,
        prior_attempts=0,
        budget_id="offline-failure",
    )
    with pytest.raises(AppServerProtocolError, match="synthetic offline transport failure"):
        _invoke(failed_model)

    next_variant = CodexAppServerChatModel(max_inference_turns=8)
    next_variant.usage_ledger.durable_budget = DurableInferenceBudget(
        ledger_path,
        maximum_attempts=1,
        prior_attempts=0,
        budget_id="offline-failure",
    )
    with pytest.raises(AppServerError, match="Run-wide App Server inference limit reached"):
        _invoke(next_variant)
    assert calls() == 1
    assert failed_model.usage_ledger.summary()["attempts"][0]["status"] == "preflight_failed"


def test_durable_budget_caps_concurrent_process_style_ledgers(tmp_path, monkeypatch) -> None:
    calls = _install_fake_transport(monkeypatch)
    ledger_path = tmp_path / "run-wide-budget.json"

    def invoke(index: int) -> str:
        model = CodexAppServerChatModel(max_inference_turns=1)
        model.usage_ledger.durable_budget = DurableInferenceBudget(
            ledger_path,
            maximum_attempts=3,
            prior_attempts=0,
            budget_id="offline-concurrent",
        )
        try:
            _invoke(model, f"cross-variant concurrent {index}")
            return "completed"
        except AppServerError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(invoke, range(12)))
    assert results.count("completed") == 3
    assert results.count("blocked") == 9
    assert calls() == 3


def test_durable_budget_survives_separate_python_processes(tmp_path) -> None:
    ledger_path = tmp_path / "cross-process-budget.json"
    first = DurableInferenceBudget(
        ledger_path,
        maximum_attempts=2,
        prior_attempts=0,
        budget_id="offline-subprocess",
    )
    assert first.reserve() == 1
    # Keep the test program simple while checking the actual inter-process lock.
    script = (
        "from pathlib import Path; import sys; "
        "from app.appserver_chat import DurableInferenceBudget, AppServerError; "
        "b=DurableInferenceBudget(Path(sys.argv[1]), maximum_attempts=2, "
        "prior_attempts=0, budget_id='offline-subprocess'); "
        "\ntry: b.reserve(); print('reserved')"
        "\nexcept AppServerError: print('blocked')"
    )
    outcomes = []
    for _ in range(2):
        child = subprocess.run(
            [sys.executable, "-c", script, str(ledger_path)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
        )
        outcomes.append(child.stdout.strip())
    assert outcomes == ["reserved", "blocked"]
    assert first.summary()["reserved_attempts"] == 2


def test_malformed_structured_response_is_recorded_separately(monkeypatch) -> None:
    record = _record(1)

    def fake_invoke(self, **kwargs):
        del self, kwargs
        return "not-json", record

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)
    model = CodexAppServerChatModel(max_inference_turns=1)
    with pytest.raises(AppServerProtocolError, match="constrained JSON"):
        _invoke(model)
    summary = model.usage_ledger.summary()
    assert summary["attempts"][0]["status"] == "schema_parse_failed"
    assert summary["schema_parse_failures"] == 1
    assert summary["inference_turns"] == 1


def test_transport_failure_after_submission_is_distinguished(monkeypatch) -> None:
    def fake_invoke(self, **kwargs):
        del self
        kwargs["on_turn_submitted"]()
        raise AppServerProtocolError("synthetic submitted failure")

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)
    model = CodexAppServerChatModel(max_inference_turns=1)
    with pytest.raises(AppServerProtocolError, match="synthetic submitted failure"):
        _invoke(model)
    summary = model.usage_ledger.summary()
    assert summary["attempts"][0]["status"] == "submitted_failed"
    assert summary["submitted_failures"] == 1


def _case(name: str, *, source_text: str) -> Candidate:
    evidence = Evidence(
        source_url=f"https://example.org/{name}.pdf",
        locator="page:4, methods",
        route="saved_fixture",
        retrieved_at="2026-11-29T00:00:00Z",
        text=source_text,
        source_kind="publication_methods",
    )
    return Candidate(
        candidate_id=name,
        name=f"Researcher {name}",
        lane="publication",
        work_id=f"work-{name}",
        title=f"Thin Film Study {name}",
        publication_date="2025-01-01",
        institutions=(f"Example Institute {name}",),
        affiliation_scope="publication_time_only",
        evidence=(evidence,),
        identity_basis="byline attribution",
    )


def _proposal(case: Candidate, capability: Capability, quote: str) -> FindingProposal:
    return FindingProposal(
        case_id=case.case_id,
        capability_id=capability.capability_id,
        evidence_id=case.evidence[0].evidence_id,
        quote=quote,
        method="magnetron sputtering",
        method_role="performed",
        relevance="direct_relevance",
        rationale="The saved methods text reports the deposition method.",
    )


class _MemoryJournal:
    def __init__(self) -> None:
        self.findings: dict[str, dict] = {}
        self.events: list[tuple[str, dict]] = []

    def event(self, kind: str, data: dict) -> None:
        self.events.append((kind, data))

    def add_finding(self, proposal: FindingProposal) -> str:
        finding_id = f"finding-{len(self.findings) + 1}"
        self.findings[finding_id] = {
            "finding_id": finding_id,
            **proposal.model_dump(mode="json"),
        }
        return finding_id


def test_invalid_quote_twice_blocks_third_valid_quote_per_case_only() -> None:
    first = _case(
        "first",
        source_text="The coating was deposited by magnetron sputtering at room temperature.",
    )
    unrelated = _case(
        "unrelated",
        source_text="The sample was fabricated by magnetron sputtering under argon gas.",
    )
    capability = Capability(
        technology="magnetron sputtering",
        scope="optional RF power supply",
        availability="optional",
        evidence_id="ev:product-page",
        quote="Magnetron sputtering source with optional RF power supply.",
    )
    journal = _MemoryJournal()
    workflow = CP5Workflow(
        document=Path("unused.pdf"),
        source_url="https://example.org/product.pdf",
        retrieved_at="2026-11-29T00:00:00Z",
        discovery=SimpleNamespace(mode="offline_replay"),
        journal=journal,
        max_model_attempts=4,
    )
    workflow.model = SimpleNamespace(
        usage_ledger=SimpleNamespace(summary=lambda: {"attempted_turns": 0})
    )
    workflow.cases = {first.case_id: first, unrelated.case_id: unrelated}
    workflow.capabilities = {capability.capability_id: capability}
    workflow.inspected = {first.case_id, unrelated.case_id}

    invalid = _proposal(first, capability, "This quote is not in the source.")
    valid_first = _proposal(
        first,
        capability,
        "deposited by magnetron sputtering at room temperature",
    )
    valid_unrelated = _proposal(
        unrelated,
        capability,
        "fabricated by magnetron sputtering under argon gas",
    )

    first_rejection = json.loads(workflow.submit_finding(invalid))
    second_rejection = json.loads(workflow.submit_finding(invalid))
    third_attempt = json.loads(workflow.submit_finding(valid_first))
    unrelated_attempt = json.loads(workflow.submit_finding(valid_unrelated))

    assert first_rejection["status"] == "not_captured"
    assert first_rejection["correction_available"] is True
    assert second_rejection["status"] == "not_captured"
    assert second_rejection["correction_available"] is False
    assert third_attempt["status"] == "not_captured"
    assert first.case_id not in {row["case_id"] for row in journal.findings.values()}
    assert unrelated_attempt["status"] == "candidate_not_verified"
    assert len(journal.findings) == 1
    assert next(iter(journal.findings.values()))["case_id"] == unrelated.case_id

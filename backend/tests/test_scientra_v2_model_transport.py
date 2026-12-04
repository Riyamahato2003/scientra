"""Failure injection at the real V2 OpenAI-compatible HTTP transport boundary."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app.scientra_v2.budget import V2ExecutionBudget
from app.scientra_v2.coordinator import run_scientra_v2
from app.scientra_v2.direct_transport import (
    DirectChatCompletionsTransport,
    ModelTransportError,
)
from app.scientra_v2.hermes_adapter import HermesCoordinatorModel
from app.scientra_v2.models import (
    CoordinatorAction,
    CoordinatorDecision,
    OpportunityDossierV2,
    OpportunityRecord,
    ResearchStateV2,
    VerificationResultV2,
    compute_dynamic_window_start,
)


class _ReplyServer:
    def __init__(self, replies: list[tuple[int, dict[str, Any] | None, float]]) -> None:
        self.replies = deque(replies)
        self.request_received = threading.Event()
        self.requests: list[dict[str, Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                owner.requests.append(request)
                owner.request_received.set()
                status, body, delay = owner.replies.popleft()
                if delay:
                    time.sleep(delay)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                raw = json.dumps(body or {"error": "injected"}).encode()
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def endpoint(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}/openai/v1/"

    def __enter__(self) -> _ReplyServer:
        self.thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)


def _completion(
    content: str, *, completion_tokens: int = 3, finish_reason: str = "stop"
) -> dict[str, Any]:
    return {
        "id": "test-response",
        "object": "chat.completion",
        "created": 1,
        "model": "test-deployment",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": 7,
            "completion_tokens": completion_tokens,
            "total_tokens": 7 + completion_tokens,
        },
    }


def _transport(
    tmp_path: Path,
    endpoint: str,
    *,
    timeout: float = 4,
    max_output: int = 100,
    role_caps: dict[str, int] | None = None,
):
    budget = V2ExecutionBudget(
        tmp_path / "budget.json", max_calls=10, max_tokens=100_000, max_tool_calls=10
    )
    transport = DirectChatCompletionsTransport(
        budget=budget,
        endpoint=endpoint,
        api_key="test-only-key",
        model="test-deployment",
        max_output_tokens=max_output,
        role_output_token_caps=role_caps,
        per_request_timeout_s=timeout,
        worker_cwd=Path(__file__).resolve().parents[1],
    )
    return transport, budget


def _pid_is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_direct_http_request_is_one_non_streaming_request_with_usage(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion('{"ok":true}'), 0)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint)
        assert transport.invoke("Return a JSON object.", role="test") == '{"ok":true}'
        assert len(server.requests) == 1
        assert server.requests[0]["stream"] is False
        assert server.requests[0]["max_tokens"] == 100
        assert budget.snapshot()["actual_tokens_reported"] == 10


def test_http_500_is_surfaced_without_retry_and_usage_stays_unknown(tmp_path: Path) -> None:
    with _ReplyServer([(500, {"error": {"message": "injected"}}, 0)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint)
        with pytest.raises(ModelTransportError) as caught:
            transport.invoke("test", role="test")
        assert caught.value.status_code == 500
        assert len(server.requests) == 1
        assert budget.snapshot()["unknown_usage_calls"] == 1


def test_output_limit_is_enforced_even_when_server_ignores_requested_cap(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion("oversized", completion_tokens=101), 0)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint, max_output=100)
        with pytest.raises(ModelTransportError, match="OutputLimitExceeded"):
            transport.invoke("test", role="test")
        assert len(server.requests) == 1
        assert budget.snapshot()["unknown_usage_calls"] == 1


def test_role_specific_output_limit_is_sent_and_reserved(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion("{}"), 0)]) as server:
        transport, budget = _transport(
            tmp_path,
            server.endpoint,
            timeout=15,
            max_output=100,
            role_caps={"brochure_profile": 320},
        )
        assert transport.invoke("Extract evidence.", role="brochure_profile") == "{}"
        row = budget.snapshot()["requests"][0]
        assert server.requests[0]["max_tokens"] == 320
        assert row["output_cap"] == 320


def test_provider_length_termination_is_not_accepted_as_complete(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion('{"partial":', finish_reason="length"), 0)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint)
        with pytest.raises(ModelTransportError, match="OutputLimitExceeded"):
            transport.invoke("test", role="test")
        assert len(server.requests) == 1
        assert budget.snapshot()["unknown_usage_calls"] == 1


def test_absolute_timeout_terminates_the_local_http_worker(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion("late"), 10)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint, timeout=4.0)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            transport.invoke("test", role="test")
        elapsed = time.monotonic() - started
        assert server.request_received.wait(0.5)
        assert elapsed < 5.0
        assert transport.last_worker_pid is not None
        assert _pid_is_gone(transport.last_worker_pid)
        assert budget.snapshot()["unknown_usage_calls"] == 1


def test_cancellation_terminates_the_local_http_worker(tmp_path: Path) -> None:
    with _ReplyServer([(200, _completion("late"), 10)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint, timeout=15)
        started = time.monotonic()

        def cancelled() -> bool:
            return server.request_received.is_set()

        with pytest.raises(InterruptedError):
            transport.invoke("test", role="test", cancelled=cancelled)
        assert time.monotonic() - started < 3
        assert transport.last_worker_pid is not None
        assert _pid_is_gone(transport.last_worker_pid)
        assert budget.snapshot()["unknown_usage_calls"] == 1


def test_malformed_coordinator_output_gets_one_bounded_direct_repair(tmp_path: Path) -> None:
    good = CoordinatorDecision(action=CoordinatorAction(operation="stop")).model_dump_json()
    with _ReplyServer([(200, _completion("not-json"), 0), (200, _completion(good), 0)]) as server:
        transport, budget = _transport(tmp_path, server.endpoint)
        model = HermesCoordinatorModel(transport)  # same typed V2 adapter; transport is direct
        state = ResearchStateV2(
            run_id="transport-test",
            mode="controlled_reasoning",
            evaluation_date="2026-12-04",
            dynamic_window_start=compute_dynamic_window_start("2026-12-04"),
            geography="India",
            commercial_objective="Transport test",
            manufacturer="Example",
            product_family="Example instrument",
            product_profile_summary="Synthetic profile.",
        )
        result = model.decide(state, deadline=time.monotonic() + 10, cancelled=lambda: False)
        assert result.action.operation == "stop"
        assert len(server.requests) == 2
        assert budget.snapshot()["calls_reserved"] == 2


def test_run_state_records_interruption_instead_of_remaining_running(tmp_path: Path) -> None:
    class InterruptedCoordinator:
        def decide(self, state: ResearchStateV2, **kwargs: Any) -> CoordinatorDecision:
            raise KeyboardInterrupt

    state = ResearchStateV2(
        run_id="interrupted-test",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="State test",
        manufacturer="Example",
        product_family="Example instrument",
    )
    out = run_scientra_v2(
        state,
        coordinator=InterruptedCoordinator(),
        tools=object(),  # No tool is dispatched before interruption.
        state_path=tmp_path / "state.json",
    )
    saved = json.loads((tmp_path / "state.json").read_text())
    assert out.status == "interrupted"
    assert out.execution_status == "interrupted"
    assert saved["status"] == "interrupted"


def test_run_propagates_deadline_and_cancellation_into_coordinator_and_verifier() -> None:
    deadline = time.monotonic() + 10
    calls: dict[str, Any] = {}

    class ContextCoordinator:
        def decide(
            self,
            state: ResearchStateV2,
            *,
            budget_snapshot: dict[str, Any] | None = None,
            deadline: float | None = None,
            cancelled: Any | None = None,
        ) -> CoordinatorDecision:
            calls["coordinator"] = (deadline, cancelled)
            return CoordinatorDecision(
                action=CoordinatorAction(operation="stop"),
                dossiers=[OpportunityDossierV2(opportunity_id="opp-context")],
            )

    class ContextVerifier:
        def verify(
            self,
            state: ResearchStateV2,
            dossier: OpportunityDossierV2,
            *,
            deadline: float | None = None,
            cancelled: Any | None = None,
        ) -> VerificationResultV2:
            calls["verifier"] = (deadline, cancelled)
            return VerificationResultV2(opportunity_id=dossier.opportunity_id, status="completed")

    def cancel_check() -> bool:
        return False

    state = ResearchStateV2(
        run_id="deadline-propagation",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Verify lifecycle propagation",
        manufacturer="Example",
        product_family="Instrument",
        opportunities=[OpportunityRecord(opportunity_id="opp-context", institution="Inst")],
    )
    result = run_scientra_v2(
        state,
        coordinator=ContextCoordinator(),
        verifier=ContextVerifier(),
        tools=object(),
        deadline=deadline,
        cancelled=cancel_check,
    )
    assert calls["coordinator"] == (deadline, cancel_check)
    assert calls["verifier"] == (deadline, cancel_check)
    assert result.status == "completed"


def test_deadline_expiring_during_decision_finalizes_run_state(tmp_path: Path) -> None:
    class SlowCoordinator:
        def decide(
            self, state: ResearchStateV2, *, deadline: float | None = None, **kwargs: Any
        ) -> CoordinatorDecision:
            time.sleep(0.06)
            return CoordinatorDecision(action=CoordinatorAction(operation="stop"))

    state = ResearchStateV2(
        run_id="deadline-finalization",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Expire during coordinator",
        manufacturer="Example",
        product_family="Instrument",
    )
    path = tmp_path / "deadline-state.json"
    result = run_scientra_v2(
        state,
        coordinator=SlowCoordinator(),
        tools=object(),
        deadline=time.monotonic() + 0.02,
        state_path=path,
    )
    saved = json.loads(path.read_text())
    assert result.status == "failed"
    assert result.execution_status == "deadline_exhausted"
    assert saved["status"] == "failed"

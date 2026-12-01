from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import fitz
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.workflow_execution import AUTHORIZATION_ENV
from app.workflow_local import DATA_ENV, TOKEN_ENV
from app.workflow_operations import CAMPAIGN_ID_ENV, CAMPAIGN_LEDGER_ENV, LiveWorkflowOperations

TOKEN = "local-workflow-test-token-0000001"
HEADERS = {"X-Showcase-Token": TOKEN}
ADVISORY_COVERAGE_WARNING = (
    "Some brochure pages have no extracted text and could not be interpreted."
)
LEGACY_PARTIAL_COVERAGE_WARNING = (
    "The product assignments have partial brochure coverage; omitted source-listed topics "
    "remain unassessed."
)


@dataclass
class SyntheticOperations:
    started: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    persist_started: threading.Event = field(default_factory=threading.Event)
    persist_release: threading.Event = field(default_factory=threading.Event)
    research_calls: int = 0
    interpret_calls: int = 0
    persist_calls: int = 0
    unstarted_cancel_calls: int = 0
    allow_unstarted_cancel: bool = True
    fail_persistence_once: bool = False
    block_persistence: bool = False
    interpretation_warnings: list[str] = field(default_factory=list)
    interpretation_coverage_blockers: list[str] = field(default_factory=list)

    def authorize(self, request, _directory):
        return request.run_id

    def interpret(self, request, approval, cancelled):
        self.interpret_calls += 1
        return {
            "assignments": [
                {
                    "manufacturer": "Synthetic Example",
                    "product_family": "Fixture Tool",
                    "publication_queries": ["synthetic material analysis"],
                }
            ],
            "assignment_texts": ["Synthetic test assignment"],
            "warnings": self.interpretation_warnings,
            "coverage_blockers": self.interpretation_coverage_blockers,
        }

    def research(self, request, approval, assignment, journal, progress, cancelled):
        self.research_calls += 1
        progress("candidate_investigation", {})
        progress("independent_validation", {})
        self.started.set()
        assert self.release.wait(3)
        journal.mkdir()
        status = "cancelled" if cancelled() else "completed"
        (journal / "result.json").write_text(json.dumps({"status": status}))

    def persist(self, run_id, journal):
        self.persist_calls += 1
        if self.block_persistence:
            self.persist_started.set()
            assert self.persist_release.wait(3)
        if self.fail_persistence_once and self.persist_calls == 1:
            raise RuntimeError("synthetic write failure")
        return {
            "status": json.loads((journal / "result.json").read_text())["status"],
            "message": "Synthetic fixture.",
            "persistence": {"run_id": run_id},
        }

    def cancel_unstarted_research(self, request, directory):
        self.unstarted_cancel_calls += 1
        return self.allow_unstarted_cancel


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv(DATA_ENV, str(tmp_path / "workflow"))
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    monkeypatch.delenv(AUTHORIZATION_ENV, raising=False)
    monkeypatch.delenv(CAMPAIGN_ID_ENV, raising=False)
    monkeypatch.delenv(CAMPAIGN_LEDGER_ENV, raising=False)
    with TestClient(app, client=("127.0.0.1", 5555)) as value:
        yield value


def create(client):
    with fitz.open() as doc:
        doc.new_page().insert_text(
            (70, 70), "Synthetic Example fixture tool for materials analysis."
        )
        content = doc.tobytes()
    upload = client.post(
        "/v1/workflow/documents",
        headers={**HEADERS, "Content-Type": "application/pdf"},
        content=content,
    )
    assert upload.status_code == 200, upload.text
    result = client.post(
        "/v1/workflow/investigations",
        headers=HEADERS,
        json={"document_ids": [upload.json()["document_id"]]},
    )
    assert result.status_code == 201, result.text
    assert result.json()["status"] == "uploaded"
    return result.json()["run_id"]


def act(client, run_id, action: str | dict[str, Any]):
    payload = action if isinstance(action, dict) else {"action": action}
    return client.post(
        f"/v1/workflow/investigations/{run_id}/actions",
        json=payload,
        headers=HEADERS,
    )


def await_status(client, run_id, status):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        response = client.get(f"/v1/workflow/runs/{run_id}", headers=HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] == status:
            return body
        time.sleep(0.02)
    pytest.fail(f"{status=} not reached: {body}")


def test_requires_an_owner_grant(client):
    run_id = create(client)
    response = act(client, run_id, "interpret")
    assert response.status_code == 200
    assert response.json()["status"] == "blocked"
    assert response.json()["execution_started"] is False
    endpoint = f"/v1/workflow/investigations/{run_id}/actions"
    assert client.post(endpoint, json={"action": "interpret"}).status_code == 403


def test_assignment_warnings_require_explicit_acknowledgement_before_research(client, monkeypatch):
    operations = SyntheticOperations(interpretation_warnings=[ADVISORY_COVERAGE_WARNING])
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")

    unacknowledged = act(client, run_id, "research")

    assert unacknowledged.status_code == 409
    assert "acknowledge assignment warnings" in unacknowledged.text
    saved = client.get(f"/v1/workflow/runs/{run_id}", headers=HEADERS).json()
    assert saved["status"] == "assignment_generated"
    assert saved.get("assignment_warning_acknowledgement") is None
    assert operations.research_calls == 0

    acknowledged = act(
        client,
        run_id,
        {
            "action": "research",
            "assignment_index": 0,
            "acknowledge_assignment_warnings": True,
        },
    )

    assert acknowledged.status_code == 200, acknowledged.text
    assert operations.started.wait(2)
    saved = client.get(f"/v1/workflow/runs/{run_id}", headers=HEADERS).json()
    assert saved["assignment_warning_acknowledgement"]["assignment_index"] == 0
    assert len(saved["assignment_warning_acknowledgement"]["warning_sha256"]) == 64
    assert saved["assignment_warning_acknowledgement"]["acknowledged_at"]
    operations.release.set()
    await_status(client, run_id, "completed")


def test_required_coverage_blockers_cannot_be_acknowledged_away(client, monkeypatch):
    operations = SyntheticOperations(
        interpretation_warnings=[LEGACY_PARTIAL_COVERAGE_WARNING],
        interpretation_coverage_blockers=["Magnetron sputtering module method was not assigned."],
    )
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")

    response = act(
        client,
        run_id,
        {
            "action": "research",
            "assignment_index": 0,
            "acknowledge_assignment_warnings": True,
        },
    )

    assert response.status_code == 409
    assert "required product coverage gaps" in response.text
    assert operations.research_calls == 0


def test_legacy_partial_coverage_warning_remains_a_hard_block(client, monkeypatch):
    operations = SyntheticOperations(interpretation_warnings=[LEGACY_PARTIAL_COVERAGE_WARNING])
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")

    response = act(
        client,
        run_id,
        {
            "action": "research",
            "assignment_index": 0,
            "acknowledge_assignment_warnings": True,
        },
    )

    assert response.status_code == 409
    assert "required product coverage gaps" in response.text
    assert operations.research_calls == 0


def test_cancel_and_resume_persistence_without_repeating_research(client, monkeypatch):
    operations = SyntheticOperations(fail_persistence_once=True)
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    state = await_status(client, run_id, "assignment_generated")
    assert state["interpretation"]["assignment_texts"] == ["Synthetic test assignment"]
    assert act(client, run_id, "research").status_code == 200
    assert operations.started.wait(2)
    assert act(client, run_id, "research").status_code == 409
    assert act(client, run_id, "cancel").json()["cancel_requested"] is True
    operations.release.set()
    stopped = await_status(client, run_id, "cancelled")
    assert stopped["pending_step"] == "research"
    assert act(client, run_id, "resume").status_code == 200
    await_status(client, run_id, "failed")
    assert act(client, run_id, "resume").status_code == 200
    stopped = await_status(client, run_id, "cancelled")
    assert stopped["persistence"]["run_id"] == run_id
    assert operations.interpret_calls == operations.research_calls == 1
    assert operations.persist_calls == 2
    phases = [entry["stage"] for entry in stopped["progress"]]
    assert "candidate_investigation" in phases
    assert "independent_validation" in phases
    runs = client.get("/v1/workflow/runs", headers=HEADERS).json()["runs"]
    assert any(row["run_id"] == run_id and row["status"] == "cancelled" for row in runs)


def test_idle_assignment_can_cancel_before_research_dispatch(client, monkeypatch):
    operations = SyntheticOperations()
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    state = await_status(client, run_id, "assignment_generated")
    assert not state.get("research_started")

    response = act(client, run_id, "cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert response.json()["cancel_requested"] is True
    assert response.json()["pending_step"] is None
    assert operations.unstarted_cancel_calls == 1
    assert operations.research_calls == 0


def test_failed_interpretation_can_cancel_after_verified_pre_dispatch_failure(
    client, monkeypatch, tmp_path
):
    operations = SyntheticOperations()
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    state_path = tmp_path / "workflow" / "investigations" / run_id / "state.json"
    failed_state = json.loads(state_path.read_text())
    failed_state.update(
        status="failed",
        pending_step="interpret",
        interpretation_started=True,
        execution_started=True,
        failure_type="ProductInterpretationError",
    )
    state_path.write_text(json.dumps(failed_state))
    state_path.chmod(0o600)

    response = act(client, run_id, "cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert response.json()["pending_step"] is None
    assert operations.unstarted_cancel_calls == 1
    assert operations.research_calls == 0


def test_blocked_empty_interpretation_can_cancel_before_research_dispatch(
    client, monkeypatch, tmp_path
):
    operations = SyntheticOperations()
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    run_directory = tmp_path / "workflow" / "investigations" / run_id
    state_path = run_directory / "state.json"
    blocked_state = json.loads(state_path.read_text())
    blocked_state.update(
        status="blocked",
        pending_step="interpret",
        interpretation_started=True,
        execution_started=True,
    )
    state_path.write_text(json.dumps(blocked_state))
    state_path.chmod(0o600)
    interpretation_path = run_directory / "interpretation.json"
    interpretation_path.write_text(json.dumps({"assignments": []}))
    interpretation_path.chmod(0o600)

    response = act(client, run_id, "cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert response.json()["pending_step"] is None
    assert operations.unstarted_cancel_calls == 1
    assert operations.research_calls == 0


def test_idle_legacy_assignment_without_research_marker_can_cancel_when_verified(
    client, monkeypatch, tmp_path
):
    operations = SyntheticOperations()
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")

    state_path = tmp_path / "workflow" / "investigations" / run_id / "state.json"
    legacy_state = json.loads(state_path.read_text())
    legacy_state.pop("research_started")
    state_path.write_text(json.dumps(legacy_state))

    response = act(client, run_id, "cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert operations.unstarted_cancel_calls == 1
    assert operations.research_calls == 0


def test_idle_assignment_cancel_fails_closed_when_settlement_cannot_be_proven(client, monkeypatch):
    operations = SyntheticOperations(allow_unstarted_cancel=False)
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")

    response = act(client, run_id, "cancel")

    assert response.status_code == 409
    assert "could not be verified" in response.json()["detail"]
    latest = client.get(f"/v1/workflow/runs/{run_id}", headers=HEADERS).json()
    assert latest["status"] == "assignment_generated"
    assert operations.unstarted_cancel_calls == 1


def test_cancel_is_rejected_after_atomic_persistence_boundary(client, monkeypatch):
    operations = SyntheticOperations(block_persistence=True)
    operations.persist_release.clear()
    monkeypatch.setattr(app.state, "investigation_operations", operations, raising=False)
    run_id = create(client)
    assert act(client, run_id, "interpret").status_code == 200
    await_status(client, run_id, "assignment_generated")
    assert act(client, run_id, "research").status_code == 200
    operations.release.set()
    assert operations.persist_started.wait(2)

    response = act(client, run_id, "cancel")
    assert response.status_code == 409
    assert "not cancellable" in response.json()["detail"]

    operations.persist_release.set()
    state = await_status(client, run_id, "completed")
    assert state["cancel_requested"] is False
    assert operations.persist_calls == 1


def test_authorization_file_is_bound_expiring_and_private(client, monkeypatch, tmp_path):
    from app.workflow_execution import InvestigationRequest, MissingAuthorization

    caller = LiveWorkflowOperations(lambda _: None)
    monkeypatch.setattr(caller, "_graph_ready", lambda: True)
    request = InvestigationRequest(document_ids=("a" * 64,))
    path = tmp_path / "approved.json"
    monkeypatch.setenv(AUTHORIZATION_ENV, str(path))
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1/unused")
    grant = {
        "run_id": request.run_id,
        "authorization_id": "owner-approval-01",
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "provider": "parallel",
        "hermes_root": str(tmp_path),
        "public_documents_only": True,
        "public_source_access": True,
    }
    path.write_text(json.dumps(grant))
    path.chmod(0o644)
    with pytest.raises(MissingAuthorization):
        caller.authorize(request, tmp_path)
    path.chmod(0o600)
    assert caller.authorize(request, tmp_path)[0].run_id == request.run_id
    with pytest.raises(MissingAuthorization):
        caller.authorize(InvestigationRequest(document_ids=("b" * 64,)), tmp_path)
    alternate = tmp_path / "alternate.json"
    alternate.write_text(json.dumps(grant))
    alternate.chmod(0o600)
    monkeypatch.setenv(AUTHORIZATION_ENV, str(alternate))
    with pytest.raises(MissingAuthorization, match="different grant"):
        caller.authorize(request, tmp_path)
    monkeypatch.setenv(AUTHORIZATION_ENV, str(path))
    path.write_text(json.dumps({**grant, "authorization_id": "replacement-approval"}))
    with pytest.raises(MissingAuthorization, match="different grant"):
        caller.authorize(request, tmp_path)
    path.write_text(json.dumps({**grant, "expires_at": "2020-02-01T00:00:00Z"}))
    with pytest.raises(MissingAuthorization):
        caller.authorize(request, tmp_path)
    path.write_text(json.dumps(grant))
    monkeypatch.setenv(CAMPAIGN_ID_ENV, "scripted-campaign-01")
    campaign_path = tmp_path / "missing-campaign.json"
    monkeypatch.setenv(CAMPAIGN_LEDGER_ENV, str(campaign_path))
    monkeypatch.delenv("SCIENTRA_INVESTIGATION_CAMPAIGN_LIMITS", raising=False)
    with pytest.raises(MissingAuthorization, match="different grant"):
        caller.authorize(request, tmp_path)
    from app.workflow_campaign import CampaignBudgetLedger

    campaign = CampaignBudgetLedger(
        campaign_path, authorization_id="scripted-campaign-01"
    ).snapshot()
    assert campaign.consumed == {
        "luna": 0,
        "parallel": 0,
        "public_extract": 0,
        "direct_http": 0,
    }
    assert campaign.outstanding == campaign.consumed


def test_actual_local_pipeline_with_scripted_transports_and_disposable_database(
    client, monkeypatch, tmp_path
):
    """Run the real workflow, including its agent runtime, with scripted transports."""
    import os

    import psycopg
    from test_adaptive_research import (
        ARTICLE,
        IDENTITY,
        METHOD,
        PROFILE,
        PROFILE_TEXT,
        FakeDirect,
        FakeProvider,
    )

    from app.appserver_chat import CodexAppServerChatModel, InferenceRecord
    from app.discovery.fetch import FetchResult
    from app.knowledge_graph.adaptive_persistence import load_adaptive_run
    from app.research_harness import runtime
    from app.research_harness.orchestration import ROUND_TOOL
    from app.workflow_campaign import CampaignBudgetLedger

    database_url = os.environ.get("SCIENTRA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("requires disposable PostgreSQL with migrations")
    monkeypatch.setenv("DATABASE_URL", database_url)
    manufacturer_line = "Fixture Instruments Atlas Series is a PVD coating system."
    brochure_method = "Radio frequency magnetron sputtering deposits thin films."
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), manufacturer_line)
        page.insert_text((50, 85), brochure_method)
        content = doc.tobytes()
    uploaded = client.post(
        "/v1/workflow/documents",
        headers={**HEADERS, "Content-Type": "application/pdf"},
        content=content,
    )
    assert uploaded.status_code == 200, uploaded.text
    request = client.post(
        "/v1/workflow/investigations",
        headers=HEADERS,
        json={"document_ids": [uploaded.json()["document_id"]]},
    )
    run_id = request.json()["run_id"]
    campaign = CampaignBudgetLedger(
        tmp_path / "campaign.json", authorization_id="scripted-campaign-01"
    )
    campaign.reserve_run(
        "investigation-test-setup",
        upper_bounds={"luna": 0, "parallel": 0, "public_extract": 0, "direct_http": 0},
    )
    monkeypatch.setenv(CAMPAIGN_LEDGER_ENV, str(campaign.path))
    monkeypatch.setenv(CAMPAIGN_ID_ENV, campaign.authorization_id)
    grant = tmp_path / "owner-authorization.json"
    grant.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "authorization_id": "scripted-integration-01",
                "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                "provider": "parallel",
                "hermes_root": str(tmp_path),
                "public_documents_only": True,
                "public_source_access": True,
            }
        )
    )
    grant.chmod(0o600)
    monkeypatch.setenv(AUTHORIZATION_ENV, str(grant))

    class ScriptedProvider(FakeProvider):
        def __init__(self, _root, provider, *, authorized):
            super().__init__()
            assert provider == "parallel" and authorized

        def close(self):
            pass

    class ScriptedDirect(FakeDirect):
        def __init__(self, *, budget, **_kwargs):
            super().__init__()
            self.budget = budget

        def fetch(self, url):
            self.budget.reserve()
            result = super().fetch(url)
            if url == ARTICLE:
                source_text = (
                    f"Synthetic sputtered thin films study. {IDENTITY} "
                    f"DOI: 10.5555/synthetic-study. {METHOD}"
                )
                body = ("<html><body><p>" + source_text + "</p></body></html>").encode()
                return FetchResult(
                    url,
                    url,
                    200,
                    {"Content-Type": "text/html"},
                    body,
                    True,
                    "accepted_candidate",
                )
            return result

    candidate = {
        "name": "Researcher Example",
        "candidate_ref": "fixture-lead",
        "institution": "Example Institute",
        "capability_index": 0,
        "relevance": "direct_relevance",
        "rationale": "Synthetic study and brochure describe the same method.",
        "unresolved": ["current affiliation"],
    }
    original_claims = (
        (
            "research_identity",
            "Researcher Example is listed as an author of the original study.",
            f"Synthetic sputtered thin films study. {IDENTITY} DOI: 10.5555/synthetic-study.",
        ),
        ("publication_affiliation", "Publication affiliation", IDENTITY),
        ("performed_method", "Magnetron sputtering in study", METHOD),
    )

    def claim(kind, statement, quote, source_id):
        return {
            "kind": kind,
            "statement": statement,
            "citation": {"source_id": source_id, "quote": quote},
        }

    def source_id(state, url):
        return next(
            row["source_id"]
            for row in state["latest_receipts"]
            if row.get("url") == url and row.get("route") == "direct_public_source"
        )

    calls = []

    def scripted_app_server(model, **request):
        assert model.model_id == "gpt-6-luna"
        payload = json.loads(request["prompt_text"].rsplit("\nUSER\n", 1)[-1])
        tools = request["output_schema"]["properties"]["name"]["enum"]
        output = {"kind": "final", "name": "", "arguments_json": "{}", "content": ""}
        if len(calls) == 0:
            assert tools == [""]
            source_ref = payload["source_windows"][0]["source_ref"]
            identity = {"source_ref": source_ref, "quote": manufacturer_line}
            product = {
                "manufacturer": "Fixture Instruments",
                "manufacturer_source": identity,
                "product_family": "Atlas Series",
                "family_sources": [identity],
                "instrument_category": "PVD coating system",
                "category_source": identity,
                "claims": [
                    {
                        "term": "Radio frequency magnetron sputtering",
                        "kind": "method",
                        "status": "documented",
                        "citation": {"source_ref": source_ref, "quote": brochure_method},
                    }
                ],
                "research_directions": [
                    {
                        "direction": "thin-film phase evolution",
                        "rationale": (
                            "Magnetron sputtering supports research on deposited-film phases."
                        ),
                        "basis_quotes": [{"source_ref": source_ref, "quote": brochure_method}],
                    }
                ],
            }
            output["content"] = json.dumps({"products": [product]})
        elif ROUND_TOOL in tools:
            assert tools == [ROUND_TOOL]
            plan = {"leads": [], "actions": [], "investigation_summary": "Synthetic stage."}
            step = len(calls)
            if step == 1:
                plan.update(actions=[{"operation": "fetch", "url": ARTICLE}], done=False)
            elif step == 2:
                article_id = source_id(payload, ARTICLE)
                original = [claim(*item, article_id) for item in original_claims]
                original[0]["publication"] = {
                    "title": "Synthetic sputtered thin films study",
                    "doi": "10.5555/synthetic-study",
                }
                original[0]["identity_basis"] = "publication_byline"
                original[2]["publication"] = {
                    "title": "Synthetic sputtered thin films study",
                    "doi": "10.5555/synthetic-study",
                    "method": "radio frequency magnetron sputtering",
                }
                plan.update(leads=[{**candidate, "claims": original}], done=True)
            elif step == 3:
                lead_id = payload["candidates"][0]["lead_id"]
                plan.update(
                    actions=[{"operation": "fetch", "url": PROFILE, "lead_id": lead_id}],
                    done=False,
                )
            else:
                assert step == 4
                profile_id = source_id(payload, PROFILE)
                anchor = payload["candidates"][0]["identity_anchors"][0]
                corroboration = claim(
                    "research_identity",
                    "Name corroborated by faculty profile",
                    PROFILE_TEXT,
                    profile_id,
                )
                plan.update(leads=[{**candidate, "claims": [anchor, corroboration]}], done=True)
            output.update(
                kind="tool_call",
                name=ROUND_TOOL,
                arguments_json=json.dumps({"round_plan": plan}),
            )
        else:
            assert tools == [""] and len(calls) == 5
            packet = payload[0]
            assert len(packet["lead"]["claims"]) == 4
            assert len(packet["independent_original_sources"]) == 1
            verdict = {
                "lead_id": packet["lead_id"],
                "claim_verdicts": ["supported"] * 4,
                "identity_supported": True,
                "institution_supported": True,
                "capability_supported": True,
                "scientific_relevance_supported": True,
                "researcher_identity": "supported",
                "scientific_relevance": "supported",
                "current_affiliation": "unresolved",
                "research_currency": "unresolved",
                "commercial_demand": "unresolved",
                "rationale": "Synthetic independent review.",
            }
            output["content"] = json.dumps({"verdicts": [verdict]})
        calls.append(output["kind"])
        return json.dumps(output), InferenceRecord(
            model="gpt-6-luna",
            provider="openai",
            effort="medium",
            thread_id="synthetic-investigation",
            turn_id=f"synthetic-turn-{len(calls)}",
            input_tokens=10,
            output_tokens=5,
            total_tokens=15,
            content_tokens=5,
        )

    monkeypatch.setattr(runtime, "HermesProvider", ScriptedProvider)
    monkeypatch.setattr(runtime, "DirectFetcher", ScriptedDirect)
    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", scripted_app_server)
    assert act(client, run_id, "interpret").status_code == 200
    stage = await_status(client, run_id, "assignment_generated")
    assert brochure_method in stage["interpretation"]["assignment_texts"][0]
    assignment = stage["interpretation"]["assignments"][0]
    assert assignment["research_direction_hypotheses"][0]["direction"] == (
        "thin-film phase evolution"
    )
    assert (
        "Hypothesis: thin-film phase evolution." in stage["interpretation"]["assignment_texts"][0]
    )
    assert "hypotheses, not manufacturer claims" in stage["interpretation"]["assignment_texts"][0]
    assert act(client, run_id, "research").status_code == 200
    stage = await_status(client, run_id, "partially_completed")
    assert (
        stage["research_result"]["candidates"][0]["disposition"] == "supported_scientific_candidate"
    )
    assert stage["research_result"]["candidates"][0]["evidence_attribution"] == {
        "publication_authorship": "unknown",
        "study_method": "study_level_only",
        "individual_instrument_operation": "unknown",
    }
    assert stage["research_result"]["candidates"][0]["commercial_demand"] == "unresolved"
    assert stage["research_result"]["candidates"][0]["commercial_qualification"] == "unknown"
    assert stage["persistence"]["candidate_count"] == 1
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        graph_record = load_adaptive_run(connection, run_id)
    assert graph_record["result"]["mode"] == "synthetic_offline"
    assert graph_record["result"]["supported"][0]["lead_id"]
    assert graph_record["result"]["supported"][0]["evidence_attribution"] == {
        "publication_authorship": "unknown",
        "study_method": "study_level_only",
        "individual_instrument_operation": "unknown",
    }
    assert graph_record["result"]["research_planner"] == "deep_agents"
    assert stage["research_result"]["model_usage"]["attempted_turns"] == 5
    assert stage["research_result"]["model_usage"]["run_wide_budget"]["total_attempts_used"] == 6
    assert calls == ["final", "tool_call", "tool_call", "tool_call", "tool_call", "final"]
    journal_path = tmp_path / "workflow" / "investigations" / run_id / "journal" / "events.jsonl"
    journal_events = [json.loads(line) for line in journal_path.read_text().splitlines()]
    search_attempts = [event for event in journal_events if event["kind"] == "web_search_attempt"]
    followup_searches = [
        event for event in journal_events if event["kind"] == "candidate_followup_search"
    ]
    initial_queries = graph_record["result"]["brief"]["initial_queries"]
    assert len(initial_queries) >= 4
    assert [event["data"]["query"] for event in search_attempts[:4]] == initial_queries[:4]
    assert len(followup_searches) == 1
    followup = followup_searches[0]["data"]
    assert followup["mandatory"] is True
    assert followup["lead_id"] == stage["research_result"]["candidates"][0]["lead_id"]
    assert search_attempts[-1]["data"]["query"] == followup["query"]
    assert len(search_attempts) == 5 <= 8
    assert stage["research_result"]["web_usage"]["search_attempts"] == 5
    assert campaign.snapshot().consumed == {
        "luna": 6,
        "parallel": 5,
        "public_extract": 0,
        "direct_http": 2,
    }
    assert not any(campaign.snapshot().outstanding.values())

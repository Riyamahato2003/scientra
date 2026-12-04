"""Integration & reliability tests for Scientra V2 live bootstrap, concurrency, and gates."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.discovery.fetch import FetchResponse
from app.scientra_v2 import (
    BudgetExceeded,
    ClaimRecord,
    CoordinatorAction,
    CoordinatorDecision,
    EvidenceItem,
    OpportunityDossierV2,
    OpportunityRecord,
    ResearchStateV2,
    SpecialistResult,
    SpecialistTask,
    V2ExecutionBudget,
    VerificationResultV2,
    run_scientra_v2,
)
from app.scientra_v2.context import build_coordinator_context
from app.scientra_v2.tools import load_product_profile
from run_scientra_v2 import bootstrap_live_v2_components


class _FakeProvider:
    name = "synthetic_provider"
    mode = "live"

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        return {
            "results": [
                {
                    "url": "https://example.org/synthetic-lab",
                    "title": "Synthetic Lab Page",
                    "excerpts": [f"Result for {query}"],
                    "published_at": "2026-09-01",
                }
            ]
        }

    def extract(self, url: str) -> list[dict[str, Any]]:
        return [{"url": url, "excerpts": ["Synthetic provider extract text."]}]


class _FakeOpenAlex:
    def __init__(self, delay_for_name: str = "") -> None:
        self.delay_for_name = delay_for_name

    def search_authors(self, name: str, per_page: int = 10) -> list[dict[str, Any]]:
        if self.delay_for_name and self.delay_for_name in name:
            time.sleep(0.15)
        inst = "Alpha Institute" if "Alice" in name else "Beta University"
        aid = "https://openalex.org/A1" if "Alice" in name else "https://openalex.org/A2"
        return [
            {
                "author_id": aid,
                "display_name": name,
                "affiliations": [{"display_name": inst, "country_code": "IN"}],
                "works_count": 12,
            }
        ]

    def search_works(self, req: dict[str, Any]) -> Any:
        aid = str(req.get("author_id") or "")
        if "A1" in aid:
            time.sleep(0.15)

        class _Hit:
            def __init__(self, wid: str, title: str, aid_short: str, inst: str) -> None:
                self.url = f"https://openalex.org/{wid}"
                self.title = title
                self.published_at = "2026-08-01"
                self.excerpts = [f"Abstract for {title}"]
                self.provider_metadata = {
                    "work_id": wid,
                    "doi": f"10.1000/{wid}",
                    "publication_year": 2026,
                    "authorships": [
                        {
                            "author_id": f"https://openalex.org/{aid_short}",
                            "author_name": title.split()[0] + " Researcher",
                            "institutions": [inst],
                        }
                    ],
                }

        class _Resp:
            def __init__(self, hits: list[Any]) -> None:
                self.hits = hits

        if "A1" in aid:
            return _Resp([_Hit("W_ALICE", "Alice Synthetic Paper", "A1", "Alpha Institute")])
        return _Resp([_Hit("W_BOB", "Bob Synthetic Paper", "A2", "Beta University")])


def test_live_bootstrap_path_with_mocked_network_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_provider_request(
        self,
        provider: str,
        operation: str,
        url: str,
        method: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "results": [
                {
                    "url": "https://example.org/synthetic-lab",
                    "title": "Synthetic Lab Page",
                    "content": "Thin film deposition facility.",
                    "published_at": "2026-09-01",
                }
            ]
        }

    monkeypatch.setattr(
        "app.research_harness.web.KeenableTinyFishProvider._request",
        fake_provider_request,
    )
    monkeypatch.setattr(
        "app.research_harness.web.resolve_public_destination",
        lambda url: (url, "93.184.216.34"),
    )
    monkeypatch.setattr(
        "app.discovery.fetch.resolve_public_destination",
        lambda url: (url, "93.184.216.34"),
    )

    def fake_fetch_transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str):
        body = (
            b"<html><title>Synthetic Lab</title><body>Experimental facility details.</body></html>"
        )
        return FetchResponse(
            status_code=200,
            headers={"content-type": "text/html"},
            body=body,
        )

    components = bootstrap_live_v2_components(
        out_dir=tmp_path / "live_boot",
        max_calls=10,
        max_tokens=50_000,
        max_tool_calls=20,
        fetch_transport=fake_fetch_transport,
        openalex_client=_FakeOpenAlex(),
        model="synthetic-model",
        endpoint="https://example.invalid/v1",
        api_key="synthetic-key",
    )
    assert components["coordinator"] is not None
    assert components["specialist"] is not None
    assert components["verifier"] is not None

    tools = components["tools"]
    search_res = tools.execute(
        CoordinatorAction(
            operation="search_web",
            opportunity_id="opp_boot",
            query="thin film deposition research laboratory",
        )
    )
    assert search_res.status in ("ok", "partial")
    assert len(search_res.evidence) >= 1

    fetch_res = tools.execute(
        CoordinatorAction(
            operation="fetch_source",
            opportunity_id="opp_boot",
            url="https://example.org/synthetic-lab",
        )
    )
    assert fetch_res.status == "ok", fetch_res.result_summary
    assert fetch_res.evidence[0].source_id

    read_res = tools.execute(
        CoordinatorAction(
            operation="read_source",
            opportunity_id="opp_boot",
            source_id=fetch_res.evidence[0].source_id,
        )
    )
    assert read_res.status == "ok"


def test_concurrent_specialists_do_not_contaminate_opportunity_ids(tmp_path: Path) -> None:
    components = bootstrap_live_v2_components(
        out_dir=tmp_path / "race_test",
        max_calls=10,
        max_tokens=50_000,
        max_tool_calls=20,
        provider=_FakeProvider(),
        openalex_client=_FakeOpenAlex(delay_for_name="Alice"),
        model="synthetic-model",
        endpoint="https://example.invalid/v1",
        api_key="synthetic-key",
    )
    tools = components["tools"]
    gateway = components["gateway"]

    receipts: dict[str, Any] = {}
    errors: list[Exception] = []

    def worker(opp_id: str, researcher: str, inst: str) -> None:
        try:
            receipts[opp_id] = tools.execute(
                CoordinatorAction(
                    operation="search_author_publications",
                    opportunity_id=opp_id,
                    researcher=researcher,
                    institution=inst,
                )
            )
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("opp_race_A", "Alice Researcher", "Alpha Institute"))
    t2 = threading.Thread(target=worker, args=("opp_race_B", "Bob Researcher", "Beta University"))
    t1.start()
    time.sleep(0.02)
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert not errors
    assert receipts["opp_race_A"].evidence[0].evidence_id == "W_ALICE"
    assert receipts["opp_race_B"].evidence[0].evidence_id == "W_BOB"
    # Verify ObservationStore recorded each publication under its own opportunity_id
    by_opp = gateway.observations.by_opportunity
    assert "W_ALICE" in str(by_opp.get("opp_race_A", {}))
    assert "W_BOB" not in str(by_opp.get("opp_race_A", {}))
    assert "W_BOB" in str(by_opp.get("opp_race_B", {}))
    assert "W_ALICE" not in str(by_opp.get("opp_race_B", {}))


def test_batch_deadline_detaches_hung_specialist_without_blocking() -> None:
    class _HungSpecialist:
        def run_task(self, task: SpecialistTask, state: ResearchStateV2, tools: Any, **kwargs: Any):
            if task.opportunity_id == "opp_hung":
                time.sleep(4.0)
                return SpecialistResult(
                    task_id=task.task_id,
                    capability=task.capability,
                    opportunity_id=task.opportunity_id,
                    status="completed",
                )
            return SpecialistResult(
                task_id=task.task_id,
                capability=task.capability,
                opportunity_id=task.opportunity_id,
                status="completed",
                evidence_added=[
                    EvidenceItem(evidence_id="ev_ok", status="verified", excerpt="Fast result")
                ],
            )

    class _Coord:
        def __init__(self) -> None:
            self.turn = 0

        def decide(self, state: ResearchStateV2, **kwargs: Any) -> CoordinatorDecision:
            self.turn += 1
            if self.turn == 1:
                return CoordinatorDecision(
                    action=CoordinatorAction(
                        operation="delegate_batch",
                        specialist_batch=[
                            SpecialistTask(
                                task_id="t_hung",
                                capability="procurement_infrastructure",
                                opportunity_id="opp_hung",
                                objective="Slow check",
                            ),
                            SpecialistTask(
                                task_id="t_ok",
                                capability="funding_intelligence",
                                opportunity_id="opp_ok",
                                objective="Fast check",
                            ),
                        ],
                    )
                )
            return CoordinatorDecision(
                action=CoordinatorAction(operation="stop"),
                dossiers=[
                    OpportunityDossierV2(opportunity_id="opp_ok", supporting_evidence_ids=["ev_ok"])
                ],
            )

    class _NoopTools:
        def execute(self, action: CoordinatorAction, **kwargs: Any):
            raise AssertionError("not called")

    state = ResearchStateV2(
        run_id="r_hang",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Test deadline",
        manufacturer="Synthetic",
        product_family="System",
        opportunities=[
            OpportunityRecord(opportunity_id="opp_hung", institution="Hung Inst"),
            OpportunityRecord(opportunity_id="opp_ok", institution="Fast Inst"),
        ],
    )
    t0 = time.monotonic()
    out = run_scientra_v2(
        state,
        coordinator=_Coord(),
        tools=_NoopTools(),
        specialist=_HungSpecialist(),
        specialist_timeout_s=0.15,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5
    statuses = {r.opportunity_id: r.status for r in out.specialist_results}
    assert statuses == {"opp_hung": "timed_out", "opp_ok": "completed"}
    assert "ev_ok" in out.evidence_ledger


def test_budget_blocks_after_over_budget_usage_and_brochure_llm_uses_budget(tmp_path: Path) -> None:
    budget = V2ExecutionBudget(tmp_path / "b.json", max_calls=5, max_tokens=2000, max_tool_calls=5)
    rid = budget.reserve(100, 100, role="test")
    with pytest.raises(BudgetExceeded):
        budget.record_aggregate_usage(
            [rid], prompt_tokens=1500, completion_tokens=800, total_tokens=2300
        )
    with pytest.raises(BudgetExceeded):
        budget.reserve(10, 10, role="blocked_after_violation")

    budget2 = V2ExecutionBudget(
        tmp_path / "b2.json", max_calls=3, max_tokens=50_000, max_tool_calls=5
    )

    class _FakeTransport:
        def invoke(
            self,
            prompt: str,
            *,
            role: str,
            deadline: float | None = None,
            cancelled: Any | None = None,
        ) -> str:
            r = budget2.reserve(len(prompt.encode()), 500, role=role)
            budget2.record_aggregate_usage(
                [r], prompt_tokens=50, completion_tokens=50, total_tokens=100
            )
            return (
                '{"manufacturer": "Acme", "product_family": "X1", '
                '"models": ["X1"], "summary": "Test"}'
            )

    brochure = tmp_path / "Acme-X1.html"
    brochure.write_text("<html><body><h1>Acme X1</h1><p>Specs</p></body></html>", encoding="utf-8")
    prof = load_product_profile(
        brochure, product_key="acme", use_llm=True, transport=_FakeTransport()
    )
    assert prof.manufacturer == "Acme"
    assert budget2.snapshot()["calls_reserved"] == 1


def test_verifier_contradiction_downgrades_buying_claims_and_revisits() -> None:
    ev_own = EvidenceItem(evidence_id="ev_own", status="verified", excerpt="Tender notice.")
    ev_other = EvidenceItem(
        evidence_id="ev_other", status="verified", excerpt="Other opp evidence."
    )
    opp = OpportunityRecord(
        opportunity_id="opp_v",
        institution="Inst V",
        evidence_ids=["ev_own"],
        claim_ids=["cl_proc"],
    )
    state = ResearchStateV2(
        run_id="r_ver",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Verify",
        manufacturer="Synthetic",
        product_family="System",
        evidence_ledger={"ev_own": ev_own, "ev_other": ev_other},
        claims={
            "cl_proc": ClaimRecord(
                claim_id="cl_proc",
                opportunity_id="opp_v",
                claim_kind="observed_fact",
                domain="procurement",
                statement="Claimed open tender.",
                supporting_evidence_ids=["ev_own"],
                status="supported",
            )
        },
        opportunities=[opp],
    )

    class _Coord:
        def __init__(self) -> None:
            self.stops = 0

        def decide(self, st: ResearchStateV2, **kwargs: Any) -> CoordinatorDecision:
            self.stops += 1
            return CoordinatorDecision(
                action=CoordinatorAction(operation="stop"),
                dossiers=[
                    OpportunityDossierV2(
                        opportunity_id="opp_v",
                        disposition="direct_purchasing_opportunity",
                        qualification_level="L5",
                        supporting_evidence_ids=["ev_own", "ev_other"],
                    )
                ],
            )

    class _Verifier:
        def __init__(self) -> None:
            self.calls = 0

        def verify(
            self, st: ResearchStateV2, dossier: OpportunityDossierV2
        ) -> VerificationResultV2:
            self.calls += 1
            return VerificationResultV2(
                opportunity_id="opp_v",
                status="completed",
                contradicted_claim_ids=["cl_proc"],
                material_contradictions=["Tender was already awarded."],
                requested_checks=["Confirm award status"] if self.calls == 1 else [],
            )

    class _NoopTools:
        def execute(self, action: CoordinatorAction, **kwargs: Any):
            raise AssertionError("not called")

    out = run_scientra_v2(
        state,
        coordinator=_Coord(),
        tools=_NoopTools(),
        verifier=_Verifier(),
    )
    dossier = out.dossiers[0]
    assert dossier.supporting_evidence_ids == ["ev_own"]
    assert dossier.qualification_level == "L2"
    assert dossier.disposition == "unresolved"
    assert "Tender was already awarded." in dossier.contradictory_findings
    assert len(out.verifications) == 2


def test_context_preserves_older_material_evidence_and_deferred_cases() -> None:
    ev_ledger = {
        f"ev_{i:02d}": EvidenceItem(
            evidence_id=f"ev_{i:02d}", status="verified", excerpt=f"Excerpt {i}"
        )
        for i in range(50)
    }
    opp_active = OpportunityRecord(
        opportunity_id="opp_a",
        institution="Inst A",
        claim_ids=["cl_old"],
        evidence_ids=["ev_00"],
    )
    opp_def = OpportunityRecord(
        opportunity_id="opp_d",
        institution="Inst Deferred",
        status="deferred",
        deferred_reason="Awaiting grant",
        revisit_conditions=["Sanction notice"],
    )
    state = ResearchStateV2(
        run_id="r_ctx",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Test context",
        manufacturer="Synthetic",
        product_family="System",
        evidence_ledger=ev_ledger,
        claims={
            "cl_old": ClaimRecord(
                claim_id="cl_old",
                opportunity_id="opp_a",
                claim_kind="observed_fact",
                domain="scientific",
                statement="Older material claim",
                supporting_evidence_ids=["ev_00"],
                status="supported",
            )
        },
        opportunities=[opp_active, opp_def],
    )
    ctx = build_coordinator_context(state)
    assert '"ev_00"' in ctx
    assert "Inst Deferred" in ctx
    assert "omitted_evidence_ids_available_via_read_source" in ctx


def test_budget_exhaustion_produces_useful_partial_dossiers(tmp_path: Path) -> None:
    budget = V2ExecutionBudget(
        tmp_path / "b_part.json", max_calls=1, max_tokens=20_000, max_tool_calls=5
    )
    state = ResearchStateV2(
        run_id="r_part",
        mode="controlled_reasoning",
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective="Test partial",
        manufacturer="Synthetic",
        product_family="System",
        evidence_ledger={
            "ev_p": EvidenceItem(evidence_id="ev_p", status="verified", excerpt="Useful evidence")
        },
        opportunities=[
            OpportunityRecord(
                opportunity_id="opp_p",
                institution="Inst Partial",
                initial_signal="Active thin-film research",
                evidence_ids=["ev_p"],
            )
        ],
    )

    class _BudgetCoord:
        def decide(self, st: ResearchStateV2, **kwargs: Any) -> CoordinatorDecision:
            budget.reserve(100, 100, role="coord")
            raise BudgetExceeded("simulated exhaustion")

    class _NoopTools:
        def execute(self, action: CoordinatorAction, **kwargs: Any):
            raise AssertionError("not called")

    out = run_scientra_v2(
        state,
        coordinator=_BudgetCoord(),
        tools=_NoopTools(),
        budget=budget,
    )
    assert out.status == "partial"
    assert out.execution_status == "budget_exhausted"
    assert out.synthesis_status == "partial"
    assert out.verification_status == "not_run"
    assert len(out.dossiers) == 1
    assert out.dossiers[0].supporting_evidence_ids == ["ev_p"]

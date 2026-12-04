"""Coordinator-led adaptive research loop, specialist delegation, and gates for Scientra V2."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Any, Protocol

from app.scientra_v2.budget import BudgetExceeded, V2ExecutionBudget
from app.scientra_v2.models import (
    AccountRecord,
    CollaborationRecord,
    CoordinatorDecision,
    EquipmentAsset,
    EvidenceItem,
    FundingRecord,
    OpportunityDossierV2,
    OpportunityRecord,
    ProcurementRecord,
    PublicationRecord,
    ResearcherRecord,
    ResearchStateV2,
    SpecialistResult,
    SpecialistTask,
    ToolReceipt,
    VerificationResultV2,
    compute_dynamic_window_start,
)
from app.scientra_v2.tools import V2ToolPort


class CoordinatorPort(Protocol):
    def decide(
        self, state: ResearchStateV2, *, budget_snapshot: dict[str, Any] | None = None
    ) -> CoordinatorDecision: ...


class SpecialistPort(Protocol):
    def run_task(
        self,
        task: SpecialistTask,
        state: ResearchStateV2,
        tools: V2ToolPort,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> SpecialistResult: ...


class VerifierPort(Protocol):
    def verify(
        self, state: ResearchStateV2, dossier: OpportunityDossierV2
    ) -> VerificationResultV2: ...


def _write_state(path: Path | None, state: ResearchStateV2) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _find_opportunity(state: ResearchStateV2, opportunity_id: str) -> OpportunityRecord | None:
    if not opportunity_id:
        return None
    return next((o for o in state.opportunities if o.opportunity_id == opportunity_id), None)


def _link_id(target: list[str], item_id: str) -> None:
    if item_id and item_id not in target:
        target.append(item_id)


def _merge_evidence(
    state: ResearchStateV2, items: list[EvidenceItem], opportunity_id: str = ""
) -> None:
    opp = _find_opportunity(state, opportunity_id)
    for item in items:
        if item.evidence_id and item.evidence_id not in state.evidence_ledger:
            state.evidence_ledger[item.evidence_id] = item
        if opp is not None:
            _link_id(opp.evidence_ids, item.evidence_id)


def _merge_specialist_result(state: ResearchStateV2, result: SpecialistResult) -> None:
    state.specialist_results.append(result)
    opp = _find_opportunity(state, result.opportunity_id)
    if opp is not None and opp.status == "unexamined":
        opp.status = "researching"

    _merge_evidence(state, result.evidence_added, result.opportunity_id)

    for acc in result.accounts:
        state.accounts[acc.account_id] = acc
        if opp is not None and not opp.account_id:
            opp.account_id = acc.account_id
    for res in result.researchers:
        state.researchers[res.researcher_id] = res
        if opp is not None:
            _link_id(opp.researcher_ids, res.researcher_id)
    for eq in result.equipment_assets:
        state.equipment_assets[eq.asset_id] = eq
        if opp is not None:
            _link_id(opp.equipment_ids, eq.asset_id)
    for fund in result.funding_records:
        state.funding_records[fund.funding_id] = fund
        if opp is not None:
            _link_id(opp.funding_ids, fund.funding_id)
    for proc in result.procurement_records:
        state.procurement_records[proc.procurement_id] = proc
        if opp is not None:
            _link_id(opp.procurement_ids, proc.procurement_id)
    for pub in result.publications:
        state.publications[pub.publication_id] = pub
        if opp is not None:
            _link_id(opp.publication_ids, pub.publication_id)
    for col in result.collaborations:
        state.collaborations[col.collaboration_id] = col
        if opp is not None:
            _link_id(opp.collaboration_ids, col.collaboration_id)
    for claim in result.claims:
        state.claims[claim.claim_id] = claim
        if opp is not None:
            _link_id(opp.claim_ids, claim.claim_id)
            if claim.status == "contradicted" or claim.contradicting_evidence_ids:
                _link_id(opp.contradictions, claim.statement)
    if opp is not None:
        for c in result.contradictions:
            _link_id(opp.contradictions, c)
        for q in result.unresolved_questions:
            _link_id(opp.unresolved_questions, q)


def _apply_upsert_entity(
    state: ResearchStateV2, opportunity_id: str, payload: dict[str, Any]
) -> ToolReceipt:
    kind = str(payload.get("entity_type") or "")
    data = payload.get("data")
    if not isinstance(data, dict):
        return ToolReceipt(
            operation="upsert_entity",
            opportunity_id=opportunity_id,
            status="failed",
            error_category="invalid_entity_payload",
        )
    opp = _find_opportunity(state, opportunity_id)
    try:
        if kind == "account":
            rec = AccountRecord.model_validate(data)
            state.accounts[rec.account_id] = rec
            if opp is not None and not opp.account_id:
                opp.account_id = rec.account_id
        elif kind == "researcher":
            rec = ResearcherRecord.model_validate(data)
            state.researchers[rec.researcher_id] = rec
            if opp is not None:
                _link_id(opp.researcher_ids, rec.researcher_id)
        elif kind == "equipment":
            rec = EquipmentAsset.model_validate(data)
            state.equipment_assets[rec.asset_id] = rec
            if opp is not None:
                _link_id(opp.equipment_ids, rec.asset_id)
        elif kind == "funding":
            rec = FundingRecord.model_validate(data)
            state.funding_records[rec.funding_id] = rec
            if opp is not None:
                _link_id(opp.funding_ids, rec.funding_id)
        elif kind == "procurement":
            rec = ProcurementRecord.model_validate(data)
            state.procurement_records[rec.procurement_id] = rec
            if opp is not None:
                _link_id(opp.procurement_ids, rec.procurement_id)
        elif kind == "publication":
            rec = PublicationRecord.model_validate(data)
            state.publications[rec.publication_id] = rec
            if opp is not None:
                _link_id(opp.publication_ids, rec.publication_id)
        elif kind == "collaboration":
            rec = CollaborationRecord.model_validate(data)
            state.collaborations[rec.collaboration_id] = rec
            if opp is not None:
                _link_id(opp.collaboration_ids, rec.collaboration_id)
        else:
            return ToolReceipt(
                operation="upsert_entity",
                opportunity_id=opportunity_id,
                status="failed",
                error_category="unknown_entity_type",
            )
    except Exception as exc:
        return ToolReceipt(
            operation="upsert_entity",
            opportunity_id=opportunity_id,
            status="failed",
            error_category=type(exc).__name__,
            result_summary=str(exc)[:300],
        )
    return ToolReceipt(
        operation="upsert_entity",
        opportunity_id=opportunity_id,
        status="ok",
        result_summary=f"Upserted {kind} entity.",
    )


def _apply_coverage_update(state: ResearchStateV2, update: dict[str, Any]) -> None:
    if not update:
        return
    for field in (
        "explored_segments",
        "unexplored_segments",
        "productive_segments",
        "discovery_pathways_used",
        "coverage_notes",
    ):
        vals = update.get(field)
        if isinstance(vals, list):
            target = getattr(state.coverage, field)
            for v in vals:
                if isinstance(v, str) and v and v not in target:
                    target.append(v)


def enforce_deterministic_gates(
    dossier: OpportunityDossierV2, state: ResearchStateV2
) -> OpportunityDossierV2:
    """Enforce provenance integrity and L1-L5 deterministic qualification rules."""
    known_evidence = set(state.evidence_ledger.keys())
    valid_ids = [eid for eid in dossier.supporting_evidence_ids if eid in known_evidence]
    missing_ids = [eid for eid in dossier.supporting_evidence_ids if eid not in known_evidence]
    if missing_ids:
        dossier.supporting_evidence_ids = valid_ids
        note = "Cited evidence IDs missing from persisted ledger: " + ", ".join(
            sorted(set(missing_ids))
        )
        if note not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(note)

    opp = _find_opportunity(state, dossier.opportunity_id)
    opp_procs = [
        state.procurement_records[pid]
        for pid in (opp.procurement_ids if opp else [])
        if pid in state.procurement_records
    ]
    opp_funds = [
        state.funding_records[fid]
        for fid in (opp.funding_ids if opp else [])
        if fid in state.funding_records
    ]
    has_open_procurement = any(
        p.lifecycle_status in {"open", "under_evaluation", "re_tendered"} for p in opp_procs
    )
    has_equipment_budget = any(
        f.equipment_budget_status == "confirmed_equipment_allocation" for f in opp_funds
    )
    has_active_funding = any(f.status in {"active", "announced"} for f in opp_funds)

    level = dossier.qualification_level
    if level == "L5" and not has_open_procurement:
        downgraded = "L4" if has_equipment_budget else ("L3" if has_active_funding else "L2")
        dossier.qualification_level = downgraded  # type: ignore[assignment]
        msg = "Deterministic gate: L5 requires an open/active procurement record; downgraded."
        if msg not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(msg)
    elif level == "L4" and not (has_equipment_budget or has_open_procurement):
        # Allow L4 only if explicit equipment demand claim is supported with evidence
        has_demand_claim = any(
            state.claims[cid].domain in {"procurement", "capability_gap"}
            and state.claims[cid].status == "supported"
            and bool(state.claims[cid].supporting_evidence_ids)
            for cid in (opp.claim_ids if opp else [])
            if cid in state.claims
        )
        if not has_demand_claim:
            dossier.qualification_level = (
                "L3" if has_active_funding else "L2"  # type: ignore[assignment]
            )
            msg = (
                "Deterministic gate: L4 requires documented equipment demand or "
                "sanctioned equipment budget; downgraded."
            )
            if msg not in dossier.material_uncertainties:
                dossier.material_uncertainties.append(msg)
    elif level == "L3" and not has_active_funding:
        dossier.qualification_level = "L2"
        msg = (
            "Deterministic gate: L3 requires verified active or announced funding; "
            "downgraded to L2."
        )
        if msg not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(msg)

    return dossier


def _run_specialist_safe(
    specialist: SpecialistPort,
    task: SpecialistTask,
    state: ResearchStateV2,
    tools: V2ToolPort,
    *,
    deadline: float | None,
    cancelled: Callable[[], bool] | None,
    specialist_timeout_s: float,
) -> SpecialistResult:
    task_deadline = time.monotonic() + specialist_timeout_s
    if deadline is not None:
        task_deadline = min(task_deadline, deadline)
    try:
        return specialist.run_task(
            task,
            state,
            tools,
            deadline=task_deadline,
            cancelled=cancelled,
        )
    except BudgetExceeded:
        raise
    except TimeoutError as exc:
        return SpecialistResult(
            task_id=task.task_id,
            capability=task.capability,
            opportunity_id=task.opportunity_id,
            status="timed_out",
            error_category=type(exc).__name__,
            unresolved_questions=[f"Specialist timed out: {task.objective}"],
        )
    except Exception as exc:
        return SpecialistResult(
            task_id=task.task_id,
            capability=task.capability,
            opportunity_id=task.opportunity_id,
            status="failed",
            error_category=type(exc).__name__,
            summary=f"Specialist failed safely: {exc}"[:300],
            unresolved_questions=[f"Specialist failed before resolving: {task.objective}"],
        )


def run_scientra_v2(
    state: ResearchStateV2,
    *,
    coordinator: CoordinatorPort,
    tools: V2ToolPort,
    specialist: SpecialistPort | None = None,
    verifier: VerifierPort | None = None,
    budget: V2ExecutionBudget | None = None,
    state_path: Path | None = None,
    cancelled: Callable[[], bool] | None = None,
    deadline: float | None = None,
    max_concurrent_specialists: int = 3,
    specialist_timeout_s: float = 45.0,
) -> ResearchStateV2:
    """Run the Scientra V2 coordinator-led adaptive commercial intelligence loop."""
    if not state.dynamic_window_start:
        state.dynamic_window_start = compute_dynamic_window_start(state.evaluation_date, months=24)

    state.status = "running"
    state.execution_status = "running"
    _write_state(state_path, state)

    try:
        while True:
            if cancelled and cancelled():
                state.status = "cancelled"
                state.execution_status = "cancelled"
                state.stopping_reason = "execution_cancelled"
                break
            if deadline is not None and time.monotonic() >= deadline:
                state.status = "partial"
                state.execution_status = "deadline_exhausted"
                state.stopping_reason = "harness_deadline_reached"
                break

            budget_snap = budget.snapshot() if budget is not None else None
            decision = coordinator.decide(state, budget_snapshot=budget_snap)
            action = decision.action
            _apply_coverage_update(state, action.coverage_update)
            state.decisions.append(
                {
                    "action": action.model_dump(mode="json"),
                    "comparative_rationale": decision.comparative_rationale,
                }
            )

            if action.operation == "stop":
                state.execution_status = "completed"
                state.stopping_reason = (
                    action.question or "coordinator_stopped_with_sufficient_evidence"
                )
                if decision.dossiers:
                    processed: list[OpportunityDossierV2] = []
                    for raw_dossier in decision.dossiers:
                        gated = enforce_deterministic_gates(raw_dossier, state)
                        if verifier is not None:
                            try:
                                vres = verifier.verify(state, gated)
                                state.verifications.append(vres)
                                gated.verification_status = vres.status
                            except BudgetExceeded:
                                gated.verification_status = "incomplete"
                                state.verification_status = "incomplete"
                            except Exception as exc:
                                gated.verification_status = "failed"
                                state.verification_status = "failed"
                                state.error_category = type(exc).__name__
                        else:
                            gated.verification_status = "not_run"
                        processed.append(gated)
                        opp = _find_opportunity(state, gated.opportunity_id)
                        if opp is not None and opp.status != "deferred":
                            opp.status = "assessed"
                    state.dossiers = processed
                    state.synthesis_status = "completed"
                    if state.verification_status not in ("incomplete", "failed"):
                        if verifier is None:
                            state.verification_status = "not_run"
                        elif all(d.verification_status == "completed" for d in processed):
                            state.verification_status = "completed"
                        else:
                            state.verification_status = "incomplete"
                else:
                    state.synthesis_status = "not_run"
                    state.verification_status = "not_run"

                for opp in state.opportunities:
                    if opp.status in ("deferred", "rejected"):
                        state.deferred_or_rejected.append(
                            {
                                "opportunity_id": opp.opportunity_id,
                                "institution": opp.institution,
                                "status": opp.status,
                                "reason": opp.deferred_reason,
                                "revisit_conditions": opp.revisit_conditions,
                            }
                        )

                state.status = (
                    "completed"
                    if state.verification_status in ("completed", "not_run")
                    and state.synthesis_status == "completed"
                    else "partial"
                )
                break

            if action.operation == "add_opportunity":
                cand = action.candidate
                if not cand:
                    raise ValueError("add_opportunity requires candidate")
                if any(o.opportunity_id == cand.opportunity_id for o in state.opportunities):
                    state.tool_receipts.append(
                        ToolReceipt(
                            operation="add_opportunity",
                            opportunity_id=cand.opportunity_id,
                            status="failed",
                            error_category="duplicate_opportunity_id",
                        )
                    )
                else:
                    cand.status = "unexamined"
                    state.opportunities.append(cand)
                    state.tool_receipts.append(
                        ToolReceipt(
                            operation="add_opportunity",
                            opportunity_id=cand.opportunity_id,
                            status="ok",
                            result_summary="Opportunity added to shared state.",
                        )
                    )
            elif action.operation == "defer_opportunity":
                opp = _find_opportunity(state, action.opportunity_id)
                if opp is not None:
                    opp.status = "deferred"
                    opp.deferred_reason = action.deferred_reason or action.rationale
                    for cond in action.revisit_conditions:
                        _link_id(opp.revisit_conditions, cond)
                state.tool_receipts.append(
                    ToolReceipt(
                        operation="defer_opportunity",
                        opportunity_id=action.opportunity_id,
                        status="ok" if opp is not None else "failed",
                        error_category="" if opp is not None else "unknown_opportunity_id",
                        result_summary=action.deferred_reason
                        or "Opportunity deferred with revisit conditions.",
                    )
                )
            elif action.operation == "upsert_entity":
                receipt = _apply_upsert_entity(state, action.opportunity_id, action.entity_payload)
                state.tool_receipts.append(receipt)
            elif action.operation == "record_claim":
                if action.claim is None:
                    raise ValueError("record_claim requires claim")
                claim = action.claim
                state.claims[claim.claim_id] = claim
                opp = _find_opportunity(state, claim.opportunity_id or action.opportunity_id)
                if opp is not None:
                    _link_id(opp.claim_ids, claim.claim_id)
                    if claim.status == "contradicted" or claim.contradicting_evidence_ids:
                        _link_id(opp.contradictions, claim.statement)
                state.tool_receipts.append(
                    ToolReceipt(
                        operation="record_claim",
                        opportunity_id=claim.opportunity_id or action.opportunity_id,
                        status="ok",
                        result_summary=f"Recorded claim {claim.claim_id} ({claim.status}).",
                    )
                )
            elif action.operation == "delegate_specialist":
                if specialist is None or action.specialist_task is None:
                    state.tool_receipts.append(
                        ToolReceipt(
                            operation="delegate_specialist",
                            opportunity_id=action.opportunity_id,
                            status="unavailable",
                            error_category="specialist_not_configured",
                        )
                    )
                else:
                    s_res = _run_specialist_safe(
                        specialist,
                        action.specialist_task,
                        state,
                        tools,
                        deadline=deadline,
                        cancelled=cancelled,
                        specialist_timeout_s=specialist_timeout_s,
                    )
                    _merge_specialist_result(state, s_res)
            elif action.operation == "delegate_batch":
                if specialist is None or not action.specialist_batch:
                    state.tool_receipts.append(
                        ToolReceipt(
                            operation="delegate_batch",
                            opportunity_id=action.opportunity_id,
                            status="unavailable",
                            error_category="specialist_batch_not_configured",
                        )
                    )
                else:
                    workers = max(1, min(max_concurrent_specialists, len(action.specialist_batch)))
                    results: list[SpecialistResult] = []
                    budget_hit: BudgetExceeded | None = None
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        future_map = {
                            pool.submit(
                                _run_specialist_safe,
                                specialist,
                                task,
                                state,
                                tools,
                                deadline=deadline,
                                cancelled=cancelled,
                                specialist_timeout_s=specialist_timeout_s,
                            ): task
                            for task in action.specialist_batch
                        }
                        for fut, task in future_map.items():
                            try:
                                results.append(fut.result(timeout=specialist_timeout_s + 5.0))
                            except BudgetExceeded as exc:
                                budget_hit = exc
                            except FuturesTimeoutError:
                                results.append(
                                    SpecialistResult(
                                        task_id=task.task_id,
                                        capability=task.capability,
                                        opportunity_id=task.opportunity_id,
                                        status="timed_out",
                                        error_category="FuturesTimeoutError",
                                        unresolved_questions=[
                                            f"Specialist timed out: {task.objective}"
                                        ],
                                    )
                                )
                            except Exception as exc:
                                results.append(
                                    SpecialistResult(
                                        task_id=task.task_id,
                                        capability=task.capability,
                                        opportunity_id=task.opportunity_id,
                                        status="failed",
                                        error_category=type(exc).__name__,
                                    )
                                )
                    for s_res in results:
                        _merge_specialist_result(state, s_res)
                    if budget_hit is not None:
                        raise budget_hit
            else:
                try:
                    receipt = tools.execute(action)
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    receipt = ToolReceipt(
                        operation=action.operation,
                        opportunity_id=action.opportunity_id,
                        status="failed",
                        error_category=type(exc).__name__,
                        result_summary="Tool execution failed; no evidence was added.",
                    )
                state.tool_receipts.append(receipt)
                _merge_evidence(state, receipt.evidence, action.opportunity_id)
                opp = _find_opportunity(state, action.opportunity_id)
                if opp is not None and opp.status == "unexamined":
                    opp.status = "researching"

            _write_state(state_path, state)
    except BudgetExceeded as exc:
        state.status = "partial"
        state.execution_status = "budget_exhausted"
        state.stopping_reason = str(exc)
    except Exception as exc:
        state.status = "failed"
        state.execution_status = "failed"
        state.error_category = type(exc).__name__
        state.stopping_reason = str(exc)[:300]
    finally:
        _write_state(state_path, state)

    return state

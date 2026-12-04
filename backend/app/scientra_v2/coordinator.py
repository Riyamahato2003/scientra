"""Coordinator-led adaptive research loop, specialist delegation, and gates for Scientra V2."""

from __future__ import annotations

import inspect
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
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
    RecommendedSalesAction,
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
        self,
        state: ResearchStateV2,
        *,
        budget_snapshot: dict[str, Any] | None = None,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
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
        self,
        state: ResearchStateV2,
        dossier: OpportunityDossierV2,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> VerificationResultV2: ...


def _invoke_port(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Pass lifecycle controls to capable adapters while keeping simple test ports valid."""
    try:
        signature = inspect.signature(method)
        if not any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values()):
            kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
    except (TypeError, ValueError):
        pass
    return method(*args, **kwargs)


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


def _has_supported_evidence(
    evidence_ids: list[str], state: ResearchStateV2, allowed_ids: set[str]
) -> bool:
    for eid in evidence_ids:
        if eid not in allowed_ids:
            continue
        item = state.evidence_ledger.get(eid)
        if item is not None and item.status in {"verified", "partial"}:
            return True
    return False


def enforce_deterministic_gates(
    dossier: OpportunityDossierV2, state: ResearchStateV2
) -> OpportunityDossierV2:
    """Enforce provenance, opportunity-scoped evidence, and L1-L5 qualification rules."""
    opp = _find_opportunity(state, dossier.opportunity_id)
    known_evidence = set(state.evidence_ledger.keys())
    opp_evidence = set(opp.evidence_ids) if opp and opp.evidence_ids else known_evidence
    allowed_evidence = known_evidence & opp_evidence

    valid_ids = [eid for eid in dossier.supporting_evidence_ids if eid in allowed_evidence]
    missing_or_foreign = [
        eid for eid in dossier.supporting_evidence_ids if eid not in allowed_evidence
    ]
    if missing_or_foreign:
        dossier.supporting_evidence_ids = valid_ids
        note = "Cited evidence IDs missing or not scoped to this opportunity: " + ", ".join(
            sorted(set(missing_or_foreign))
        )
        if note not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(note)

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
        p.lifecycle_status in {"open", "under_evaluation", "re_tendered"}
        and _has_supported_evidence(p.evidence_ids, state, allowed_evidence)
        for p in opp_procs
    )
    has_equipment_budget = any(
        f.equipment_budget_status == "confirmed_equipment_allocation"
        and _has_supported_evidence(f.evidence_ids, state, allowed_evidence)
        for f in opp_funds
    )
    has_active_funding = any(
        f.status in {"active", "announced"}
        and _has_supported_evidence(f.evidence_ids, state, allowed_evidence)
        for f in opp_funds
    )

    level = dossier.qualification_level
    if level == "L5" and not has_open_procurement:
        downgraded = "L4" if has_equipment_budget else ("L3" if has_active_funding else "L2")
        dossier.qualification_level = downgraded  # type: ignore[assignment]
        msg = (
            "Deterministic gate: L5 requires an open/active procurement record "
            "backed by supported evidence; downgraded."
        )
        if msg not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(msg)
    elif level == "L4" and not (has_equipment_budget or has_open_procurement):
        has_demand_claim = any(
            state.claims[cid].domain in {"procurement", "capability_gap"}
            and state.claims[cid].status == "supported"
            and _has_supported_evidence(
                state.claims[cid].supporting_evidence_ids, state, allowed_evidence
            )
            for cid in (opp.claim_ids if opp else [])
            if cid in state.claims
        )
        if not has_demand_claim:
            dossier.qualification_level = (
                "L3" if has_active_funding else "L2"  # type: ignore[assignment]
            )
            msg = (
                "Deterministic gate: L4 requires documented equipment demand or "
                "sanctioned equipment budget backed by evidence; downgraded."
            )
            if msg not in dossier.material_uncertainties:
                dossier.material_uncertainties.append(msg)
    elif level == "L3" and not has_active_funding:
        dossier.qualification_level = "L2"
        msg = (
            "Deterministic gate: L3 requires verified active or announced funding "
            "backed by evidence; downgraded to L2."
        )
        if msg not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(msg)

    return dossier


def _apply_verifier_enforcement(
    dossier: OpportunityDossierV2, vres: VerificationResultV2, state: ResearchStateV2
) -> OpportunityDossierV2:
    """Enforce verifier contradictions & unresolved buying claims on the dossier."""
    dossier.verification_status = vres.status
    for cid in vres.contradicted_claim_ids:
        if cid in state.claims:
            state.claims[cid].status = "contradicted"
            stmt = state.claims[cid].statement
            if stmt not in dossier.contradictory_findings:
                dossier.contradictory_findings.append(stmt)
    for mc in vres.material_contradictions:
        if mc and mc not in dossier.contradictory_findings:
            dossier.contradictory_findings.append(mc)

    buying_domains = {"procurement", "funding", "commercial", "capability_gap"}
    contradicted_or_unresolved_buying = any(
        (cid in vres.contradicted_claim_ids or cid in vres.unresolved_claim_ids)
        and cid in state.claims
        and state.claims[cid].domain in buying_domains
        for cid in (vres.contradicted_claim_ids + vres.unresolved_claim_ids)
    )
    if (
        vres.contradicted_claim_ids
        or vres.material_contradictions
        or contradicted_or_unresolved_buying
    ):
        if dossier.qualification_level in {"L4", "L5"}:
            dossier.qualification_level = "L2"
            note = (
                "Verification gate: unsupported or contradicted buying/procurement "
                "claims prevent L4/L5 qualification."
            )
            if note not in dossier.material_uncertainties:
                dossier.material_uncertainties.append(note)
        if dossier.disposition == "direct_purchasing_opportunity":
            dossier.disposition = "unresolved"
            note = (
                "Verification gate: direct purchasing disposition downgraded due to "
                "contradicted or unresolved material claims."
            )
            if note not in dossier.material_uncertainties:
                dossier.material_uncertainties.append(note)

    if vres.unresolved_claim_ids:
        note = "Verification completed with unresolved claims: " + ", ".join(
            sorted(set(vres.unresolved_claim_ids))
        )
        if note not in dossier.material_uncertainties:
            dossier.material_uncertainties.append(note)

    return enforce_deterministic_gates(dossier, state)


def _synthesize_partial_dossiers(state: ResearchStateV2) -> list[OpportunityDossierV2]:
    """Synthesize deterministic partial dossiers from accumulated state on interruption."""
    out: list[OpportunityDossierV2] = []
    for opp in state.opportunities:
        if opp.status in ("deferred", "rejected"):
            continue
        opp_claims = [state.claims[cid] for cid in opp.claim_ids if cid in state.claims]
        partial_dossier = OpportunityDossierV2(
            opportunity_id=opp.opportunity_id,
            institution_and_account=opp.institution or opp.account_id,
            current_scientific_research=opp.initial_signal or "Interrupted during research.",
            disposition="unresolved",
            qualification_level="L1" if opp.evidence_ids else "none",
            qualification_rationale="Partial synthesis from accumulated state before completion.",
            recommended_next_sales_action=RecommendedSalesAction(
                target_contact=opp.researcher_summary or "unresolved",
                engagement_format="monitor_only",
                rationale="Resume investigation before outreach.",
            ),
            supporting_evidence_ids=list(opp.evidence_ids),
            contradictory_findings=list(opp.contradictions),
            material_uncertainties=list(opp.unresolved_questions)
            + [f"Partial synthesis due to: {state.stopping_reason or state.execution_status}"],
            revisit_conditions=list(opp.revisit_conditions),
            verification_status="not_run",
        )
        if opp_claims:
            partial_dossier.documented_or_hypothesized_capability_gap = (
                "; ".join(c.statement for c in opp_claims if c.domain == "capability_gap")
                or "unknown"
            )
        out.append(enforce_deterministic_gates(partial_dossier, state))
    return out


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
    max_verification_revisit_rounds: int = 1,
) -> ResearchStateV2:
    """Run the Scientra V2 coordinator-led adaptive commercial intelligence loop."""
    if not state.dynamic_window_start:
        state.dynamic_window_start = compute_dynamic_window_start(state.evaluation_date, months=24)

    state.status = "running"
    state.execution_status = "running"
    _write_state(state_path, state)
    revisit_rounds_used = 0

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
            decision = _invoke_port(
                coordinator.decide,
                state,
                budget_snapshot=budget_snap,
                deadline=deadline,
                cancelled=cancelled,
            )
            if cancelled and cancelled():
                state.status = "cancelled"
                state.execution_status = "cancelled"
                state.stopping_reason = "execution_cancelled_during_model_decision"
                break
            if deadline is not None and time.monotonic() >= deadline:
                state.status = (
                    "partial" if state.evidence_ledger or state.opportunities else "failed"
                )
                state.execution_status = "deadline_exhausted"
                state.stopping_reason = "harness_deadline_reached_during_model_decision"
                break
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
                    requested_followups: list[tuple[str, str]] = []
                    for raw_dossier in decision.dossiers:
                        gated = enforce_deterministic_gates(raw_dossier, state)
                        if verifier is not None:
                            try:
                                vres = _invoke_port(
                                    verifier.verify,
                                    state,
                                    gated,
                                    deadline=deadline,
                                    cancelled=cancelled,
                                )
                                state.verifications.append(vres)
                                gated = _apply_verifier_enforcement(gated, vres, state)
                                for check in vres.requested_checks:
                                    if check:
                                        requested_followups.append((gated.opportunity_id, check))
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

                    # Allow verifier-requested follow-up checks to return to coordinator
                    can_revisit = (
                        bool(requested_followups)
                        and revisit_rounds_used < max_verification_revisit_rounds
                        and (deadline is None or time.monotonic() < deadline)
                        and (budget is None or budget.remaining_calls() >= 2)
                    )
                    if can_revisit:
                        revisit_rounds_used += 1
                        for opp_id, check in requested_followups:
                            opp = _find_opportunity(state, opp_id)
                            if opp is not None:
                                opp.status = "researching"
                                _link_id(opp.unresolved_questions, f"Verifier check: {check}")
                        _write_state(state_path, state)
                        continue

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
                    batch_deadline = time.monotonic() + specialist_timeout_s
                    if deadline is not None:
                        batch_deadline = min(batch_deadline, deadline)
                    pool = ThreadPoolExecutor(max_workers=workers)
                    future_map = {
                        pool.submit(
                            _run_specialist_safe,
                            specialist,
                            task,
                            state,
                            tools,
                            deadline=batch_deadline,
                            cancelled=cancelled,
                            specialist_timeout_s=specialist_timeout_s,
                        ): task
                        for task in action.specialist_batch
                    }
                    results: list[SpecialistResult] = []
                    budget_hit: BudgetExceeded | None = None
                    try:
                        remaining = max(0.0, batch_deadline - time.monotonic())
                        done, not_done = wait(future_map.keys(), timeout=remaining)
                        for fut in done:
                            task = future_map[fut]
                            try:
                                results.append(fut.result())
                            except BudgetExceeded as exc:
                                budget_hit = exc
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
                        for fut in not_done:
                            task = future_map[fut]
                            fut.cancel()
                            results.append(
                                SpecialistResult(
                                    task_id=task.task_id,
                                    capability=task.capability,
                                    opportunity_id=task.opportunity_id,
                                    status="timed_out",
                                    error_category="DeadlineExceeded",
                                    summary=(
                                        "Specialist exceeded batch deadline; background thread "
                                        "detached and any in-flight usage marked unknown."
                                    ),
                                    unresolved_questions=[
                                        f"Specialist timed out: {task.objective}"
                                    ],
                                )
                            )
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)

                    for s_res in results:
                        _merge_specialist_result(state, s_res)
                    if budget_hit is not None:
                        raise budget_hit
            else:
                try:
                    receipt = tools.execute(action, deadline=deadline, cancelled=cancelled)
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
    except KeyboardInterrupt:
        state.status = "interrupted"
        state.execution_status = "interrupted"
        state.stopping_reason = "local_execution_interrupted"
    except TimeoutError as exc:
        state.status = "partial" if state.evidence_ledger or state.opportunities else "failed"
        state.execution_status = (
            "deadline_exhausted"
            if deadline is not None and time.monotonic() >= deadline
            else "failed"
        )
        state.error_category = "TimeoutError"
        state.stopping_reason = str(exc)[:300] or "model_or_tool_timeout"
    except BudgetExceeded as exc:
        state.status = "partial"
        state.execution_status = "budget_exhausted"
        state.stopping_reason = str(exc)
    except Exception as exc:
        state.status = "partial" if state.evidence_ledger or state.opportunities else "failed"
        state.execution_status = "failed"
        state.error_category = type(exc).__name__
        state.stopping_reason = str(exc)[:300]
    finally:
        if (
            state.status in ("partial", "cancelled", "interrupted")
            and not state.dossiers
            and state.opportunities
        ):
            state.dossiers = _synthesize_partial_dossiers(state)
            state.synthesis_status = "partial"
            if state.verification_status == "not_started":
                state.verification_status = "not_run"
        _write_state(state_path, state)

    return state

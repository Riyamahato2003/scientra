"""Compact, provenance-preserving context builders for Scientra V2.

Prevents dumping the entire accumulated source corpus into every model turn
while preserving material evidence, earlier contradictions, equipment configs,
publications, deferred opportunities, and hypothesis revisions.
"""

from __future__ import annotations

import json
from typing import Any

from app.scientra_v2.models import (
    OpportunityDossierV2,
    OpportunityRecord,
    ResearchStateV2,
    SpecialistTask,
)


def _material_evidence_ids(state: ResearchStateV2) -> list[str]:
    """Collect evidence IDs referenced by claims, entities, and opportunities."""
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(ids: list[str]) -> None:
        for eid in ids:
            if eid and eid in state.evidence_ledger and eid not in seen:
                seen.add(eid)
                ordered.append(eid)

    for claim in state.claims.values():
        _add(claim.supporting_evidence_ids)
        _add(claim.contradicting_evidence_ids)
    for eq in state.equipment_assets.values():
        _add(eq.evidence_ids)
    for fund in state.funding_records.values():
        _add(fund.evidence_ids)
    for proc in state.procurement_records.values():
        _add(proc.evidence_ids)
    for pub in state.publications.values():
        _add(pub.evidence_ids)
    for opp in state.opportunities:
        _add(opp.evidence_ids)
    for eid in state.evidence_ledger:
        if eid not in seen:
            seen.add(eid)
            ordered.append(eid)
    return ordered


def _compact_evidence_index(
    state: ResearchStateV2,
    evidence_ids: list[str] | None = None,
    *,
    limit: int = 40,
    include_content: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    if evidence_ids is not None:
        ordered_ids = [eid for eid in evidence_ids if eid in state.evidence_ledger]
    else:
        ordered_ids = _material_evidence_ids(state)

    selected_ids = ordered_ids[:limit]
    omitted_ids = ordered_ids[limit:]
    out: list[dict[str, Any]] = []
    for eid in selected_ids:
        item = state.evidence_ledger[eid]
        row: dict[str, Any] = {
            "evidence_id": item.evidence_id,
            "source_url": item.source_url,
            "source_title": item.source_title,
            "source_date": item.source_date,
            "retrieved_at": item.retrieved_at,
            "evidence_scope": item.evidence_scope,
            "retrieval_status": item.status,
            "note": "raw_retrieved_source_not_yet_verified_claim",
            "locator": item.locator,
            "excerpt": item.excerpt[:500] if not include_content else item.excerpt[:1500],
        }
        if include_content and item.content:
            row["content"] = item.content[:3000]
        out.append(row)
    return out, omitted_ids


def _opportunity_brief(state: ResearchStateV2, opp: OpportunityRecord) -> dict[str, Any]:
    opp_claims = [
        state.claims[cid].model_dump(mode="json") for cid in opp.claim_ids if cid in state.claims
    ]
    return {
        "opportunity_id": opp.opportunity_id,
        "account_id": opp.account_id,
        "title": opp.title,
        "discovery_pathway": opp.discovery_pathway,
        "institution": opp.institution,
        "researcher_summary": opp.researcher_summary,
        "status": opp.status,
        "initial_signal": opp.initial_signal,
        "seed_urls": opp.seed_urls[:6],
        "linked_counts": {
            "researchers": len(opp.researcher_ids),
            "equipment": len(opp.equipment_ids),
            "funding": len(opp.funding_ids),
            "procurement": len(opp.procurement_ids),
            "publications": len(opp.publication_ids),
            "collaborations": len(opp.collaboration_ids),
            "evidence": len(opp.evidence_ids),
        },
        "hypotheses": opp.hypotheses,
        "unresolved_questions": opp.unresolved_questions,
        "contradictions": opp.contradictions,
        "deferred_reason": opp.deferred_reason,
        "revisit_conditions": opp.revisit_conditions,
        "claims": opp_claims,
    }


def build_coordinator_context(
    state: ResearchStateV2,
    *,
    budget_snapshot: dict[str, Any] | None = None,
) -> str:
    """Build a compact, continuity-preserving state snapshot for the coordinator."""
    ev_index, omitted_ev = _compact_evidence_index(state, limit=40, include_content=False)
    # Always preserve all deferred opportunities and all claims/contradictions
    deferred_opps = [
        _opportunity_brief(state, opp) for opp in state.opportunities if opp.status == "deferred"
    ]
    all_claims = [c.model_dump(mode="json") for c in state.claims.values()]
    payload: dict[str, Any] = {
        "run_id": state.run_id,
        "mode": state.mode,
        "evaluation_date": state.evaluation_date,
        "dynamic_window_start_24m": state.dynamic_window_start,
        "geography": state.geography,
        "commercial_objective": state.commercial_objective,
        "manufacturer": state.manufacturer,
        "product_family": state.product_family,
        "product_profile_summary": state.product_profile_summary[:4000],
        "coverage": state.coverage.model_dump(mode="json"),
        "budget": budget_snapshot or {},
        "accounts": [acc.model_dump(mode="json") for acc in state.accounts.values()],
        "researchers": [r.model_dump(mode="json") for r in state.researchers.values()],
        "equipment_assets": [e.model_dump(mode="json") for e in state.equipment_assets.values()],
        "funding_records": [f.model_dump(mode="json") for f in state.funding_records.values()],
        "procurement_records": [
            p.model_dump(mode="json") for p in state.procurement_records.values()
        ],
        "publications": [pub.model_dump(mode="json") for pub in state.publications.values()],
        "collaborations": [c.model_dump(mode="json") for c in state.collaborations.values()],
        "claims_and_revisions": all_claims,
        "opportunities": [_opportunity_brief(state, opp) for opp in state.opportunities],
        "deferred_opportunities": deferred_opps,
        "recent_specialist_results": [
            {
                "task_id": sr.task_id,
                "capability": sr.capability,
                "opportunity_id": sr.opportunity_id,
                "status": sr.status,
                "summary": sr.summary[:1000],
                "evidence_added": [
                    {
                        "evidence_id": ev.evidence_id,
                        "source_date": ev.source_date,
                        "evidence_scope": ev.evidence_scope,
                        "retrieval_status": ev.status,
                        "excerpt": ev.excerpt[:400],
                    }
                    for ev in sr.evidence_added
                ],
                "contradictions": sr.contradictions,
                "unresolved_questions": sr.unresolved_questions,
            }
            for sr in state.specialist_results[-8:]
        ],
        "recent_tool_receipts": [
            {
                "operation": tr.operation,
                "opportunity_id": tr.opportunity_id,
                "status": tr.status,
                "source_ids": tr.source_ids,
                "error_category": tr.error_category,
                "result_summary": tr.result_summary[:600],
            }
            for tr in state.tool_receipts[-8:]
        ],
        "evidence_index": ev_index,
        "omitted_evidence_ids_available_via_read_source": omitted_ev,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_specialist_context(state: ResearchStateV2, task: SpecialistTask) -> str:
    """Build a focused, low-bloat context packet for a delegated specialist worker."""
    opp = next((o for o in state.opportunities if o.opportunity_id == task.opportunity_id), None)
    relevant_eids = list(
        dict.fromkeys(task.relevant_evidence_ids + (opp.evidence_ids if opp else []))
    )
    ev_items, _ = _compact_evidence_index(
        state, relevant_eids if relevant_eids else None, limit=20, include_content=True
    )
    payload: dict[str, Any] = {
        "evaluation_date": state.evaluation_date,
        "dynamic_window_start_24m": state.dynamic_window_start,
        "geography": state.geography,
        "manufacturer": state.manufacturer,
        "product_family": state.product_family,
        "product_profile_summary": state.product_profile_summary[:3000],
        "assignment": task.model_dump(mode="json"),
        "opportunity": _opportunity_brief(state, opp) if opp else None,
        "relevant_evidence": ev_items,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_verifier_context(state: ResearchStateV2, dossier: OpportunityDossierV2) -> str:
    """Build an evidence-complete verification packet for a single dossier."""
    opp = next((o for o in state.opportunities if o.opportunity_id == dossier.opportunity_id), None)
    eids = list(dict.fromkeys(dossier.supporting_evidence_ids + (opp.evidence_ids if opp else [])))
    claims = [
        c.model_dump(mode="json")
        for c in state.claims.values()
        if c.opportunity_id == dossier.opportunity_id
    ]
    ev_items, _ = _compact_evidence_index(
        state, eids if eids else None, limit=40, include_content=True
    )
    payload: dict[str, Any] = {
        "evaluation_date": state.evaluation_date,
        "manufacturer": state.manufacturer,
        "product_family": state.product_family,
        "product_profile_summary": state.product_profile_summary[:3000],
        "dossier": dossier.model_dump(mode="json"),
        "opportunity": _opportunity_brief(state, opp) if opp else None,
        "claims": claims,
        "original_evidence": ev_items,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)

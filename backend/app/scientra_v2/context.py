"""Compact, provenance-preserving context builders for Scientra V2.

Prevents dumping the entire accumulated source corpus into every model turn
while preserving material claims, contradictions, temporal anchors, and
selective evidence references.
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


def _compact_evidence_index(
    state: ResearchStateV2,
    evidence_ids: list[str] | None = None,
    *,
    limit: int = 30,
    include_content: bool = False,
) -> list[dict[str, Any]]:
    items = (
        [state.evidence_ledger[eid] for eid in evidence_ids if eid in state.evidence_ledger]
        if evidence_ids is not None
        else list(state.evidence_ledger.values())
    )
    out: list[dict[str, Any]] = []
    for item in items[-limit:]:
        row: dict[str, Any] = {
            "evidence_id": item.evidence_id,
            "source_url": item.source_url,
            "source_title": item.source_title,
            "source_date": item.source_date,
            "retrieved_at": item.retrieved_at,
            "evidence_scope": item.evidence_scope,
            "status": item.status,
            "locator": item.locator,
            "excerpt": item.excerpt[:500] if not include_content else item.excerpt[:1500],
        }
        if include_content and item.content:
            row["content"] = item.content[:3000]
        out.append(row)
    return out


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
    """Build a compact, structured state snapshot for the primary coordinator."""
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
        "accounts": [acc.model_dump(mode="json") for acc in list(state.accounts.values())[:25]],
        "researchers": [r.model_dump(mode="json") for r in list(state.researchers.values())[:30]],
        "equipment_assets": [
            e.model_dump(mode="json") for e in list(state.equipment_assets.values())[:30]
        ],
        "funding_records": [
            f.model_dump(mode="json") for f in list(state.funding_records.values())[:30]
        ],
        "procurement_records": [
            p.model_dump(mode="json") for p in list(state.procurement_records.values())[:30]
        ],
        "publications": [
            pub.model_dump(mode="json") for pub in list(state.publications.values())[:30]
        ],
        "collaborations": [
            c.model_dump(mode="json") for c in list(state.collaborations.values())[:20]
        ],
        "opportunities": [_opportunity_brief(state, opp) for opp in state.opportunities],
        "recent_specialist_results": [
            {
                "task_id": sr.task_id,
                "capability": sr.capability,
                "opportunity_id": sr.opportunity_id,
                "status": sr.status,
                "summary": sr.summary[:800],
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
        "evidence_index": _compact_evidence_index(state, limit=30, include_content=False),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_specialist_context(state: ResearchStateV2, task: SpecialistTask) -> str:
    """Build a focused, low-bloat context packet for a delegated specialist worker."""
    opp = next((o for o in state.opportunities if o.opportunity_id == task.opportunity_id), None)
    relevant_eids = list(
        dict.fromkeys(task.relevant_evidence_ids + (opp.evidence_ids if opp else []))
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
        "relevant_evidence": _compact_evidence_index(
            state, relevant_eids if relevant_eids else None, limit=15, include_content=True
        ),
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
    payload: dict[str, Any] = {
        "evaluation_date": state.evaluation_date,
        "manufacturer": state.manufacturer,
        "product_family": state.product_family,
        "product_profile_summary": state.product_profile_summary[:3000],
        "dossier": dossier.model_dump(mode="json"),
        "opportunity": _opportunity_brief(state, opp) if opp else None,
        "claims": claims,
        "original_evidence": _compact_evidence_index(
            state, eids if eids else None, limit=30, include_content=True
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)

"""Controlled reasoning comparison: Scientra V2 vs Canonical/V1 instructions.

Uses frozen evidence packets with zero external retrieval calls, under a strict
shared V2ExecutionBudget. Does not modify canonical_pipeline.py.
"""

# ruff: noqa: E402
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_BACKEND_ROOT = str(Path(__file__).resolve().parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from app.scientra_v2.budget import V2ExecutionBudget
from app.scientra_v2.context import build_coordinator_context
from app.scientra_v2.hermes_adapter import _HermesTurnTransport
from app.scientra_v2.models import (
    EvidenceItem,
    OpportunityRecord,
    ResearchStateV2,
    compute_dynamic_window_start,
)
from app.scientra_v2.prompts import COORDINATOR_SYSTEM_INSTRUCTIONS


def _v1_prompt(doc: dict[str, Any], case: dict[str, Any]) -> str:
    from app.research_harness.hermes_runner import INVESTIGATE_PROMPT

    base = INVESTIGATE_PROMPT.format(
        manufacturer=doc["manufacturer"],
        family=doc["product_family"],
        product_summary=json.dumps(doc["manufacturer_profile"], ensure_ascii=False),
        name=case.get("researcher") or case.get("institution", ""),
        institution=case.get("institution", ""),
        seed_url="not supplied; reasoning-only packet",
    )
    return (
        "Reasoning-only mode (no retrieval). Preserve facts, uncertainty, dates, and scope.\n\n"
        + base
        + "\n\nFrozen case (synthetic):\n"
        + json.dumps(case, ensure_ascii=False, indent=2)
    )


def _v2_prompt(doc: dict[str, Any], case: dict[str, Any]) -> str:
    ev_items = [
        EvidenceItem(
            evidence_id=ev["evidence_id"],
            source_id=ev.get("source_id", ev["evidence_id"]),
            source_url=ev.get("source_url", ""),
            source_title=ev.get("source_title", ""),
            source_date=ev.get("source_date"),
            retrieved_at=ev.get("retrieved_at", ""),
            evidence_scope=ev.get("evidence_scope", "unknown"),
            status=ev.get("status", "unresolved"),
            excerpt=ev.get("content", "")[:1200],
            content=ev.get("content", ""),
        )
        for ev in case.get("evidence", [])
    ]
    opp = OpportunityRecord(
        opportunity_id=case["opportunity_id"],
        institution=case.get("institution", ""),
        researcher_summary=case.get("researcher", ""),
        initial_signal=case.get("initial_signal", ""),
        evidence_ids=[e.evidence_id for e in ev_items],
    )
    eval_date = doc["evaluation_date"]
    state = ResearchStateV2(
        run_id="v2-controlled-eval",
        mode="controlled_reasoning",
        evaluation_date=eval_date,
        dynamic_window_start=compute_dynamic_window_start(eval_date, 24),
        geography=doc["geography"],
        commercial_objective=doc["commercial_objective"],
        manufacturer=doc["manufacturer"],
        product_family=doc["product_family"],
        product_profile_summary=json.dumps(doc["manufacturer_profile"], ensure_ascii=False),
        manufacturer_profile=doc["manufacturer_profile"],
        evidence_ledger={e.evidence_id: e for e in ev_items},
        opportunities=[opp],
    )
    ctx = build_coordinator_context(state)
    return (
        f"{COORDINATOR_SYSTEM_INSTRUCTIONS}\n\n"
        "Reasoning-only mode (no retrieval). Return a JSON object with: "
        "next_question, capability_gap_hypothesis, commercial_disposition, "
        "qualification_level (L1-L5 or none, never L6), recommended_sales_action, "
        "and material_uncertainties.\n\n"
        f"STATE:\n{ctx}"
    )


def run_comparison(cases_path: Path, out_dir: Path, *, max_calls: int, max_tokens: int) -> Path:
    repo = Path(__file__).resolve().parent.parent
    allowed = (repo / "evaluations").resolve()
    dest = out_dir.resolve()
    if not dest.is_relative_to(allowed):
        raise ValueError("out_dir must stay under evaluations/")
    dest.mkdir(parents=True, exist_ok=True)

    doc = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = doc["cases"]
    if max_calls < 2 * len(cases):
        raise ValueError("paired comparison requires 2 calls per case")

    budget = V2ExecutionBudget(
        dest / "v2_eval_budget.json",
        max_calls=max_calls,
        max_tokens=max_tokens,
        max_tool_calls=1,
    )
    transport = _HermesTurnTransport(budget=budget, max_output_tokens=1200)
    results: list[dict[str, Any]] = []
    started = time.monotonic()

    for case in cases:
        for arm, prompt in (
            ("canonical_v1_instructions", _v1_prompt(doc, case)),
            ("scientra_v2_coordinator", _v2_prompt(doc, case)),
        ):
            t0 = time.monotonic()
            row: dict[str, Any] = {
                "case_id": case["opportunity_id"],
                "arm": arm,
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            }
            try:
                resp = transport.invoke(prompt, role=f"eval:{arm}")
                row["status"] = "ok"
                row["response"] = resp
            except Exception as exc:
                row["status"] = "failed"
                row["error"] = f"{type(exc).__name__}: {exc}"
            row["elapsed_seconds"] = round(time.monotonic() - t0, 3)
            results.append(row)

    out_path = dest / "v2_vs_canonical_comparison.json"
    out_path.write_text(
        json.dumps(
            {
                "evaluated_at": datetime.now(UTC).isoformat(),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "budget": budget.snapshot(),
                "results": results,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run controlled V2 vs Canonical reasoning comparison"
    )
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=120_000)
    parser.add_argument("--execute-model", action="store_true")
    args = parser.parse_args()
    if not args.execute_model:
        raise SystemExit("Refusing model execution without --execute-model.")
    out = run_comparison(
        args.cases, args.out_dir, max_calls=args.max_calls, max_tokens=args.max_tokens
    )
    print(str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

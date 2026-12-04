"""Run a bounded offline, paired reasoning comparison on supplied JSON cases.

No retrieval tools are initialized or made available. Both prompt arms receive
the same frozen evidence. This is an experimental entry point; production code
does not import it.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.research_harness.adaptive_controller import (
    ExecutionBudget,
    HermesDecisionModel,
    OpportunityContext,
    ResearchState,
    _decision_prompt,
)

MAX_WALL_SECONDS = 60 * 60
BASELINE_INSTRUCTIONS = """Apply the current Scientra candidate-investigation instructions below.
This is reasoning-only. No search, retrieval or source access is permitted. Use
only the supplied evidence; preserve supported facts, inference, uncertainty,
publication scope and dates. Scientific fit is not purchasing intent. An
existing shared system is not automatic disqualification. Do not invent
funding, equipment gaps, procurement or buying intent. Return concise JSON with
next_research_question, rationale, scientific_relevance, product_fit,
installed_equipment, capability_gap, commercial_pathway, buying_confidence,
recommended_sales_action, evidence_ids and uncertainties.

"""


def _load_cases(path: Path) -> tuple[dict[str, Any], list[OpportunityContext]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("evaluation_type") != "synthetic_reasoning_fixture_not_commercial_research":
        raise ValueError("runner only accepts explicitly labeled synthetic cases")
    opportunities = [OpportunityContext.model_validate(item) for item in document["cases"]]
    if not opportunities or len(opportunities) > 12:
        raise ValueError("evaluation requires 1 to 12 cases")
    return document, opportunities


def _baseline_prompt(document: dict[str, Any], case: OpportunityContext) -> str:
    from app.research_harness.hermes_runner import INVESTIGATE_PROMPT

    base = INVESTIGATE_PROMPT.format(
        manufacturer=document["manufacturer"],
        family=document["product_family"],
        product_summary=json.dumps(document["manufacturer_profile"], ensure_ascii=False),
        name=case.researcher or case.institution,
        institution=case.institution,
        seed_url="not supplied; reasoning-only packet",
    )
    return (
        BASELINE_INSTRUCTIONS
        + base
        + "\n\nFrozen case and evidence (synthetic):\n"
        + case.model_dump_json(indent=2)
    )


def _adaptive_prompt(document: dict[str, Any], case: OpportunityContext) -> str:
    state = ResearchState(
        run_id="synthetic-paired-eval",
        mode="controlled_reasoning",
        evaluation_date=document["evaluation_date"],
        geography=document["geography"],
        commercial_objective=document["commercial_objective"],
        manufacturer=document["manufacturer"],
        product_family=document["product_family"],
        manufacturer_profile=document["manufacturer_profile"],
        opportunities=[case],
    )
    return _decision_prompt(state)


def run(cases_path: Path, run_dir: Path, *, max_calls: int, max_tokens: int) -> Path:
    repo = Path(__file__).resolve().parents[1]
    allowed = (repo / "evaluations" / "adaptive_research").resolve()
    destination = run_dir.resolve()
    if not destination.is_relative_to(allowed):
        raise ValueError("run directory must stay under evaluations/adaptive_research")
    destination.mkdir(parents=True, exist_ok=False)

    document, opportunities = _load_cases(cases_path)
    if max_calls < 2 * len(opportunities):
        raise ValueError("paired comparison requires two model calls per case")
    ledger = destination / "model_budget.json"
    budget = ExecutionBudget(ledger, max_calls=max_calls, max_tokens=max_tokens)
    model = HermesDecisionModel(budget=budget)
    deadline = time.monotonic() + MAX_WALL_SECONDS
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    for index, opportunity in enumerate(opportunities):
        for arm, prompt in (
            ("existing_investigator_instructions", _baseline_prompt(document, opportunity)),
            ("adaptive_evidence_led_controller", _adaptive_prompt(document, opportunity)),
        ):
            if time.monotonic() >= deadline:
                results.append(
                    {
                        "case_id": opportunity.opportunity_id,
                        "arm": arm,
                        "status": "deadline_exhausted",
                    }
                )
                break
            before = budget.snapshot()["calls_reserved"]
            row: dict[str, Any] = {
                "case_id": opportunity.opportunity_id,
                "arm": arm,
                "status": "started",
                "prompt_sha256": __import__("hashlib").sha256(prompt.encode()).hexdigest(),
            }
            try:
                row["response"] = model._invoke(prompt)
                row["status"] = "completed"
            except Exception as exc:
                row["status"] = "failed_or_budget_blocked"
                row["error_type"] = type(exc).__name__
                row["error"] = str(exc)[:300]
                results.append(row)
                (destination / "comparison.json").write_text(
                    json.dumps({"results": results, "budget": budget.snapshot()}, indent=2),
                    encoding="utf-8",
                )
                raise
            row["reserved_request_count"] = budget.snapshot()["calls_reserved"] - before
            row["execution_order"] = index * 2 + (0 if arm.startswith("existing") else 1)
            results.append(row)

    artifact = {
        "evaluation_type": document["evaluation_type"],
        "model": model.model,
        "provider_route": "configured existing endpoint; details withheld",
        "live_retrieval_calls": 0,
        "results": results,
        "budget": budget.snapshot(),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "completed_at": datetime.now(UTC).isoformat(),
    }
    output = destination / "comparison.json"
    output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--execute-model", action="store_true")
    parser.add_argument("--max-calls", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=120_000)
    args = parser.parse_args()
    if not args.execute_model:
        parser.error("provide --execute-model to authorize the bounded model comparison")
    if not 1 <= args.max_calls <= 8:
        parser.error("synthetic comparison is limited to 8 calls (4 paired cases)")
    if not 1 <= args.max_tokens <= 120_000:
        parser.error("synthetic comparison is limited to 120,000 reserved tokens")
    output = run(args.cases, args.run_dir, max_calls=args.max_calls, max_tokens=args.max_tokens)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

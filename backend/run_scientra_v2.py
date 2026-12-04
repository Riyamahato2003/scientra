"""Isolated CLI entry point for Scientra V2.

Does not import or modify canonical_pipeline.py.
Requires explicit --execute-model for live LLM/retrieval runs; defaults to --dry-run.
"""

# ruff: noqa: E402
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

_BACKEND_ROOT = str(Path(__file__).resolve().parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from app.scientra_v2.budget import V2ExecutionBudget
from app.scientra_v2.coordinator import run_scientra_v2
from app.scientra_v2.hermes_adapter import (
    HermesCoordinatorModel,
    HermesSpecialistWorker,
    HermesVerifier,
    _HermesTurnTransport,
)
from app.scientra_v2.models import ResearchStateV2, compute_dynamic_window_start
from app.scientra_v2.tools import ScientraV2Tools, load_product_profile


def build_initial_state(
    *,
    brochure_path: Path,
    product_key: str,
    geography: str,
    objective: str,
    out_dir: Path,
    use_llm_profile: bool,
) -> ResearchStateV2:
    eval_date = datetime.now(UTC).date().isoformat()
    profile = load_product_profile(
        brochure_path,
        product_key=product_key,
        cache_dir=out_dir / "profile_cache",
        use_llm=use_llm_profile,
    )
    return ResearchStateV2(
        run_id=f"v2_{product_key}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
        mode="autonomous_discovery",
        evaluation_date=eval_date,
        dynamic_window_start=compute_dynamic_window_start(eval_date, months=24),
        geography=geography,
        commercial_objective=objective,
        manufacturer=profile.manufacturer,
        product_family=profile.product_family,
        product_profile_summary=profile.to_prompt_summary(max_chars=4000),
        manufacturer_profile=profile.model_dump(mode="json"),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Scientra V2 Adaptive Research Entry Point")
    parser.add_argument("--brochure", type=Path, required=True)
    parser.add_argument("--product-key", required=True)
    parser.add_argument("--geography", default="India")
    parser.add_argument(
        "--objective",
        default="Identify evidence-backed commercial opportunities for the manufacturer.",
    )
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, default=24)
    parser.add_argument("--max-tokens", type=int, default=180_000)
    parser.add_argument("--max-tool-calls", type=int, default=60)
    parser.add_argument("--max-wall-seconds", type=int, default=900)
    parser.add_argument("--execute-model", action="store_true")
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    state = build_initial_state(
        brochure_path=args.brochure,
        product_key=args.product_key,
        geography=args.geography,
        objective=args.objective,
        out_dir=args.out_dir,
        use_llm_profile=args.execute_model,
    )
    state_path = args.out_dir / "v2_state.json"
    state_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")

    if not args.execute_model:
        print(
            json.dumps(
                {
                    "mode": "dry_run",
                    "run_id": state.run_id,
                    "manufacturer": state.manufacturer,
                    "product_family": state.product_family,
                    "state_path": str(state_path),
                },
                indent=2,
            )
        )
        return 0

    from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
    from app.discovery.providers import OpenAlexClient
    from app.research_harness.hermes_gateway import (
        ObservationStore,
        ScientraRetrievalGateway,
        TaskStore,
    )
    from app.research_harness.opportunity_models import DecisionJournalStore
    from app.research_harness.web import KeenableTinyFishProvider, Limits, WebResearch

    budget = V2ExecutionBudget(
        args.out_dir / "v2_budget.json",
        max_calls=args.max_calls,
        max_tokens=args.max_tokens,
        max_tool_calls=args.max_tool_calls,
    )
    transport = _HermesTurnTransport(budget=budget)
    coordinator = HermesCoordinatorModel(transport)
    specialist = HermesSpecialistWorker(transport)
    verifier = HermesVerifier(transport)

    web = WebResearch(
        provider=KeenableTinyFishProvider(),
        fetcher=DirectFetcher(urllib_fetch_transport),
        limits=Limits(),
    )
    gateway = ScientraRetrievalGateway(
        web=web,
        task_store=TaskStore(args.out_dir / "task_store.json"),
        obs_store=ObservationStore(args.out_dir / "obs_store.json"),
        decision_journal=DecisionJournalStore(args.out_dir / "decision_journal.json"),
        openalex_client=OpenAlexClient(),
        out_dir=args.out_dir,
    )
    tools = ScientraV2Tools(gateway, budget=budget)

    final_state = run_scientra_v2(
        state,
        coordinator=coordinator,
        tools=tools,
        specialist=specialist,
        verifier=verifier,
        budget=budget,
        state_path=state_path,
        deadline=time.monotonic() + args.max_wall_seconds,
    )
    (args.out_dir / "v2_dossiers.json").write_text(
        json.dumps(
            [d.model_dump(mode="json") for d in final_state.dossiers],
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Completed V2 run {final_state.run_id} with status={final_state.status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

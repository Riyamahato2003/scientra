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
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_BACKEND_ROOT = str(Path(__file__).resolve().parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from app.research_harness.product_profile import ProductCapabilityProfile
from app.scientra_v2.budget import V2ExecutionBudget
from app.scientra_v2.coordinator import run_scientra_v2
from app.scientra_v2.direct_transport import DirectChatCompletionsTransport
from app.scientra_v2.hermes_adapter import (
    HermesCoordinatorModel,
    HermesSpecialistWorker,
    HermesVerifier,
    _HermesTurnTransport,
)
from app.scientra_v2.models import ResearchStateV2, compute_dynamic_window_start
from app.scientra_v2.runtime import build_v2_retrieval_gateway
from app.scientra_v2.tools import ScientraV2Tools, load_product_profile


def build_initial_state(
    *,
    brochure_path: Path,
    product_key: str,
    geography: str,
    objective: str,
    out_dir: Path,
    use_llm_profile: bool,
    transport: Any | None = None,
    deadline: float | None = None,
) -> ResearchStateV2:
    eval_date = datetime.now(UTC).date().isoformat()
    profile = load_product_profile(
        brochure_path,
        product_key=product_key,
        cache_dir=out_dir / "profile_cache",
        use_llm=use_llm_profile,
        transport=transport,
        deadline=deadline,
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


def bootstrap_live_v2_components(
    *,
    out_dir: Path,
    max_calls: int,
    max_tokens: int,
    max_tool_calls: int,
    fetch_transport: Callable[..., Any] | None = None,
    provider: Any | None = None,
    openalex_client: Any | None = None,
    model: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    model_transport: str = "direct",
) -> dict[str, Any]:
    """Bootstrap budget, transport, coordinator, specialist, verifier, and live gateway."""
    budget = V2ExecutionBudget(
        out_dir / "v2_budget.json",
        max_calls=max_calls,
        max_tokens=max_tokens,
        max_tool_calls=max_tool_calls,
    )
    if model_transport == "hermes":
        transport = _HermesTurnTransport(
            budget=budget, model=model, endpoint=endpoint, api_key=api_key
        )
    elif model_transport == "direct":
        transport = DirectChatCompletionsTransport(
            budget=budget,
            model=model,
            endpoint=endpoint,
            api_key=api_key,
            role_output_token_caps={"brochure_profile": 6000},
        )
    else:
        raise ValueError("model_transport must be 'direct' or 'hermes'")
    coordinator = HermesCoordinatorModel(transport)
    specialist = HermesSpecialistWorker(transport)
    verifier = HermesVerifier(transport)
    gateway = build_v2_retrieval_gateway(
        out_dir / "retrieval",
        fetch_transport=fetch_transport,
        provider=provider,
        openalex_client=openalex_client,
    )
    tools = ScientraV2Tools(gateway, budget=budget)
    return {
        "budget": budget,
        "transport": transport,
        "coordinator": coordinator,
        "specialist": specialist,
        "verifier": verifier,
        "gateway": gateway,
        "tools": tools,
    }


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
    parser.add_argument("--model-transport", choices=("direct", "hermes"), default="direct")
    args = parser.parse_args()

    absolute_deadline = time.monotonic() + args.max_wall_seconds

    args.out_dir.mkdir(parents=True, exist_ok=True)
    state_path = args.out_dir / "v2_state.json"

    if not args.execute_model:
        state = build_initial_state(
            brochure_path=args.brochure,
            product_key=args.product_key,
            geography=args.geography,
            objective=args.objective,
            out_dir=args.out_dir,
            use_llm_profile=False,
        )
        state_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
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

    components = bootstrap_live_v2_components(
        out_dir=args.out_dir,
        max_calls=args.max_calls,
        max_tokens=args.max_tokens,
        max_tool_calls=args.max_tool_calls,
        model_transport=args.model_transport,
    )
    state = build_initial_state(
        brochure_path=args.brochure,
        product_key=args.product_key,
        geography=args.geography,
        objective=args.objective,
        out_dir=args.out_dir,
        use_llm_profile=True,
        transport=components["transport"],
        deadline=absolute_deadline,
    )
    state_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")

    profile = ProductCapabilityProfile.model_validate(state.manufacturer_profile)
    if not profile.is_usable_for_research():
        state.status = "failed"
        state.execution_status = "product_profile_unusable"
        state.stopping_reason = (
            "Manufacturer product profile lacks source-backed substantive extraction; "
            "autonomous research was not started."
        )
        state.error_category = "ProductProfileUnusable"
        state_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        print(f"V2 run not started: {state.stopping_reason}", file=sys.stderr)
        return 2

    final_state = run_scientra_v2(
        state,
        coordinator=components["coordinator"],
        tools=components["tools"],
        specialist=components["specialist"],
        verifier=components["verifier"],
        budget=components["budget"],
        state_path=state_path,
        deadline=absolute_deadline,
    )
    (args.out_dir / "v2_dossiers.json").write_text(
        json.dumps(
            [d.model_dump(mode="json") for d in final_state.dossiers],
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Finished V2 run {final_state.run_id} with status={final_state.status}")
    return 130 if final_state.status == "interrupted" else 0


if __name__ == "__main__":
    raise SystemExit(main())

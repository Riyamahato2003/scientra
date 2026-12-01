"""Run the isolated CP5 product-first Deep Agents replay (explicit Luna opt-in)."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from app.appserver_chat import DurableInferenceBudget
from app.cp5.evidence import Journal
from app.cp5.persistence import korvus_replay_persister
from app.cp5.replay import ReplayDiscovery
from app.cp5.workflow import CP5Workflow


def _prior_attempt_ceiling(root: Path) -> int:
    """Carry forward the historical global ceiling recorded for this overnight run."""
    path = root / "experiments" / "overnight" / "usage_ledger.json"
    if not path.is_file():
        return 0
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
        maximum = history["maximum_attempts"]
        remaining = history["remaining_attempt_ceiling"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ValueError("historical App Server usage ledger is malformed") from None
    if (
        not isinstance(maximum, int)
        or isinstance(maximum, bool)
        or not isinstance(remaining, int)
        or isinstance(remaining, bool)
        or not 0 <= remaining <= maximum
    ):
        raise ValueError("historical App Server usage ceiling is invalid")
    return maximum - remaining


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--document", required=True, type=Path)
    p.add_argument("--source-url", required=True)
    p.add_argument(
        "--retrieved-at", required=True, help="Actual timezone-aware saved-source timestamp"
    )
    p.add_argument(
        "--fixture-root", required=True, type=Path, help="Read-only CP2-R4 fixture directory"
    )
    p.add_argument(
        "--run-dir", required=True, type=Path, help="New output directory in this worktree"
    )
    p.add_argument("--max-model-attempts", type=int, default=12, choices=range(4, 17))
    p.add_argument(
        "--global-budget-ledger",
        type=Path,
        help="Shared durable ledger path used by all CP5 variants under one authorization.",
    )
    p.add_argument("--global-budget-limit", type=int, default=36)
    p.add_argument("--global-budget-prior-attempts", type=int)
    p.add_argument("--global-budget-id", default="scientra-overnight-2026-11-29")
    p.add_argument(
        "--execute-luna", action="store_true", help="Explicitly authorize local Codex usage"
    )
    p.add_argument(
        "--persist-korvus", action="store_true", help="Opt in to pre-imported loopback test DB"
    )
    args = p.parse_args()
    if not args.execute_luna:
        p.error("explicit --execute-luna authorization is required; no inference attempted")
    parsed = urlparse(args.source_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        p.error("source-url must be credential-free HTTPS")
    try:
        if datetime.fromisoformat(args.retrieved_at.replace("Z", "+00:00")).utcoffset() is None:
            raise ValueError
    except ValueError:
        p.error("retrieved-at must be an ISO 8601 timestamp with timezone")
    root = Path(__file__).resolve().parents[1]
    run_dir = args.run_dir.resolve()
    if not run_dir.is_relative_to(root / "experiments"):
        p.error("run-dir must be inside this worktree's experiments directory")
    if not args.document.is_file():
        p.error("document is missing")
    global_budget_path = args.global_budget_ledger or (
        root / "experiments" / "overnight" / "durable_attempt_budget.json"
    )
    try:
        prior_attempts = (
            args.global_budget_prior_attempts
            if args.global_budget_prior_attempts is not None
            else _prior_attempt_ceiling(root)
        )
        durable_budget = DurableInferenceBudget(
            global_budget_path,
            maximum_attempts=args.global_budget_limit,
            prior_attempts=prior_attempts,
            budget_id=args.global_budget_id,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        p.error(str(exc))
    discovery = ReplayDiscovery(args.fixture_root.resolve())
    journal = Journal(run_dir)
    persistence = (
        korvus_replay_persister(args.document, args.source_url, journal, run_dir.name)
        if args.persist_korvus
        else None
    )
    workflow = CP5Workflow(
        document=args.document.resolve(),
        source_url=args.source_url,
        retrieved_at=args.retrieved_at,
        discovery=discovery,
        journal=journal,
        max_model_attempts=args.max_model_attempts,
        persistence=persistence,
        durable_budget=durable_budget,
    )
    result = workflow.run()
    print(
        json.dumps(
            {
                k: result.get(k)
                for k in (
                    "status",
                    "blocked_stage",
                    "error_type",
                    "candidates",
                    "captured",
                    "model_usage",
                    "discovery_usage",
                    "persistence",
                )
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    print("Run artifacts:", run_dir)
    return 0 if result["status"] == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

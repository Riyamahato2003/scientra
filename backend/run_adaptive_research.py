"""Run one explicitly authorized adaptive scientific research experiment.

Only public manufacturer documents and public scientific sources are allowed.
The keyless provider is fixed for the run and never rotated to evade a limit.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.appserver_chat import DurableInferenceBudget
from app.cp5.evidence import Journal
from app.research_harness.runtime import LiveResearchOptions, live_research_engine
from app.research_harness.web import public_url


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--document",
        nargs=2,
        action="append",
        metavar=("LOCAL_PDF", "PUBLIC_SOURCE_URL"),
        required=True,
    )
    p.add_argument("--hermes-root", type=Path, required=True)
    p.add_argument("--provider", choices=("exa", "parallel"), required=True)
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--budget-ledger", type=Path, required=True)
    p.add_argument("--budget-id", required=True)
    p.add_argument("--total-authorized-attempts", type=int, required=True, choices=range(1, 41))
    p.add_argument("--prior-attempts", type=int, default=0)
    p.add_argument("--max-model-attempts", type=int, default=12, choices=range(4, 17))
    p.add_argument("--search-limit", type=int, default=8, choices=range(1, 21))
    p.add_argument("--openalex-search-limit", type=int, default=0, choices=range(0, 21))
    p.add_argument("--extract-limit", type=int, default=4, choices=range(0, 13))
    p.add_argument("--direct-limit", type=int, default=8, choices=range(0, 21))
    p.add_argument("--research-rounds", type=int, default=5, choices=range(1, 11))
    p.add_argument("--followup-rounds", type=int, default=2, choices=range(1, 4))
    p.add_argument("--execute-luna", action="store_true")
    p.add_argument("--authorize-public-provider", action="store_true")
    p.add_argument("--public-documents-only", action="store_true")
    p.add_argument("--deny-source-url", action="append", default=[])
    args = p.parse_args()
    if not (args.execute_luna and args.authorize_public_provider and args.public_documents_only):
        p.error("explicit model, public provider and public-document authorization required")
    root = Path(__file__).resolve().parents[1]
    allowed = (root / "experiments" / "adaptive_research").resolve()
    run = args.run_dir.resolve()
    ledger = args.budget_ledger.resolve()
    if not run.is_relative_to(allowed) or not ledger.is_relative_to(allowed):
        p.error("run and ledger must be under experiments/adaptive_research")
    if ledger.is_relative_to(run):
        p.error("shared budget ledger must be outside a single run directory")
    documents = tuple((Path(path).resolve(), public_url(url)) for path, url in args.document)
    if not 1 <= len(documents) <= 5 or any(not x.is_file() for x, _ in documents):
        p.error("one to five existing public manufacturer documents required")
    if args.openalex_search_limit > args.search_limit:
        p.error("OpenAlex search limit must fit within shared search allowance")
    journal = Journal(run)
    budget = DurableInferenceBudget(
        ledger,
        maximum_attempts=args.total_authorized_attempts,
        prior_attempts=args.prior_attempts,
        budget_id=args.budget_id,
    )
    options = LiveResearchOptions(
        hermes_root=args.hermes_root,
        provider=args.provider,
        inference_budget=budget,
        max_model_attempts=args.max_model_attempts,
        max_searches=args.search_limit,
        max_source_fetches=args.direct_limit,
        max_provider_extracts=args.extract_limit,
        max_openalex_searches=args.openalex_search_limit,
        research_rounds=args.research_rounds,
        followup_rounds=args.followup_rounds,
        prior_source_denials=tuple(args.deny_source_url),
    )
    try:
        with live_research_engine(journal=journal, options=options) as engine:
            result = engine.run(documents)
    except (OSError, ValueError, RuntimeError) as exc:
        result = {"status": "blocked", "blocked_stage": "setup", "error_type": type(exc).__name__}
        journal.event("blocked", result)
        journal.report(result)
    print(
        json.dumps(
            {
                k: result.get(k)
                for k in (
                    "status",
                    "blocked_stage",
                    "error_type",
                    "candidate_versions",
                    "web_usage",
                    "model_usage",
                    "web_attempts",
                    "unique_candidates",
                    "source_unavailable_count",
                )
            },
            indent=2,
        )
    )
    print("Run artifacts:", run)
    return 0 if result["status"] == "partial_supported" else 2


if __name__ == "__main__":
    raise SystemExit(main())

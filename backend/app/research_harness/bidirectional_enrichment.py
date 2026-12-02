"""Bidirectional targeted enrichment (Paper-First <-> Commercial-First) for opportunity convergence."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.providers import OpenAlexClient, ParallelClient
from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    run_paper_intelligence,
)
from app.research_harness.population_pipeline import (
    CommercialSignal,
    RankedAccount,
    aggregate_and_rank_accounts,
    normalize_institution,
    normalize_researcher,
)

_ENRICH_SIGNAL_PROMPT = """Extract ONLY factual commercial/laboratory signals for the specific target researchers/institutions below.
Do NOT invent grants, labs, or equipment. Do NOT transfer signals between unrelated researchers at the same institution.
Classify `signal_type`: `new_lab_or_faculty | grant_or_funding | facility_expansion | research_programme | procurement_or_award | other`.
Set `is_already_purchased_or_awarded=true` ONLY if an equivalent system was already purchased/installed or a formal tender/contract was awarded for that specific lab.

Return ONLY a JSON array:
[
  {{
    "signal_type": "...",
    "institution": "...",
    "researcher": "...",
    "laboratory": "...",
    "title": "...",
    "url": "...",
    "published_at": "...",
    "summary": "...",
    "verbatim_snippet": "...",
    "is_already_purchased_or_awarded": false
  }}
]

### Targets & Search Hits
{hits_block}"""


def select_convergence_targets(
    ranked: list[RankedAccount],
    *,
    n_paper_first: int = 5,
    n_commercial_first: int = 5,
) -> tuple[list[RankedAccount], list[RankedAccount]]:
    """Select top-N paper-only accounts and top-N commercial-only accounts by evidence quality."""
    paper_only = [
        a for a in ranked
        if a.paper_count > 0
        and not a.commercial_signals
        and a.lead_researcher
        and a.institution != "Unknown Institution"
    ]
    paper_only.sort(
        key=lambda a: (
            a.own_system_pain_points,
            a.product_match_count + a.future_opportunity_papers,
            a.rank_score,
            a.full_text_papers,
        ),
        reverse=True,
    )

    commercial_only = [
        a for a in ranked
        if a.paper_count == 0
        and a.commercial_signals
        and a.institution != "Unknown Institution"
        and "negative_own_opportunity_signal" not in a.rank_reasons
    ]
    commercial_only.sort(
        key=lambda a: (
            a.rank_score,
            1 if a.lead_researcher else 0,
            len(a.commercial_signals),
        ),
        reverse=True,
    )
    return paper_only[:n_paper_first], commercial_only[:n_commercial_first]


def enrich_paper_first_accounts(
    *,
    accounts: list[RankedAccount],
    out_dir: Path,
) -> dict[str, Any]:
    """Run batched Parallel searches for paper-only accounts to recover grants, new labs, and equipment status."""
    from app.research_harness.hermes_runner import _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=SharedCallBudget(max(15, len(accounts) * 2 + 5)),
        max_retries=1,
        timeout=20,
    )

    raw_hits: list[dict[str, Any]] = []
    parallel_calls = 0
    parallel_failures = 0
    for acct in accounts:
        parallel_calls += 1
        res_words = [w for w in acct.lead_researcher.split() if len(w) > 1][:3]
        inst_words = [w for w in acct.institution.split() if len(w) > 2][:3]
        q_short = " ".join((res_words + inst_words)[:5])
        if len(q_short.split()) < 3:
            q_short = f"{q_short} research lab grant"
        objective = (
            f"Find current funded grants, new laboratory setup, equipment facilities, or recruitment for "
            f"{acct.lead_researcher} at {acct.institution}."
        )
        try:
            resp = parallel.search({"objective": objective, "search_queries": (q_short,), "mode": "fast"})
            for h in resp.hits[:4]:
                raw_hits.append(
                    {
                        "target_researcher": acct.lead_researcher,
                        "target_institution": acct.institution,
                        "title": h.title,
                        "url": h.url,
                        "published_at": h.published_at,
                        "excerpts": list(h.excerpts[:2]),
                    }
                )
        except Exception:
            parallel_failures += 1

    AIAgent, _ = _init_hermes()
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    signals: list[CommercialSignal] = []
    llm_calls = 0
    total_tokens = 0
    for i in range(0, len(raw_hits), 12):
        chunk = raw_hits[i : i + 12]
        hits_block = "\n\n".join(
            f"- target: {h['target_researcher']} @ {h['target_institution']}\n"
            f"  title: {h['title']}\n  url: {h['url']}\n  published_at: {h['published_at']}\n"
            f"  excerpts: {' | '.join(h['excerpts'])}"
            for h in chunk
        )
        agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=1,
            enabled_toolsets=[],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        res = agent.run_conversation(_ENRICH_SIGNAL_PROMPT.format(hits_block=hits_block))
        llm_calls += res.get("api_calls") or 0
        total_tokens += res.get("total_tokens") or 0
        m = re.search(r"\[.*\]", str(res.get("final_response") or ""), re.DOTALL)
        if m:
            try:
                for item in json.loads(m.group(0)):
                    if isinstance(item, dict) and item.get("institution") and item.get("url"):
                        try:
                            signals.append(CommercialSignal.model_validate(item))
                        except Exception:
                            pass
            except json.JSONDecodeError:
                pass

    return {
        "elapsed_seconds": round(time.time() - t0, 2),
        "parallel_calls": parallel_calls,
        "parallel_failures": parallel_failures,
        "llm_calls": llm_calls,
        "total_tokens": total_tokens,
        "signals": [s.model_dump(mode="json") for s in signals],
    }


def enrich_commercial_first_accounts(
    *,
    accounts: list[RankedAccount],
    product_key: str,
    out_dir: Path,
    country_code: str = "IN",
    from_date: str = "2022-01-01",
) -> dict[str, Any]:
    """Query OpenAlex for commercial-only accounts and batch-extract PaperEvidenceRecords."""
    queries: list[str] = []
    for acct in accounts:
        if acct.lead_researcher:
            queries.append(f"{acct.lead_researcher} {acct.institution}")
        elif acct.laboratory:
            queries.append(f"{acct.laboratory} {acct.institution}")
        else:
            queries.append(f"{acct.institution} thin film perovskite")
    return run_paper_intelligence(
        product_key=product_key,
        queries=queries,
        out_dir=out_dir,
        country_code=country_code,
        from_date=from_date,
        per_page=8,
        max_papers=max(8, len(accounts) * 2),
        batch_size=3,
        enable_full_text=True,
    )

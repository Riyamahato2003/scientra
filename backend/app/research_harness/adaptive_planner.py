"""Adaptive Research Planner & Institutional Coverage Tracker for Scientra V1 (§9-10)."""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.research_harness.hermes_gateway import ScientraRetrievalGateway, _candidate_key
from app.research_harness.opportunity_models import DiscoveryStrategy, OpportunitySeed
from app.research_harness.population_pipeline import (
    classify_researcher_identity,
    normalize_institution,
    normalize_researcher,
)
from app.research_harness.product_profile import ProductCapabilityProfile

INSTITUTION_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("IIT", ("iit ", "indian institute of technology")),
    ("NIT", ("nit ", "national institute of technology", "vnit", "mnnit", "mnit")),
    ("IISER", ("iiser", "indian institute of science education and research")),
    ("IISc", ("iisc", "indian institute of science")),
    ("CSIR", ("csir", "cgcri", "npl", "cecri", "ncl", "iict", "imm")),
    ("DAE", ("dae", "barc", "igcar", "rrcat", "tifr", "hri", "vecc", "sinp", "iop")),
    ("DST", ("dst", "inst mohali", "jncasr", "sn bose", "raman research", "iasst", "ceNS", "arci")),
    ("Central University", ("central university", "university of hyderabad", "jnu", "bhu", "jamia", "amu", "pondicherry university", "tezpur university", "delhi university")),
    ("State University", ("anna university", "jadavpur university", "panjab university", "osmania university", "pune university", "calcutta university", "madras university")),
    ("Private Research University", ("plaksha", "ashoka", "shiv nadar", "vit", "srm", "bits", "amity", "manipal", "thapar", "krea")),
    ("Startup", ("pvt ltd", "private limited", "technologies", "labs", "semiconductor", "quantum", "photonics")),
    ("Industrial R&D", ("tata", "reliance", "bhel", "bel", "isro", "drdo", "applied materials", "corporate r&d")),
)


def classify_institution_category(institution: str) -> str:
    low = f" {normalize_institution(institution)} "
    for cat, markers in INSTITUTION_CATEGORIES:
        if any(m.lower() in low for m in markers):
            return cat
    if "university" in low or "college" in low:
        return "Other University"
    return "Emerging / Other Research Centre"


class PlannerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seeds: list[OpportunitySeed] = Field(default_factory=list)
    strategy_yields: dict[str, int] = Field(default_factory=dict)
    strategy_invocation_yields: list[dict[str, Any]] = Field(default_factory=list)
    strategies_executed: list[str] = Field(default_factory=list)
    decision_trace: list[dict[str, Any]] = Field(default_factory=list)
    institutional_coverage: dict[str, int] = Field(default_factory=dict)
    missing_institution_categories: list[str] = Field(default_factory=list)
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    api_calls: int = 0
    elapsed_s: float = 0.0
    provider_stats: dict[str, int] = Field(default_factory=dict)


def _record_strategy_yield(
    totals: dict[str, int], invocations: list[dict[str, Any]], *, strategy: str,
    raw_yield: int, unique_contributions: int,
) -> None:
    totals[strategy] = totals.get(strategy, 0) + unique_contributions
    invocations.append({
        "strategy": strategy,
        "invocation": sum(1 for item in invocations if item["strategy"] == strategy) + 1,
        "raw_yield": raw_yield,
        "unique_opportunity_contributions": unique_contributions,
    })


_STRATEGY_PROMPTS: dict[DiscoveryStrategy, str] = {
    "researcher_first": (
        "Strategy A (Researcher-first) for **{manufacturer} {family}**.\n"
        "Product Profile:\n{profile_summary}\n\n"
        "Target Geography: {geography}. {cutoff_note}\n"
        "Use `scientra_openalex_search` and `scientra_web_search` to discover 6-10 distinct experimental researchers "
        "publishing in aligned materials/techniques, especially where papers note experimental limitations, "
        "external/shared facility dependence, or emerging device/material directions.\n"
        "Do NOT return anyone in: {exclude_list}.\n"
        "Return ONLY a JSON array of objects:\n"
        '[{{"researcher_name": "...", "laboratory": "...", "institution": "...", "project_or_programme": "...", "initial_signal": "...", "seed_urls": ["https://..."], "source_date": "YYYY-MM-DD or YYYY"}}]'
    ),
    "emerging_demand_first": (
        "Strategy B (Emerging-demand-first) for **{manufacturer} {family}**.\n"
        "Product Profile:\n{profile_summary}\n\n"
        "Target Geography: {geography}. {cutoff_note}\n"
        "Use `scientra_web_search` to find 6-10 opportunities signaled by:\n"
        "- Research recruitment (PhD, postdoc, JRF, RA, project staff) for experimental programmes requiring these capabilities\n"
        "- New experimental programmes, research direction changes, or transitions from simulation to physical fabrication\n"
        "- New laboratory formation.\n"
        "Do NOT use formal tenders as positive signals. Do NOT return anyone in: {exclude_list}.\n"
        "Return ONLY a JSON array:\n"
        '[{{"researcher_name": "...", "laboratory": "...", "institution": "...", "project_or_programme": "...", "initial_signal": "...", "seed_urls": ["https://..."], "source_date": "YYYY-MM-DD or YYYY"}}]'
    ),
    "funding_first": (
        "Strategy C (Funding-first) for **{manufacturer} {family}**.\n"
        "Product Profile:\n{profile_summary}\n\n"
        "Target Geography: {geography}. {cutoff_note}\n"
        "Use `scientra_web_search` to discover 6-10 opportunities signaled by active grants/missions "
        "(ANRF, SERB, DST-FIST, National Quantum Mission, MoE-STARS, DRDO, BRNS, CSIR, industrial collaborations, "
        "funded consortiums like ANRF-PAIR, or deep-tech scientific startups).\n"
        "Note: Distinguish funding hub vs spoke/equipment-destination institution where applicable.\n"
        "Do NOT equate total grant value with equipment budget. Do NOT return anyone in: {exclude_list}.\n"
        "Return ONLY a JSON array:\n"
        '[{{"researcher_name": "...", "laboratory": "...", "institution": "...", "project_or_programme": "...", "initial_signal": "...", "seed_urls": ["https://..."], "source_date": "YYYY-MM-DD or YYYY"}}]'
    ),
    "infrastructure_first": (
        "Strategy D (Infrastructure-first) for **{manufacturer} {family}**.\n"
        "Product Profile:\n{profile_summary}\n\n"
        "Target Geography: {geography}. {cutoff_note}\n"
        "Use `scientra_web_search` to discover 6-10 opportunities signaled by:\n"
        "- New laboratories or cleanroom/fabrication centre expansion\n"
        "- Faculty relocation to a new institution (where previous equipment stayed behind)\n"
        "- Institutional annual equipment plans or existing facility bottlenecks (pre-tender).\n"
        "Do NOT return formal tenders or already-installed systems as future buying opportunities.\n"
        "Do NOT return anyone in: {exclude_list}.\n"
        "Return ONLY a JSON array:\n"
        '[{{"researcher_name": "...", "laboratory": "...", "institution": "...", "project_or_programme": "...", "initial_signal": "...", "seed_urls": ["https://..."], "source_date": "YYYY-MM-DD or YYYY"}}]'
    ),
    "agent_generated": (
        "Strategy E (Adaptive Expansion) for **{manufacturer} {family}**.\n"
        "Product Profile:\n{profile_summary}\n\n"
        "Target Geography: {geography}. {cutoff_note}\n"
        "Current institutional coverage so far: {coverage_summary}.\n"
        "Underrepresented institutional types to explore if relevant: {missing_categories}.\n"
        "Generate your own novel search angles (e.g., semiconductor/quantum startups, CSIR/DAE labs, private research universities, "
        "industrial R&D, or specific application niches) using `scientra_web_search` and `scientra_openalex_search`.\n"
        "Do NOT return anyone in: {exclude_list}.\n"
        "Return ONLY a JSON array:\n"
        '[{{"researcher_name": "...", "laboratory": "...", "institution": "...", "project_or_programme": "...", "initial_signal": "...", "seed_urls": ["https://..."], "source_date": "YYYY-MM-DD or YYYY"}}]'
    ),
}


def _extract_json_array(text: str) -> list[dict[str, Any]]:
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
        return [x for x in arr if isinstance(x, dict)]
    except json.JSONDecodeError:
        return []


def _persist_planner_checkpoint(
    gateway: ScientraRetrievalGateway,
    *,
    status: str,
    round_index: int,
    phase: str,
    strategies_executed: list[str],
    decision_trace: list[dict[str, Any]],
    seeds: list[OpportunitySeed],
    observed_context: str,
    objective: str,
    strategy: str = "",
) -> None:
    """Persist the last known planner state so interrupted live runs remain inspectable."""
    progress_path = getattr(gateway, "progress_path", None)
    if not progress_path:
        return
    path = Path(progress_path).with_name("planner_trace.json")
    payload = {
        "status": status,
        "round": round_index + 1,
        "phase": phase,
        "strategy": strategy,
        "strategies_executed": strategies_executed,
        "decision_trace": decision_trace,
        "candidate_count": len(seeds),
        "opportunity_ids": [seed.opportunity_id for seed in seeds],
        "observed_context": observed_context[:2400],
        "next_objective": objective,
        "updated_at": time.time(),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return


def run_adaptive_planner(
    *,
    profile: ProductCapabilityProfile,
    gateway: ScientraRetrievalGateway,
    AIAgent: Any,
    endpoint: str,
    api_key: str,
    model: str,
    geography: str = "India",
    before_date: str | None = None,
    exclude_candidates: set[str] | None = None,
    strategies: tuple[DiscoveryStrategy, ...] = (
        "emerging_demand_first",
        "researcher_first",
        "funding_first",
        "infrastructure_first",
        "agent_generated",
    ),
    target_min_seeds: int = 18,
    max_iters_per_strategy: int = 5,
) -> PlannerResult:
    """Execute adaptive multi-strategy discovery and track institutional coverage."""
    t0 = time.time()
    norm_excludes = {normalize_researcher(x) for x in (exclude_candidates or set()) if normalize_researcher(x)}
    cutoff_note = (
        f"STRICT HISTORICAL CUTOFF: {before_date}. Do NOT use or return any source/event dated after {before_date}. "
        "Historical search returns archived snapshot URLs only; it deliberately withholds current search-index titles, "
        "excerpts, and dates. Fetch and read an archived snapshot before using it to form a candidate or factual claim. "
        "Do not infer source contents from its URL, model memory, or current search results."
        if before_date
        else ""
    )

    seen_opp_keys: set[str] = set()
    seeds: list[OpportunitySeed] = []
    strategy_yields: dict[str, int] = {}
    strategy_invocation_yields: list[dict[str, Any]] = []
    strategies_executed: list[str] = []
    cov_counter: Counter[str] = Counter()
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    api_calls = 0

    profile_summary = profile.to_prompt_summary(max_chars=1800)

    available = list(dict.fromkeys(strategies))
    decision_trace: list[dict[str, Any]] = []
    observed_context = "No research results yet."
    pending_objective = "Choose the best first discovery direction for the supplied product and geography."
    max_rounds = min(8, max(1, len(available) + 2))
    for round_index in range(max_rounds):
        choices = available if round_index == 0 else [item for item in available if item not in strategies_executed]
        if not choices:
            choices = available
        planner = AIAgent(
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
        progress_path = getattr(gateway, "progress_path", None)
        if progress_path:
            progress_root = Path(progress_path)
            planner._scientra_progress_path = progress_root.with_name(
                f"{progress_root.stem}.round-{round_index + 1}.decision.json"
            )
        _persist_planner_checkpoint(
            gateway,
            status="running",
            round_index=round_index,
            phase="planner_decision",
            strategies_executed=strategies_executed,
            decision_trace=decision_trace,
            seeds=seeds,
            observed_context=observed_context,
            objective=pending_objective,
        )
        decision_prompt = (
            "You are the central Scientra research planner. Choose one next research direction from "
            f"{choices}, or STOP. Make the choice from the observed result and unresolved uncertainty, "
            "not a prescribed order. Return only JSON: {\"next_strategy\": string, \"objective\": string, "
            "\"rationale\": string, \"continue\": boolean}.\n"
            f"Product: {profile.manufacturer} {profile.product_family}; geography: {geography}; cutoff: {before_date or 'live'}.\n"
            f"Previously explored: {strategies_executed}. Coverage: {dict(cov_counter)}.\n"
            f"Current candidates: {[s.model_dump(mode='json') for s in seeds[-8:]]}.\n"
            f"Observed retrieval result: {observed_context[:5000]}\n"
            f"Unresolved objective: {pending_objective}"
        )
        try:
            plan_res = planner.run_conversation(decision_prompt)
            total_tokens += int(plan_res.get("total_tokens") or 0)
            prompt_tokens += int(plan_res.get("prompt_tokens") or 0)
            completion_tokens += int(plan_res.get("completion_tokens") or 0)
            api_calls += int(plan_res.get("api_calls") or 0)
            raw_text = str(plan_res.get("final_response") or "")
            match = re.search(r"\{.*\}", raw_text, re.DOTALL)
            plan_obj = json.loads(match.group(0)) if match else {}
        except Exception:
            plan_obj = {}
        selected = str(plan_obj.get("next_strategy") or "")
        if plan_obj.get("continue") is False or selected.upper() == "STOP":
            decision_trace.append({"round": round_index + 1, "phase": "planning", "observation": observed_context[:1200], "decision": "stop", "rationale": plan_obj.get("rationale", "Planner found no useful follow-up.")})
            break
        if selected not in available:
            # Retrieval-informed fallback: follow publications scientifically,
            # funding mentions through funding research, otherwise change source angle.
            observed = observed_context.casefold()
            selected = (
                "researcher_first" if "publication" in observed or "openalex" in observed else
                "funding_first" if any(term in observed for term in ("grant", "funded", "award")) else
                next((item for item in available if item not in strategies_executed), available[0])
            )
            plan_obj = {"next_strategy": selected, "objective": "Use observed findings to deepen the unresolved question.", "rationale": "Fallback after unparseable planner response; direction selected from observed source content.", "continue": True}
        strat = selected
        pending_objective = str(plan_obj.get("objective") or "Follow the highest-value unresolved question from current evidence.")
        decision_trace.append({"round": round_index + 1, "phase": "planning", "observation": observed_context[:1200], "decision": strat, "objective": pending_objective, "rationale": str(plan_obj.get("rationale") or "")[:500]})
        if strat == "agent_generated" and len(seeds) >= target_min_seeds:
            # Run agent_generated if institutional coverage is narrow or seed pool is below target
            if len(cov_counter) >= 5:
                continue

        strategies_executed.append(strat)
        excl_preview = ", ".join(sorted(norm_excludes | {s.researcher_name for s in seeds if s.researcher_name})[:30]) or "none"
        missing_cats = [cat for cat, _ in INSTITUTION_CATEGORIES if cov_counter.get(cat, 0) == 0]

        prompt = _STRATEGY_PROMPTS[strat].format(
            manufacturer=profile.manufacturer,
            family=profile.product_family,
            profile_summary=profile_summary,
            geography=geography,
            cutoff_note=cutoff_note,
            exclude_list=excl_preview,
            coverage_summary=dict(cov_counter),
            missing_categories=", ".join(missing_cats[:6]) or "none",
        ) + (f"\n\nCENTRAL PLANNER FOLLOW-UP OBJECTIVE (based on prior tool output): {pending_objective}\n"
             f"Prior result to investigate: {observed_context[:2400]}" if round_index else "")

        agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=max_iters_per_strategy,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        if progress_path:
            progress_root = Path(progress_path)
            agent._scientra_progress_path = progress_root.with_name(
                f"{progress_root.stem}.round-{round_index + 1}.strategy.json"
            )
        _persist_planner_checkpoint(
            gateway,
            status="running",
            round_index=round_index,
            phase="strategy_retrieval",
            strategies_executed=strategies_executed,
            decision_trace=decision_trace,
            seeds=seeds,
            observed_context=observed_context,
            objective=pending_objective,
            strategy=strat,
        )
        try:
            res = agent.run_conversation(prompt)
        except Exception:
            strategy_yields.setdefault(strat, 0)
            observed_context = f"Strategy {strat} failed to execute; consider a different provider angle or source category."
            _persist_planner_checkpoint(
                gateway,
                status="running",
                round_index=round_index,
                phase="strategy_error",
                strategies_executed=strategies_executed,
                decision_trace=decision_trace,
                seeds=seeds,
                observed_context=observed_context,
                objective=pending_objective,
                strategy=strat,
            )
            continue

        total_tokens += int(res.get("total_tokens") or 0)
        prompt_tokens += int(res.get("prompt_tokens") or 0)
        completion_tokens += int(res.get("completion_tokens") or 0)
        api_calls += int(res.get("api_calls") or 0)

        rows = _extract_json_array(str(res.get("final_response") or ""))
        tool_results = [str(msg.get("content") or "")[:1200] for msg in (res.get("messages") or []) if isinstance(msg, dict) and msg.get("role") == "tool"]
        failure_markers = (
            "provider_transient_error",
            "provider_stopped",
            "search_budget_or_provider_stopped",
            "provider_error",
        )
        only_failed_retrievals = bool(tool_results) and all(
            any(marker in result for marker in failure_markers) for result in tool_results
        )
        if not rows and not only_failed_retrievals:
            # 1-turn tool-free synthesis fallback from actual tool-call results
            tool_snippets = [
                f"[tool] {str(msg['content'])[:1600]}"
                for msg in (res.get("messages") or [])
                if isinstance(msg, dict) and msg.get("role") == "tool" and msg.get("content")
            ]
            fallback_ctx = "\n".join(tool_snippets[-12:])
            if fallback_ctx:
                synth = AIAgent(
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
                try:
                    s_res = synth.run_conversation(
                        f"Extract all valid candidate opportunities discovered for {profile.manufacturer} {profile.product_family} "
                        f"from the search output below as ONLY a JSON array "
                        f'[{{"researcher_name":"...","laboratory":"...","institution":"...","project_or_programme":"...","initial_signal":"...","seed_urls":["https://..."],"source_date":"YYYY-MM-DD or YYYY"}}]:\n\n'
                        f"{fallback_ctx[:12000]}"
                    )
                    total_tokens += int(s_res.get("total_tokens") or 0)
                    prompt_tokens += int(s_res.get("prompt_tokens") or 0)
                    completion_tokens += int(s_res.get("completion_tokens") or 0)
                    api_calls += int(s_res.get("api_calls") or 0)
                    rows = _extract_json_array(str(s_res.get("final_response") or ""))
                except Exception:
                    rows = []
        added = 0
        raw_yield = len(rows)
        for row in rows:
            inst = str(row.get("institution") or "").strip()
            rname = str(row.get("researcher_name") or row.get("name") or "").strip()
            lab = str(row.get("laboratory") or "").strip()
            prog = str(row.get("project_or_programme") or "").strip()
            if not inst or (not rname and not lab and not prog):
                continue
            if (
                classify_researcher_identity(rname) != "unresolved"
                and normalize_researcher(rname) in norm_excludes
            ):
                continue
            sdate = str(row.get("source_date") or "").strip() or None
            if before_date and sdate and not gateway._allows_date(sdate):
                gateway._log_excluded(
                    url_or_id=str((row.get("seed_urls") or [""])[0]),
                    reason="post_cutoff_planner_seed",
                    title=prog or rname,
                    date_seen=sdate,
                )
                continue

            researcher_key = rname if classify_researcher_identity(rname) != "unresolved" else ""
            acct_key = _candidate_key(researcher_key or lab or inst, inst)
            prog_slug = re.sub(r"[^a-z0-9]+", "_", prog.casefold()).strip("_")[:32]
            opp_id = f"{acct_key}__{prog_slug}" if prog_slug else acct_key
            if opp_id in seen_opp_keys:
                continue
            seen_opp_keys.add(opp_id)

            cat = classify_institution_category(inst)
            cov_counter[cat] += 1
            urls = [str(u).strip() for u in (row.get("seed_urls") or []) if isinstance(u, str) and u.strip().startswith("http")]
            seeds.append(
                OpportunitySeed(
                    opportunity_id=opp_id,
                    account_key=acct_key,
                    discovery_strategy=strat,
                    researcher_name=rname,
                    laboratory=lab,
                    institution=inst,
                    institution_category=cat,
                    project_or_programme=prog,
                    initial_signal=str(row.get("initial_signal") or "").strip()[:500],
                    seed_urls=urls[:5],
                    source_date=sdate,
                )
            )
            added += 1
        _record_strategy_yield(
            strategy_yields, strategy_invocation_yields, strategy=strat,
            raw_yield=raw_yield, unique_contributions=added,
        )
        observed_context = "\n".join([*(tool_results[-5:]), f"Final response: {str(res.get('final_response') or '')[:1500]}", f"New candidate count: {added}"])
        decision_trace.append({"round": round_index + 1, "phase": "retrieval_result", "observation": observed_context[:1200], "decision": f"assess_next_direction_after_{strat}", "objective": pending_objective, "rationale": "Planner will reassess this observed tool output before its next research call."})
        _persist_planner_checkpoint(
            gateway,
            status="running",
            round_index=round_index,
            phase="retrieval_complete",
            strategies_executed=strategies_executed,
            decision_trace=decision_trace,
            seeds=seeds,
            observed_context=observed_context,
            objective=pending_objective,
            strategy=strat,
        )

    missing_final = [cat for cat, _ in INSTITUTION_CATEGORIES if cov_counter.get(cat, 0) == 0]
    _persist_planner_checkpoint(
        gateway,
        status="completed",
        round_index=max(0, len(decision_trace) - 1),
        phase="finished",
        strategies_executed=strategies_executed,
        decision_trace=decision_trace,
        seeds=seeds,
        observed_context=observed_context,
        objective=pending_objective,
    )
    return PlannerResult(
        seeds=seeds,
        strategy_yields=strategy_yields,
        strategy_invocation_yields=strategy_invocation_yields,
        strategies_executed=strategies_executed,
        decision_trace=decision_trace,
        institutional_coverage=dict(cov_counter),
        missing_institution_categories=missing_final,
        total_tokens=total_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        api_calls=api_calls,
        elapsed_s=round(time.time() - t0, 2),
        provider_stats=dict(gateway.stats),
    )

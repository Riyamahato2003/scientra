"""Adaptive Research Planner & Institutional Coverage Tracker for Scientra V1 (§9-10)."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.research_harness.hermes_gateway import ScientraRetrievalGateway, _candidate_key
from app.research_harness.opportunity_models import DiscoveryStrategy, OpportunitySeed
from app.research_harness.population_pipeline import normalize_institution, normalize_researcher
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
    strategies_executed: list[str] = Field(default_factory=list)
    institutional_coverage: dict[str, int] = Field(default_factory=dict)
    missing_institution_categories: list[str] = Field(default_factory=list)
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    api_calls: int = 0
    elapsed_s: float = 0.0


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
    max_iters_per_strategy: int = 10,
) -> PlannerResult:
    """Execute adaptive multi-strategy discovery and track institutional coverage."""
    t0 = time.time()
    norm_excludes = {normalize_researcher(x) for x in (exclude_candidates or set()) if normalize_researcher(x)}
    cutoff_note = (
        f"STRICT HISTORICAL CUTOFF: {before_date}. Do NOT use or return any source/event dated after {before_date}."
        if before_date
        else ""
    )

    seen_opp_keys: set[str] = set()
    seeds: list[OpportunitySeed] = []
    strategy_yields: dict[str, int] = {}
    strategies_executed: list[str] = []
    cov_counter: Counter[str] = Counter()
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    api_calls = 0

    profile_summary = profile.to_prompt_summary(max_chars=1800)

    for strat in strategies:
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
        )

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
        try:
            res = agent.run_conversation(prompt)
        except Exception:
            strategy_yields[strat] = 0
            continue

        total_tokens += int(res.get("total_tokens") or 0)
        prompt_tokens += int(res.get("prompt_tokens") or 0)
        completion_tokens += int(res.get("completion_tokens") or 0)
        api_calls += int(res.get("api_calls") or 0)

        rows = _extract_json_array(str(res.get("final_response") or ""))
        if not rows:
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
        for row in rows:
            inst = str(row.get("institution") or "").strip()
            rname = str(row.get("researcher_name") or row.get("name") or "").strip()
            lab = str(row.get("laboratory") or "").strip()
            prog = str(row.get("project_or_programme") or "").strip()
            if not inst or (not rname and not lab and not prog):
                continue
            if rname and normalize_researcher(rname) in norm_excludes:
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

            acct_key = _candidate_key(rname or lab or inst, inst)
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
        strategy_yields[strat] = added

    missing_final = [cat for cat, _ in INSTITUTION_CATEGORIES if cov_counter.get(cat, 0) == 0]
    return PlannerResult(
        seeds=seeds,
        strategy_yields=strategy_yields,
        strategies_executed=strategies_executed,
        institutional_coverage=dict(cov_counter),
        missing_institution_categories=missing_final,
        total_tokens=total_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        api_calls=api_calls,
        elapsed_s=round(time.time() - t0, 2),
    )

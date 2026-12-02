"""Population-first discovery, commercial signal fusion, account ranking, and selective investigation (Milestone 3)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.budget import SharedSearchBudget
from app.discovery.providers import ParallelClient
from app.research_harness.hermes_gateway import (
    ObservationStore,
    ScientraRetrievalGateway,
    _candidate_key,
    register_scientra_tools,
)
from app.research_harness.paper_intelligence import PaperEvidenceRecord, run_paper_intelligence

_INST_ALIASES: tuple[tuple[str, str], ...] = (
    ("indian institute of technology", "iit"),
    ("national institute of technology", "nit"),
    ("indian institute of science education and research", "iiser"),
    ("indian institute of science", "iisc"),
    ("national centre for photovoltaic research and education", "ncpre"),
    ("tata institute of fundamental research", "tifr"),
    ("jawaharlal nehru centre for advanced scientific research", "jncasr"),
)


def normalize_institution(name: str) -> str:
    """Normalize common academic institution names for cross-source aggregation."""
    s = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    s = re.sub(r"\s+", " ", s).strip()
    for full, short in _INST_ALIASES:
        if s.startswith(full):
            s = short + s[len(full) :]
            break
    return s


class CommercialSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_type: Literal[
        "new_lab_or_faculty",
        "grant_or_funding",
        "facility_expansion",
        "research_programme",
        "procurement_or_award",
        "other",
    ]
    institution: str
    researcher: str = ""
    title: str
    url: str
    published_at: str | None = None
    summary: str
    verbatim_snippet: str = ""
    is_already_purchased_or_awarded: bool = False


class RankedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_key: str
    institution: str
    lead_researcher: str
    researchers: list[str] = Field(default_factory=list)
    paper_count: int = 0
    full_text_papers: int = 0
    own_system_pain_points: int = 0
    product_match_count: int = 0
    future_opportunity_papers: int = 0
    commercial_signals: list[CommercialSignal] = Field(default_factory=list)
    paper_titles: list[str] = Field(default_factory=list)
    pain_point_summaries: list[str] = Field(default_factory=list)
    materials: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    funding_mentions: list[str] = Field(default_factory=list)
    rank_score: int = 0
    rank_reasons: list[str] = Field(default_factory=list)


_SIGNAL_EXTRACT_PROMPT = """You are a scientific instrumentation commercial intelligence analyst.
Extract ONLY factual commercial/institutional signals from the search hits below for **{manufacturer} {family}** ({product_summary}).

Rules:
- Do NOT invent institutions, researchers, grants, or dates.
- Classify `signal_type`:
  - `new_lab_or_faculty`: newly appointed faculty, new lab setup, startup grant, new group
  - `grant_or_funding`: new research grant (ANRF, SERB, DST-FIST, MeitY, MNRE, etc.)
  - `facility_expansion`: new cleanroom, center of excellence, lab expansion
  - `research_programme`: new experimental programme or multi-year initiative
  - `procurement_or_award`: tender published, PO/contract awarded, or equivalent equipment already purchased
  - `other`: relevant institutional/lab profile without clear timing
- Set `is_already_purchased_or_awarded=true` ONLY if the snippet indicates an existing equivalent system was already bought or a contract/tender was already awarded.

Return ONLY a JSON array of objects:
[
  {{
    "signal_type": "...",
    "institution": "...",
    "researcher": "...",
    "title": "...",
    "url": "...",
    "published_at": "...",
    "summary": "...",
    "verbatim_snippet": "...",
    "is_already_purchased_or_awarded": false
  }}
]

### Search Hits
{hits_block}"""

_SELECTIVE_INVESTIGATE_PROMPT = """Focused commercial timing & equipment verification for **{manufacturer} {family}** ({product_summary}).

Target Account: **{researcher}** — **{institution}**
Pre-gathered intelligence (DO NOT waste iterations re-discovering this):
{seed_brief}

Your focused mission (max 8 iterations):
1. Verify whether **{researcher}**'s lab at **{institution}** ALREADY owns equivalent {family} equipment or recently purchased/awarded a tender for it.
2. Verify active funding, new lab setup, cleanroom expansion, or upcoming experimental plans that would justify a FUTURE purchase.
3. Use `scientra_web_search`, `scientra_fetch_source`, and `scientra_read_source` (with `keywords`) to inspect primary sources (faculty page, lab page, grants, announcements).
4. Record every verified fact with `scientra_record_observations_batch` (exact URL + verbatim quote + date).

Return a concise factual brief covering: (a) existing equipment check, (b) future buying rationale & timing, (c) financial capacity, and (d) key uncertainties."""


def aggregate_and_rank_accounts(
    records: list[PaperEvidenceRecord],
    signals: list[CommercialSignal],
) -> list[RankedAccount]:
    """Fuse publication intelligence and commercial signals by institution and rank accounts."""
    buckets: dict[str, dict[str, Any]] = {}

    def _get_bucket(inst_name: str) -> dict[str, Any]:
        key = normalize_institution(inst_name) or "unknown"
        if key not in buckets:
            buckets[key] = {
                "account_key": key,
                "institution": inst_name.strip() or "Unknown Institution",
                "researchers": [],
                "researcher_counts": {},
                "records": [],
                "signals": [],
            }
        return buckets[key]

    for rec in records:
        inst = rec.institutions[0] if rec.institutions else "Unknown Institution"
        b = _get_bucket(inst)
        b["records"].append(rec)
        for idx, r in enumerate(rec.lead_researchers):
            r_clean = r.strip()
            if not r_clean:
                continue
            if r_clean not in b["researchers"]:
                b["researchers"].append(r_clean)
            # Prefer senior/last author (typically PI) over first author (often student)
            wt = 2 if idx == len(rec.lead_researchers) - 1 else 1
            b["researcher_counts"][r_clean] = b["researcher_counts"].get(r_clean, 0) + wt

    for sig in signals:
        inst = sig.institution.strip() or "Unknown Institution"
        b = _get_bucket(inst)
        b["signals"].append(sig)
        if sig.researcher.strip():
            rc = sig.researcher.strip()
            if rc not in b["researchers"]:
                b["researchers"].append(rc)
            b["researcher_counts"][rc] = b["researcher_counts"].get(rc, 0) + 2

    ranked: list[RankedAccount] = []
    for key, b in buckets.items():
        recs: list[PaperEvidenceRecord] = b["records"]
        sigs: list[CommercialSignal] = b["signals"]
        if key == "unknown" and not sigs:
            continue

        own_pps: list[str] = []
        materials: list[str] = []
        methods: list[str] = []
        funding: list[str] = []
        ft_count = 0
        pm_count = 0
        opp_count = 0
        has_ext_dep = False

        for r in recs:
            if r.content_scope == "full_text":
                ft_count += 1
            for m in r.materials:
                if m and m not in materials:
                    materials.append(m)
            for meth in r.existing_methods_instruments:
                if meth and meth not in methods:
                    methods.append(meth)
            for f in r.funding_acknowledgments:
                if f and f not in funding:
                    funding.append(f)
            if r.external_facility_dependence and "not stated" not in r.external_facility_dependence.lower() and "not reported" not in r.external_facility_dependence.lower():
                has_ext_dep = True
            for pp in r.pain_points:
                if pp.attribution_is_authors_own_system:
                    own_pps.append(f"[{pp.category}] {pp.description}")
            if r.product_match:
                if r.product_match.addresses_pain_point:
                    pm_count += 1
                if r.product_match.creates_future_opportunity:
                    opp_count += 1

        # Deterministic ranking score (0-100) for selective investigation priority
        reasons: list[str] = []
        fit_pts = 0
        if recs:
            fit_pts += min(12, len(recs) * 6)
        if pm_count:
            fit_pts += min(10, pm_count * 5)
            reasons.append(f"product_match_papers={pm_count}")
        if opp_count:
            fit_pts += 8
            reasons.append(f"future_opp_papers={opp_count}")
        fit_pts = min(30, fit_pts)

        pain_pts = min(20, len(own_pps) * 8)
        if own_pps:
            reasons.append(f"own_system_pain_points={len(own_pps)}")
        if has_ext_dep:
            pain_pts = min(25, pain_pts + 5)
            reasons.append("external_facility_dependence")

        timing_pts = 0
        purchased_penalty = 0
        for s in sigs:
            if s.is_already_purchased_or_awarded or s.signal_type == "procurement_or_award":
                purchased_penalty = max(purchased_penalty, 20)
                reasons.append("signal_purchased_or_awarded_penalty")
            elif s.signal_type == "new_lab_or_faculty":
                timing_pts = max(timing_pts, 24)
                reasons.append("new_lab_or_faculty_signal")
            elif s.signal_type == "facility_expansion":
                timing_pts = max(timing_pts, 22)
                reasons.append("facility_expansion_signal")
            elif s.signal_type == "grant_or_funding":
                timing_pts = max(timing_pts, 18)
                reasons.append("grant_or_funding_signal")
            elif s.signal_type == "research_programme":
                timing_pts = max(timing_pts, 14)
                reasons.append("research_programme_signal")
            else:
                timing_pts = max(timing_pts, 6)

        corr_pts = 0
        if recs and sigs:
            corr_pts += 10
            reasons.append("multi_source_corroboration")
        if len(recs) >= 2:
            corr_pts += 5
            reasons.append(f"multi_paper_account={len(recs)}")
        if ft_count:
            corr_pts += 3

        score = max(0, min(100, fit_pts + pain_pts + timing_pts + corr_pts - purchased_penalty))

        # Pick best lead researcher (prefer signal-matched or most frequent, fallback to first)
        rcounts: dict[str, int] = b["researcher_counts"]
        lead_res = max(rcounts, key=lambda k: rcounts[k]) if rcounts else ""

        ranked.append(
            RankedAccount(
                account_key=key,
                institution=b["institution"],
                lead_researcher=lead_res,
                researchers=b["researchers"][:10],
                paper_count=len(recs),
                full_text_papers=ft_count,
                own_system_pain_points=len(own_pps),
                product_match_count=pm_count,
                future_opportunity_papers=opp_count,
                commercial_signals=sigs,
                paper_titles=[r.title for r in recs[:6]],
                pain_point_summaries=own_pps[:6],
                materials=materials[:12],
                methods=methods[:10],
                funding_mentions=funding[:8],
                rank_score=score,
                rank_reasons=reasons,
            )
        )

    ranked.sort(key=lambda a: (a.rank_score, a.own_system_pain_points, a.paper_count), reverse=True)
    return ranked


def run_population_pipeline(
    *,
    product_key: str,
    paper_queries: list[str],
    signal_queries: list[str],
    out_dir: Path,
    country_code: str = "IN",
    from_date: str = "2023-01-01",
    per_page: int = 25,
    max_papers: int = 14,
    top_k: int = 4,
) -> dict[str, Any]:
    """Execute Milestone 3 end-to-end: paper intelligence + commercial signals -> rank -> selective investigate + validate."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env
    from app.research_harness.hermes_validator import _build_runtime, validate_candidate

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = PRODUCT_SPECS[product_key]

    # Stage 1: Population paper intelligence (abstract-first, optional OpenAlex content API)
    paper_res = run_paper_intelligence(
        product_key=product_key,
        queries=paper_queries,
        out_dir=out_dir / "paper_intel",
        country_code=country_code,
        from_date=from_date,
        per_page=per_page,
        max_papers=max_papers,
        batch_size=3,
        enable_full_text=True,
    )
    records = [PaperEvidenceRecord.model_validate(r) for r in paper_res.get("records", [])]

    # Stage 2: Commercial signal discovery via authenticated ParallelClient
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    search_budget = SharedSearchBudget(30, openalex_limit=10, provider_limit=20)
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=search_budget,
        max_retries=1,
        timeout=20,
    )

    raw_sig_hits: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    parallel_calls = 0
    parallel_failures = 0
    for sq in signal_queries:
        parallel_calls += 1
        words = [w for w in sq.strip().split() if w]
        q_short = " ".join(words[:5]) if len(words) >= 3 else f"{sq.strip()} India research"
        try:
            resp = parallel.search(
                {
                    "objective": sq,
                    "search_queries": (q_short,),
                    "mode": "fast",
                }
            )
            for h in resp.hits:
                if h.url in seen_urls:
                    continue
                seen_urls.add(h.url)
                raw_sig_hits.append(
                    {
                        "title": h.title,
                        "url": h.url,
                        "published_at": h.published_at,
                        "excerpts": list(h.excerpts[:2]),
                    }
                )
        except Exception:
            parallel_failures += 1

    AIAgent, registry = _init_hermes()
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    signal_tokens = 0
    signal_llm_calls = 0
    signals: list[CommercialSignal] = []
    if raw_sig_hits:
        hits_block = "\n\n".join(
            f"- title: {h['title']}\n  url: {h['url']}\n  published_at: {h['published_at']}\n  excerpts: {' | '.join(h['excerpts'])}"
            for h in raw_sig_hits[:18]
        )
        sig_agent = AIAgent(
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
        s_res = sig_agent.run_conversation(
            _SIGNAL_EXTRACT_PROMPT.format(
                manufacturer=spec["manufacturer"],
                family=spec["family"],
                product_summary=spec["summary"],
                hits_block=hits_block,
            )
        )
        signal_llm_calls += s_res.get("api_calls") or 0
        signal_tokens += s_res.get("total_tokens") or 0
        txt = str(s_res.get("final_response") or "")
        m = re.search(r"\[.*\]", txt, re.DOTALL)
        if m:
            try:
                arr = json.loads(m.group(0))
                for item in arr:
                    if isinstance(item, dict) and item.get("institution") and item.get("url"):
                        try:
                            signals.append(CommercialSignal.model_validate(item))
                        except Exception:
                            pass
            except json.JSONDecodeError:
                pass

    # Stage 3: Account aggregation & ranking
    ranked = aggregate_and_rank_accounts(records, signals)
    (out_dir / "ranked_accounts.json").write_text(
        json.dumps([a.model_dump(mode="json") for a in ranked], indent=2),
        encoding="utf-8",
    )

    # Stage 4: Selective deep investigation + independent validation on top-K accounts
    selected = [a for a in ranked if a.lead_researcher and a.institution != "Unknown Institution"][:top_k]
    inv_tokens = 0
    inv_calls = 0
    val_tokens = 0
    val_calls = 0
    validated_leads: list[dict[str, Any]] = []

    _, _, _, _, _, _, _, gateway = _build_runtime(out_dir)
    register_scientra_tools(registry, gateway)

    for acct in selected:
        seed_lines = [
            f"- Rank Score: {acct.rank_score}/100 ({', '.join(acct.rank_reasons)})",
            f"- Papers ({acct.paper_count}): {'; '.join(acct.paper_titles[:3])}",
        ]
        if acct.pain_point_summaries:
            seed_lines.append(f"- Own-system pain points: {'; '.join(acct.pain_point_summaries[:3])}")
        if acct.methods:
            seed_lines.append(f"- Methods/instruments observed: {', '.join(acct.methods[:5])}")
        if acct.commercial_signals:
            sig_txt = "; ".join(f"[{s.signal_type}] {s.summary} ({s.url})" for s in acct.commercial_signals[:3])
            seed_lines.append(f"- Commercial signals: {sig_txt}")

        inv_agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=8,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        inv_res = inv_agent.run_conversation(
            _SELECTIVE_INVESTIGATE_PROMPT.format(
                manufacturer=spec["manufacturer"],
                family=spec["family"],
                product_summary=spec["summary"],
                researcher=acct.lead_researcher,
                institution=acct.institution,
                seed_brief="\n".join(seed_lines),
            )
        )
        inv_calls += inv_res.get("api_calls") or 0
        inv_tokens += inv_res.get("total_tokens") or 0

        ckey = _candidate_key(acct.lead_researcher, acct.institution)
        v_res = validate_candidate(
            candidate_key=ckey,
            name=acct.lead_researcher,
            institution=acct.institution,
            product_key=product_key,
            prior_summary=str(inv_res.get("final_response") or "\n".join(seed_lines)),
            out_dir=out_dir,
            allow_reinvestigate=False,
        )
        val_calls += v_res.get("api_calls") or v_res.get("validator_api_calls") or 0
        val_tokens += v_res.get("total_tokens") or v_res.get("validator_tokens") or 0
        validated_leads.append(
            {
                "account_key": acct.account_key,
                "rank_score": acct.rank_score,
                "rank_reasons": acct.rank_reasons,
                "researcher": acct.lead_researcher,
                "institution": acct.institution,
                "investigation_tokens": inv_res.get("total_tokens") or 0,
                "validation": v_res,
            }
        )

    total_tokens = (
        int(paper_res.get("total_tokens") or 0)
        + signal_tokens
        + inv_tokens
        + val_tokens
    )
    report = {
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "paper_intel_summary": {k: v for k, v in paper_res.items() if k not in ("records", "accounts")},
        "parallel_calls": parallel_calls,
        "parallel_failures": parallel_failures,
        "signals_extracted": len(signals),
        "ranked_accounts_total": len(ranked),
        "selected_for_investigation": len(selected),
        "tokens": {
            "paper_intel_tokens": int(paper_res.get("total_tokens") or 0),
            "signal_tokens": signal_tokens,
            "investigation_tokens": inv_tokens,
            "validation_tokens": val_tokens,
            "total_tokens": total_tokens,
        },
        "llm_calls": {
            "paper_intel_calls": int(paper_res.get("llm_calls") or 0),
            "signal_calls": signal_llm_calls,
            "investigation_calls": inv_calls,
            "validation_calls": val_calls,
        },
        "validated_leads": validated_leads,
    }
    (out_dir / "population_pipeline_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report

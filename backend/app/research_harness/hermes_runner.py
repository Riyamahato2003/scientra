"""Autonomous two-phase Hermes + Scientra research runner (experimental)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)
_HERMES_ROOT = "/Users/devayushrout/.hermes/hermes-agent"
if _HERMES_ROOT not in sys.path:
    sys.path.insert(0, _HERMES_ROOT)
import hermes_bootstrap  # noqa: F401

from app.commercial.adaptive_qualification import qualify_commercial_observations
from app.cp5.evidence import Journal
from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
from app.discovery.providers import OpenAlexClient, ParallelClient
from app.foundation_activation.documents import extract_document
from app.research_harness.hermes_gateway import (
    ObservationStore,
    ScientraRetrievalGateway,
    TaskStore,
    _candidate_key,
    register_scientra_tools,
)
from app.research_harness.web import HermesProvider, Limits, WebResearch, public_url

PRODUCT_SPECS: dict[str, dict[str, str]] = {
    "korvus": {
        "manufacturer": "Korvus Technology",
        "family": "HEX Series",
        "summary": (
            "Korvus Technology HEX Series modular PVD systems: Fission magnetron sputtering "
            "(metals/dielectrics), thermal evaporation, mini e-beam evaporation, ORCA organic "
            "material deposition (50-600 C), RF substrate pre-cleaning/bias, and glovebox-integrated "
            "PVD for perovskite solar cells, solid-state/thin-film batteries, optical coatings, "
            "semiconductors, and new materials R&D."
        ),
    },
    "prevac_sputtering": {
        "manufacturer": "PREVAC",
        "family": "Sputtering Systems",
        "summary": (
            "PREVAC UHV/HV magnetron sputtering systems (RF/DC/pulsed-DC, multi-target co-sputtering, "
            "cluster/load-lock integration, substrate heating/bias, in-situ RHEED/ellipsometry) for "
            "oxide, nitride, spintronic, superconducting, optical, and semiconductor thin-film R&D."
        ),
    },
    "prevac_mbe": {
        "manufacturer": "PREVAC",
        "family": "MBE Systems",
        "summary": (
            "PREVAC Molecular Beam Epitaxy (MBE) UHV systems (effusion cells, e-beam evaporators, "
            "RHEED, cryo-shrouds, load-lock/UHV cluster transfer) for epitaxial III-V, 2D, topological, "
            "quantum, oxide, and nitride thin-film growth."
        ),
    },
}

DISCOVERY_LANES: list[tuple[str, str]] = [
    (
        "lane_new_faculty_non_tier1",
        "Find 8-10 recently appointed (2023-2026) EXPERIMENTAL Assistant Professors in India at NITs, "
        "IISERs, newer IITs (Tirupati, Palakkad, Jammu, Bhilai, Goa, Dharwad, Mandi, Ropar, Patna), "
        "central/state universities, or CSIR labs working on thin-film solar cells, perovskites, "
        "optical coatings, solid-state batteries, or thin-film devices requiring: {product_summary}.\n"
        "Avoid purely computational researchers. Use scientra_web_search and scientra_openalex_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
    (
        "lane_funded_programs",
        "Find 8-10 Indian experimental PIs with active 2024-2028 ANRF / SERB / DST-INSPIRE / DST-FIST / "
        "BRNS / CSIR / MNRE grants involving experimental thin-film deposition, sputtering, evaporation, "
        "OLED/organic electronics, or air-sensitive battery fabrication compatible with: {product_summary}.\n"
        "Use scientra_web_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
    (
        "lane_external_facility_and_papers",
        "Find 8-10 Indian experimental research groups publishing 2024-2026 papers using sputtered, "
        "thermally/e-beam evaporated, or epitaxial thin films (at universities, colleges, NITs, CSIR labs) "
        "who rely on external/shared deposition facilities or are expanding lab capability for: {product_summary}.\n"
        "Use scientra_openalex_search and scientra_web_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
]

EXPAND_LANE_PROMPT = (
    "Find 10 MORE distinct Indian experimental PIs (NOT in {exclude_names}) at regional universities, "
    "NITs, IISERs, CSIR institutes, or newer IITs with 2024-2026 experimental work or active grants "
    "aligned with: {product_summary}.\n"
    "Use scientra_web_search and scientra_openalex_search. "
    'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].'
)

INVESTIGATE_PROMPT = """Independently investigate ONE candidate for **{manufacturer} {family}** ({product_summary}):

Candidate: **{name}** — **{institution}** (seed: {seed_url})

Instructions:
1. Search & fetch official `.ac.in`/`.res.in` faculty/lab pages, active 2024-2028 grants, and 2023-2026 experimental publications (`scientra_web_search`, `scientra_openalex_search`, `scientra_fetch_source`, `scientra_read_source`). Never bypass access restrictions.
2. Establish:
   - `role_activity`: current official appointment & active experimental lab
   - `scientific_fit`: actual experimental deposition methods (`status="contradicted"` if computational/simulation-only)
   - `equipment_compatibility`: specific compatible {manufacturer} {family} configuration (or mismatch)
   - `funding`: active 2024-2028 grants / equipment allocation / purchasing pathway
   - `unmet_need`: explicit requirement, external/shared facility dependency, or new lab setup (never infer from missing website info alone)
   - `commercial_timing`: early-stage pre-procurement timing (tenders are NOT positive discovery signals)
   - `disqualifying_evidence`: search `"<Name>" "<Institute>" ("installed" OR "commissioned" OR "tender" OR "awarded" OR "Moorfield" OR "HHV" OR "Korvus" OR "PREVAC" OR "AJA")`. Set `status="disqualified"` ONLY if tied to this specific lab/opportunity; set `status="supported"` ONLY if clean search succeeded with no disqualifying acquisition; set `status="unresolved"` if search failed.
3. Call `scientra_record_observations_batch` with exact verbatim `quote`s from fetched `source_id`s.
4. Summarize briefly and stop."""


def _load_env(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def _init_hermes():
    os.environ["HERMES_API_TIMEOUT"] = "45"
    hermes_root = Path("/Users/devayushrout/.hermes/hermes-agent")
    if str(hermes_root) not in sys.path:
        sys.path.insert(0, str(hermes_root))
    import hermes_bootstrap  # noqa: F401
    from run_agent import AIAgent
    from tools.registry import registry

    if not getattr(AIAgent, "_scientra_patched", False):
        _orig_build = AIAgent._build_api_kwargs

        def _patched_build(self, api_messages, **kwargs):
            kw = _orig_build(self, api_messages, **kwargs)
            kw["timeout"] = 45.0
            if "tools" in kw and "reasoning_effort" not in kw:
                kw["reasoning_effort"] = "none"
            return kw

        AIAgent._build_api_kwargs = _patched_build
        AIAgent._scientra_patched = True
    return AIAgent, registry


def run_engine(
    *,
    mode: str,
    product_key: str,
    out_dir: Path,
    target_leads: int = 12,
    max_workers: int = 3,
    max_candidates: int = 30,
) -> dict[str, Any]:
    AIAgent, registry = _init_hermes()
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    spec = PRODUCT_SPECS[product_key]
    out_dir.mkdir(parents=True, exist_ok=True)
    journal_path = out_dir / "journal"
    if (journal_path / "events.jsonl").exists():
        # Resume mode: rehydrate sources from existing journal
        rehydrated: dict[str, dict] = {}
        for line in open(journal_path / "events.jsonl", encoding="utf-8"):
            ev = json.loads(line)
            if ev.get("kind") == "web_source":
                d = ev["data"]
                sid = d["source_id"]
                sha = d.get("original_sha256")
                text = ""
                if sha:
                    for ext in (".html", ".pdf"):
                        p = journal_path / "sources" / f"{sha}{ext}"
                        if p.exists():
                            doc = extract_document(p, source_url=d["url"])
                            text = "\n\n".join(f"[{pg.locator}]\n{pg.text}" for pg in doc.pages)
                            break
                rehydrated[sid] = {
                    "source_id": sid,
                    "url": d["url"],
                    "route": d["route"],
                    "retrieved_at": d["retrieved_at"],
                    "text": text,
                }

        class AppendJournal:
            def __init__(self, p: Path):
                self.path = p

            def event(self, kind: str, data: dict) -> None:
                with open(self.path / "events.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"kind": kind, "data": data}) + "\n")

        journal: Any = AppendJournal(journal_path)
    else:
        rehydrated = {}
        journal = Journal(journal_path)

    observations = ObservationStore(out_dir / "observations.json")
    tasks = TaskStore(out_dir / "tasks.json")
    direct_budget = SharedCallBudget(400)
    parallel_budget = SharedCallBudget(300)
    parallel_client = ParallelClient(api_key=scientra_env["PARALLEL_API_KEY"], budget=parallel_budget)
    provider = HermesProvider(Path("/Users/devayushrout/.hermes/hermes-agent"), "exa", authorized=True)

    def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str):
        if public_url(url) in web.denied:
            raise ValueError("restricted redirect target")
        return urllib_fetch_transport(url, timeout=timeout, max_bytes=max_bytes, pinned_ip=pinned_ip)

    direct = DirectFetcher(budget=direct_budget, max_bytes=8_000_000, max_redirects=3, transport=transport)
    search_budget = SharedSearchBudget(600, openalex_limit=250, provider_limit=350)
    alex = OpenAlexClient(budget=search_budget, max_retries=1, timeout=15)
    web = WebResearch(
        provider,
        journal,
        Limits(search=600, extract=80, direct=800),
        direct=direct,
        direct_attempts=lambda: direct_budget.snapshot().reserved,
        openalex_search=alex.search_works,
        openalex_limit=250,
        search_attempt_budget=search_budget,
        openalex_institution_country_code="IN",
        provider_search_limit=350,
    )
    web.sources.update(rehydrated)
    gateway = ScientraRetrievalGateway(
        web=web, journal=journal, observations=observations, parallel_client=parallel_client
    )
    register_scientra_tools(registry, gateway)

    def _run_agent(prompt: str, max_iters: int) -> dict[str, Any]:
        agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=max_iters,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        return agent.run_conversation(prompt)

    def _investigate_one(cand: dict[str, str]) -> None:
        name = cand["name"]
        inst = cand["institution"]
        seed = cand.get("seed_url", "")
        key = _candidate_key(name, inst)
        existing = tasks.ensure_task(key, name, inst)
        if existing["status"] == "completed":
            return
        tasks.mark_running(key)
        t0 = time.time()
        try:
            prompt = INVESTIGATE_PROMPT.format(
                manufacturer=spec["manufacturer"],
                family=spec["family"],
                product_summary=spec["summary"],
                name=name,
                institution=inst,
                seed_url=seed,
            )
            res = _run_agent(prompt, max_iters=22)
            tasks.mark_finished(
                key,
                status="completed" if res.get("completed") else "incomplete",
                api_calls=res.get("api_calls") or 0,
                total_tokens=res.get("total_tokens") or 0,
                prompt_tokens=res.get("prompt_tokens") or 0,
                completion_tokens=res.get("completion_tokens") or 0,
                elapsed_s=time.time() - t0,
                stop_reason="completed" if res.get("completed") else "max_iterations",
            )
        except Exception as exc:
            tasks.mark_finished(
                key,
                status="failed",
                api_calls=0,
                total_tokens=0,
                prompt_tokens=0,
                completion_tokens=0,
                elapsed_s=time.time() - t0,
                stop_reason="exception",
                error=f"{type(exc).__name__}: {exc}",
            )

    def _run_batch(cands: list[dict[str, str]]) -> None:
        pool = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futs = [(c, pool.submit(_investigate_one, c)) for c in cands]
            for c, fut in futs:
                try:
                    fut.result(timeout=210)
                except FuturesTimeout:
                    key = _candidate_key(c["name"], c["institution"])
                    tasks.mark_finished(
                        key,
                        status="incomplete",
                        api_calls=0,
                        total_tokens=0,
                        prompt_tokens=0,
                        completion_tokens=0,
                        elapsed_s=210.0,
                        stop_reason="worker_timeout_210s",
                    )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    t_start = time.time()
    discovery_tokens = 0
    try:
        if mode == "validate":
            seed_cands = [
                {"name": "Jitendra Kumar", "institution": "IIT Jodhpur", "seed_url": ""},
                {"name": "Monojit Bag", "institution": "IIT Roorkee", "seed_url": ""},
                {"name": "Dinesh Kabra", "institution": "IIT Bombay / NCPRE", "seed_url": ""},
                {"name": "Sesha Sai Behara", "institution": "IIT Gandhinagar", "seed_url": ""},
            ]
            _run_batch(seed_cands)
        else:
            # Phase C: Multi-lane discovery + dynamic expansion
            def _run_lane(lane_tuple: tuple[str, str]) -> list[dict[str, str]]:
                nonlocal discovery_tokens
                _, tmpl = lane_tuple
                res = _run_agent(tmpl.format(product_summary=spec["summary"]), max_iters=10)
                discovery_tokens += res.get("total_tokens") or 0
                txt = str(res.get("final_response") or "")
                m = re.search(r"\[.*\]", txt, re.DOTALL)
                if not m:
                    return []
                try:
                    rows = json.loads(m.group(0))
                    return [r for r in rows if isinstance(r, dict) and r.get("name") and r.get("institution")]
                except json.JSONDecodeError:
                    return []

            with ThreadPoolExecutor(max_workers=3) as pool:
                lane_lists = list(pool.map(_run_lane, DISCOVERY_LANES))

            dedup: dict[str, dict[str, str]] = {}
            for rows in lane_lists:
                for r in rows:
                    k = _candidate_key(str(r["name"]), str(r["institution"]))
                    if k not in dedup:
                        dedup[k] = {
                            "name": str(r["name"]).strip(),
                            "institution": str(r["institution"]).strip(),
                            "seed_url": str(r.get("seed_url") or ""),
                        }

            # Investigate initial discovered pool
            initial_batch = list(dedup.values())[:max_candidates]
            _run_batch(initial_batch)

            # Check yield; expand dynamically if < target_leads
            def _current_yield() -> int:
                cnt = 0
                for ck, cv in observations.candidates.items():
                    ass = qualify_commercial_observations(
                        candidate_key=ck,
                        name=cv["name"],
                        institution=cv["institution"],
                        observations=cv["observations"],
                        sources=web.sources,
                    )
                    if ass.disposition in ("qualified", "promising"):
                        cnt += 1
                return cnt

            if _current_yield() < target_leads and len(tasks.tasks) < max_candidates:
                excl = ", ".join(list(dedup.keys())[:25])
                res = _run_agent(
                    EXPAND_LANE_PROMPT.format(exclude_names=excl, product_summary=spec["summary"]),
                    max_iters=10,
                )
                discovery_tokens += res.get("total_tokens") or 0
                txt = str(res.get("final_response") or "")
                m = re.search(r"\[.*\]", txt, re.DOTALL)
                if m:
                    try:
                        extra = [
                            r
                            for r in json.loads(m.group(0))
                            if isinstance(r, dict) and r.get("name") and r.get("institution")
                        ]
                        new_batch = []
                        for r in extra:
                            k = _candidate_key(str(r["name"]), str(r["institution"]))
                            if k not in dedup and len(tasks.tasks) + len(new_batch) < max_candidates:
                                item = {
                                    "name": str(r["name"]).strip(),
                                    "institution": str(r["institution"]).strip(),
                                    "seed_url": str(r.get("seed_url") or ""),
                                }
                                dedup[k] = item
                                new_batch.append(item)
                        if new_batch:
                            _run_batch(new_batch)
                    except json.JSONDecodeError:
                        pass
    finally:
        provider.close()

    assessments = []
    for key, task in sorted(tasks.tasks.items()):
        cand = observations.candidates.get(
            key, {"name": task["name"], "institution": task["institution"], "observations": []}
        )
        ass = qualify_commercial_observations(
            candidate_key=key,
            name=cand["name"],
            institution=cand["institution"],
            observations=cand["observations"],
            sources=web.sources,
        )
        assessments.append(ass.model_dump(mode="json"))

    inv_tokens = sum(t["total_tokens"] for t in tasks.tasks.values())
    summary = {
        "mode": mode,
        "product": product_key,
        "elapsed_seconds": round(time.time() - t_start, 2),
        "investigated_candidates": len(tasks.tasks),
        "task_status_counts": dict(Counter(t["status"] for t in tasks.tasks.values())),
        "disposition_counts": dict(Counter(a["disposition"] for a in assessments)),
        "qualification_level_counts": dict(Counter(a["qualification_level"] for a in assessments)),
        "discovery_tokens": discovery_tokens,
        "investigation_tokens": inv_tokens,
        "total_tokens": discovery_tokens + inv_tokens,
        "archived_sources": len(web.sources),
        "gateway_stats": gateway.stats,
        "web_summary": web.summary(),
        "tasks": list(tasks.tasks.values()),
        "assessments": assessments,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["validate", "discover"], required=True)
    parser.add_argument("--product", choices=list(PRODUCT_SPECS), default="korvus")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--target-leads", type=int, default=12)
    parser.add_argument("--max-workers", type=int, default=3)
    parser.add_argument("--max-candidates", type=int, default=30)
    args = parser.parse_args()
    summary = run_engine(
        mode=args.mode,
        product_key=args.product,
        out_dir=Path(args.out_dir),
        target_leads=args.target_leads,
        max_workers=args.max_workers,
        max_candidates=args.max_candidates,
    )
    print(
        f"DONE mode={args.mode} product={args.product} elapsed={summary['elapsed_seconds']}s | "
        f"tasks={summary['task_status_counts']} | dispositions={summary['disposition_counts']} | "
        f"tokens={summary['total_tokens']} | sources={summary['archived_sources']}"
    )


if __name__ == "__main__":
    main()

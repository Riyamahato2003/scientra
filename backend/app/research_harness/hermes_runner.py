"""Autonomous two-phase Hermes + Scientra research runner (experimental)."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)
_HERMES_ROOT = "/Users/devayushrout/.hermes/hermes-agent"
if _HERMES_ROOT not in sys.path:
    sys.path.insert(0, _HERMES_ROOT)

from app.commercial.adaptive_qualification import qualify_commercial_observations
from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
from app.discovery.providers import OpenAlexClient
from app.foundation_activation.documents import extract_document
from app.research_harness.hermes_gateway import (
    ObservationStore,
    ScientraRetrievalGateway,
    TaskStore,
    _candidate_key,
    register_scientra_tools,
)
from app.research_harness.opportunity_models import DecisionJournalStore
from app.research_harness.web import KeenableTinyFishProvider, Limits, WebResearch, public_url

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


def _assessment_json_is_structured(text: str) -> bool:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return False
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return False
    required = {
        "researcher_name", "researcher_role", "institution", "research_programme",
        "relevant_publications", "materials_and_objectives", "existing_experimental_processes",
        "scientific_requirements_or_limitations", "acquisition_strategy", "recommended_sales_action",
    }
    return (
        isinstance(value, dict)
        and required.issubset(value)
        and bool(value.get("researcher_name"))
        and isinstance(value.get("relevant_publications"), list)
    )


def _run_protected_finalization(agent_class: Any, *, endpoint: str, api_key: str, model: str, prompt: str) -> dict[str, Any]:
    """Run one Hermes synthesis turn with no registered toolsets available."""
    finalizer = agent_class(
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
    return finalizer.run_conversation(prompt)


def _protected_finalization_prompt(evidence: dict[str, Any]) -> str:
    """Require the same top-level investigator contract consumed by dossier assembly."""
    return (
        "Convert the supplied partial investigation and retained evidence into the investigator JSON object consumed by Scientra. "
        "Do not search, browse, fetch, call tools, invent evidence, or claim that unfinished research is complete. "
        "Return one JSON object only, with these exact top-level keys: researcher_name, researcher_role, openalex_author_id, "
        "contact_info, laboratory, institution, previous_institution, relocation_detected, consortium_roles, research_programme, "
        "relevant_publications, materials_and_objectives, existing_experimental_processes, scientific_requirements_or_limitations, "
        "proposed_manufacturer_configuration, expected_experimental_benefits, alternative_approaches, technical_qualification, "
        "emerging_demand_hypothesis, existing_equipment_and_facility_access, incremental_equipment_rationale, "
        "funding_and_financial_pathway, commercial_timing, acquisition_strategy, recommended_sales_action. "
        "Use strings for narrative fields, a boolean for relocation_detected, an object for consortium_roles, and a list for relevant_publications. "
        "Do not wrap these fields inside researcher, assessment, opportunity_assessment, or another nested object. "
        "Preserve the partial evidence and remaining uncertainties in the appropriate narrative fields. "
        "Copy verified publication identity, DOI, author ID, affiliation, content_scope and passages only from verified_publications; "
        "keep abstract-only records labeled abstract_only and do not add methods or limitations absent from the supplied evidence. "
        "Evidence packet:\n" + json.dumps(evidence, ensure_ascii=False)
    )


def _finalize_when_needed(
    agent_class: Any,
    *,
    endpoint: str,
    api_key: str,
    model: str,
    prompt: str,
    research_completed: bool,
    research_response: str,
) -> tuple[dict[str, Any], str]:
    """Skip redundant synthesis and allow one no-tool repair for malformed output."""
    if research_completed and _assessment_json_is_structured(research_response):
        return {}, ""
    combined: dict[str, Any] = {"api_calls": 0, "total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0}
    last_result: dict[str, Any] = {}
    for attempt in range(2):
        bounded_prompt = prompt
        if attempt:
            bounded_prompt += (
                "\n\nThe previous finalization response did not match the required top-level JSON contract. "
                "Make one bounded correction from the evidence packet above. Return the dossier fields at the top level; "
                "do not wrap them in an assessment or researcher object. Do not call tools."
            )
        try:
            result = _run_protected_finalization(
                agent_class, endpoint=endpoint, api_key=api_key, model=model, prompt=bounded_prompt
            )
        except Exception as exc:
            if not last_result:
                return {}, f"{type(exc).__name__}: {exc}"
            return last_result, f"{type(exc).__name__}: {exc}"
        last_result = result
        for key in ("api_calls", "total_tokens", "prompt_tokens", "completion_tokens"):
            combined[key] += int(result.get(key) or 0)
        if _assessment_json_is_structured(str(result.get("final_response") or "")):
            successful = dict(result)
            successful.update(combined)
            return successful, ""
    last_result.update(combined)
    return last_result, "Malformed structured assessment after one bounded repair attempt."

DISCOVERY_LANES: list[tuple[str, str]] = [
    (
        "lane_new_faculty_and_labs",
        "Find 8-10 specific named Indian EXPERIMENTAL PIs (Assistant/Associate Professors appointed 2022-2026) "
        "or newly established laboratories at IITs, IISERs, NITs, IISc, central/state universities, or CSIR labs "
        "whose research programmes require: {product_summary}.\n"
        "Return ONLY individual named PIs (never group labels or students). Avoid purely computational researchers. "
        "Use scientra_web_search and scientra_openalex_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
    (
        "lane_funded_programmes",
        "Find 8-10 specific named Indian experimental PIs with active 2024-2028 ANRF / SERB CRG / PM-ECRG / "
        "National Quantum Mission (NQM) / MoE-STARS / DST-FIST / DRDO / BRNS / CSIR grants aligned with: {product_summary}.\n"
        "Return ONLY individual named PIs (never group labels). Use scientra_web_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
    (
        "lane_capability_and_facility_gaps",
        "Find 8-10 specific named Indian experimental PIs expanding capabilities or relying on external/shared "
        "institutional facilities (e.g., CIF/CRF/nano-centres) for work aligned with: {product_summary}.\n"
        "Return ONLY individual named PIs (never generic user-group labels). "
        "Use scientra_web_search and scientra_openalex_search. "
        'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].',
    ),
]

EXPAND_LANE_PROMPT = (
    "Find 10 MORE distinct named Indian experimental PIs (NOT in {exclude_names}) with demand signals "
    "(new faculty lab, active 2024-2028 grant, or shared-facility/capability expansion) aligned with: {product_summary}.\n"
    "Return ONLY individual named PIs. Use scientra_web_search and scientra_openalex_search. "
    'Return ONLY a JSON array: [{{"name": "...", "institution": "...", "seed_url": "..."}}].'
)

SCREEN_PROMPT = """Lightweight Stage-1 screening for **{manufacturer} {family}** ({product_summary}):
Candidate: **{name}** — **{institution}** (seed: {seed_url})

Run AT MOST 2 searches (`scientra_web_search` and/or `scientra_openalex_search`).
Distinguish AFFIRMATIVE mismatch from incomplete search:
- Return `"verdict": "reject"` ONLY if affirmative evidence shows {name} is purely computational/DFT/theory-only, a student/postdoc/non-PI, or in an unrelated clinical/biological field.
- Return `"verdict": "pass"` if experimental PI fit is confirmed.
- Return `"verdict": "uncertain"` if 2 searches do not surface enough evidence (do NOT reject a relevant PI due to sparse search results).

Return ONLY a JSON object:
{{"verdict": "pass" | "uncertain" | "reject", "reason": "<concise 1-sentence reason>"}}"""

INVESTIGATE_PROMPT = """Independently investigate ONE candidate for **{manufacturer} {family}** ({product_summary}):

Candidate: **{name}** — **{institution}** (seed: {seed_url})

Instructions:
1. Choose the strongest starting point (official `.ac.in`/`.res.in` faculty/lab pages, active 2024-2028 grants, new lab setup, shared-facility context, or experimental publications) using `scientra_web_search`, `scientra_openalex_search`, `scientra_fetch_source`, and `scientra_read_source` (use `keywords` to keep reads compact). Never bypass access restrictions.
2. Investigate commercially (existing institutional/shared equipment is relevant context, NOT an automatic disqualification; allow defensible commercial inferences clearly separated from verified facts; do NOT require explicit tenders or treat tenders as positive signals):
   - `role_activity`: official appointment & active experimental lab
   - `scientific_fit`: experimental methods (`status="contradicted"` if computational/theory-only)
   - `equipment_compatibility`: why {manufacturer} {family} is scientifically relevant
   - `funding`: credible financial & institutional capacity / purchasing pathway
   - `unmet_need`: specific reason the account could need additional equipment (new lab, shared-facility bottleneck, capability transition/expansion)
   - `commercial_timing`: why now (early-stage pre-procurement timing)
   - `relocation`: direct-source evidence that this researcher moved from a prior institution to the current one; quote the exact passage and do not infer equipment need from the move
   - `disqualifying_evidence`: verify whether the opportunity has already been satisfied (recent lab-specific installation/award of an equivalent system). Set `status="disqualified"` ONLY if already satisfied; `status="supported"` if clean check completed; `status="unresolved"` if search failed.
3. As soon as any primary-source page establishes a material fact, immediately call `scientra_record_observations_batch` with that fact and an exact verbatim `quote` from its fetched `source_id`. Do not defer recording until the end. Record supported, contradicted, and unresolved checks as they are established; a failed or blocked fetch is not evidence about the underlying claim.
4. Do not repeat a search objective or refetch/read a source already captured unless a specific unresolved question requires it. Stop when the principal equipment-gap and buying-timing questions are answered or when two targeted checks fail to resolve them. Do not keep searching to fill every sales-brief field.
5. After each materially new decision, call `scientra_record_decision` with the evidence obtained, remaining uncertainty, and next question. If the central question is resolved or no useful next check remains, choose `terminate` and finish.
6. End with a concise 7-point sales brief (Relevance, Need, Why Now, Financial/Institutional Capacity, Existing Equipment, Not Already Satisfied, Practical Next Sales Action), distinguishing verified facts from commercial inferences."""


def _load_env(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def _init_hermes(progress_path: Path | None = None):
    import glob
    import socket
    import types

    os.environ["HERMES_API_TIMEOUT"] = "45"
    hermes_root = Path("/Users/devayushrout/.hermes/hermes-agent")
    if str(hermes_root) not in sys.path:
        sys.path.insert(0, str(hermes_root))
    for sp in glob.glob("/Users/devayushrout/.hermes/installs/*/environments/*/venv/lib/python*/site-packages"):
        if sp not in sys.path:
            sys.path.append(sp)
    if "hermes_bootstrap" not in sys.modules:
        hb = types.ModuleType("hermes_bootstrap")
        hb._happy_eyeballs_create_connection = socket.create_connection  # type: ignore[attr-defined]
        hb.apply_windows_utf8_bootstrap = lambda: None  # type: ignore[attr-defined]
        sys.modules["hermes_bootstrap"] = hb
    from run_agent import AIAgent
    from tools.registry import registry

    if not getattr(AIAgent, "_scientra_patched", False):
        _orig_build = AIAgent._build_api_kwargs

        def _patched_build(self, api_messages, **kwargs):
            kw = _orig_build(self, api_messages, **kwargs)
            kw["timeout"] = 45.0
            if "tools" in kw and "reasoning_effort" not in kw:
                kw["reasoning_effort"] = "none"
            pp = getattr(self, "_scientra_progress_path", None)
            if pp is not None:
                try:
                    progress = {}
                    if pp.exists():
                        try:
                            saved = json.loads(pp.read_text(encoding="utf-8"))
                            if isinstance(saved, dict):
                                progress = saved
                        except (OSError, json.JSONDecodeError):
                            pass
                    progress.update(
                        {
                            "pid": os.getpid(),
                            "api_calls": getattr(self, "session_api_calls", 0),
                            "total_tokens": getattr(self, "session_total_tokens", 0),
                            "prompt_tokens": getattr(self, "session_prompt_tokens", 0),
                            "completion_tokens": getattr(self, "session_output_tokens", 0),
                            "updated_at": time.time(),
                        }
                    )
                    tmp = pp.with_suffix(".tmp")
                    tmp.write_text(json.dumps(progress), encoding="utf-8")
                    tmp.replace(pp)
                except OSError:
                    pass
            return kw

        AIAgent._build_api_kwargs = _patched_build
        AIAgent._scientra_patched = True
    return AIAgent, registry


def _rehydrate_sources(journal_path: Path) -> dict[str, dict]:
    rehydrated: dict[str, dict] = {}
    events_file = journal_path / "events.jsonl"
    if not events_file.exists():
        return rehydrated
    for line in open(events_file, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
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
                "historical_snapshot_date": d.get("historical_snapshot_date"),
                "historical_snapshot_verified": bool(d.get("historical_snapshot_verified")),
                "public_availability_date": d.get("public_availability_date"),
                "public_availability_verified": bool(d.get("public_availability_verified")),
                "availability_proof": d.get("availability_proof"),
                "retained_sha256": d.get("retained_sha256"),
                "original_sha256": d.get("original_sha256"),
                "truncated": bool(d.get("truncated")),
            }
    return rehydrated


class _LockedAppendJournal:
    def __init__(self, p: Path):
        self.path = p

    def event(self, kind: str, data: dict) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        events_file = self.path / "events.jsonl"
        lock_file = self.path / "events.lock"
        with open(lock_file, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                with open(events_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"kind": kind, "data": data}) + "\n")
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _build_runtime(
    out_dir: Path,
    *,
    before_date: str | None = None,
    current_opportunity_id: str = "",
    progress_path: Path | None = None,
):
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    out_dir.mkdir(parents=True, exist_ok=True)
    journal_path = out_dir / "journal"
    (journal_path / "sources").mkdir(parents=True, exist_ok=True)
    rehydrated = _rehydrate_sources(journal_path) if (journal_path / "events.jsonl").exists() else {}
    journal: Any = _LockedAppendJournal(journal_path)

    observations = ObservationStore(out_dir / "observations.json")
    tasks = TaskStore(out_dir / "tasks.json")
    decision_journal = DecisionJournalStore(out_dir / "decision_journal.json")
    excluded_log_path = out_dir / "excluded_sources.jsonl"
    direct_budget = SharedCallBudget(800, state_path=out_dir / "direct_fetch_budget.json")
    search_budget = SharedSearchBudget(
        600,
        openalex_limit=250,
        provider_limit=350,
        state_path=out_dir / "shared_search_budget.json",
    )
    tinyfish_search_budget = SharedCallBudget(
        25, state_path=out_dir / "tinyfish_search_budget.json"
    )
    managed_fetch_budget = SharedCallBudget(
        80, state_path=out_dir / "managed_fetch_budget.json"
    )
    provider = KeenableTinyFishProvider(
        scientra_env["KEENABLE_API_KEY"],
        "" if os.environ.get("SCIENTRA_DISABLE_TINYFISH") == "1" else scientra_env.get("TINYFISH_API_KEY", ""),
        journal=journal,
        search_budget=search_budget,
        tinyfish_search_budget=tinyfish_search_budget,
        fetch_budget=managed_fetch_budget,
    )

    def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str):
        if public_url(url) in web.denied:
            raise ValueError("restricted redirect target")
        return urllib_fetch_transport(url, timeout=timeout, max_bytes=max_bytes, pinned_ip=pinned_ip)

    direct = DirectFetcher(budget=direct_budget, max_bytes=8_000_000, max_redirects=3, transport=transport)
    alex = OpenAlexClient(
        budget=search_budget,
        api_key=scientra_env.get("OPENALEX_API_KEY"),
        max_retries=1,
        timeout=15,
    )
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
        historical_availability_manifest_path=out_dir / "historical_availability_manifest.json",
    )
    web.sources.update(rehydrated)
    gateway = ScientraRetrievalGateway(
        web=web,
        journal=journal,
        observations=observations,
        parallel_client=None,
        before_date=before_date,
        openalex_client=alex,
        decision_journal=decision_journal,
        excluded_log_path=excluded_log_path,
        current_opportunity_id=current_opportunity_id,
        progress_path=progress_path,
        archive_budget_path=out_dir / "archive_lookup_budget.json",
        parallel_circuit_path=out_dir / "provider_circuit_state.json",
    )
    gateway._persist_progress()
    return endpoint, api_key, model, observations, tasks, provider, web, gateway


def run_worker_subprocess(spec_path: Path) -> None:
    cfg = json.loads(spec_path.read_text(encoding="utf-8"))
    out_dir = Path(cfg["out_dir"])
    stage = cfg["stage"]
    cand = cfg["candidate"]
    product_key = cfg["product_key"]
    before_date = cfg.get("before_date")
    current_opportunity_id = str(cfg.get("opportunity_id") or "")
    max_iters = int(cfg["max_iters"])
    progress_path = Path(cfg["progress_path"])
    result_path = Path(cfg["result_path"])

    AIAgent, registry = _init_hermes(progress_path)
    endpoint, api_key, model, observations, _, provider, _, gateway = _build_runtime(
        out_dir,
        before_date=before_date,
        current_opportunity_id=current_opportunity_id,
        progress_path=progress_path,
    )
    register_scientra_tools(registry, gateway)
    spec = PRODUCT_SPECS.get(product_key, {"manufacturer": product_key, "family": product_key, "summary": ""})
    if cfg.get("custom_prompt"):
        prompt = str(cfg["custom_prompt"])
    else:
        prompt_tmpl = SCREEN_PROMPT if stage == "screen" else INVESTIGATE_PROMPT
        prompt = prompt_tmpl.format(
            manufacturer=spec["manufacturer"],
            family=spec["family"],
            product_summary=cfg.get("product_summary") or spec["summary"],
            name=cand["name"],
            institution=cand["institution"],
            seed_url=cand.get("seed_url", ""),
        )
    if before_date and stage == "investigate":
        prompt += (
            f"\n\nHISTORICAL BENCHMARK CUTOFF ({before_date}): Use ONLY evidence dated on or before {before_date}. "
            f"Do NOT cite or quote any papers, grants, awards, or tenders dated after {before_date} — post-cutoff observations are rejected."
        )
    t0 = time.time()
    try:
        research_iterations = max(1, max_iters - 2) if stage == "investigate" else max_iters
        agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=research_iterations,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        agent._scientra_progress_path = progress_path
        res = agent.run_conversation(prompt)
        research_completed = bool(res.get("completed"))
        synthesis: dict[str, Any] = {}
        synthesis_error = ""
        research_response = str(res.get("final_response") or "")
        valid_completed_assessment = research_completed and _assessment_json_is_structured(research_response)
        if stage == "investigate":
            observations._load()
            opportunity = observations.by_opportunity.get(current_opportunity_id, {})
            evidence = {
                "researcher": cand.get("name"),
                "institution": cand.get("institution"),
                "research_response": str(res.get("final_response") or "")[:12000],
                "verified_publications": opportunity.get("scientific_publications", []),
                "quote_backed_observations": opportunity.get("observations", []),
            }
            synthesis_prompt = _protected_finalization_prompt(evidence)
            # Keep the investigator response and durable tool evidence available
            # even when the bounded synthesis call fails.
            synthesis, synthesis_error = _finalize_when_needed(
                AIAgent, endpoint=endpoint, api_key=api_key, model=model, prompt=synthesis_prompt,
                research_completed=research_completed, research_response=research_response,
            )
        synthesized_assessment = _assessment_json_is_structured(str(synthesis.get("final_response") or ""))
        assessment_response = str(synthesis.get("final_response") or research_response)
        finalization_status = (
            "already_completed" if valid_completed_assessment
            else "synthesized_partial" if synthesized_assessment and not research_completed
            else "completed" if synthesized_assessment
            else "structured_output_failure" if stage == "investigate"
            else "not_applicable"
        )
        out = {
            "completed": research_completed,
            "research_completed": research_completed,
            "synthesis_completed": synthesized_assessment or valid_completed_assessment,
            "synthesis_status": (
                "already_completed" if valid_completed_assessment
                else "synthesized_partial" if synthesized_assessment and not research_completed
                else "completed" if synthesized_assessment
                else "failed" if synthesis_error or (stage == "investigate")
                else "not_applicable"
            ),
            "synthesis_error": synthesis_error,
            "finalization_status": finalization_status,
            "research_final_response": str(res.get("final_response") or ""),
            "final_response": assessment_response,
            "api_calls": int(res.get("api_calls") or 0) + int(synthesis.get("api_calls") or 0),
            "total_tokens": int(res.get("total_tokens") or 0) + int(synthesis.get("total_tokens") or 0),
            "prompt_tokens": int(res.get("prompt_tokens") or 0) + int(synthesis.get("prompt_tokens") or 0),
            "completion_tokens": int(res.get("completion_tokens") or 0) + int(synthesis.get("completion_tokens") or 0),
            "elapsed_s": round(time.time() - t0, 2),
            "gateway_stats": gateway.stats,
            "provider_stats": provider.stats,
            "error": None,
        }
    except Exception as exc:
        out = {
            "completed": False,
            "final_response": "",
            "api_calls": 0,
            "total_tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "elapsed_s": round(time.time() - t0, 2),
            "gateway_stats": gateway.stats,
            "provider_stats": provider.stats,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        provider.close()
    result_path.write_text(json.dumps(out), encoding="utf-8")


def run_validator_subprocess(spec_path: Path) -> None:
    """Run one independent validator request in an isolated worker process."""
    cfg = json.loads(spec_path.read_text(encoding="utf-8"))
    from app.research_harness.hermes_validator import validate_candidate

    args = dict(cfg["validation_args"])
    args["out_dir"] = Path(args["out_dir"])
    result = validate_candidate(**args)
    result_path = Path(cfg["result_path"])
    tmp = result_path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    tmp.replace(result_path)


def run_engine(
    *,
    mode: str,
    product_key: str,
    out_dir: Path,
    target_leads: int = 12,
    max_workers: int = 3,
    max_candidates: int = 30,
    worker_timeout: float = 150.0,
    before_date: str | None = None,
    candidates_override: list[dict[str, str]] | None = None,
    skip_screen: bool = False,
) -> dict[str, Any]:
    AIAgent, registry = _init_hermes()
    endpoint, api_key, model, observations, tasks, provider, web, gateway = _build_runtime(
        out_dir, before_date=before_date
    )
    register_scientra_tools(registry, gateway)
    spec = PRODUCT_SPECS[product_key]
    worker_dir = out_dir / "workers"
    worker_dir.mkdir(parents=True, exist_ok=True)
    aggregated_gateway_stats: dict[str, int] = dict(gateway.stats)
    aggregated_provider_stats: dict[str, dict[str, int]] = {
        name: dict(values) for name, values in provider.stats.items()
    }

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

    def _run_subprocess_stage(cands: list[dict[str, str]], *, stage: str, max_iters: int, timeout_s: float) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        queue = list(cands)
        active: list[tuple[dict[str, str], str, subprocess.Popen, float, Path, Path, Path]] = []

        def _launch(c: dict[str, str]) -> None:
            key = _candidate_key(c["name"], c["institution"])
            if stage == "investigate":
                existing = tasks.ensure_task(key, c["name"], c["institution"])
                if existing["status"] in ("completed", "screen_rejected"):
                    return
                tasks.mark_running(key)
            else:
                tasks.ensure_task(key, c["name"], c["institution"])
            spec_p = worker_dir / f"{key}.{stage}.spec.json"
            prog_p = worker_dir / f"{key}.{stage}.progress.json"
            res_p = worker_dir / f"{key}.{stage}.result.json"
            for p in (prog_p, res_p):
                if p.exists():
                    p.unlink()
            spec_p.write_text(
                json.dumps(
                    {
                        "out_dir": str(out_dir),
                        "stage": stage,
                        "candidate": c,
                        "product_key": product_key,
                        "before_date": before_date,
                        "max_iters": max_iters,
                        "progress_path": str(prog_p),
                        "result_path": str(res_p),
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker-json", str(spec_p)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            active.append((c, key, proc, time.monotonic(), prog_p, res_p, spec_p))

        while queue or active:
            while queue and len(active) < max_workers:
                _launch(queue.pop(0))
            still_active = []
            for c, key, proc, started, prog_p, res_p, spec_p in active:
                rc = proc.poll()
                elapsed = time.monotonic() - started
                if rc is None and elapsed <= timeout_s:
                    still_active.append((c, key, proc, started, prog_p, res_p, spec_p))
                    continue
                terminated_pid: int | None = None
                if rc is None:
                    terminated_pid = proc.pid
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                res_data: dict[str, Any] = {}
                if res_p.exists():
                    try:
                        res_data = json.loads(res_p.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        pass
                elif prog_p.exists():
                    try:
                        res_data = json.loads(prog_p.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        pass
                for gk, gv in (res_data.get("gateway_stats") or {}).items():
                    aggregated_gateway_stats[gk] = aggregated_gateway_stats.get(gk, 0) + int(gv)
                for provider_key, counters in (res_data.get("provider_stats") or {}).items():
                    if provider_key not in aggregated_provider_stats:
                        aggregated_provider_stats[provider_key] = {}
                    for counter, value in counters.items():
                        aggregated_provider_stats[provider_key][counter] = (
                            aggregated_provider_stats[provider_key].get(counter, 0) + int(value)
                        )
                results[key] = res_data
                if stage == "screen":
                    verdict = "pass"
                    reason = ""
                    m = re.search(r"\{.*\}", str(res_data.get("final_response") or ""), re.DOTALL)
                    if m:
                        try:
                            parsed = json.loads(m.group(0))
                            verdict = str(parsed.get("verdict") or "pass").lower()
                            reason = str(parsed.get("reason") or "")
                        except json.JSONDecodeError:
                            pass
                    results[key]["verdict"] = verdict
                    results[key]["reason"] = reason
                    if verdict == "reject":
                        tasks.mark_finished(
                            key,
                            status="screen_rejected",
                            api_calls=int(res_data.get("api_calls") or 0),
                            total_tokens=int(res_data.get("total_tokens") or 0),
                            prompt_tokens=int(res_data.get("prompt_tokens") or 0),
                            completion_tokens=int(res_data.get("completion_tokens") or 0),
                            elapsed_s=round(elapsed, 2),
                            stop_reason="screen_rejected",
                            error=reason[:200],
                            terminated_pid=terminated_pid,
                        )
                    else:
                        # Reconcile screening tokens into task even when passing
                        with tasks._locked():
                            t = tasks.tasks[key]
                            t["api_calls"] += int(res_data.get("api_calls") or 0)
                            t["total_tokens"] += int(res_data.get("total_tokens") or 0)
                            t["prompt_tokens"] += int(res_data.get("prompt_tokens") or 0)
                            t["completion_tokens"] += int(res_data.get("completion_tokens") or 0)
                            t["elapsed_s"] = round(t["elapsed_s"] + elapsed, 2)
                            tasks._save()
                else:
                    if terminated_pid is not None:
                        st = "incomplete"
                        sr = "worker_killed_timeout"
                    elif res_data.get("error"):
                        st = "failed"
                        sr = "exception"
                    elif res_data.get("completed"):
                        st = "completed"
                        sr = "completed"
                    else:
                        st = "incomplete"
                        sr = "max_iterations"
                    tasks.mark_finished(
                        key,
                        status=st,  # type: ignore[arg-type]
                        api_calls=int(res_data.get("api_calls") or 0),
                        total_tokens=int(res_data.get("total_tokens") or 0),
                        prompt_tokens=int(res_data.get("prompt_tokens") or 0),
                        completion_tokens=int(res_data.get("completion_tokens") or 0),
                        elapsed_s=round(elapsed, 2),
                        stop_reason=sr,
                        error=res_data.get("error"),
                        terminated_pid=terminated_pid,
                    )
            active = still_active
            if active:
                time.sleep(0.3)
        return results

    def _run_batch(cands: list[dict[str, str]]) -> None:
        if not skip_screen:
            to_screen = [
                c for c in cands
                if tasks.ensure_task(_candidate_key(c["name"], c["institution"]), c["name"], c["institution"])["status"] == "pending"
            ]
            if to_screen:
                screen_res = _run_subprocess_stage(to_screen, stage="screen", max_iters=5, timeout_s=50.0)
                cands = [
                    c for c in cands
                    if screen_res.get(_candidate_key(c["name"], c["institution"]), {}).get("verdict") != "reject"
                ]
        if cands:
            _run_subprocess_stage(cands, stage="investigate", max_iters=18, timeout_s=worker_timeout)

    t_start = time.time()
    discovery_tokens = 0
    try:
        if mode == "validate":
            seed_cands = candidates_override or [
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
                res = _run_agent(tmpl.format(product_summary=spec["summary"]), max_iters=8)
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

            lane_pool = ThreadPoolExecutor(max_workers=3)
            lane_lists: list[list[dict[str, str]]] = []
            try:
                lane_futs = [lane_pool.submit(_run_lane, lane) for lane in DISCOVERY_LANES]
                for lf in lane_futs:
                    try:
                        lane_lists.append(lf.result(timeout=130))
                    except Exception:
                        lane_lists.append([])
            finally:
                lane_pool.shutdown(wait=False, cancel_futures=True)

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

    tasks._load()
    observations._load()
    all_sources = {**web.sources, **_rehydrate_sources(out_dir / "journal")}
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
            sources=all_sources,
        )
        assessments.append(ass.model_dump(mode="json"))

    inv_tokens = sum(t["total_tokens"] for t in tasks.tasks.values())
    summary = {
        "mode": mode,
        "product": product_key,
        "before_date": before_date,
        "elapsed_seconds": round(time.time() - t_start, 2),
        "investigated_candidates": len(tasks.tasks),
        "task_status_counts": dict(Counter(t["status"] for t in tasks.tasks.values())),
        "disposition_counts": dict(Counter(a["disposition"] for a in assessments)),
        "qualification_level_counts": dict(Counter(a["qualification_level"] for a in assessments)),
        "discovery_tokens": discovery_tokens,
        "investigation_tokens": inv_tokens,
        "total_tokens": discovery_tokens + inv_tokens,
        "archived_sources": len(all_sources),
        "gateway_stats": aggregated_gateway_stats,
        "provider_stats": aggregated_provider_stats,
        "web_summary": web.summary(),
        "tasks": list(tasks.tasks.values()),
        "assessments": assessments,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-json", default=None)
    parser.add_argument("--validator-json", default=None)
    parser.add_argument("--mode", choices=["validate", "discover"], default="validate")
    parser.add_argument("--product", choices=list(PRODUCT_SPECS), default="korvus")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--target-leads", type=int, default=12)
    parser.add_argument("--max-workers", type=int, default=3)
    parser.add_argument("--max-candidates", type=int, default=30)
    parser.add_argument("--worker-timeout", type=float, default=150.0)
    parser.add_argument("--before-date", default=None)
    parser.add_argument("--candidates-json", default=None)
    parser.add_argument("--skip-screen", action="store_true")
    args = parser.parse_args()
    if args.worker_json:
        run_worker_subprocess(Path(args.worker_json))
        return
    if args.validator_json:
        run_validator_subprocess(Path(args.validator_json))
        return
    if not args.out_dir:
        parser.error("--out-dir is required unless --worker-json is set")
    cands_override = None
    if args.candidates_json:
        cands_override = json.loads(Path(args.candidates_json).read_text(encoding="utf-8"))
    summary = run_engine(
        mode=args.mode,
        product_key=args.product,
        out_dir=Path(args.out_dir),
        target_leads=args.target_leads,
        max_workers=args.max_workers,
        max_candidates=args.max_candidates,
        worker_timeout=args.worker_timeout,
        before_date=args.before_date,
        candidates_override=cands_override,
        skip_screen=args.skip_screen,
    )
    print(
        f"DONE mode={args.mode} product={args.product} elapsed={summary['elapsed_seconds']}s | "
        f"tasks={summary['task_status_counts']} | dispositions={summary['disposition_counts']} | "
        f"tokens={summary['total_tokens']} | sources={summary['archived_sources']}"
    )


if __name__ == "__main__":
    main()

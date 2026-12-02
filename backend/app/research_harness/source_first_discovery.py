"""Source-first primary register & programme discovery for Scientra (Milestone 5A)."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
from app.discovery.providers import ParallelClient
from app.foundation_activation.documents import extract_document


class ProjectRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigator: str = ""
    laboratory: str = ""
    institution: str
    project_objective: str
    funding_agency: str = ""
    amount: str = ""
    sanction_date: str = ""
    project_duration: str = ""
    experimental_requirements: str = ""
    matched_product_capability: str = ""
    creates_future_equipment_need: bool = False
    equipment_need_rationale: str = ""
    is_already_purchased_or_awarded: bool = False
    signal_type: Literal[
        "new_lab_or_faculty",
        "grant_or_funding",
        "facility_expansion",
        "research_programme",
        "procurement_or_award",
        "other",
    ] = "grant_or_funding"
    source_url: str


_REGISTER_EXTRACT_PROMPT = """You are a senior scientific instrumentation commercial analyst evaluating **{manufacturer} {family}** ({product_summary}).

Below are primary source documents (university sponsored-research registers, DST-FIST/ANRF/SERB lists, national lab announcements, or new-faculty/cleanroom pages).
Extract **multiple relevant recent projects / lab developments** (especially 2024–2026) that involve thin-film deposition, perovskites, solar cells, batteries, OLEDs, semiconductors, nanomaterials, cleanrooms, or gloveboxes.

CRITICAL ATTRIBUTION RULES:
- **Exact attribution only:** Extract `investigator` and `laboratory` ONLY if explicitly stated for that specific project/lab in the source. If a project lists a coordinator/PI, record that exact name. If not stated, leave `investigator` as `""` — NEVER guess or transfer a researcher from another lab!
- **Experimental requirements:** State what experiments the researchers plan to perform and whether they match {manufacturer} {family} capabilities.
- **No inflation:** Set `creates_future_equipment_need=true` ONLY when the project/lab development plausibly requires new or expanded deposition/PVD capability (e.g., new lab setup, cleanroom/glovebox expansion, thin-film device fabrication programme without existing equivalent dedicated tool).
- **Disqualifiers:** Set `is_already_purchased_or_awarded=true` and `signal_type="procurement_or_award"` if the source reports an already-installed equivalent system or an awarded PO/tender for that specific lab.

Return ONLY a JSON array of objects:
[
  {{
    "investigator": "...",
    "laboratory": "...",
    "institution": "...",
    "project_objective": "...",
    "funding_agency": "...",
    "amount": "...",
    "sanction_date": "...",
    "project_duration": "...",
    "experimental_requirements": "...",
    "matched_product_capability": "...",
    "creates_future_equipment_need": true,
    "equipment_need_rationale": "...",
    "is_already_purchased_or_awarded": false,
    "signal_type": "grant_or_funding|facility_expansion|new_lab_or_faculty|research_programme|procurement_or_award|other",
    "source_url": "..."
  }}
]

### Primary Sources
{sources_block}"""


def _score_register_url(url: str, title: str) -> int:
    blob = f"{url} {title}".lower()
    score = 0
    for kw, pts in (
        ("sponsored-research", 5),
        ("r-d-projects", 5),
        ("funded-projects", 5),
        ("dst-fist", 5),
        ("anrf", 4),
        ("serb", 4),
        ("cleanroom", 4),
        ("annual-report", 4),
        ("projects", 3),
        ("faculty", 2),
        ("csir", 3),
        ("arci", 3),
        ("cecri", 3),
        ("npl", 3),
        ("ac.in", 2),
        ("res.in", 2),
    ):
        if kw in blob:
            score += pts
    if any(bad in blob for bad in ("indiamart", "linkedin.com", "youtube.com", "facebook.com")):
        score -= 10
    return score


def run_source_first_discovery(
    *,
    product_key: str,
    register_queries: list[str],
    out_dir: Path,
    max_sources: int = 12,
    batch_size: int = 2,
) -> dict[str, Any]:
    """Discover primary research registers/announcements, fetch full documents, and batch-extract ProjectRecords."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    sources_dir = out_dir / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)

    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    spec = PRODUCT_SPECS[product_key]

    search_budget = SharedSearchBudget(40, openalex_limit=5, provider_limit=35)
    direct_budget = SharedCallBudget(max_sources * 2 + 10)
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=search_budget,
        max_retries=1,
        timeout=20,
    )
    direct = DirectFetcher(
        budget=direct_budget,
        max_bytes=8_000_000,
        max_redirects=3,
        transport=urllib_fetch_transport,
    )

    candidates: dict[str, dict[str, Any]] = {}
    parallel_calls = 0
    parallel_failures = 0
    for q in register_queries:
        parallel_calls += 1
        words = [w for w in q.strip().split() if w]
        q_short = " ".join(words[:5]) if len(words) >= 3 else f"{q.strip()} India projects"
        try:
            resp = parallel.search({"objective": q, "search_queries": (q_short,), "mode": "fast"})
            for h in resp.hits:
                if h.url not in candidates:
                    candidates[h.url] = {
                        "url": h.url,
                        "title": h.title,
                        "published_at": h.published_at,
                        "excerpts": list(h.excerpts[:2]),
                        "score": _score_register_url(h.url, h.title),
                    }
        except Exception:
            parallel_failures += 1

    ranked_urls = sorted(candidates.values(), key=lambda x: x["score"], reverse=True)[:max_sources]

    # Fetch full primary source documents (DirectFetcher -> extract_document, fallback to Parallel.extract or excerpts)
    fetched_docs: list[dict[str, Any]] = []
    direct_calls = 0
    direct_failures = 0
    parallel_extract_calls = 0
    for item in ranked_urls:
        url = item["url"]
        text = ""
        method = "excerpts_only"
        direct_calls += 1
        try:
            cap = direct.fetch(url)
            ext = ".pdf" if "pdf" in (cap.content_type or "").lower() else ".html"
            sha = hashlib.sha256(cap.body).hexdigest()
            fpath = sources_dir / f"{sha}{ext}"
            if not fpath.exists():
                fpath.write_bytes(cap.body)
            doc = extract_document(fpath, source_url=cap.final_url)
            text = "\n\n".join(pg.text for pg in doc.pages).strip()
            if len(text) > 400:
                method = "direct_fetch"
        except Exception:
            direct_failures += 1

        if len(text) <= 400:
            parallel_extract_calls += 1
            try:
                ex_resp = parallel.extract({"urls": (url,), "objective": "Extract funded research projects, PIs, amounts, dates, and equipment/cleanroom details."})
                if ex_resp.hits:
                    text = "\n".join(ex_resp.hits[0].excerpts).strip()
                    if len(text) > 250:
                        method = "parallel_extract"
            except Exception:
                pass

        if len(text) <= 250:
            text = "\n".join(item["excerpts"])

        if text.strip():
            # Keep the most dense/relevant window up to 9000 chars per primary source
            fetched_docs.append(
                {
                    "url": url,
                    "title": item["title"],
                    "method": method,
                    "text": text[:9000],
                }
            )

    AIAgent, _ = _init_hermes()
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    projects: list[ProjectRecord] = []
    llm_calls = 0
    total_tokens = 0
    for i in range(0, len(fetched_docs), batch_size):
        chunk = fetched_docs[i : i + batch_size]
        block = "\n\n".join(
            f"--- Primary Source ({d['method']}) ---\nurl: {d['url']}\ntitle: {d['title']}\ncontent:\n{d['text']}\n"
            for d in chunk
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
        res = agent.run_conversation(
            _REGISTER_EXTRACT_PROMPT.format(
                manufacturer=spec["manufacturer"],
                family=spec["family"],
                product_summary=spec["summary"],
                sources_block=block,
            )
        )
        llm_calls += res.get("api_calls") or 0
        total_tokens += res.get("total_tokens") or 0
        txt = str(res.get("final_response") or "")
        m = re.search(r"\[.*\]", txt, re.DOTALL)
        if m:
            try:
                arr = json.loads(m.group(0))
                for item in arr:
                    if isinstance(item, dict) and item.get("institution") and item.get("project_objective"):
                        try:
                            projects.append(ProjectRecord.model_validate(item))
                        except Exception:
                            pass
            except json.JSONDecodeError:
                pass

    summary = {
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "candidate_urls_found": len(candidates),
        "sources_fetched": len(fetched_docs),
        "source_methods": {
            "direct_fetch": sum(1 for d in fetched_docs if d["method"] == "direct_fetch"),
            "parallel_extract": sum(1 for d in fetched_docs if d["method"] == "parallel_extract"),
            "excerpts_only": sum(1 for d in fetched_docs if d["method"] == "excerpts_only"),
        },
        "parallel_calls": parallel_calls,
        "parallel_failures": parallel_failures,
        "parallel_extract_calls": parallel_extract_calls,
        "direct_fetch_calls": direct_calls,
        "direct_fetch_failures": direct_failures,
        "projects_extracted": len(projects),
        "llm_calls": llm_calls,
        "total_tokens": total_tokens,
        "projects": [p.model_dump(mode="json") for p in projects],
    }
    (out_dir / "source_first_projects.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary

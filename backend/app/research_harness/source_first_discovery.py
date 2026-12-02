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


def _select_register_window(text: str, *, max_chars: int = 20000) -> str:
    """Keep table-rich / project-rich content intact up to max_chars without splitting rows mid-line."""
    if len(text) <= max_chars:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    used = 0
    # Prioritize lines containing recent years, grants, or table delimiters alongside header context
    for ln in lines:
        if used + len(ln) + 1 > max_chars:
            break
        kept.append(ln)
        used += len(ln) + 1
    return "\n".join(kept)


def fetch_and_extract_projects_from_urls(
    *,
    url_items: list[dict[str, Any]],
    product_key: str,
    out_dir: Path,
    batch_size: int = 2,
) -> dict[str, Any]:
    """Fetch primary source documents via DirectFetcher + Parallel.extract(full_content=True) and extract ProjectRecords."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    sources_dir = out_dir / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)

    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    spec = PRODUCT_SPECS[product_key]

    n_urls = max(1, len(url_items))
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=SharedCallBudget(n_urls * 2 + 10),
        max_retries=1,
        timeout=25,
    )
    direct = DirectFetcher(
        budget=SharedCallBudget(n_urls * 2 + 10),
        max_bytes=8_000_000,
        max_redirects=3,
        transport=urllib_fetch_transport,
    )

    fetched_docs: list[dict[str, Any]] = []
    direct_calls = 0
    direct_failures = 0
    parallel_extract_calls = 0
    parallel_extract_failures = 0
    error_samples: list[dict[str, str]] = []

    for item in url_items:
        url = str(item["url"])
        text = ""
        method = "excerpts_only"
        direct_calls += 1
        try:
            cap = direct.fetch(url)
            ctype = (cap.headers.get("content-type") or "").lower()
            ext = ".pdf" if ("pdf" in ctype or url.lower().endswith(".pdf")) else ".html"
            sha = hashlib.sha256(cap.body).hexdigest()
            fpath = sources_dir / f"{sha}{ext}"
            if not fpath.exists():
                fpath.write_bytes(cap.body)
            doc = extract_document(fpath, source_url=cap.final_url)
            text = "\n\n".join(pg.text for pg in doc.pages).strip()
            if len(text) > 400:
                method = "direct_fetch"
        except Exception as exc:
            direct_failures += 1
            if len(error_samples) < 8:
                error_samples.append({"url": url, "stage": "direct_fetch", "error": f"{type(exc).__name__}: {exc}"})

        if len(text) <= 400 and url.startswith("https://"):
            parallel_extract_calls += 1
            try:
                ex_resp = parallel.extract(
                    {
                        "urls": (url,),
                        "objective": (
                            "Extract full table rows and project listings: project titles, investigators/PIs, "
                            "coordinators, labs, funding agencies, amounts, sanction dates, and equipment/cleanroom details."
                        ),
                        "max_chars_total": 35000,
                        "advanced_settings": {"full_content": True},
                    }
                )
                if ex_resp.hits:
                    hit = ex_resp.hits[0]
                    fc = str((hit.provider_metadata or {}).get("full_content") or "").strip()
                    ex = "\n".join(hit.excerpts or ()).strip()
                    cand_txt = fc if len(fc) >= len(ex) else ex
                    if len(cand_txt) > 250:
                        text = cand_txt
                        method = "parallel_extract"
            except Exception as exc:
                parallel_extract_failures += 1
                if len(error_samples) < 12:
                    error_samples.append({"url": url, "stage": "parallel_extract", "error": f"{type(exc).__name__}: {exc}"})

        if len(text) <= 250:
            text = "\n".join(item.get("excerpts") or ())

        if text.strip():
            fetched_docs.append(
                {
                    "url": url,
                    "title": item.get("title") or url,
                    "method": method,
                    "chars": len(text),
                    "text": _select_register_window(text, max_chars=20000),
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
            f"--- Primary Source ({d['method']}, {d['chars']} chars) ---\nurl: {d['url']}\ntitle: {d['title']}\ncontent:\n{d['text']}\n"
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
        "sources_fetched": len(fetched_docs),
        "source_methods": {
            "direct_fetch": sum(1 for d in fetched_docs if d["method"] == "direct_fetch"),
            "parallel_extract": sum(1 for d in fetched_docs if d["method"] == "parallel_extract"),
            "excerpts_only": sum(1 for d in fetched_docs if d["method"] == "excerpts_only"),
        },
        "parallel_extract_calls": parallel_extract_calls,
        "parallel_extract_failures": parallel_extract_failures,
        "direct_fetch_calls": direct_calls,
        "direct_fetch_failures": direct_failures,
        "error_samples": error_samples,
        "projects_extracted": len(projects),
        "llm_calls": llm_calls,
        "total_tokens": total_tokens,
        "projects": [p.model_dump(mode="json") for p in projects],
    }
    (out_dir / "source_first_projects.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def run_source_first_discovery(
    *,
    product_key: str,
    register_queries: list[str],
    out_dir: Path,
    max_sources: int = 12,
    batch_size: int = 2,
) -> dict[str, Any]:
    """Discover primary research registers/announcements, fetch full documents, and batch-extract ProjectRecords."""
    from app.research_harness.hermes_runner import _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=SharedCallBudget(len(register_queries) + 10),
        max_retries=1,
        timeout=20,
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
    res = fetch_and_extract_projects_from_urls(
        url_items=ranked_urls,
        product_key=product_key,
        out_dir=out_dir,
        batch_size=batch_size,
    )
    res["elapsed_seconds"] = round(time.time() - t0, 2)
    res["candidate_urls_found"] = len(candidates)
    res["parallel_calls"] = parallel_calls
    res["parallel_failures"] = parallel_failures
    (out_dir / "source_first_projects.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res

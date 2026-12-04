"""Lightweight scientific paper pain-point intelligence & product matching (Milestone 2)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
from app.discovery.providers import OpenAlexClient
from app.foundation_activation.documents import extract_document

_THEORY_ONLY_RE = re.compile(
    r"\b(?:first[- ]principles|density functional theory|dft calculations?|molecular dynamics simulation|"
    r"monte carlo simulation|review article|systematic review|meta-analysis|machine learning potential)\b",
    re.IGNORECASE,
)
_EXPERIMENTAL_RE = re.compile(
    r"\b(?:deposit(?:ed|ion)|sputter(?:ed|ing)|evaporat(?:ed|ion)|epitax(?:y|ial)|mbe|"
    r"molecular beam|thin film|solar cell|device|fabricat(?:ed|ion)|anneal(?:ed|ing)|"
    r"rheed|xrd|sem|tem|afm|glovebox|substrate|chamber|vacuum)\b",
    re.IGNORECASE,
)


class ScientificPainPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    description: str
    claim_type: Literal["explicit_limitation", "supported_inference", "speculative_hypothesis"]
    section: str
    verbatim_passage: str
    attribution_is_authors_own_system: bool = True


class ProductCapabilityMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_configuration: str
    addresses_pain_point: bool
    expected_scientific_improvement: str
    adequate_solution_already_exists: bool | None = None
    alternative_solutions: str = ""
    creates_future_opportunity: bool = False
    rationale: str = ""


class PaperEvidenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_id: str
    doi: str | None = None
    title: str
    publication_year: int | None = None
    source_url: str
    content_scope: Literal["full_text", "abstract_only", "title_only"]
    extraction_status: Literal["completed", "malformed_output"] = "malformed_output"
    evidence_confidence: Literal["high", "medium", "low"] = "low"
    full_text_source: Literal["openalex_grobid_xml", "openalex_pdf", "none"] = "none"
    lead_researchers: list[str] = Field(default_factory=list)
    institutions: list[str] = Field(default_factory=list)
    author_institution_pairs: list[dict[str, str]] = Field(default_factory=list)
    materials: list[str] = Field(default_factory=list)
    experimental_objective: str = ""
    existing_methods_instruments: list[str] = Field(default_factory=list)
    processing_conditions: str = ""
    key_results: str = ""
    pain_points: list[ScientificPainPoint] = Field(default_factory=list)
    external_facility_dependence: str = ""
    planned_future_work: str = ""
    funding_acknowledgments: list[str] = Field(default_factory=list)
    product_match: ProductCapabilityMatch | None = None


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = doi.strip().lower()
    d = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", d)
    d = re.sub(r"^doi:\s*", "", d)
    return d.strip("/") or None


def deduplicate_works(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate OpenAlex SearchHit dicts by normalized DOI, work_id, or title."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for h in hits:
        meta = h.get("provider_metadata") or {}
        doi = normalize_doi(meta.get("doi"))
        wid = str(meta.get("work_id") or "").strip().lower()
        tkey = re.sub(r"[^a-z0-9]+", "", (h.get("title") or "").lower())
        keys = [k for k in (doi and f"doi:{doi}", wid and f"wid:{wid}", tkey and f"t:{tkey}") if k]
        if any(k in seen for k in keys):
            continue
        seen.update(keys)
        out.append(h)
    return out


def screen_abstract(hit: dict[str, Any]) -> tuple[bool, str]:
    """Screen title + abstract for experimental relevance; avoid discarding sparse OA records unless theory/review."""
    title = str(hit.get("title") or "")
    excerpts = " ".join(hit.get("excerpts") or ())
    blob = f"{title}\n{excerpts}".strip()
    if not blob:
        return False, "empty_title_and_abstract"
    if _THEORY_ONLY_RE.search(blob) and not _EXPERIMENTAL_RE.search(blob):
        return False, "theory_simulation_or_review_only"
    if _EXPERIMENTAL_RE.search(blob):
        return True, "experimental_fit"
    return False, "no_experimental_deposition_signal"


def extract_targeted_sections(full_text: str, *, max_chars: int = 8500) -> str:
    """Extract Experimental/Methods, Results/Discussion, Limitations/Conclusions, and Acknowledgments."""
    if len(full_text) <= max_chars:
        return full_text
    section_re = re.compile(
        r"(?im)^(?:#+\s*)?(?:\d+\.?\s*)?(abstract|experimental|methods|materials and methods|"
        r"results|discussion|conclusion|summary|acknowledg(?:e)?ments?|limitations?|future)\b.*$"
    )
    matches = list(section_re.finditer(full_text))
    if not matches:
        head = full_text[: max_chars // 2]
        tail = full_text[-max_chars // 2 :]
        return f"{head}\n\n[...middle omitted...]\n\n{tail}"
    chunks: list[str] = [full_text[: min(900, len(full_text))]]
    used = len(chunks[0])
    per_sec = max(400, (max_chars - used) // max(1, len(matches)))
    for idx, m in enumerate(matches):
        if used >= max_chars:
            break
        start = m.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
        avail = max_chars - used
        seg = full_text[start : min(end, start + min(per_sec, avail))]
        if len(seg) < 40:
            continue
        chunks.append(seg)
        used += len(seg)
    return "\n\n".join(chunks)[:max_chars]


def extract_openalex_short_id(work_id: str | None) -> str | None:
    """Extract OpenAlex short ID (e.g. W4406846456) from a work URL or ID string."""
    if not work_id:
        return None
    m = re.search(r"\b(W\d{4,})\b", work_id)
    return m.group(1) if m else None


def parse_grobid_tei_xml(xml_bytes: bytes) -> str:
    """Parse OpenAlex GROBID TEI XML into section-headed plain text."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return ""
    ns = {"tei": "http://www.tei-c.org/ns/1.0"}
    sections: list[str] = []

    def _txt(el: ET.Element | None) -> str:
        if el is None:
            return ""
        return " ".join("".join(el.itertext()).split())

    abstract_el = root.find(".//tei:teiHeader//tei:profileDesc/tei:abstract", ns)
    abs_txt = _txt(abstract_el)
    if abs_txt:
        sections.append(f"## Abstract\n{abs_txt}")

    for container_xpath in (".//tei:text/tei:body//tei:div", ".//tei:text/tei:back//tei:div"):
        for div in root.findall(container_xpath, ns):
            head_el = div.find("tei:head", ns)
            head = _txt(head_el)
            paras = [_txt(p) for p in div.findall("tei:p", ns)]
            paras = [p for p in paras if p]
            if not paras:
                continue
            header = f"## {head}" if head else "## Section"
            sections.append(f"{header}\n" + "\n".join(paras))

    return "\n\n".join(sections).strip()


_EXTRACT_PROMPT = """You are a senior scientific instrumentation analyst evaluating **{manufacturer} {family}** ({product_summary}).

Analyze the following {count} research paper(s). For EACH paper:
- Respect `content_scope` (`full_text` vs `abstract_only` vs `title_only`). NEVER claim full-text details if `content_scope != "full_text"`.
- Set `adequate_solution_already_exists=true` ONLY when affirmative evidence in the text shows an established adequate solution already exists (set `null` for numerical studies, possible alternatives, or missing equipment info).
- Extract ONLY facts and limitations genuinely present in the provided text.
- **Attribution rule:** Set `attribution_is_authors_own_system=true` ONLY if the limitation/bottleneck belongs to the authors' own experimental system/work (NOT cited literature or another lab).
- Distinguish `explicit_limitation` vs `supported_inference` vs `speculative_hypothesis`.
- Do NOT manufacture scientific problems to justify selling equipment.

Return ONLY a JSON array (one object per paper, in the same order):
[
  {{
    "work_id": "...",
    "materials": ["..."],
    "experimental_objective": "...",
    "existing_methods_instruments": ["..."],
    "processing_conditions": "...",
    "key_results": "...",
    "pain_points": [
      {{
        "category": "contamination|uniformity|thickness_control|vacuum|temperature|integration|multilayer|external_facility|material_compatibility|other",
        "description": "...",
        "claim_type": "explicit_limitation|supported_inference|speculative_hypothesis",
        "section": "...",
        "verbatim_passage": "...",
        "attribution_is_authors_own_system": true
      }}
    ],
    "external_facility_dependence": "...",
    "planned_future_work": "...",
    "funding_acknowledgments": ["..."],
    "product_match": {{
      "product_configuration": "...",
      "addresses_pain_point": true,
      "expected_scientific_improvement": "...",
      "adequate_solution_already_exists": false,
      "alternative_solutions": "...",
      "creates_future_opportunity": false,
      "rationale": "..."
    }}
  }}
]

### Papers
{papers_block}"""


def run_paper_intelligence(
    *,
    product_key: str,
    queries: list[str],
    out_dir: Path,
    country_code: str = "IN",
    from_date: str = "2023-01-01",
    before_date: str | None = None,
    per_page: int = 20,
    max_papers: int = 12,
    batch_size: int = 2,
    enable_full_text: bool = True,
) -> dict[str, Any]:
    """Abstract-first, full-text-optional paper intelligence via OpenAlex + batched extraction."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    progress_path = out_dir / "paper_evidence.progress.json"

    def save_progress(
        *, status: str, phase: str, prepared_papers: list[dict[str, Any]] | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "status": status,
            "phase": phase,
            "updated_at_epoch": time.time(),
            "product": product_key,
            "prepared_papers": prepared_papers or [],
            "records": [record.model_dump(mode="json") for record in records],
            **(metrics or {}),
        }
        tmp = progress_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, progress_path)

    records: list[PaperEvidenceRecord] = []
    save_progress(status="running", phase="openalex_retrieval")
    journal_path = out_dir / "journal"
    (journal_path / "sources").mkdir(parents=True, exist_ok=True)

    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    openalex_api_key = scientra_env.get("OPENALEX_API_KEY")

    search_budget = SharedSearchBudget(40, openalex_limit=30, provider_limit=10)
    direct_budget = SharedCallBudget(max(30, max_papers * 2 + 5))
    alex = OpenAlexClient(
        budget=search_budget,
        api_key=openalex_api_key,
        max_retries=1,
        timeout=15,
    )
    direct = DirectFetcher(
        budget=direct_budget,
        max_bytes=8_000_000,
        max_redirects=3,
        transport=urllib_fetch_transport,
    )

    raw_hits: list[dict[str, Any]] = []
    openalex_calls = 0
    openalex_failures = 0
    for q in queries:
        openalex_calls += 1
        try:
            request = {
                    "search": q,
                    "institution_country_code": country_code,
                    "from_publication_date": from_date,
                    "per_page": per_page,
                }
            if before_date:
                request["to_publication_date"] = before_date
            resp = alex.search_works(request)
            for h in resp.hits:
                raw_hits.append(h.model_dump(mode="json"))
        except Exception:
            openalex_failures += 1

    deduped = deduplicate_works(raw_hits)
    screened_in: list[dict[str, Any]] = []
    screened_out: list[dict[str, str]] = []
    for h in deduped:
        ok, reason = screen_abstract(h)
        if ok:
            screened_in.append(h)
        else:
            screened_out.append({"title": str(h.get("title") or ""), "reason": reason})

    # Prioritize OA & recent papers with rich abstracts
    screened_in.sort(
        key=lambda x: (
            1 if ((x.get("provider_metadata") or {}).get("open_access") or {}).get("is_oa") else 0,
            1 if len(" ".join(x.get("excerpts") or ())) >= 300 else 0,
            int((x.get("provider_metadata") or {}).get("publication_year") or 0),
        ),
        reverse=True,
    )
    selected = screened_in[:max_papers]

    # Abstract-first with one focused optional full-text attempt via OpenAlex authenticated content API
    prepared: list[dict[str, Any]] = []
    full_text_count = 0
    abstract_only_count = 0
    title_only_count = 0
    direct_fetch_calls = 0
    direct_fetch_failures = 0
    http_ok_count = 0
    content_unavailable_count = 0
    parse_failed_count = 0

    for h in selected:
        meta = h.get("provider_metadata") or {}
        boa = meta.get("best_oa_location") or {}
        wid_raw = str(meta.get("work_id") or h.get("url") or "")
        short_id = extract_openalex_short_id(wid_raw)
        public_source_url = str(boa.get("landing_page_url") or boa.get("pdf_url") or h.get("url") or wid_raw)
        abstract_text = " ".join(h.get("excerpts") or ())
        content_scope: Literal["full_text", "abstract_only", "title_only"] = "abstract_only" if abstract_text.strip() else "title_only"
        full_text_source: Literal["openalex_grobid_xml", "openalex_pdf", "none"] = "none"
        body_text = abstract_text if abstract_text.strip() else str(h.get("title") or "")

        if enable_full_text and short_id and openalex_api_key:
            grobid_public = f"https://content.openalex.org/works/{short_id}.grobid-xml"
            grobid_auth = f"{grobid_public}?api_key={openalex_api_key}"
            direct_fetch_calls += 1
            enriched = False
            try:
                cap = direct.fetch(grobid_auth)
                http_ok_count += 1
                parsed_xml = parse_grobid_tei_xml(cap.body)
                if len(parsed_xml) > 1200:
                    sha = hashlib.sha256(cap.body).hexdigest()
                    src_file = journal_path / "sources" / f"{sha}.tei.xml"
                    if not src_file.exists():
                        src_file.write_bytes(cap.body)
                    content_scope = "full_text"
                    full_text_source = "openalex_grobid_xml"
                    body_text = extract_targeted_sections(parsed_xml)
                    public_source_url = grobid_public
                    full_text_count += 1
                    enriched = True
                else:
                    parse_failed_count += 1
            except Exception:
                direct_fetch_failures += 1
                content_unavailable_count += 1

            if not enriched:
                pdf_public = f"https://content.openalex.org/works/{short_id}.pdf"
                pdf_auth = f"{pdf_public}?api_key={openalex_api_key}"
                direct_fetch_calls += 1
                try:
                    cap = direct.fetch(pdf_auth)
                    http_ok_count += 1
                    sha = hashlib.sha256(cap.body).hexdigest()
                    src_file = journal_path / "sources" / f"{sha}.pdf"
                    if not src_file.exists():
                        src_file.write_bytes(cap.body)
                    doc = extract_document(src_file, source_url=pdf_public)
                    full = "\n\n".join(f"[{pg.locator}]\n{pg.text}" for pg in doc.pages).strip()
                    if len(full) > 1200:
                        content_scope = "full_text"
                        full_text_source = "openalex_pdf"
                        body_text = extract_targeted_sections(full)
                        public_source_url = pdf_public
                        full_text_count += 1
                        enriched = True
                    else:
                        parse_failed_count += 1
                except Exception as exc:
                    if "DocumentExtractionError" in type(exc).__name__ or "empty_document" in str(exc) or "pdf_layout" in str(exc):
                        parse_failed_count += 1
                    else:
                        direct_fetch_failures += 1
                        content_unavailable_count += 1

            if not enriched:
                if content_scope == "title_only":
                    title_only_count += 1
                else:
                    abstract_only_count += 1
        else:
            if content_scope == "title_only":
                title_only_count += 1
            else:
                abstract_only_count += 1

        auths = meta.get("authorships") or []
        target_cc = (country_code or "").strip().upper()
        matched_researchers: list[str] = []
        all_researchers: list[str] = []
        matched_insts: list[str] = []
        other_insts: list[str] = []
        ai_pairs: list[dict[str, str]] = []
        for idx_a, a in enumerate(auths):
            aname = str(a.get("author_name") or "").strip()
            aid = str(a.get("author_id") or "").strip()
            if aname and aname not in all_researchers:
                all_researchers.append(aname)
            author_in_target = False
            for ins in a.get("institutions") or []:
                nm = str(ins.get("display_name") or "").strip()
                iid = str(ins.get("id") or ins.get("institution_id") or "").strip()
                cc = str(ins.get("country_code") or "").strip().upper()
                if not nm:
                    continue
                if target_cc and cc == target_cc:
                    author_in_target = True
                    if nm not in matched_insts:
                        matched_insts.append(nm)
                elif nm not in other_insts:
                    other_insts.append(nm)
                if aname:
                    ai_pairs.append(
                        {
                            "author_name": aname,
                            "author_id": aid,
                            "institution_name": nm,
                            "institution_id": iid,
                            "country_code": cc,
                            "is_senior_author": "true" if idx_a == len(auths) - 1 else "false",
                        }
                    )
            if author_in_target and aname and aname not in matched_researchers:
                matched_researchers.append(aname)
        researchers = matched_researchers or all_researchers
        insts = matched_insts + [x for x in other_insts if x not in matched_insts]
        prepared.append(
            {
                "work_id": wid_raw,
                "doi": normalize_doi(meta.get("doi")),
                "title": str(h.get("title") or ""),
                "publication_year": meta.get("publication_year"),
                "source_url": public_source_url,
                "content_scope": content_scope,
                "full_text_source": full_text_source,
                "lead_researchers": researchers[:8],
                "institutions": insts[:6],
                "author_institution_pairs": ai_pairs[:16],
                "text": body_text,
            }
        )

    # Persist source passages before optional model extraction. If the isolated
    # extractor is terminated, these remain explicitly retrieved source text,
    # not model-verified scientific claims.
    save_progress(
        status="partial", phase="model_extraction", prepared_papers=prepared,
        metrics={"openalex_calls": openalex_calls, "openalex_failures": openalex_failures,
                 "direct_fetch_calls": direct_fetch_calls, "direct_fetch_failures": direct_fetch_failures},
    )

    # Batched LLM extraction (no per-paper autonomous agent!)
    AIAgent, _ = _init_hermes()
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]
    spec = PRODUCT_SPECS[product_key]

    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    llm_calls = 0

    for i in range(0, len(prepared), batch_size):
        chunk = prepared[i : i + batch_size]
        blocks = []
        for idx, pitem in enumerate(chunk, 1):
            blocks.append(
                f"--- Paper {idx} ---\n"
                f"work_id: {pitem['work_id']}\n"
                f"doi: {pitem['doi']}\n"
                f"title: {pitem['title']}\n"
                f"year: {pitem['publication_year']}\n"
                f"content_scope: {pitem['content_scope']}\n"
                f"researchers: {', '.join(pitem['lead_researchers'])}\n"
                f"institutions: {', '.join(pitem['institutions'])}\n"
                f"text:\n{pitem['text']}\n"
            )
        prompt = _EXTRACT_PROMPT.format(
            manufacturer=spec["manufacturer"],
            family=spec["family"],
            product_summary=spec["summary"],
            count=len(chunk),
            papers_block="\n".join(blocks),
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
        res = agent.run_conversation(prompt)
        llm_calls += res.get("api_calls") or 0
        total_tokens += res.get("total_tokens") or 0
        prompt_tokens += res.get("prompt_tokens") or 0
        completion_tokens += res.get("completion_tokens") or 0
        txt = str(res.get("final_response") or "")
        m = re.search(r"\[.*\]", txt, re.DOTALL)
        parsed_arr: list[dict[str, Any]] = []
        if m:
            try:
                parsed_value = json.loads(m.group(0))
                parsed_arr = parsed_value if isinstance(parsed_value, list) else []
            except json.JSONDecodeError:
                parsed_arr = []
        for idx, pitem in enumerate(chunk):
            item_ok = idx < len(parsed_arr) and isinstance(parsed_arr[idx], dict)
            ext_d = parsed_arr[idx] if item_ok else {}
            pain_points = []
            for pp in ext_d.get("pain_points") or []:
                if isinstance(pp, dict) and pp.get("description"):
                    try:
                        pain_points.append(
                            ScientificPainPoint(
                                category=str(pp.get("category") or "other"),
                                description=str(pp.get("description") or ""),
                                claim_type=pp.get("claim_type") if pp.get("claim_type") in ("explicit_limitation", "supported_inference", "speculative_hypothesis") else "supported_inference",
                                section=str(pp.get("section") or pitem["content_scope"]),
                                verbatim_passage=str(pp.get("verbatim_passage") or "")[:400],
                                attribution_is_authors_own_system=bool(pp.get("attribution_is_authors_own_system", True)),
                            )
                        )
                    except Exception:
                        pass
            pm_raw = ext_d.get("product_match")
            pm = None
            if isinstance(pm_raw, dict) and pm_raw.get("product_configuration"):
                pm = ProductCapabilityMatch(
                    product_configuration=str(pm_raw.get("product_configuration") or ""),
                    addresses_pain_point=bool(pm_raw.get("addresses_pain_point")),
                    expected_scientific_improvement=str(pm_raw.get("expected_scientific_improvement") or ""),
                    adequate_solution_already_exists=pm_raw.get("adequate_solution_already_exists"),
                    alternative_solutions=str(pm_raw.get("alternative_solutions") or ""),
                    creates_future_opportunity=bool(pm_raw.get("creates_future_opportunity")),
                    rationale=str(pm_raw.get("rationale") or ""),
                )
            own_pps = [p for p in pain_points if p.attribution_is_authors_own_system]
            if pitem["content_scope"] == "full_text":
                ev_conf: Literal["high", "medium", "low"] = (
                    "high"
                    if (own_pps or ext_d.get("existing_methods_instruments") or ext_d.get("funding_acknowledgments"))
                    else "medium"
                )
            else:
                ev_conf = "medium" if own_pps else "low"
            records.append(
                PaperEvidenceRecord(
                    work_id=pitem["work_id"],
                    doi=pitem["doi"],
                    title=pitem["title"],
                    publication_year=pitem["publication_year"],
                    source_url=pitem["source_url"],
                    content_scope=pitem["content_scope"],
                    evidence_confidence=ev_conf,
                    full_text_source=pitem["full_text_source"],
                    lead_researchers=pitem["lead_researchers"],
                    institutions=pitem["institutions"],
                    author_institution_pairs=pitem.get("author_institution_pairs", []),
                    materials=[str(x) for x in (ext_d.get("materials") or [])],
                    experimental_objective=str(ext_d.get("experimental_objective") or ""),
                    existing_methods_instruments=[str(x) for x in (ext_d.get("existing_methods_instruments") or [])],
                    processing_conditions=str(ext_d.get("processing_conditions") or ""),
                    key_results=str(ext_d.get("key_results") or ""),
                    pain_points=pain_points,
                    external_facility_dependence=str(ext_d.get("external_facility_dependence") or ""),
                    planned_future_work=str(ext_d.get("planned_future_work") or ""),
                    funding_acknowledgments=[str(x) for x in (ext_d.get("funding_acknowledgments") or [])],
                    product_match=pm,
                    extraction_status="completed" if item_ok else "malformed_output",
                )
            )
        save_progress(
            status="partial", phase="model_extraction", prepared_papers=prepared,
            metrics={"openalex_calls": openalex_calls, "openalex_failures": openalex_failures,
                     "direct_fetch_calls": direct_fetch_calls, "direct_fetch_failures": direct_fetch_failures,
                     "llm_calls": llm_calls, "total_tokens": total_tokens,
                     "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        )

    # Group evidence by account (institution)
    accounts: dict[str, dict[str, Any]] = {}
    for rec in records:
        inst = rec.institutions[0] if rec.institutions else "Unknown Institution"
        slot = accounts.setdefault(inst, {"institution": inst, "researchers": [], "papers": [], "pain_points_count": 0})
        for r in rec.lead_researchers:
            if r not in slot["researchers"]:
                slot["researchers"].append(r)
        slot["papers"].append(rec.doi or rec.work_id)
        slot["pain_points_count"] += len(rec.pain_points)

    summary = {
        "status": "completed" if all(record.extraction_status == "completed" for record in records) else "partial",
        "phase": "completed",
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "raw_hits": len(raw_hits),
        "deduplicated_papers": len(deduped),
        "screened_in": len(screened_in),
        "screened_out": len(screened_out),
        "selected_for_extraction": len(prepared),
        "full_text_retrieved": full_text_count,
        "usable_full_text_count": full_text_count,
        "abstract_only": abstract_only_count,
        "title_only": title_only_count,
        "http_ok_count": http_ok_count,
        "content_unavailable_count": content_unavailable_count,
        "parse_failed_count": parse_failed_count,
        "pain_points_extracted": sum(len(r.pain_points) for r in records),
        "verified_product_matches": sum(1 for r in records if r.product_match and r.product_match.addresses_pain_point),
        "unique_accounts": len(accounts),
        "openalex_calls": openalex_calls,
        "openalex_failures": openalex_failures,
        "direct_fetch_calls": direct_fetch_calls,
        "direct_fetch_failures": direct_fetch_failures,
        "llm_calls": llm_calls,
        "total_tokens": total_tokens,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "records": [r.model_dump(mode="json") for r in records],
        "accounts": list(accounts.values()),
    }
    (out_dir / "paper_evidence.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    save_progress(status=summary["status"], phase="completed", prepared_papers=prepared, metrics=summary)
    return summary


def _run_isolated_command(
    command: list[str], payload: dict[str, Any], *, timeout_seconds: float, cwd: Path | None = None
) -> tuple[str, str, float]:
    """Run one optional stage in a killable process group and reap it on timeout."""
    started = time.monotonic()
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
        cwd=cwd,
    )
    try:
        stdout, _ = process.communicate(json.dumps(payload), timeout=timeout_seconds)
        return ("completed" if process.returncode == 0 else "failed", stdout, time.monotonic() - started)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
        # The worker may spawn helpers that outlive the group leader. Kill any
        # remaining members before returning control to the pipeline.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        return "timed_out", "", time.monotonic() - started


def run_bounded_paper_intelligence(
    *, timeout_seconds: float = 180.0, **kwargs: Any
) -> dict[str, Any]:
    """Run optional broad enrichment out of process so a stalled model call is cancellable."""
    out_dir = Path(kwargs["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    status, _, elapsed = _run_isolated_command(
        [sys.executable, "-m", "app.research_harness.paper_intelligence", "--worker"],
        {**kwargs, "out_dir": str(out_dir)},
        timeout_seconds=timeout_seconds,
        cwd=Path(__file__).resolve().parents[2],
    )
    evidence_path = out_dir / "paper_evidence.json"
    progress_path = out_dir / "paper_evidence.progress.json"
    if status == "completed" and evidence_path.exists():
        return json.loads(evidence_path.read_text(encoding="utf-8"))
    progress: dict[str, Any] = {}
    if progress_path.exists():
        try:
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            progress = {}
    if progress:
        progress["status"] = "timed_out" if status == "timed_out" else "failed"
        progress["termination_elapsed_seconds"] = round(elapsed, 2)
        tmp = progress_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(progress, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, progress_path)
    result = {
        "status": "timed_out" if status == "timed_out" else "failed",
        "phase": progress.get("phase", "worker_startup"),
        "elapsed_seconds": round(elapsed, 2),
        "records": progress.get("records", []),
        "partial_source_evidence_count": len(progress.get("prepared_papers", [])),
        "openalex_calls": progress.get("openalex_calls", 0),
        "llm_calls": progress.get("llm_calls", 0),
        "total_tokens": progress.get("total_tokens", 0),
        "prompt_tokens": progress.get("prompt_tokens", 0),
        "completion_tokens": progress.get("completion_tokens", 0),
        "error_type": "StageTimeout" if status == "timed_out" else "WorkerFailure",
        "in_flight_usage": "unknown" if status == "timed_out" else "not_reported",
    }
    (out_dir / "scientific_enrichment_status.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def _worker_main() -> None:
    request = json.loads(sys.stdin.read())
    request["out_dir"] = Path(request["out_dir"])
    run_paper_intelligence(**request)


if __name__ == "__main__" and "--worker" in sys.argv:
    _worker_main()

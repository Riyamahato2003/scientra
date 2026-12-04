"""Population-first discovery, commercial signal fusion, account ranking, and selective investigation (Milestone 3)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.budget import SharedCallBudget
from app.discovery.providers import ParallelClient
from app.research_harness.hermes_gateway import _candidate_key, register_scientra_tools
from app.research_harness.paper_intelligence import PaperEvidenceRecord, run_paper_intelligence

_INST_ALIASES: tuple[tuple[str, str], ...] = (
    ("indian institute of technology", "iit"),
    ("national institute of technology", "nit"),
    ("indian institute of science education and research", "iiser"),
    ("indian institute of science", "iisc"),
    ("national centre for photovoltaic research and education", "ncpre"),
    ("tata institute of fundamental research", "tifr"),
    ("jawaharlal nehru centre for advanced scientific research", "jncasr"),
    ("visvesvaraya national institute of technology", "vnit"),
)


def normalize_institution(name: str) -> str:
    """Normalize common academic institution names for cross-source aggregation."""
    s = re.sub(r"\([^)]*\)", " ", (name or "").lower())
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for full, short in _INST_ALIASES:
        if s.startswith(full):
            s = short + s[len(full) :]
            break
    if s == "vnit":
        s = "vnit nagpur"
    return s


def normalize_researcher(name: str) -> str:
    """Normalize researcher names for per-opportunity attribution (strips titles/roles/punctuation)."""
    s = re.sub(r"\([^)]*\)", " ", (name or "").lower())
    s = re.sub(r"\b(?:dr|prof|professor|mr|ms|mrs|coordinator|principal investigator|co-principal investigator)\.?\b", " ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def classify_researcher_identity(name: str) -> Literal["candidate_name_unverified", "unresolved"]:
    """Classify a discovered name without claiming that it is independently verified."""
    normalized = normalize_researcher(name)
    placeholders = {
        "unknown", "unknown contact", "unknown researcher", "not identified",
        "not specified", "unidentified", "unidentified contact",
        "unidentified researcher", "unidentified technical contact",
        "no researcher identified", "not available", "n a", "na", "none",
    }
    if (
        not normalized
        or normalized in placeholders
        or normalized.startswith(("unknown ", "unidentified ", "not identified "))
    ):
        return "unresolved"
    return "candidate_name_unverified"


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
    laboratory: str = ""
    title: str
    url: str
    published_at: str | None = None
    summary: str
    verbatim_snippet: str = ""
    is_already_purchased_or_awarded: bool = False


class PreliminaryScoreBreakdown(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scientific_product_compatibility: int = Field(ge=0, le=20)
    emerging_equipment_requirement: int = Field(ge=0, le=30)
    future_buying_potential_and_timing: int = Field(ge=0, le=35)
    financial_capacity: int = Field(ge=0, le=15)
    convergence_signals: list[str] = Field(default_factory=list)


class TechnicalHypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    material_or_sample: str = ""
    existing_experimental_process: str = ""
    limitation_or_requirement: str = ""
    recommended_configuration: str = ""
    expected_improvement: str = ""
    alternative_methods: str = ""
    supporting_evidence: list[str] = Field(default_factory=list)
    claim_basis: Literal["explicit", "inferred", "none"] = "none"


class RankedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_key: str
    institution: str
    lead_researcher: str
    laboratory: str = ""
    openalex_author_id: str = ""
    openalex_institution_id: str = ""
    researchers: list[str] = Field(default_factory=list)
    paper_count: int = 0
    full_text_papers: int = 0
    own_system_pain_points: int = 0
    product_match_count: int = 0
    future_opportunity_papers: int = 0
    commercial_signals: list[CommercialSignal] = Field(default_factory=list)
    institution_context_signals: list[CommercialSignal] = Field(default_factory=list)
    linked_papers: list[dict[str, Any]] = Field(default_factory=list)
    technical_hypothesis: TechnicalHypothesis | None = None
    technical_qualification: Literal["supported_match", "plausible_hypothesis", "insufficient_evidence", "incompatible"] = "insufficient_evidence"
    technical_qualification_reason: str = ""
    paper_titles: list[str] = Field(default_factory=list)
    pain_point_summaries: list[str] = Field(default_factory=list)
    materials: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    funding_mentions: list[str] = Field(default_factory=list)
    preliminary_breakdown: PreliminaryScoreBreakdown | None = None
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

Your focused mission (max 6 iterations):
1. If Target Account is a laboratory/facility rather than a named person, identify the **responsible facility director, programme coordinator, technical manager, or PI** for this specific experimental capability.
2. Verify whether this specific lab/team at **{institution}** ALREADY owns equivalent {family} equipment or recently purchased/awarded a tender for it (do NOT transfer equipment from unrelated labs).
3. Verify active funding, new lab setup, cleanroom expansion, capacity limits, or upcoming experimental plans that would justify a FUTURE purchase.
4. Use `scientra_web_search`, `scientra_fetch_source`, and `scientra_read_source` (with `keywords`) to inspect primary sources and record verified facts with `scientra_record_observations_batch`.

Return a concise factual brief covering: (a) responsible director/PI/coordinator, (b) existing equipment check, (c) future buying rationale & timing, (d) financial pathway, and (e) key uncertainties."""


def _classify_process_modality(blob: str) -> str:
    b = (blob or "").lower()
    found: list[str] = []
    checks = [
        ("PVD (sputtering/thermal/e-beam evaporation)", ("sputter", "thermal evaporat", "e-beam", "physical vapor deposition", "pvd")),
        ("MBE", ("molecular beam epitaxy", "mbe")),
        ("ALD", ("atomic layer deposition", "ald")),
        ("CVD", ("chemical vapor deposition", "cvd", "pecvd", "mocvd")),
        ("PLD", ("pulsed laser deposition", "pld")),
        ("Solution processing", ("spin coat", "spin-coat", "solution process", "sol-gel", "doctor blade", "spray pyrolysis")),
        ("Electrochemical", ("electrodeposition", "electrochemical", "electropolymer", "pouch cell", "slurry coat")),
    ]
    for label, kws in checks:
        if any(k in b for k in kws):
            found.append(label)
    return "; ".join(found) if found else "Unspecified experimental process"


def build_technical_hypothesis(
    recs: list[PaperEvidenceRecord],
    sigs: list[CommercialSignal],
    materials: list[str],
    methods: list[str],
    product_spec: dict[str, str] | None = None,
) -> TechnicalHypothesis:
    """Build an 8-part scientific product-matching hypothesis from coherent paper/signal evidence."""
    ev_refs: list[str] = []
    # Pick (record, pain_point, product_match) coherently from the SAME paper
    chosen_pm = None
    chosen_pp = None
    best_pair_score = -1
    for r in recs:
        if r.doi:
            ev_refs.append(f"DOI:{r.doi} ({r.title[:70]})")
        elif r.title:
            ev_refs.append(r.title[:80])
        own_pps = [pp for pp in r.pain_points if pp.attribution_is_authors_own_system]
        pm = r.product_match
        cand_pp = next((pp for pp in own_pps if pp.claim_type == "explicit_limitation"), own_pps[0] if own_pps else None)
        pair_score = (2 if (pm and pm.addresses_pain_point) else 0) + (2 if (pm and pm.creates_future_opportunity) else 0) + (2 if cand_pp else 0) + (1 if pm else 0)
        if pair_score > best_pair_score:
            best_pair_score = pair_score
            chosen_pm = pm
            chosen_pp = cand_pp
    for s in sigs[:3]:
        ev_refs.append(f"[{s.signal_type}] {s.url}")

    sig_blob = " ".join(f"{s.title} {s.summary} {s.verbatim_snippet}" for s in sigs)
    proc_blob = " ".join(methods) + " " + sig_blob
    modality = _classify_process_modality(proc_blob)

    mat_str = ", ".join(materials[:6]) if materials else "Thin-film / device materials (from programme scope)"
    if chosen_pm and chosen_pm.product_configuration:
        rec_cfg = chosen_pm.product_configuration
        exp_imp = chosen_pm.expected_scientific_improvement or chosen_pm.rationale
        alt = chosen_pm.alternative_solutions or "Continue existing process or use shared facility"
        lim = chosen_pp.description if chosen_pp else chosen_pm.rationale
        # Do NOT label an inferred product solution as explicit just because the scientific limitation is explicit
        explicit_equip = (
            chosen_pp is not None
            and chosen_pp.claim_type == "explicit_limitation"
            and chosen_pm.addresses_pain_point
            and chosen_pm.creates_future_opportunity
        )
        basis: Literal["explicit", "inferred", "none"] = "explicit" if explicit_equip else "inferred"
    elif sigs:
        sb = sig_blob.lower()
        mfg = (product_spec or {}).get("manufacturer", "Manufacturer")
        fam = (product_spec or {}).get("family", "Instrumentation")
        psummary = (product_spec or {}).get("summary", "").lower()
        # Match dynamically against manufacturer capability profile rather than hardcoding Korvus
        cap_hits = [
            kw for kw in ("sputter", "thermal evaporat", "e-beam", "glovebox", "organic", "mbe", "rheed", "epitax", "uhv", "cleanroom", "pvd")
            if kw in sb and (not psummary or kw in psummary or kw in ("cleanroom", "pvd"))
        ]
        if cap_hits:
            rec_cfg = f"{mfg} {fam} ({', '.join(cap_hits[:3])} capability — conditional on unverified lab deposition gap)"
            basis = "inferred"
        elif any(k in sb for k in ("solid-state battery", "solid state battery", "electrolyte", "interlayer")):
            rec_cfg = f"None verified yet for {mfg} {fam} — battery programmes often use electrochemical/slurry routes; qualify whether vacuum thin-film deposition is required"
            basis = "none"
        else:
            rec_cfg = f"None verified yet for {mfg} {fam} — requires experimental workflow confirmation"
            basis = "none"
        lim = sigs[0].summary[:220]
        exp_imp = f"Potential controlled deposition capability via {mfg} {fam} if programme requires vacuum thin-film growth"
        alt = "Solution processing, ALD/CVD, electrochemical routes, or existing shared/campus facilities"
    else:
        return TechnicalHypothesis(claim_basis="none")

    return TechnicalHypothesis(
        material_or_sample=mat_str,
        existing_experimental_process=f"{modality}" + (f" ({', '.join(methods[:4])})" if methods else ""),
        limitation_or_requirement=lim,
        recommended_configuration=rec_cfg,
        expected_improvement=exp_imp,
        alternative_methods=alt,
        supporting_evidence=ev_refs[:6],
        claim_basis=basis,
    )


def qualify_technical_fit(
    *,
    paper_count: int,
    product_match_count: int,
    future_opportunity_papers: int,
    technical_hypothesis: TechnicalHypothesis | None,
    commercial_signals: list[CommercialSignal],
    product_spec: dict[str, str] | None = None,
    records: list[PaperEvidenceRecord] | None = None,
) -> tuple[Literal["supported_match", "plausible_hypothesis", "insufficient_evidence", "incompatible"], str]:
    """Lightweight pre-validation technical qualification gate distinguishing 4 states."""
    th = technical_hypothesis
    cfg = (th.recommended_configuration if th else "").lower()
    proc = (th.existing_experimental_process if th else "").lower()
    lim = (th.limitation_or_requirement if th else "").lower()
    neg_cfg = any(
        cfg.startswith(pfx)
        for pfx in ("no hex", "no direct hex", "no korvus", "no prevac", "no clear match", "none verified")
    )
    all_incomplete_scope = bool(records) and all(r.content_scope in ("abstract_only", "title_only") for r in records)
    affirmative_adequate = bool(records) and any(
        r.product_match and r.product_match.adequate_solution_already_exists is True
        for r in records
    )

    # 1. Established technical incompatibility (affirmative incompatible modality or established adequate solution)
    if paper_count > 0 and ("ald" in proc or "electrochemical" in proc or "solution processing" in proc) and "pvd" not in proc and "mbe" not in proc:
        if not any(k in (cfg + " " + lim) for k in ("pvd", "sputter", "evaporat", "glovebox", "metalliz", "mbe")):
            return (
                "incompatible",
                "Experimental process is established as non-vacuum/non-target modality without a compatible deposition requirement.",
            )
    if paper_count > 0 and neg_cfg and future_opportunity_papers == 0:
        if any(k in (cfg + " " + lim + " " + proc) for k in ("silicon photonics", "dbr", "ald", "numerical", "simulation", "sol-gel")) and not all_incomplete_scope:
            return (
                "incompatible",
                "Linked paper established an incompatible process modality for this manufacturer.",
            )
        if affirmative_adequate and product_match_count == 0:
            return (
                "incompatible",
                "Affirmative evidence shows an adequate solution already exists.",
            )
        if all_incomplete_scope:
            return (
                "insufficient_evidence",
                "Incomplete abstract/title-only evidence: no fabrication bottleneck or equipment requirement established (retain for enrichment/watchlist).",
            )
        return (
            "incompatible",
            "Linked paper product match explicitly found no supported manufacturer configuration for the stated limitation.",
        )

    # 2. Specific, supported product capability match
    if (th and th.claim_basis == "explicit") or (
        (product_match_count > 0 or future_opportunity_papers > 0) and not neg_cfg
    ):
        return (
            "supported_match",
            "Specific experimental limitation or future opportunity matched to manufacturer capability.",
        )

    # 3. Incomplete paper evidence without a supported match -> insufficient_evidence (not incompatible!)
    if paper_count > 0 and th and th.claim_basis == "none":
        return (
            "insufficient_evidence",
            "Incomplete paper evidence: no compatible experimental requirement established yet (retain for enrichment/watchlist).",
        )

    if paper_count > 0 and not neg_cfg:
        if all_incomplete_scope and not commercial_signals:
            return (
                "insufficient_evidence",
                "Abstract-only/title-only evidence requires full-text or commercial enrichment before validation.",
            )
        return ("plausible_hypothesis", "Paper-backed technical hypothesis warrants targeted commercial/technical clarification.")

    # 4. Signal-only facility/lab opportunities (do NOT reject solely because publications are unavailable)
    if commercial_signals:
        if neg_cfg:
            return (
                "insufficient_evidence",
                "Commercial signal lacks verified experimental workflow details (retain for targeted enrichment/watchlist).",
            )
        return (
            "plausible_hypothesis",
            "Facility/lab signal indicates plausible equipment alignment; publications unavailable or pending enrichment.",
        )

    return ("insufficient_evidence", "No technical or commercial basis established yet.")


def _split_researchers(raw: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[;|]", raw or "") if p.strip()]
    return parts


def projects_to_commercial_signals(projects: list[dict[str, Any]]) -> list[CommercialSignal]:
    """Convert extracted source-first ProjectRecord dicts into CommercialSignal items."""
    out: list[CommercialSignal] = []
    for p in projects:
        inst = str(p.get("institution") or "").strip()
        url = str(p.get("source_url") or "").strip()
        if not inst or not url:
            continue
        agency = str(p.get("funding_agency") or "").strip()
        amt = str(p.get("amount") or "").strip()
        dt = str(p.get("sanction_date") or "").strip()
        req = str(p.get("experimental_requirements") or "").strip()
        rat = str(p.get("equipment_need_rationale") or "").strip()
        obj = str(p.get("project_objective") or "").strip()
        meta_bits = [x for x in (agency, amt, dt) if x]
        prefix = f"[{', '.join(meta_bits)}] " if meta_bits else ""
        summary = f"{prefix}{obj}"
        if req:
            summary += f" | Exp req: {req}"
        if rat:
            summary += f" | Equipment rationale: {rat}"
        sig_type = str(p.get("signal_type") or "grant_or_funding")
        if sig_type not in (
            "new_lab_or_faculty",
            "grant_or_funding",
            "facility_expansion",
            "research_programme",
            "procurement_or_award",
            "other",
        ):
            sig_type = "grant_or_funding"
        out.append(
            CommercialSignal(
                signal_type=sig_type,  # type: ignore[arg-type]
                institution=inst,
                researcher=str(p.get("investigator") or "").strip(),
                laboratory=str(p.get("laboratory") or "").strip(),
                title=obj[:160] or inst,
                url=url,
                published_at=dt or None,
                summary=summary[:700],
                verbatim_snippet=req[:350],
                is_already_purchased_or_awarded=bool(p.get("is_already_purchased_or_awarded")),
            )
        )
    return out


def _is_stale_or_completed_signal(sig: CommercialSignal) -> bool:
    blob = f"{sig.published_at or ''} {sig.title} {sig.summary}".lower()
    if any(k in blob for k in ("completed", "commissioned", "already installed", "concluded")):
        return True
    has_recent = any(y in blob for y in ("2024", "2025", "2026"))
    has_old = any(y in blob for y in ("2018", "2019", "2020", "2021", "2022"))
    return has_old and not has_recent


def aggregate_and_rank_accounts(
    records: list[PaperEvidenceRecord],
    signals: list[CommercialSignal],
    product_spec: dict[str, str] | None = None,
) -> list[RankedAccount]:
    """Attribute publications and commercial signals to specific researcher/lab opportunities and rank (20/30/35/15)."""
    buckets: dict[str, dict[str, Any]] = {}
    inst_context: dict[str, list[CommercialSignal]] = {}

    def _get_bucket(
        inst_name: str,
        researcher_name: str,
        lab_name: str = "",
        author_id: str = "",
        inst_id: str = "",
    ) -> dict[str, Any]:
        inst_key = normalize_institution(inst_name) or "unknown"
        res_key = normalize_researcher(researcher_name) or normalize_researcher(lab_name) or "__lab__"
        key = f"{inst_key}::{res_key}"
        if key not in buckets:
            buckets[key] = {
                "account_key": key,
                "inst_key": inst_key,
                "institution": inst_name.strip() or "Unknown Institution",
                "lead_researcher": researcher_name.strip(),
                "laboratory": lab_name.strip(),
                "openalex_author_id": author_id.strip(),
                "openalex_institution_id": inst_id.strip(),
                "researchers": [researcher_name.strip()] if researcher_name.strip() else [],
                "records": [],
                "signals": [],
            }
        else:
            if lab_name.strip() and not buckets[key]["laboratory"]:
                buckets[key]["laboratory"] = lab_name.strip()
            if author_id.strip() and not buckets[key]["openalex_author_id"]:
                buckets[key]["openalex_author_id"] = author_id.strip()
            if inst_id.strip() and not buckets[key]["openalex_institution_id"]:
                buckets[key]["openalex_institution_id"] = inst_id.strip()
        return buckets[key]

    # 1. Index commercial signals first so matching publication records converge onto the same researcher opportunity
    for sig in signals:
        inst = sig.institution.strip() or "Unknown Institution"
        inst_key = normalize_institution(inst) or "unknown"
        r_list = _split_researchers(sig.researcher)
        if not r_list:
            inst_context.setdefault(inst_key, []).append(sig)
            b = _get_bucket(inst, "", sig.laboratory)
            b["signals"].append(sig)
        else:
            primary_res = r_list[0]
            b = _get_bucket(inst, primary_res, sig.laboratory)
            b["signals"].append(sig)
            for r in r_list:
                if r not in b["researchers"]:
                    b["researchers"].append(r)

    # 2. Attribute each paper using author_institution_pairs (with OpenAlex IDs) when available
    for rec in records:
        pairs = rec.author_institution_pairs or []
        chosen_inst = rec.institutions[0] if rec.institutions else "Unknown Institution"
        chosen_res = rec.lead_researchers[-1] if rec.lead_researchers else ""
        chosen_aid = ""
        chosen_iid = ""
        if pairs:
            # First check if any (author, institution) pair matches an existing signal bucket
            matched_pair = None
            for p in pairs:
                ik = normalize_institution(p.get("institution_name", ""))
                rk = normalize_researcher(p.get("author_name", ""))
                if ik and rk and f"{ik}::{rk}" in buckets:
                    matched_pair = p
                    break
            if matched_pair is None:
                # Prefer senior author affiliated with the primary/target institution
                matched_pair = next(
                    (p for p in reversed(pairs) if normalize_institution(p.get("institution_name", "")) == normalize_institution(chosen_inst)),
                    pairs[-1],
                )
            chosen_inst = matched_pair.get("institution_name") or chosen_inst
            chosen_res = matched_pair.get("author_name") or chosen_res
            chosen_aid = matched_pair.get("author_id") or ""
            chosen_iid = matched_pair.get("institution_id") or ""
        else:
            ik0 = normalize_institution(chosen_inst) or "unknown"
            for r in rec.lead_researchers:
                rk = normalize_researcher(r)
                if rk and f"{ik0}::{rk}" in buckets:
                    chosen_res = r
                    break
        if (normalize_institution(chosen_inst) or "unknown") == "unknown":
            continue
        b = _get_bucket(chosen_inst, chosen_res, author_id=chosen_aid, inst_id=chosen_iid)
        b["records"].append(rec)
        for r in rec.lead_researchers:
            rc = r.strip()
            if rc and rc not in b["researchers"]:
                b["researchers"].append(rc)

    ranked: list[RankedAccount] = []
    for key, b in buckets.items():
        recs: list[PaperEvidenceRecord] = b["records"]
        sigs: list[CommercialSignal] = b["signals"]
        ctx_sigs: list[CommercialSignal] = [
            s for s in inst_context.get(b["inst_key"], []) if s not in sigs
        ]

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
            if (
                r.external_facility_dependence
                and "not stated" not in r.external_facility_dependence.lower()
                and "not reported" not in r.external_facility_dependence.lower()
            ):
                has_ext_dep = True
            for pp in r.pain_points:
                if pp.attribution_is_authors_own_system:
                    own_pps.append(f"[{pp.category}] {pp.description}")
            if r.product_match:
                if r.product_match.addresses_pain_point:
                    pm_count += 1
                if r.product_match.creates_future_opportunity:
                    opp_count += 1

        # Signal inspection (only active/non-stale signals attributed to THIS opportunity)
        active_sigs = [s for s in sigs if not _is_stale_or_completed_signal(s)]
        sig_types = {s.signal_type for s in active_sigs}
        has_negative_opp = any(
            s.is_already_purchased_or_awarded or s.signal_type == "procurement_or_award"
            for s in sigs
        )
        sig_blob = " ".join(f"{s.title} {s.summary} {s.verbatim_snippet}" for s in active_sigs).lower()
        if any(kw in sig_blob for kw in ("inup", "external facility", "shared facility")):
            has_ext_dep = True

        has_new_lab = "new_lab_or_faculty" in sig_types
        has_expansion = "facility_expansion" in sig_types
        has_grant = "grant_or_funding" in sig_types
        has_paper_funding = bool(funding)
        has_programme = "research_programme" in sig_types
        has_commercial_timing = has_new_lab or has_expansion or has_grant or has_programme

        convergence: list[str] = []
        if recs:
            convergence.append("experimental_publication")
        if own_pps:
            convergence.append(f"own_system_pain_points({len(own_pps)})")
        if has_ext_dep:
            convergence.append("external_facility_dependence")
        if has_new_lab:
            convergence.append("new_lab_or_faculty")
        if has_expansion:
            convergence.append("facility_expansion")
        if has_grant:
            convergence.append("funded_research_grant")
        if has_programme:
            convergence.append("emerging_research_programme")

        # 1. Scientific & product compatibility (0-20)
        compat = 0
        if recs:
            compat += min(10, len(recs) * 6)
        if pm_count or opp_count:
            compat += min(8, pm_count * 4 + opp_count * 4)
        if sigs and any(
            kw in sig_blob
            for kw in ("perovskite", "thin-film", "thin film", "pvd", "sputter", "evaporat", "battery", "solar", "glovebox", "cleanroom", "htl")
        ):
            compat += 12 if not recs else 4
        compat = min(20, compat)

        # 2. Emerging equipment requirement (0-30)
        req_pts = 0
        if own_pps:
            req_pts += min(12, len(own_pps) * 6)
        if has_ext_dep:
            req_pts += 8
        if has_expansion:
            req_pts += 14
        if has_new_lab:
            req_pts += 12
        if has_grant and (has_new_lab or has_expansion or has_ext_dep or own_pps):
            req_pts += 6
        if not has_commercial_timing and not has_expansion:
            req_pts = min(16, req_pts)
        req_pts = min(30, req_pts)

        # 3. Future buying potential & timing (0-35)
        timing_pts = 0
        if has_new_lab:
            timing_pts += 16
        if has_expansion:
            timing_pts += 18
        if has_grant:
            timing_pts += 12
        if has_programme:
            timing_pts += 9
        # Convergence bonus when >= 2 independent positive signals align
        pos_dims = sum([bool(recs), bool(own_pps), has_ext_dep, has_new_lab, has_expansion, has_grant, has_programme])
        if pos_dims >= 2 and has_commercial_timing:
            timing_pts += 6
        if pos_dims >= 3 and has_commercial_timing:
            timing_pts += 4
        if not has_commercial_timing:
            # Paper-only pain point without commercial timing cannot outrank credible emerging need
            timing_pts = min(8, 4 if own_pps or has_ext_dep else 2)
        if has_negative_opp:
            timing_pts = min(5, timing_pts)
        timing_pts = min(35, timing_pts)

        # 4. Financial capacity (0-15)
        fin_pts = 4
        if has_grant and ("dst-fist" in sig_blob or "serb" in sig_blob or "anrf" in sig_blob):
            fin_pts = 13
        elif has_grant:
            fin_pts = 11
        elif has_new_lab or has_expansion:
            fin_pts = 8
        elif has_paper_funding:
            fin_pts = 7
        elif recs:
            fin_pts = 5
        if has_negative_opp:
            fin_pts = min(6, fin_pts)
        fin_pts = min(15, fin_pts)

        breakdown = PreliminaryScoreBreakdown(
            scientific_product_compatibility=compat,
            emerging_equipment_requirement=req_pts,
            future_buying_potential_and_timing=timing_pts,
            financial_capacity=fin_pts,
            convergence_signals=convergence,
        )
        score = compat + req_pts + timing_pts + fin_pts
        if has_negative_opp:
            score = min(25, score)

        reasons = list(convergence)
        if has_negative_opp:
            reasons.append("negative_own_opportunity_signal")

        linked_papers = [
            {
                "work_id": r.work_id,
                "doi": r.doi,
                "title": r.title,
                "publication_year": r.publication_year,
                "source_url": r.source_url,
                "content_scope": r.content_scope,
                "materials": r.materials[:8],
                "existing_methods_instruments": r.existing_methods_instruments[:6],
                "pain_points": [pp.model_dump(mode="json") for pp in r.pain_points[:4]],
                "product_match": r.product_match.model_dump(mode="json") if r.product_match else None,
            }
            for r in recs[:6]
        ]
        tech_hyp = build_technical_hypothesis(recs, sigs, materials, methods, product_spec=product_spec)
        tech_qual, tech_qual_reason = qualify_technical_fit(
            paper_count=len(recs),
            product_match_count=pm_count,
            future_opportunity_papers=opp_count,
            technical_hypothesis=tech_hyp,
            commercial_signals=sigs,
            product_spec=product_spec,
            records=recs,
        )

        ranked.append(
            RankedAccount(
                account_key=key,
                institution=b["institution"],
                lead_researcher=b["lead_researcher"],
                laboratory=b["laboratory"],
                openalex_author_id=b.get("openalex_author_id", ""),
                openalex_institution_id=b.get("openalex_institution_id", ""),
                researchers=b["researchers"][:10],
                paper_count=len(recs),
                full_text_papers=ft_count,
                own_system_pain_points=len(own_pps),
                product_match_count=pm_count,
                future_opportunity_papers=opp_count,
                commercial_signals=sigs,
                institution_context_signals=ctx_sigs,
                linked_papers=linked_papers,
                technical_hypothesis=tech_hyp,
                technical_qualification=tech_qual,
                technical_qualification_reason=tech_qual_reason,
                paper_titles=[r.title for r in recs[:6]],
                pain_point_summaries=own_pps[:6],
                materials=materials[:12],
                methods=methods[:10],
                funding_mentions=funding[:8],
                preliminary_breakdown=breakdown,
                rank_score=score,
                rank_reasons=reasons,
            )
        )

    ranked.sort(
        key=lambda a: (
            a.rank_score,
            len(a.preliminary_breakdown.convergence_signals) if a.preliminary_breakdown else 0,
            len(a.commercial_signals),
            a.own_system_pain_points,
        ),
        reverse=True,
    )
    return ranked


def build_compact_evidence_packet(acct: RankedAccount, inv_summary: str) -> str:
    """Build a compact structured evidence packet for the independent validator to minimize token waste."""
    lab_str = f" | Lab: {acct.laboratory}" if acct.laboratory else ""
    lines = [
        f"Opportunity Key: {acct.account_key}{lab_str} | Preliminary Rank: {acct.rank_score}/100",
        f"Convergence Signals: {', '.join(acct.rank_reasons) or 'none'}",
    ]
    if acct.commercial_signals:
        lines.append("Commercial Triggers & Sources:")
        for s in acct.commercial_signals[:4]:
            lines.append(f"  - [{s.signal_type}] {s.summary} (Source: {s.url})")
    if acct.institution_context_signals:
        lines.append("Institution Context (NOT automatically attributed to this researcher):")
        for s in acct.institution_context_signals[:2]:
            lines.append(f"  - [{s.signal_type}] {s.summary} (Source: {s.url})")
    if acct.technical_hypothesis and acct.technical_hypothesis.claim_basis != "none":
        th = acct.technical_hypothesis
        lines.append(
            f"Technical Hypothesis ({th.claim_basis}): Material={th.material_or_sample} | "
            f"Process={th.existing_experimental_process} | Need={th.limitation_or_requirement[:180]} | "
            f"Config={th.recommended_configuration[:180]} | Improvement={th.expected_improvement[:160]} | "
            f"Alternatives={th.alternative_methods[:140]}"
        )
    if acct.linked_papers:
        lines.append("Linked Scientific Papers & Passages:")
        for lp in acct.linked_papers[:3]:
            doi_s = f"DOI:{lp['doi']} " if lp.get("doi") else ""
            lines.append(f"  - {doi_s}{lp.get('title', '')[:100]} [{lp.get('content_scope', '')}]")
            for pp in (lp.get("pain_points") or [])[:2]:
                if pp.get("verbatim_passage"):
                    lines.append(f"    * [{pp.get('claim_type', '')}] \"{str(pp['verbatim_passage'])[:200]}\"")
            pm = lp.get("product_match") or {}
            if pm.get("rationale"):
                lines.append(f"    * Match rationale: {str(pm['rationale'])[:200]}")
    elif acct.paper_titles:
        lines.append(f"Publications ({acct.paper_count}): " + "; ".join(acct.paper_titles[:3]))
    if acct.pain_point_summaries:
        lines.append("Scientific Pain Points: " + "; ".join(acct.pain_point_summaries[:3]))
    if acct.funding_mentions:
        lines.append("Funding Mentions: " + "; ".join(acct.funding_mentions[:3]))
    lines.append("Targeted Investigation Findings:")
    lines.append(inv_summary[:1300])
    lines.append(
        "Unresolved Questions to Challenge: "
        "(1) Does this specific researcher/lab already own equivalent PVD/thermal evaporation equipment? "
        "(2) Is any active institutional tender tied to this researcher or an unrelated group? "
        "(3) Does the researcher have PI purchasing authority and usable equipment budget?"
    )
    return "\n".join(lines)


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
    target_qualified: int = 0,
    max_promoted_total: int | None = None,
    register_queries: list[str] | None = None,
    max_register_sources: int = 12,
    exclude_candidates: set[str] | None = None,
) -> dict[str, Any]:
    """Execute Milestone 3-5A end-to-end: paper intel + source-first registers + signals -> rank -> selective investigate + validate."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env
    from app.research_harness.source_first_discovery import run_source_first_discovery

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
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=SharedCallBudget(max(30, len(signal_queries) + 10)),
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
    for i in range(0, min(len(raw_sig_hits), 45), 15):
        chunk_hits = raw_sig_hits[i : i + 15]
        hits_block = "\n\n".join(
            f"- title: {h['title']}\n  url: {h['url']}\n  published_at: {h['published_at']}\n  excerpts: {' | '.join(h['excerpts'])}"
            for h in chunk_hits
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

    # Stage 2b: Source-first primary register & programme discovery (if register_queries provided)
    source_first_summary: dict[str, Any] = {"sources_fetched": 0, "projects_extracted": 0, "total_tokens": 0, "llm_calls": 0}
    if register_queries:
        sf_res = run_source_first_discovery(
            product_key=product_key,
            register_queries=register_queries,
            out_dir=out_dir / "source_first",
            max_sources=max_register_sources,
            batch_size=2,
        )
        source_first_summary = {k: v for k, v in sf_res.items() if k != "projects"}
        signals.extend(projects_to_commercial_signals(sf_res.get("projects", [])))

    # Stage 3: Account aggregation & ranking
    ranked = aggregate_and_rank_accounts(records, signals, product_spec=spec)
    (out_dir / "ranked_accounts.json").write_text(
        json.dumps([a.model_dump(mode="json") for a in ranked], indent=2),
        encoding="utf-8",
    )

    # Stage 4: Selective deep investigation + independent validation on top-K technically qualified accounts
    norm_excludes = {normalize_researcher(x) for x in (exclude_candidates or set()) if normalize_researcher(x)}

    def _is_excluded(a: RankedAccount) -> bool:
        if not norm_excludes:
            return False
        candidates_to_check = [a.lead_researcher, a.laboratory, a.institution] + list(a.researchers)
        return any(normalize_researcher(c) in norm_excludes for c in candidates_to_check if c)

    eligible = [
        a for a in ranked
        if (a.lead_researcher or a.laboratory or a.commercial_signals)
        and a.institution != "Unknown Institution"
        and a.technical_qualification in ("supported_match", "plausible_hypothesis")
        and not _is_excluded(a)
    ]
    cap_total = max_promoted_total if max_promoted_total is not None else top_k
    cursor = min(top_k, len(eligible))
    selected = eligible[:cursor]
    inv_tokens = 0
    inv_calls = 0
    val_tokens = 0
    val_calls = 0
    validated_leads: list[dict[str, Any]] = []

    def _run_batch(batch: list[RankedAccount]) -> None:
        nonlocal inv_tokens, inv_calls, val_tokens, val_calls
        if not batch:
            return
        st4 = _investigate_and_validate_accounts(
            selected=batch,
            product_key=product_key,
            out_dir=out_dir,
            spec=spec,
            endpoint=endpoint,
            api_key=api_key,
            model=model,
            AIAgent=AIAgent,
            registry=registry,
            max_inv_iterations=6,
        )
        inv_tokens += st4["inv_tokens"]
        inv_calls += st4["inv_calls"]
        val_tokens += st4["val_tokens"]
        val_calls += st4["val_calls"]
        validated_leads.extend(st4["validated_leads"])

    _run_batch(selected)
    while target_qualified > 0 and cursor < min(cap_total, len(eligible)):
        qual_count = sum(
            1
            for vl in validated_leads
            if int(((vl.get("validation") or {}).get("report") or {}).get("buying_potential_score") or 0) >= 50
        )
        if qual_count >= target_qualified:
            break
        nxt = eligible[cursor : min(cursor + 3, cap_total, len(eligible))]
        if not nxt:
            break
        cursor += len(nxt)
        selected.extend(nxt)
        _run_batch(nxt)

    total_tokens = (
        int(paper_res.get("total_tokens") or 0)
        + signal_tokens
        + int(source_first_summary.get("total_tokens") or 0)
        + inv_tokens
        + val_tokens
    )
    incomplete_count = sum(
        1
        for vl in validated_leads
        if ((vl.get("validation") or {}).get("report") or {}).get("assessment_status") == "incomplete"
        or ((vl.get("validation") or {}).get("report") or {}).get("buying_potential_score") is None
    )
    report = {
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "paper_intel_summary": {k: v for k, v in paper_res.items() if k not in ("records", "accounts")},
        "source_first_summary": source_first_summary,
        "parallel_calls": parallel_calls,
        "parallel_failures": parallel_failures,
        "signals_extracted": len(signals),
        "ranked_accounts_total": len(ranked),
        "selected_for_investigation": len(selected),
        "incomplete_assessments": incomplete_count,
        "tokens": {
            "paper_intel_tokens": int(paper_res.get("total_tokens") or 0),
            "signal_tokens": signal_tokens,
            "source_first_tokens": int(source_first_summary.get("total_tokens") or 0),
            "investigation_tokens": inv_tokens,
            "validation_tokens": val_tokens,
            "total_tokens": total_tokens,
        },
        "llm_calls": {
            "paper_intel_calls": int(paper_res.get("llm_calls") or 0),
            "signal_calls": signal_llm_calls,
            "source_first_calls": int(source_first_summary.get("llm_calls") or 0),
            "investigation_calls": inv_calls,
            "validation_calls": val_calls,
        },
        "validated_leads": validated_leads,
    }
    (out_dir / "population_pipeline_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _investigate_and_validate_accounts(
    *,
    selected: list[RankedAccount],
    product_key: str,
    out_dir: Path,
    spec: dict[str, str],
    endpoint: str,
    api_key: str,
    model: str,
    AIAgent: Any,
    registry: Any,
    max_inv_iterations: int = 7,
) -> dict[str, Any]:
    """Run bounded selective investigation + compact-packet independent validation on ranked opportunities."""
    from app.research_harness.hermes_validator import _build_runtime, validate_candidate

    _, _, _, _, _, _, _, gateway = _build_runtime(out_dir)
    register_scientra_tools(registry, gateway)

    inv_tokens = 0
    inv_calls = 0
    val_tokens = 0
    val_calls = 0
    validated_leads: list[dict[str, Any]] = []

    for acct in selected:
        seed_lines = [
            f"- Opportunity: {acct.account_key} | Preliminary Rank: {acct.rank_score}/100 ({', '.join(acct.rank_reasons)})",
        ]
        if acct.technical_hypothesis and acct.technical_hypothesis.claim_basis != "none":
            th = acct.technical_hypothesis
            seed_lines.append(
                f"- Technical hypothesis ({th.claim_basis}): Material={th.material_or_sample} | "
                f"Process={th.existing_experimental_process} | Config={th.recommended_configuration}"
            )
        if acct.linked_papers:
            for lp in acct.linked_papers[:3]:
                doi_s = f"DOI:{lp['doi']} " if lp.get("doi") else ""
                seed_lines.append(f"- Paper: {doi_s}{lp.get('title', '')}")
        elif acct.paper_titles:
            seed_lines.append(f"- Papers ({acct.paper_count}): {'; '.join(acct.paper_titles[:3])}")
        if acct.pain_point_summaries:
            seed_lines.append(f"- Own-system pain points: {'; '.join(acct.pain_point_summaries[:3])}")
        if acct.methods:
            seed_lines.append(f"- Methods/instruments observed: {', '.join(acct.methods[:5])}")
        if acct.commercial_signals:
            sig_txt = "; ".join(f"[{s.signal_type}] {s.summary} ({s.url})" for s in acct.commercial_signals[:3])
            seed_lines.append(f"- Attributed commercial signals: {sig_txt}")
        if acct.institution_context_signals:
            ctx_txt = "; ".join(f"[{s.signal_type}] {s.summary} ({s.url})" for s in acct.institution_context_signals[:2])
            seed_lines.append(f"- Institution context (not yet attributed to researcher): {ctx_txt}")

        inv_agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=max_inv_iterations,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        target_name = acct.lead_researcher or acct.laboratory or f"{acct.institution} Research Facility"
        inv_res = inv_agent.run_conversation(
            _SELECTIVE_INVESTIGATE_PROMPT.format(
                manufacturer=spec["manufacturer"],
                family=spec["family"],
                product_summary=spec["summary"],
                researcher=target_name,
                institution=acct.institution,
                seed_brief="\n".join(seed_lines),
            )
        )
        inv_calls += inv_res.get("api_calls") or 0
        inv_tokens += inv_res.get("total_tokens") or 0

        inv_text = str(inv_res.get("final_response") or "\n".join(seed_lines))
        compact_packet = build_compact_evidence_packet(acct, inv_text)

        ckey = _candidate_key(target_name, acct.institution)
        v_res = validate_candidate(
            candidate_key=ckey,
            name=target_name,
            institution=acct.institution,
            product_key=product_key,
            prior_summary=compact_packet,
            out_dir=out_dir,
            allow_reinvestigate=False,
        )
        val_calls += v_res.get("api_calls") or v_res.get("validator_api_calls") or 0
        val_tokens += v_res.get("total_tokens") or v_res.get("validator_tokens") or 0
        validated_leads.append(
            {
                "account_key": acct.account_key,
                "rank_score": acct.rank_score,
                "preliminary_breakdown": acct.preliminary_breakdown.model_dump(mode="json") if acct.preliminary_breakdown else None,
                "rank_reasons": acct.rank_reasons,
                "researcher": target_name,
                "laboratory": acct.laboratory,
                "institution": acct.institution,
                "technical_hypothesis": acct.technical_hypothesis.model_dump(mode="json") if acct.technical_hypothesis else None,
                "linked_papers": acct.linked_papers,
                "commercial_signals": [s.model_dump(mode="json") for s in acct.commercial_signals],
                "investigation_tokens": inv_res.get("total_tokens") or 0,
                "validation": v_res,
            }
        )

    return {
        "inv_tokens": inv_tokens,
        "inv_calls": inv_calls,
        "val_tokens": val_tokens,
        "val_calls": val_calls,
        "validated_leads": validated_leads,
    }


def re_rank_and_investigate_archived(
    *,
    archived_dir: Path,
    out_dir: Path,
    product_key: str = "korvus",
    top_k: int = 4,
) -> dict[str, Any]:
    """Reuse archived papers, pain points, and commercial signals to re-rank and validate top-K opportunities."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = PRODUCT_SPECS[product_key]

    pe = json.loads((archived_dir / "paper_intel" / "paper_evidence.json").read_text(encoding="utf-8"))
    ra_old = json.loads((archived_dir / "ranked_accounts.json").read_text(encoding="utf-8"))

    records = [PaperEvidenceRecord.model_validate(r) for r in pe.get("records", [])]
    signals: list[CommercialSignal] = []
    for acct in ra_old:
        for s in acct.get("commercial_signals", []):
            signals.append(CommercialSignal.model_validate(s))

    ranked = aggregate_and_rank_accounts(records, signals)
    (out_dir / "ranked_accounts.json").write_text(
        json.dumps([a.model_dump(mode="json") for a in ranked], indent=2),
        encoding="utf-8",
    )

    selected = [a for a in ranked if a.lead_researcher and a.institution != "Unknown Institution"][:top_k]

    AIAgent, registry = _init_hermes()
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    stage4 = _investigate_and_validate_accounts(
        selected=selected,
        product_key=product_key,
        out_dir=out_dir,
        spec=spec,
        endpoint=endpoint,
        api_key=api_key,
        model=model,
        AIAgent=AIAgent,
        registry=registry,
        max_inv_iterations=7,
    )

    report = {
        "product": product_key,
        "mode": "archived_rerank_and_validate",
        "elapsed_seconds": round(time.time() - t0, 2),
        "archived_records": len(records),
        "archived_signals": len(signals),
        "ranked_opportunities_total": len(ranked),
        "selected_for_investigation": len(selected),
        "tokens": {
            "investigation_tokens": stage4["inv_tokens"],
            "validation_tokens": stage4["val_tokens"],
            "total_tokens": stage4["inv_tokens"] + stage4["val_tokens"],
        },
        "llm_calls": {
            "investigation_calls": stage4["inv_calls"],
            "validation_calls": stage4["val_calls"],
        },
        "validated_leads": stage4["validated_leads"],
    }
    (out_dir / "re_ranked_evaluation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def re_evaluate_archived_with_source_recovery(
    *,
    archived_dir: Path,
    out_dir: Path,
    product_key: str = "korvus",
    top_k: int = 6,
) -> dict[str, Any]:
    """Reuse archived papers/signals, recover full content for archived register URLs, include lab accounts, and validate."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env
    from app.research_harness.source_first_discovery import fetch_and_extract_projects_from_urls

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = PRODUCT_SPECS[product_key]

    pe = json.loads((archived_dir / "paper_intel" / "paper_evidence.json").read_text(encoding="utf-8"))
    ra_old = json.loads((archived_dir / "ranked_accounts.json").read_text(encoding="utf-8"))
    sf_old = json.loads((archived_dir / "source_first" / "source_first_projects.json").read_text(encoding="utf-8"))

    records = [PaperEvidenceRecord.model_validate(r) for r in pe.get("records", [])]
    # Collect unique register URLs from source_first_projects.json (falling back to commercial_signals URLs)
    reg_urls: dict[str, dict[str, Any]] = {}
    for p in sf_old.get("projects", []):
        u = str(p.get("source_url") or "").strip()
        if u and u not in reg_urls:
            reg_urls[u] = {"url": u, "title": p.get("institution") or u, "excerpts": []}

    sf_res = fetch_and_extract_projects_from_urls(
        url_items=list(reg_urls.values()),
        product_key=product_key,
        out_dir=out_dir / "source_first",
        batch_size=2,
    )

    # Keep non-source-first snippet signals from archived ranked_accounts + add newly recovered project signals
    old_reg_urls = set(reg_urls.keys())
    signals: list[CommercialSignal] = []
    for acct in ra_old:
        for s in acct.get("commercial_signals", []):
            if str(s.get("url") or "").strip() not in old_reg_urls:
                signals.append(CommercialSignal.model_validate(s))
    signals.extend(projects_to_commercial_signals(sf_res.get("projects", [])))

    ranked = aggregate_and_rank_accounts(records, signals)
    (out_dir / "ranked_accounts.json").write_text(
        json.dumps([a.model_dump(mode="json") for a in ranked], indent=2),
        encoding="utf-8",
    )

    eligible = [
        a for a in ranked
        if (a.lead_researcher or a.laboratory or a.commercial_signals)
        and a.institution != "Unknown Institution"
    ]
    selected = eligible[:top_k]

    AIAgent, registry = _init_hermes()
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    stage4 = _investigate_and_validate_accounts(
        selected=selected,
        product_key=product_key,
        out_dir=out_dir,
        spec=spec,
        endpoint=endpoint,
        api_key=api_key,
        model=model,
        AIAgent=AIAgent,
        registry=registry,
        max_inv_iterations=6,
    )

    incomplete_count = sum(
        1
        for vl in stage4["validated_leads"]
        if ((vl.get("validation") or {}).get("report") or {}).get("assessment_status") == "incomplete"
        or ((vl.get("validation") or {}).get("report") or {}).get("buying_potential_score") is None
    )
    report = {
        "product": product_key,
        "mode": "archived_source_recovery_and_lab_accounts",
        "elapsed_seconds": round(time.time() - t0, 2),
        "source_first_summary": {k: v for k, v in sf_res.items() if k != "projects"},
        "archived_records": len(records),
        "total_signals_fused": len(signals),
        "ranked_opportunities_total": len(ranked),
        "selected_for_investigation": len(selected),
        "incomplete_assessments": incomplete_count,
        "tokens": {
            "source_first_tokens": int(sf_res.get("total_tokens") or 0),
            "investigation_tokens": stage4["inv_tokens"],
            "validation_tokens": stage4["val_tokens"],
            "total_tokens": int(sf_res.get("total_tokens") or 0) + stage4["inv_tokens"] + stage4["val_tokens"],
        },
        "llm_calls": {
            "source_first_calls": int(sf_res.get("llm_calls") or 0),
            "investigation_calls": stage4["inv_calls"],
            "validation_calls": stage4["val_calls"],
        },
        "validated_leads": stage4["validated_leads"],
    }
    (out_dir / "source_recovery_evaluation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report

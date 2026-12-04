"""Canonical Scientra V1 Hybrid Agentic Scientific & Commercial Intelligence Pipeline."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app.commercial.adaptive_qualification import (
    CommercialValidationReport,
    parse_validation_report,
)
from app.cp5.evidence import exact_quote
from app.research_harness.adaptive_planner import (
    PlannerResult,
    classify_institution_category,
    run_adaptive_planner,
)
from app.research_harness.hermes_gateway import (
    ObservationStore,
    TaskStore,
    _candidate_key,
    register_scientra_tools,
)
from app.research_harness.hermes_runner import _build_runtime, _init_hermes, _rehydrate_sources
from app.research_harness.opportunity_models import (
    ConsortiumRoles,
    DecisionJournalStore,
    DiscoveryStrategy,
    OpportunityDossier,
    OpportunitySeed,
    OutreachPriorityBreakdown,
    ResourceLedger,
    TemporalEvidence,
)
from app.research_harness.population_pipeline import (
    classify_researcher_identity,
    normalize_institution,
    normalize_researcher,
)
from app.research_harness.product_profile import ProductCapabilityProfile, build_product_profile_from_brochure


_V1_SCREEN_PROMPT = """Lightweight Stage-2 screening for **{manufacturer} {family}**:
Product Profile:
{profile_summary}

Opportunity: **{name}** | Lab: **{laboratory}** | Institution: **{institution}**
Programme: **{programme}** | Initial Signal: {initial_signal} | Seed URLs: {seed_urls}
Source-matched structured scientific paper evidence:
{scientific_context}
{cutoff_note}

Run AT MOST 2 searches (`scientra_web_search` and/or `scientra_search_author_publications`).
Distinguish AFFIRMATIVE mismatch from incomplete search:
- Use the supplied paper records to assess author/institution attribution, actual experimental methods, materials, and product-specific relevance. Do not ignore these records and then mark the candidate uncertain solely because a search did not rediscover them.
- A research-method match supports scientific screening only; do not infer incremental equipment need or buying intent from publications, funding, or product fit.
- Return `"verdict": "reject"` ONLY if affirmative evidence shows the target is purely computational/theory-only WITH NO experimental programme, a student/non-PI, or in an unrelated clinical/biological domain.
- NOTE: Computational recruitment under an experimental PI or experimental quantum/materials programme is NOT a rejection!
- Return `"verdict": "pass"` if experimental alignment is plausible or confirmed.
- Return `"verdict": "uncertain"` if 2 searches do not surface enough evidence.

Also assess whether another bounded investigation is likely to produce useful commercial intelligence. Cite only sources actually inspected or supplied; use `unknown` when evidence is missing. Do not treat scientific relevance as buying intent, nor infer replacement from equipment age.
Return ONLY a JSON object:
{{"verdict": "pass" | "uncertain" | "reject", "reason": "<concise reason>", "priority_evidence": {{
"scientific_fit": "strong | moderate | weak | unknown", "research_recency": "current_2y | recent_5y | stale | unknown",
"new_programme": "verified | suggested | none | unknown", "lab_development": "verified | suggested | none | unknown",
"existing_equipment": "adequate | documented_gap | none_reported | unknown", "financial_pathway": "awarded_funding | credible_pathway | none_verified | unknown",
"procurement_stage": "planned | formal | completed | none | unknown", "source_quality": "primary | secondary | snippet_only | unknown",
"investigation_value": "high | medium | low", "evidence_note": "<brief evidence-backed explanation>", "source_urls": ["<inspected URL>"]}}}}"""


_V1_INVESTIGATE_PROMPT = """You are an experienced technical salesperson and scientific researcher investigating ONE opportunity for **{manufacturer} {family}**.
Product Profile:
{profile_summary}

Opportunity ID: `{opportunity_id}`
Researcher: **{name}** | Lab: **{laboratory}** | Institution: **{institution}**
Programme: **{programme}** | Discovery Strategy: `{strategy}`
Initial Signal: {initial_signal}
Seed URLs: {seed_urls}
Candidates linked to the same project/procurement opportunity (preserve distinct people and roles): {related_candidates}
Evidence connecting those records: {consolidation_evidence}
Optional broad scientific enrichment status: {broad_scientific_enrichment_status}. A timeout/failure means no broad model-extracted claims were verified.
Topic-level scientific evidence (not attributed to this researcher unless independently resolved): {topic_scientific_evidence}
Structured paper intelligence: {scientific_context}
{cutoff_note}

### Mandatory Hypothesis-Driven Cross-Questioning Loop
1. **Establish what is known** and form:
   - Scientific hypothesis (materials, device/sample workflow, limitations)
   - Product capability hypothesis (specific model/configuration from the profile above, NOT a generic catalog)
   - Commercial acquisition hypothesis (why new/incremental equipment may be needed now)
2. **Iterate with targeted follow-up questions (at most 6 research/retrieval tool calls, including author-publication retrieval):**
   - First inspect the supplied source-matched publication records. If they include a verified author ID and author-attributed works, use those records without repeating author resolution or retrieval. Otherwise, make the first tool call `scientra_search_author_publications` for `{name}` at `{institution}`, using a publication query derived from the uploaded product capability profile, before any web search or fetch.
   - Reuse any `source:...` identifiers in the supplied initial evidence with `scientra_read_source`; fetch again only if the retained capture does not address the required question.
   - When retrieval is needed, **first resolve the named researcher and retrieve publications by verified author ID.** Call `scientra_search_author_publications` with the exact name and current or publication-relevant institution established by primary-source evidence. If current affiliation differs from the seed, verify the move and keep previous/current institutions distinct. Inspect the returned verification status, author ID, per-work author attribution and publication-time affiliations; stop attribution if identity is unresolved or ambiguous.
   - Select only publications whose materials, methods and research objectives match the actual product capability profile. Extract scientific methods, requirements, explicit limitations and exact passages only from selected works. Preserve DOI, year, verified author ID/name and publication-time affiliation. Do not use broad topic results as a substitute for a named researcher's publication list.
   - Use `scientra_search_author_publications` (to disambiguate the researcher in OpenAlex and inspect their real papers without name collisions).
   - Use `scientra_web_search` + `scientra_fetch_source` + `scientra_read_source` (with `keywords`) to inspect lab pages, recruitment ads, grants, consortium roles (funding hub vs spoke vs equipment destination), and relocation history (equipment at a previous institution does NOT satisfy new-lab demand).
   - **Actively search for contradictory evidence:** existing equivalent lab equipment, indigenous in-house equipment building, already-awarded tenders, or adequate shared facilities.
   - **Record source-backed facts incrementally:** immediately after reading each relevant primary source or author-publication result, call `scientra_record_observations_batch` with its exact quote and source ID where available, before another search. For OpenAlex metadata without a quote-backed source capture, preserve the DOI and exact author/affiliation metadata in the structured publication assessment; do not misrepresent it as a quote-backed observation. Record contradictions and completed negative checks too. Never defer observations until the final turn.
   - **Record your reasoning steps** using `scientra_record_decision` (`opportunity_id="{opportunity_id}"`) whenever a search reveals an uncertainty, changes your hypothesis, or resolves a question. Do not repeat a resolved search objective.
3. Use `relocation` only when a primary-source passage explicitly establishes the move; relocation alone never establishes equipment demand. Every observation MUST include `opportunity_id="{opportunity_id}"`; this evidence belongs to this project only. Stop once the principal equipment-gap and buying-timing questions are answered, or after two targeted checks fail to resolve them. A blocked or failed source is not a negative finding.
4. Return ONLY a JSON object:
{{
  "researcher_name": "...",
  "researcher_role": "...",
  "openalex_author_id": "...",
  "contact_info": "...",
  "laboratory": "...",
  "institution": "...",
  "previous_institution": "...",
  "relocation_detected": false,
  "consortium_roles": {{"funding_hub": "", "spoke_institution": "", "purchasing_organization": "", "equipment_destination": ""}},
  "research_programme": "...",
  "relevant_publications": [{{"doi":"...","title":"...","verified_author":"...","publication_date":"...","content_scope":"abstract_only|full_text|title_only","materials":[],"methods":[],"instruments_and_configurations":[],"limitations":[],"future_work":"...","external_facility_dependence":"...","supporting_passages":[],"product_configuration_match":"...","expected_experimental_improvement":"...","alternatives":"..."}}],
  "materials_and_objectives": "...",
  "existing_experimental_processes": "...",
  "scientific_requirements_or_limitations": "...",
  "proposed_manufacturer_configuration": "...",
  "expected_experimental_benefits": "...",
  "alternative_approaches": "...",
  "technical_qualification": "supported_match | plausible_hypothesis | insufficient_evidence | incompatible",
  "emerging_demand_hypothesis": "...",
  "existing_equipment_and_facility_access": "...",
  "incremental_equipment_rationale": "...",
  "funding_and_financial_pathway": "...",
  "commercial_timing": "...",
  "acquisition_strategy": "buy_turnkey | indigenous_build | upgrade_component | shared_facility | outsource | unknown",
  "technical_engagement_rationale": "specific documented scientific problem a manufacturer discussion or demonstration could help clarify; empty if none",
  "strategic_application_rationale": "specific application-development value supported by evidence; do not imply collaboration interest; empty if none",
  "recommended_sales_action": "specific scientifically-informed next step"
}}"""


def _extract_json_obj(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _parse_screen_response(
    result: dict[str, Any], *, terminated: bool, worker_exit_code: int | None = None
) -> dict[str, Any] | None:
    """Accept a complete screen contract even if the agent hit its iteration cap.

    A valid final JSON contract is sufficient only when the worker exited normally
    and did not report an exception. Timed-out, failed, or malformed workers remain
    incomplete and cannot be promoted.
    """
    if terminated or (worker_exit_code is not None and worker_exit_code != 0) or result.get("error"):
        return None
    parsed = _extract_json_obj(str(result.get("final_response") or ""))
    verdict = str(parsed.get("verdict") or "").strip().casefold()
    reason = parsed.get("reason")
    if verdict not in {"pass", "uncertain", "reject"} or not isinstance(reason, str) or not reason.strip():
        return None
    assessment = parsed.get("priority_evidence")
    contract: dict[str, Any] = {"verdict": verdict, "reason": reason.strip()}
    if isinstance(assessment, dict):
        contract["priority_evidence"] = assessment
    return contract


def _investigation_completion(result: dict[str, Any], task: dict[str, Any]) -> tuple[str, str]:
    """Reconcile worker output with the durable task state, including missing timeout results."""
    if result.get("completed"):
        return "completed", "completed"
    if result.get("error"):
        return "failed", "worker_error"
    stop_reason = str(task.get("stop_reason") or "")
    if task.get("status") in {"incomplete", "running"} or task.get("terminated_pid") or stop_reason:
        return "incomplete", stop_reason or "worker_interrupted"
    if result:
        return "incomplete", "worker_returned_incomplete"
    return "not_run", "worker_result_missing"


def score_seed_for_promotion(seed: OpportunitySeed) -> tuple[int, list[str]]:
    """Evidence-led, explainable screening score; unknowns remain eligible for bounded follow-up."""
    text = " ".join((seed.initial_signal, seed.project_or_programme, " ".join(seed.seed_urls))).casefold()

    def asserted(marker: str) -> bool:
        for match in re.finditer(re.escape(marker), text):
            start = text.rfind(".", max(0, match.start() - 90), match.start())
            start = max(start, text.rfind(";", max(0, match.start() - 90), match.start()))
            context = text[max(start + 1, match.start() - 75) : match.end() + 35]
            if not re.search(
                r"\b(?:no evidence(?: of)?|not evidence(?: of)?|not established|"
                r"not confirmed|not verified|unknown|unverified|without|no current|"
                r"no documented|no substantiated|lacks|lack of|absence of|unconfirmed)\b",
                context,
            ):
                return True
        return False

    score = 0
    reasons: list[str] = []
    signals = (
        (3, ("recruit", "postdoc", "phd", "research assistant", "project staff", "new laboratory", "new lab"), "dated programme or laboratory formation signal"),
        (3, ("grant", "funded", "funding", "anrf", "dst-fist", "national quantum mission", "serb"), "potential funding or mission signal"),
        (3, ("mbe", "molecular beam epitaxy", "sputter", "thin film", "deposition", "epitax", "device fabrication", "quantum device"), "product-adjacent experimental method"),
        (2, ("instrument", "equipment", "facility", "infrastructure", "procurement", "expansion", "relocat"), "equipment or infrastructure change signal"),
        (1, ("publication", "paper", "materials", "research programme", "research program"), "identified research programme"),
    )
    for weight, markers, reason in signals:
        if any(asserted(marker) for marker in markers):
            score += weight
            reasons.append(reason)
    if any(marker in text for marker in ("already purchased", "supplier selected", "installed system", "completed tender")):
        score -= 5
        reasons.append("contradictory completed-purchase signal reduces new-system priority")
    if seed.source_date:
        score += 1
        reasons.append("source has a reported date")
    if not reasons:
        reasons.append("uncertain: no explicit technical or commercial evidence in the seed")
    return score, reasons


def _screen_priority_score(assessment: dict[str, Any]) -> tuple[int, list[str]]:
    """Translate the compact existing screen assessment into explainable slot priority."""
    score = 0
    reasons: list[str] = []
    weights = {
        "scientific_fit": {"strong": 5, "moderate": 3},
        "research_recency": {"current_2y": 4, "recent_5y": 2},
        "new_programme": {"verified": 5, "suggested": 2},
        "lab_development": {"verified": 4, "suggested": 2},
        "existing_equipment": {"documented_gap": 5, "adequate": -4},
        "financial_pathway": {"awarded_funding": 3, "credible_pathway": 1},
        "procurement_stage": {"planned": 4, "formal": 2, "completed": -12},
        "source_quality": {"primary": 3, "secondary": 1},
        "investigation_value": {"high": 3, "medium": 1, "low": -2},
    }
    for field, values in weights.items():
        value = str(assessment.get(field) or "unknown").casefold()
        weight = values.get(value, 0)
        score += weight
        if weight > 0:
            reasons.append(f"screen {field}: {value} (+{weight})")
        elif weight < 0:
            reasons.append(f"screen {field}: {value} ({weight})")
    return score, reasons


def _candidate_researcher_name(name: str) -> str:
    """Return a plausible candidate name, never an unresolved placeholder."""
    return name if classify_researcher_identity(name) != "unresolved" else ""


def rank_seeds_for_investigation(
    seeds: list[OpportunitySeed], screen_results: dict[str, dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Rank by seed and structured screen evidence; use opportunity ID only for true ties."""
    screen_results = screen_results or {}
    scored = []
    for seed in seeds:
        base_score, base_reasons = score_seed_for_promotion(seed)
        screen_score, screen_reasons = _screen_priority_score(
            (screen_results.get(seed.opportunity_id) or {}).get("priority_evidence") or {}
        )
        scored.append(((base_score + screen_score, base_reasons + screen_reasons), seed))
    scored.sort(key=lambda item: (-item[0][0], item[1].opportunity_id))
    return [
        {"rank": index, "opportunity_id": seed.opportunity_id, "score": score, "reasons": reasons}
        for index, ((score, reasons), seed) in enumerate(scored, start=1)
    ]


_OPPORTUNITY_LINK_STOPWORDS = {
    "the", "of", "and", "for", "to", "in", "a", "an", "project", "programme", "program",
    "funded", "research", "under", "with", "crore", "rs", "anrf", "pair",
}


def _opportunity_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.casefold())
        if token not in _OPPORTUNITY_LINK_STOPWORDS
    }


def _opportunity_alias_link(left: OpportunitySeed, right: OpportunitySeed) -> str | None:
    """Only link candidates on shared project or procurement evidence, never institution alone."""
    if normalize_institution(left.institution) != normalize_institution(right.institution):
        return None
    left_project = _opportunity_tokens(left.project_or_programme)
    right_project = _opportunity_tokens(right.project_or_programme)
    if len(left_project | right_project) >= 3:
        similarity = len(left_project & right_project) / len(left_project | right_project)
        left_lab = _opportunity_tokens(left.laboratory)
        right_lab = _opportunity_tokens(right.laboratory)
        lab_similarity = len(left_lab & right_lab) / max(1, len(left_lab | right_lab))
        if similarity >= 0.75 and (not left_lab or not right_lab or lab_similarity >= 0.5):
            return (
                "same institution and matching specific programme "
                f"({similarity:.2f} token overlap)"
            )

    def url_key(url: str) -> str:
        return re.sub(r"[?#].*$", "", url.strip().rstrip("/")).casefold()

    left_urls = {url_key(url) for url in left.seed_urls}
    right_urls = {url_key(url) for url in right.seed_urls}
    shared_procurement = sorted(
        url for url in left_urls & right_urls
        if re.search(r"tender|retender|procurement|nit|quotation|bid", url)
    )
    if shared_procurement:
        return f"same institution and shared procurement source {shared_procurement[0]}"
    return None


def consolidate_opportunity_aliases(
    seeds: list[OpportunitySeed], screen_results: dict[str, dict[str, Any]]
) -> tuple[list[OpportunitySeed], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Consolidate linked aliases before deep-slot allocation, preserving contacts and sources."""
    parents = list(range(len(seeds)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    links: dict[tuple[int, int], str] = {}
    for i, left in enumerate(seeds):
        for j in range(i + 1, len(seeds)):
            evidence = _opportunity_alias_link(left, seeds[j])
            if evidence:
                links[(i, j)] = evidence
                parents[find(j)] = find(i)

    clusters: dict[int, list[int]] = {}
    for i in range(len(seeds)):
        clusters.setdefault(find(i), []).append(i)

    merged: list[OpportunitySeed] = []
    merged_screens: dict[str, dict[str, Any]] = {}
    diagnostics: list[dict[str, Any]] = []
    for members in clusters.values():
        ranked = rank_seeds_for_investigation(
            [seeds[index] for index in members], screen_results
        )
        top_score = ranked[0]["score"]
        top_ids = {
            row["opportunity_id"] for row in ranked if row["score"] == top_score
        }
        representative = next(
            seed for seed in (seeds[index] for index in members)
            if seed.opportunity_id in top_ids
            and classify_researcher_identity(seed.researcher_name) != "unresolved"
        ) if any(
            seed.opportunity_id in top_ids
            and classify_researcher_identity(seed.researcher_name) != "unresolved"
            for seed in (seeds[index] for index in members)
        ) else next(
            seed for seed in (seeds[index] for index in members)
            if seed.opportunity_id == ranked[0]["opportunity_id"]
        )
        member_seeds = [seeds[index] for index in members]
        if len(members) == 1:
            merged.append(representative)
            if representative.opportunity_id in screen_results:
                merged_screens[representative.opportunity_id] = screen_results[
                    representative.opportunity_id
                ]
            continue

        candidate_rows = []
        for seed in member_seeds:
            candidate_rows.append({
                "opportunity_id": seed.opportunity_id,
                "researcher_name": seed.researcher_name,
                "researcher_identity_status": (
                    classify_researcher_identity(seed.researcher_name)
                ),
                "laboratory": seed.laboratory,
                "institution": seed.institution,
                "project_or_programme": seed.project_or_programme,
                "initial_signal": seed.initial_signal[:1500],
                "source_urls": list(seed.seed_urls),
            })
        evidence_links = [
            reason for (i, j), reason in links.items()
            if i in members and j in members
        ]
        priority_values: dict[str, Any] = {}
        priorities = [
            (screen_results.get(seed.opportunity_id) or {}).get("priority_evidence") or {}
            for seed in member_seeds
        ]
        priority_fields = set().union(*(set(item) for item in priorities))
        conflicts: dict[str, list[str]] = {}
        for field in priority_fields:
            values = list(dict.fromkeys(
                str(item.get(field) or "unknown")
                for item in priorities if item.get(field)
            ))
            if len(values) == 1:
                priority_values[field] = values[0]
            elif len(values) > 1:
                priority_values[field] = "unknown"
                conflicts[field] = values
        statuses = [(screen_results.get(seed.opportunity_id) or {}) for seed in member_seeds]
        completed = [item for item in statuses if item.get("screen_status") == "completed"]
        verdicts = {str(item.get("verdict") or "uncertain").casefold() for item in completed}
        verdict = (
            "pass" if "pass" in verdicts
            else "uncertain" if verdicts & {"uncertain"}
            else "reject"
        )
        merged_screens[representative.opportunity_id] = {
            "verdict": verdict,
            "screen_status": "completed" if completed else "incomplete",
            "reason": (
                "Consolidated opportunity from evidence-linked aliases; "
                + "; ".join(evidence_links)
            ),
            "priority_evidence": {
                **priority_values,
                "consolidation_conflicts": conflicts,
                "evidence_note": " | ".join(
                    str(item.get("evidence_note") or "")
                    for item in priorities if item.get("evidence_note")
                ),
                "source_urls": sorted({url for seed in member_seeds for url in seed.seed_urls}),
            },
        }
        all_urls = list(dict.fromkeys(url for seed in member_seeds for url in seed.seed_urls))
        all_programmes = list(dict.fromkeys(
            seed.project_or_programme
            for seed in member_seeds if seed.project_or_programme
        ))
        all_signals = list(dict.fromkeys(
            seed.initial_signal for seed in member_seeds if seed.initial_signal
        ))
        all_publications = []
        seen_publications: set[str] = set()
        for seed in member_seeds:
            for record in seed.relevant_publications:
                key = str(record.get("doi") or record.get("work_id") or record.get("title") or "")
                if key and key not in seen_publications:
                    seen_publications.add(key)
                    all_publications.append(record)
        merged.append(representative.model_copy(update={
            "seed_urls": all_urls,
            "project_or_programme": " | ".join(all_programmes)[:1200],
            "initial_signal": "\n\n".join(all_signals)[:3000],
            "relevant_publications": all_publications,
            "related_candidates": candidate_rows,
            "consolidation_evidence": evidence_links,
        }))
        diagnostics.append({
            "canonical_opportunity_id": representative.opportunity_id,
            "member_opportunity_ids": [seed.opportunity_id for seed in member_seeds],
            "associated_researchers": [
                row for row in candidate_rows
                if row["researcher_identity_status"] != "unresolved"
            ],
            "evidence_links": evidence_links,
            "priority_evidence_conflicts": conflicts,
            "decision": "consolidated_before_investigation_allocation",
        })
    return merged, merged_screens, diagnostics


def select_deep_investigation_seeds(
    ranked_seeds: list[OpportunitySeed],
    screen_results: dict[str, dict[str, Any]],
    *,
    limit: int,
    skip_screen: bool = False,
) -> tuple[list[OpportunitySeed], dict[str, str]]:
    """Promote only completed, evidence-ranked screens into expensive investigation."""
    if limit < 0:
        raise ValueError("limit must be non-negative")
    selected: list[OpportunitySeed] = []
    decisions: dict[str, str] = {}
    eligible: list[OpportunitySeed] = []
    for seed in ranked_seeds:
        result = screen_results.get(seed.opportunity_id) or {}
        if skip_screen:
            eligible.append(seed)
            continue
        verdict = str(result.get("verdict") or "uncertain").casefold()
        screen_status = str(result.get("screen_status") or "incomplete").casefold()
        if verdict == "reject":
            decisions[seed.opportunity_id] = "rejected_at_technical_screen"
        elif screen_status != "completed":
            decisions[seed.opportunity_id] = "deferred_incomplete_technical_screen"
        else:
            eligible.append(seed)

    for seed in eligible[:limit]:
        selected.append(seed)
        decisions[seed.opportunity_id] = "promoted_for_targeted_investigation"
    for seed in eligible[limit:]:
        decisions[seed.opportunity_id] = "deferred_for_bounded_investigation_capacity"
    return selected, decisions


def _deferred_waterfall_seeds(
    seeds: list[OpportunitySeed], selected_ids: set[str], consolidations: list[dict[str, Any]]
) -> list[OpportunitySeed]:
    """Defer unselected canonical opportunities; aliases are represented separately."""
    aliases = {
        member_id
        for group in consolidations
        for member_id in group["member_opportunity_ids"]
        if member_id != group["canonical_opportunity_id"]
    }
    return [
        seed for seed in seeds
        if seed.opportunity_id not in selected_ids and seed.opportunity_id not in aliases
    ]


def _append_consolidated_alias_rows(
    waterfall: list[dict[str, Any]], consolidations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Represent each raw alias once, linked to the canonical opportunity."""
    rows = list(waterfall)
    for group in consolidations:
        for member_id in group["member_opportunity_ids"]:
            if member_id == group["canonical_opportunity_id"]:
                continue
            rows.append({
                "opportunity_id": member_id,
                "decision": "consolidated_into_opportunity",
                "decision_reason": "; ".join(group["evidence_links"]),
                "consolidated_into": group["canonical_opportunity_id"],
                "associated_researchers_preserved": group["associated_researchers"],
            })
    return rows


def _candidate_stage_counts(
    *, raw_count: int, consolidated_count: int, screened_count: int, promotion_count: int,
) -> dict[str, int]:
    """Keep raw, consolidated, screened and promoted populations distinct in reports."""
    return {
        "raw_seeds": raw_count,
        "consolidated_opportunities": consolidated_count,
        "screened_candidates": screened_count,
        "promoted_to_investigation": promotion_count,
        "promotion_count": promotion_count,
    }


def paper_query_for_seed(seed: OpportunitySeed) -> str:
    """Search papers by the opportunity's research topic, then verify authorship separately."""
    topic = seed.project_or_programme.strip() or seed.initial_signal.strip()
    return topic[:300]


def publication_matches_seed(seed: OpportunitySeed, record: dict[str, Any]) -> bool:
    """Require exact normalized author and publication-time institution attribution."""
    target_name = normalize_researcher(seed.researcher_name)
    target_inst = normalize_institution(seed.institution)
    if (
        not target_name
        or not target_inst
        or classify_researcher_identity(seed.researcher_name) == "unresolved"
    ):
        return False
    return any(
        normalize_researcher(str(pair.get("author_name") or "")) == target_name
        and normalize_institution(str(pair.get("institution_name") or "")) == target_inst
        for pair in (record.get("author_institution_pairs") or [])
    )


def _incomplete_validation_report(
    *, candidate_key: str, name: str, institution: str, product_key: str, reason: str
) -> CommercialValidationReport:
    report = parse_validation_report(
        candidate_key=candidate_key,
        name=name,
        institution=institution,
        product_key=product_key,
        raw={},
    )
    return report.model_copy(
        update={
            "assessment_status": "incomplete",
            "commercial_disposition": "hold",
            "buying_potential_score": None,
            "failure_reason": reason,
        }
    )


def _publication_records(seed: OpportunitySeed) -> list[dict[str, Any]]:
    """Return only exactly attributed seed publications, deduplicated by DOI or title."""
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in seed.relevant_publications:
        if not isinstance(item, dict):
            continue
        if item.get("author_attribution_verified") is not True:
            continue
        verified_author = str(item.get("verified_author") or "").strip()
        verified_affiliation = str(item.get("verified_affiliation") or "").strip()
        author_id = str(item.get("verified_author_id") or "")
        if (
            not verified_author
            or normalize_researcher(verified_author) != normalize_researcher(seed.researcher_name)
            or (item.get("author_attribution_verified") is not True and not author_id)
            or (not author_id and normalize_institution(verified_affiliation) != normalize_institution(seed.institution))
        ):
            continue
        doi = str(item.get("doi") or "").strip().casefold()
        doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi)
        title = " ".join(str(item.get("title") or "").casefold().split())
        key = f"doi:{doi}" if doi else f"title:{title}" if title else ""
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        records.append(item)
    return records


def _publication_evidence_context(
    publications: list[dict[str, Any]], *, max_records: int = 3, max_chars: int = 6000
) -> str:
    """Render compact scientific evidence while preserving methods and product reasoning."""
    if max_records < 0 or max_chars < 1200:
        raise ValueError("publication context requires non-negative records and at least 1200 characters")
    compact: list[dict[str, Any]] = []
    for item in publications[:max_records]:
        points = item.get("pain_points") or item.get("limitations") or []
        passages = [str(value)[:220] for value in (item.get("abstract_or_full_text_passages") or item.get("supporting_passages") or [])[:3] if value]
        passages.extend([
            str(point.get("verbatim_passage") or "")[:170]
            for point in points[:2]
            if isinstance(point, dict) and point.get("verbatim_passage")
        ])
        limitations = [
            {
                "description": str(point.get("description") if isinstance(point, dict) else point)[:150],
                "supporting_passage": str(point.get("verbatim_passage") or "")[:170]
                if isinstance(point, dict) else "",
                "claim_type": str(point.get("claim_type") or "")[:40]
                if isinstance(point, dict) else "",
            }
            for point in points[:2]
        ]
        match = item.get("product_match") or {}
        if not isinstance(match, dict):
            match = {}
        publication_affiliations = (
            item.get("publication_time_affiliations")
            or item.get("author_affiliations_at_publication")
            or []
        )
        if not isinstance(publication_affiliations, list):
            publication_affiliations = []
        publication_affiliations = [
            {
                key: affiliation.get(key)
                for key in ("display_name", "id", "country_code")
                if affiliation.get(key) not in (None, "")
            }
            for affiliation in publication_affiliations
            if isinstance(affiliation, dict)
        ]
        compact.append(
            {
                "doi": str(item.get("doi") or "")[:120],
                "work_id": str(item.get("work_id") or "")[:120],
                "verified_author_id": str(item.get("verified_author_id") or "")[:120],
                "title": str(item.get("title") or "")[:150],
                "verified_author": str(item.get("verified_author") or (item.get("lead_researchers") or [""])[0])[:80],
                "verified_affiliation": str(item.get("verified_affiliation") or (item.get("institutions") or [""])[0])[:100],
                "publication_time_affiliations": publication_affiliations,
                "publication_date": item.get("publication_date") or item.get("publication_year"),
                "content_scope": str(item.get("content_scope") or "unknown")[:32],
                "materials": [str(value)[:60] for value in (item.get("materials") or [])[:4]],
                "methods_and_instruments": [
                    str(value)[:70]
                    for value in (item.get("existing_methods_instruments") or item.get("methods") or [])[:4]
                ],
                "experimental_objective": str(item.get("experimental_objective") or "")[:190],
                "processing_conditions": str(item.get("processing_conditions") or "")[:150],
                "key_results": str(item.get("key_results") or "")[:170],
                "limitations": limitations,
                "supporting_passages": passages,
                "future_work": str(item.get("planned_future_work") or item.get("future_work") or "")[:100],
                "external_facility_dependence": str(item.get("external_facility_dependence") or "")[:100],
                "funding_acknowledgments": [str(value)[:75] for value in (item.get("funding_acknowledgments") or [])[:2]],
                "product_configuration_match": str(item.get("product_configuration_match") or match.get("product_configuration") or "")[:150],
                "expected_experimental_improvement": str(item.get("expected_experimental_improvement") or match.get("expected_scientific_improvement") or "")[:110],
                "alternatives": str(item.get("alternatives") or match.get("alternative_solutions") or "")[:100],
            }
        )
    encoded = json.dumps(compact, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return encoded

    identity_keys = {
        "doi", "work_id", "verified_author_id", "verified_author", "verified_affiliation",
        "publication_time_affiliations", "publication_date", "content_scope",
    }

    def shorten(value: Any, ratio: float, key_name: str = "") -> Any:
        if key_name in identity_keys:
            return value
        if isinstance(value, dict):
            return {key: shorten(item, ratio, key) for key, item in value.items()}
        if isinstance(value, list):
            return [shorten(item, ratio, key_name) for item in value]
        if isinstance(value, str) and key_name not in identity_keys and len(value) > 40:
            keep = max(24, int(len(value) * ratio))
            return value[:keep].rstrip() + "…"
        return value

    # Shrink narrative evenly while retaining per-paper identifiers, attribution,
    # methods, results, limitations/passages, and product reasoning.
    for ratio in (0.85, 0.7, 0.55, 0.4, 0.3):
        compact = [shorten(row, ratio) for row in compact]
        encoded = json.dumps(compact, ensure_ascii=False)
        if len(encoded) <= max_chars:
            return encoded

    # Tight budgets retain all record identities, the core experimental method,
    # and the product conclusion before dropping secondary narrative.
    for row in compact:
        keep = {
            key: row[key]
            for key in (
                "doi", "work_id", "verified_author_id", "verified_author",
                "verified_affiliation", "publication_time_affiliations", "publication_date",
                "content_scope", "title", "methods_and_instruments", "experimental_objective",
                "limitations", "supporting_passages", "product_configuration_match",
                "expected_experimental_improvement",
            )
            if key in row
        }
        keep["title"] = keep["title"][:60]
        keep["methods_and_instruments"] = keep["methods_and_instruments"][:1]
        keep["experimental_objective"] = keep["experimental_objective"][:65]
        keep["limitations"] = keep["limitations"][:1]
        keep["supporting_passages"] = keep["supporting_passages"][:1]
        keep["product_configuration_match"] = keep["product_configuration_match"][:55]
        keep["expected_experimental_improvement"] = keep["expected_experimental_improvement"][:45]
        if keep["limitations"] and keep["limitations"][0].get("supporting_passage"):
            keep["limitations"][0]["supporting_passage"] = keep["limitations"][0]["supporting_passage"][:75]
        row.clear()
        row.update(keep)
    encoded = json.dumps(compact, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return encoded
    raise ValueError("verified publication context exceeds the configured prompt character budget")


def _screen_prompt_for_seed(
    *, manufacturer: str, family: str, profile_summary: str,
    seed: OpportunitySeed, cutoff_note: str = "",
) -> str:
    """Build the lightweight screen prompt with the same matched paper evidence as later stages."""
    return _V1_SCREEN_PROMPT.format(
        manufacturer=manufacturer,
        family=family,
        profile_summary=profile_summary,
        name=(
            _candidate_researcher_name(seed.researcher_name)
            or seed.laboratory or seed.institution
        ),
        laboratory=seed.laboratory or "Unspecified",
        institution=seed.institution,
        programme=seed.project_or_programme or "Unspecified",
        initial_signal=seed.initial_signal or "None",
        seed_urls=", ".join(seed.seed_urls[:3]) or "None",
        scientific_context=_publication_evidence_context(_publication_records(seed)) or "None",
        cutoff_note=cutoff_note,
    )


def _investigation_prompt_for_seed(
    *, profile: ProductCapabilityProfile, seed: OpportunitySeed, cutoff_note: str = ""
) -> str:
    """Build the investigator prompt from the same verified seed paper records as screening."""
    return _V1_INVESTIGATE_PROMPT.format(
        manufacturer=profile.manufacturer,
        family=profile.product_family,
        profile_summary=profile.to_prompt_summary(max_chars=1600),
        opportunity_id=seed.opportunity_id,
        name=(
            _candidate_researcher_name(seed.researcher_name)
            or seed.laboratory or seed.institution
        ),
        laboratory=seed.laboratory or "Unspecified",
        institution=seed.institution,
        programme=seed.project_or_programme or "Unspecified",
        strategy=seed.discovery_strategy,
        initial_signal=seed.initial_signal or "None",
        seed_urls=", ".join(seed.seed_urls[:4]) or "None",
        related_candidates=json.dumps(seed.related_candidates, ensure_ascii=False)[:1800] or "[]",
        consolidation_evidence=json.dumps(seed.consolidation_evidence, ensure_ascii=False)[:700] or "[]",
        broad_scientific_enrichment_status=seed.broad_scientific_enrichment_status,
        topic_scientific_evidence=json.dumps(seed.topic_scientific_evidence[:4], ensure_ascii=False)[:2500] or "[]",
        scientific_context=_publication_evidence_context(_publication_records(seed)) or "None",
        publication_objective=(f"{profile.product_family}; {profile.to_prompt_summary(max_chars=500)}")[:650],
        cutoff_note=cutoff_note,
    )


def _validator_prior_summary(
    *, seed: OpportunitySeed, investigation_text: str, observations: list[dict[str, Any]]
) -> str:
    """Pack all unique scoped claims, grouping repeats while retaining their sources and quotes."""
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for observation in observations:
        if str(observation.get("opportunity_id") or "") != seed.opportunity_id:
            continue
        dimension = str(observation.get("dimension") or "unknown")
        status = str(observation.get("status") or "unresolved")
        summary = " ".join(str(observation.get("summary") or "").split())[:240]
        claim_key = (dimension, status, re.sub(r"[^a-z0-9]+", " ", summary.casefold()).strip())
        grouped.setdefault(claim_key, []).append(observation)
    status_order = {"contradicted": 0, "disqualified": 0, "unresolved": 1, "partial": 2, "supported": 3}
    obs_lines: list[str] = []
    for (dimension, status, _), rows in sorted(
        grouped.items(), key=lambda item: (status_order.get(item[0][1], 2), item[0][0], item[0][2])
    ):
        sources = sorted({
            f"{row.get('source_id') or 'no-id'}@{str(row.get('source_url') or '')[:160]} date:{row.get('source_date')}"
            for row in rows
        })
        quotes = list(dict.fromkeys(str(row.get("quote") or "")[:200] for row in rows if row.get("quote")))
        summary = " ".join(str(rows[0].get("summary") or "").split())[:240]
        obs_lines.append(
            f"- [{dimension}|{status}] {summary} (sources: {'; '.join(sources)}) "
            f"exact quotes: {' | '.join(chr(34) + quote + chr(34) for quote in quotes)}"
        )
    publications = _publication_records(seed)
    scientific_context = _publication_evidence_context(publications, max_records=len(publications))
    topic_evidence_context = json.dumps(seed.topic_scientific_evidence[:4], ensure_ascii=False)[:2200]
    return (
        f"Opportunity ID: {seed.opportunity_id} | Strategy: {seed.discovery_strategy}\n"
        f"Initial Signal: {seed.initial_signal}\n"
        f"Optional broad scientific enrichment execution status: {seed.broad_scientific_enrichment_status}. This status is not evidence of scientific conclusions.\n"
        f"Other candidates associated with this same project/procurement, with distinct identities preserved: "
        f"{json.dumps(seed.related_candidates, ensure_ascii=False)[:1800]}\n"
        f"Opportunity consolidation evidence: {json.dumps(seed.consolidation_evidence, ensure_ascii=False)[:700]}\n"
        f"Unattributed topic evidence (not evidence about this candidate): {topic_evidence_context}\n"
        f"Structured scientific evidence (DOIs, verified attribution, methods and passages):\n"
        f"{scientific_context}\n\n"
        f"Investigation Summary:\n{investigation_text[:900]}\n\n"
        f"Verified Quote-Backed Observations ({len(observations)}; all material contradictions included):\n" + "\n".join(obs_lines)
    )


def _retrieve_known_author_publications(
    seeds: list[OpportunitySeed], *, gateway: Any | None, observations: ObservationStore, profile: ProductCapabilityProfile
) -> list[OpportunitySeed]:
    """After identity is known, persist product-directed verified author works for each opportunity."""
    enriched: list[OpportunitySeed] = []
    for seed in seeds:
        if gateway is not None:
            gateway.current_opportunity_id = seed.opportunity_id
        if (
            gateway is not None
            and classify_researcher_identity(seed.researcher_name) != "unresolved"
        ):
            gateway.search_author_publications(
                author_name=seed.researcher_name,
                institution=seed.institution,
                query=f"{profile.product_family} {profile.to_prompt_summary(max_chars=300)}"[:400],
                per_page=12,
            )
        opportunity = observations.by_opportunity.get(seed.opportunity_id, {})
        tool_records = opportunity.get("scientific_publications", [])
        has_candidate_name = classify_researcher_identity(seed.researcher_name) != "unresolved"
        mapped = [{
            **row,
            "verified_author": seed.researcher_name if has_candidate_name else "",
            "verified_affiliation": seed.institution if has_candidate_name else "",
            "author_attribution_verified": bool(has_candidate_name),
            "author_affiliations_at_publication": row.get("publication_time_affiliations", []),
            "supporting_passages": row.get("abstract_or_full_text_passages", []),
            "product_key": profile.product_key,
        } for row in tool_records]
        enriched.append(seed.model_copy(update={"relevant_publications": mapped or seed.relevant_publications}))
    return enriched


def run_bounded_process(command: list[str], *, timeout_s: float) -> tuple[int | None, bool, float]:
    """Wait for a child process and terminate its process group when its budget expires."""
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    started = time.monotonic()
    proc = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    timed_out = False
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait()
    return proc.returncode, timed_out, round(time.monotonic() - started, 3)


def _run_validator_subprocess(
    *,
    validation_args: dict[str, Any],
    out_dir: Path,
    opportunity_id: str,
    timeout_s: float,
) -> dict[str, Any]:
    worker_dir = out_dir / "workers"
    worker_dir.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^a-z0-9_-]+", "_", opportunity_id.casefold())[:120] or "unknown"
    spec_path = worker_dir / f"{key}.validate.spec.json"
    result_path = worker_dir / f"{key}.validate.result.json"
    spec_path.write_text(
        json.dumps(
            {
                "validation_args": {
                    **validation_args,
                    "out_dir": str(validation_args["out_dir"]),
                },
                "result_path": str(result_path),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if result_path.exists():
        result_path.unlink()
    script = Path(__file__).resolve().parent / "hermes_runner.py"
    rc, timed_out, elapsed = run_bounded_process(
        [sys.executable, str(script), "--validator-json", str(spec_path)],
        timeout_s=timeout_s,
    )
    if result_path.exists():
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(result, dict) and isinstance(result.get("report"), dict):
                result["process_status"] = "completed" if rc == 0 else "failed"
                return result
        except (OSError, json.JSONDecodeError):
            pass
    status = "timeout" if timed_out else "failed"
    return {
        "process_status": status,
        "elapsed_s": elapsed,
        "error": "validator_timeout" if timed_out else f"validator_worker_exit_{rc}",
        "cancelled_calls": int(timed_out),
        "unknown_usage_calls": 1,
        "failed_calls": 1,
    }


def _run_subprocess_workers(
    *,
    seeds: list[OpportunitySeed],
    stage: str,
    profile: ProductCapabilityProfile,
    out_dir: Path,
    tasks: TaskStore,
    ledger: ResourceLedger,
    before_date: str | None,
    max_workers: int,
    max_iters: int,
    timeout_s: float,
) -> dict[str, dict[str, Any]]:
    """Run screening or hypothesis-driven investigation in isolated subprocess workers."""
    worker_dir = out_dir / "workers"
    worker_dir.mkdir(parents=True, exist_ok=True)
    runner_script = Path(__file__).resolve().parent / "hermes_runner.py"
    profile_summary = profile.to_prompt_summary(max_chars=1600)
    cutoff_note = (
        f"HISTORICAL CUTOFF ({before_date}): Use ONLY evidence dated on or before {before_date}. "
        f"Exclude any papers, grants, awards, or tenders dated after {before_date}."
        if before_date
        else ""
    )

    results: dict[str, dict[str, Any]] = {}
    queue = list(seeds)
    active: list[tuple[OpportunitySeed, str, subprocess.Popen[bytes], float, Path, Path]] = []

    def _launch(seed: OpportunitySeed) -> None:
        key = seed.opportunity_id
        name = (
            _candidate_researcher_name(seed.researcher_name)
            or seed.laboratory or seed.institution
        )
        existing = tasks.ensure_task(key, name, seed.institution)
        stage_status = (existing.get("stage_status") or {}).get(stage)
        spec_p = worker_dir / f"{key}.{stage}.spec.json"
        prog_p = worker_dir / f"{key}.{stage}.progress.json"
        res_p = worker_dir / f"{key}.{stage}.result.json"
        if stage == "screen" and stage_status not in ("completed", "screen_rejected") and res_p.exists():
            try:
                partial = json.loads(res_p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                partial = {}
            recovered_contract = _parse_screen_response(
                partial,
                terminated=existing.get("terminated_pid") is not None,
            )
            if recovered_contract:
                recovered_status = (
                    "screen_rejected" if recovered_contract["verdict"] == "reject" else "completed"
                )
                results[key] = {
                    **partial,
                    **recovered_contract,
                    "screen_status": "completed",
                    "structured_response_valid": True,
                    "worker_completed": bool(partial.get("completed")),
                    "resumed": True,
                }
                tasks.mark_finished(
                    key,
                    status=recovered_status,
                    api_calls=0,
                    total_tokens=0,
                    prompt_tokens=0,
                    completion_tokens=0,
                    elapsed_s=0,
                    stop_reason=(
                        "screen_recovered_structured_response"
                        if not partial.get("completed")
                        else "screen_recovered_completed_result"
                    ),
                    stage="screen",
                )
                return
        if stage_status in ("completed", "screen_rejected") and res_p.exists():
            try:
                recovered = json.loads(res_p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                recovered = {}
            if stage == "screen":
                parsed = _extract_json_obj(str(recovered.get("final_response") or ""))
                results[key] = {
                    **recovered,
                    "verdict": str(parsed.get("verdict") or "uncertain").lower(),
                    "reason": str(parsed.get("reason") or ""),
                    "screen_status": "completed",
                    "resumed": True,
                }
            else:
                results[key] = {**recovered, "resumed": True}
            return
        if stage == "investigate" and existing.get("status") == "screen_rejected":
            results[key] = {"skipped_resumed": True, "status": "screen_rejected"}
            return
        # A stale running/incomplete task is retried. It is never promoted to a
        # successful screen verdict merely because a prior process disappeared.
        tasks.mark_running(key, stage=stage)

        if stage == "screen":
            prompt = _screen_prompt_for_seed(
                manufacturer=profile.manufacturer,
                family=profile.product_family,
                profile_summary=profile_summary,
                seed=seed,
                cutoff_note=cutoff_note,
            )
        else:
            prompt = _investigation_prompt_for_seed(
                profile=profile,
                seed=seed,
                cutoff_note=cutoff_note,
            )

        for p in (prog_p, res_p):
            if p.exists():
                p.unlink()
        spec_p.write_text(
            json.dumps(
                {
                    "out_dir": str(out_dir),
                    "stage": stage,
                    "opportunity_id": key,
                    "candidate": {
                        "name": name,
                        "institution": seed.institution,
                        "seed_url": seed.seed_urls[0] if seed.seed_urls else "",
                    },
                    "product_key": profile.product_key,
                    "product_summary": profile_summary,
                    "custom_prompt": prompt,
                    "before_date": before_date,
                    "max_iters": max_iters,
                    "progress_path": str(prog_p),
                    "result_path": str(res_p),
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, str(runner_script), "--worker-json", str(spec_p)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        active.append((seed, key, proc, time.monotonic(), prog_p, res_p))

    while queue or active:
        while queue and len(active) < max_workers:
            _launch(queue.pop(0))
        still_active = []
        for seed, key, proc, started, prog_p, res_p in active:
            rc = proc.poll()
            elapsed = time.monotonic() - started
            if rc is None and elapsed <= timeout_s:
                still_active.append((seed, key, proc, started, prog_p, res_p))
                continue
            terminated_pid: int | None = None
            if rc is None:
                terminated_pid = proc.pid
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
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

            gw = res_data.get("gateway_stats") or {}
            ledger.record(
                stage=f"waterfall_{stage}",
                strategy=seed.discovery_strategy,
                opportunity_id=key,
                metrics={
                    "input_tokens": int(res_data.get("prompt_tokens") or 0),
                    "output_tokens": int(res_data.get("completion_tokens") or 0),
                    "total_tokens": int(res_data.get("total_tokens") or 0),
                    "model_calls": int(res_data.get("api_calls") or 0),
                    "parallel_search_calls": int(gw.get("parallel_search_calls") or 0),
                    "parallel_search_failures": int(gw.get("parallel_search_failures") or 0),
                    "parallel_extract_calls": int(gw.get("parallel_extract_calls") or 0),
                    "exa_search_calls": int(gw.get("exa_search_calls") or 0),
                    "exa_search_failures": int(gw.get("exa_search_failures") or 0),
                    "provider_circuit_suppressions": int(gw.get("provider_circuit_suppressions") or 0),
                    "openalex_calls": int(gw.get("openalex_search_calls") or 0),
                    "openalex_failures": int(gw.get("openalex_failures") or 0),
                    "archive_lookup_calls": int(gw.get("archive_lookup_calls") or 0),
                    "archive_lookup_failures": int(gw.get("archive_lookup_failures") or 0),
                    "direct_fetch_calls": int(gw.get("direct_fetch_calls") or 0),
                    "direct_fetch_failures": int(gw.get("direct_fetch_failures") or 0),
                    "retry_attempts": int(gw.get("rate_limit_errors") or 0),
                    "cache_hits": int(gw.get("cache_hits") or 0),
                    "access_restricted_denials": int(gw.get("access_restricted_denials") or 0),
                    "provider_usage": res_data.get("provider_stats") or {},
                    "failed_calls": (
                        int(gw.get("parallel_search_failures") or 0)
                        + int(gw.get("exa_search_failures") or 0)
                        + int(gw.get("openalex_failures") or 0)
                        + int(gw.get("archive_lookup_failures") or 0)
                        + int(gw.get("direct_fetch_failures") or 0)
                    ),
                    "cancelled_calls": 1 if terminated_pid is not None else 0,
                    "execution_time_s": elapsed,
                },
            )
            results[key] = res_data
            if stage == "screen":
                parsed = _parse_screen_response(
                    res_data,
                    terminated=terminated_pid is not None,
                    worker_exit_code=rc,
                )
                verdict = parsed["verdict"] if parsed else "uncertain"
                reason = parsed["reason"] if parsed else str(res_data.get("error") or "Screen worker did not return a valid structured verdict.")
                results[key]["verdict"] = verdict
                results[key]["reason"] = reason
                if parsed and parsed.get("priority_evidence"):
                    results[key]["priority_evidence"] = parsed["priority_evidence"]
                results[key]["structured_response_valid"] = parsed is not None
                results[key]["worker_completed"] = bool(res_data.get("completed"))
                screen_status = (
                    "screen_rejected" if parsed and verdict == "reject"
                    else "completed" if parsed
                    else "incomplete"
                )
                results[key]["screen_status"] = "completed" if screen_status in ("completed", "screen_rejected") else "incomplete"
                tasks.mark_finished(
                    key,
                    status=screen_status,
                    api_calls=int(res_data.get("api_calls") or 0),
                    total_tokens=int(res_data.get("total_tokens") or 0),
                    prompt_tokens=int(res_data.get("prompt_tokens") or 0),
                    completion_tokens=int(res_data.get("completion_tokens") or 0),
                    elapsed_s=round(elapsed, 2),
                    stop_reason=(
                        "screen_rejected" if screen_status == "screen_rejected"
                        else "screen_structured_response" if screen_status == "completed" and not res_data.get("completed")
                        else "screen_completed" if screen_status == "completed"
                        else "screen_incomplete"
                    ),
                    error=reason[:200] if screen_status == "incomplete" else None,
                    terminated_pid=terminated_pid,
                    stage="screen",
                )
            else:
                if terminated_pid is not None:
                    st, sr = "incomplete", "worker_killed_timeout"
                elif res_data.get("error"):
                    st, sr = "failed", "exception"
                elif res_data.get("completed"):
                    st, sr = "completed", "completed"
                else:
                    st, sr = "incomplete", "max_iterations"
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
                    finalization_status=(
                        "worker_timeout" if terminated_pid is not None
                        else str(res_data.get("finalization_status") or "structured_output_failure")
                    ),
                )
        active = still_active
        if active:
            time.sleep(0.3)
    return results


def _build_dossier(
    *,
    seed: OpportunitySeed,
    profile: ProductCapabilityProfile,
    inv_json: dict[str, Any],
    inv_text: str,
    val_report: CommercialValidationReport,
    observations_list: list[dict[str, Any]],
    decisions: list[Any],
    sources: dict[str, dict[str, Any]],
    investigation_status: str = "not_run",
    investigation_stop_reason: str = "",
    finalization_status: str = "not_run",
) -> OpportunityDossier:
    """Assemble a complete customer-facing OpportunityDossier from all waterfall levels."""
    ob = val_report.outreach_breakdown or {}
    outreach_bd = OutreachPriorityBreakdown(
        scientific_and_product_compatibility=int(ob.get("scientific_and_product_compatibility", 0)),
        emerging_research_activity=int(ob.get("emerging_research_activity", 0)),
        proposed_equipment_value=int(ob.get("proposed_equipment_value", 0)),
        engagement_relevance_and_timing=int(ob.get("engagement_relevance_and_timing", 0)),
    )
    cr = inv_json.get("consortium_roles") or {}
    consortium = ConsortiumRoles(
        funding_hub=str(cr.get("funding_hub") or ""),
        spoke_institution=str(cr.get("spoke_institution") or ""),
        purchasing_organization=str(cr.get("purchasing_organization") or ""),
        equipment_destination=str(cr.get("equipment_destination") or ""),
    )

    temp_ev: list[TemporalEvidence] = []
    scoped_observations = [
        obs for obs in observations_list if str(obs.get("opportunity_id") or "") == seed.opportunity_id
    ]
    for obs in scoped_observations[:15]:
        sid = str(obs.get("source_id") or "")
        src = sources.get(sid) or {}
        temp_ev.append(
            TemporalEvidence(
                source_id=sid,
                source_url=str(obs.get("source_url") or src.get("url") or ""),
                source_type=str(obs.get("source_route") or src.get("route") or ""),
                supporting_passage=str(obs.get("quote") or ""),
                researcher_attribution=(
                    seed.researcher_name
                    if classify_researcher_identity(seed.researcher_name) != "unresolved"
                    else ""
                ),
                institution_attribution=seed.institution,
                document_date=obs.get("source_date"),
                event_date=obs.get("event_date"),
                public_availability_date=obs.get("public_availability_date"),
                public_availability_verified=bool(obs.get("public_availability_verified")),
                availability_proof_type=str((obs.get("availability_proof") or {}).get("proof_type") or ""),
                availability_proof_url=str((obs.get("availability_proof") or {}).get("proof_url") or ""),
                availability_proof_quote=str((obs.get("availability_proof") or {}).get("proof_quote") or ""),
                historical_snapshot_date=obs.get("snapshot_date"),
                historical_snapshot_verified=bool(obs.get("snapshot_verified")),
                retrieval_date=str(obs.get("retrieved_at") or src.get("retrieved_at") or ""),
                evidence_scope="partial_text" if sid else "snippet",
                claim_kind="observed_fact",
                confidence=val_report.evidence_confidence,
                uncertainty_note=(
                    "Public availability was not verified by an archive snapshot or reviewer-attested proof."
                    if not obs.get("public_availability_verified")
                    else ""
                ),
            )
        )

    tq = str(inv_json.get("technical_qualification") or "insufficient_evidence")
    if tq not in ("supported_match", "plausible_hypothesis", "insufficient_evidence", "incompatible"):
        tq = "plausible_hypothesis" if val_report.breakdown.scientific_product_compatibility >= 12 else "insufficient_evidence"

    elig = "eligible"
    if val_report.procurement_stage in ("purchased_or_installed", "supplier_selected"):
        elig = "ineligible_completed"
    elif val_report.acquisition_strategy == "indigenous_build":
        elig = "ineligible_indigenous"
    elif val_report.procurement_stage == "formal_procurement":
        elig = "late_stage_tender"
    elif val_report.assessment_status == "incomplete":
        elig = "unresolved"

    relocation_facts = []
    for obs in scoped_observations:
        source_id = str(obs.get("source_id") or "")
        source = sources.get(source_id) or {}
        quote = str(obs.get("quote") or "").strip()
        if (
            obs.get("dimension") == "relocation"
            and obs.get("status") == "supported"
            and str(obs.get("opportunity_id") or "") == seed.opportunity_id
            and source_id
            and quote
            and exact_quote(quote, str(source.get("text") or ""))
        ):
            relocation_facts.append(obs)
    relocation_text = " ".join(
        f"{obs.get('summary') or ''} {obs.get('quote') or ''}" for obs in relocation_facts
    ).casefold()
    claimed_previous_institution = str(inv_json.get("previous_institution") or "").strip()
    previous_institution = (
        claimed_previous_institution
        if claimed_previous_institution and claimed_previous_institution.casefold() in relocation_text
        else ""
    )

    def supported_claim(dimension: str) -> bool:
        return any(
            obs.get("dimension") == dimension
            and obs.get("status") == "supported"
            and obs.get("source_id")
            and obs.get("quote")
            and exact_quote(str(obs.get("quote")), str((sources.get(str(obs.get("source_id"))) or {}).get("text") or ""))
            for obs in scoped_observations
        )

    opportunity_type = "watchlist_unresolved_rejected"
    completed_purchase = val_report.procurement_stage in {"purchased_or_installed", "supplier_selected"}
    if not completed_purchase and (
        val_report.breakdown.emerging_equipment_need >= 18
        and val_report.breakdown.commercial_timing >= 12
        and supported_claim("unmet_need")
    ):
        has_existing = bool(str(inv_json.get("existing_equipment_and_facility_access") or "").strip())
        has_incremental_reason = bool(str(inv_json.get("incremental_equipment_rationale") or "").strip())
        opportunity_type = (
            "replacement_upgrade_expansion" if has_existing and has_incremental_reason
            else "emerging_equipment_demand"
        )
    elif (
        val_report.breakdown.scientific_product_compatibility >= 10
        and bool(str(inv_json.get("technical_engagement_rationale") or "").strip())
        and supported_claim("unmet_need")
    ):
        opportunity_type = "technical_engagement"
    elif (
        bool(str(inv_json.get("strategic_application_rationale") or "").strip())
        and supported_claim("scientific_fit")
    ):
        opportunity_type = "strategic_scientific_engagement"

    return OpportunityDossier(
        opportunity_id=seed.opportunity_id,
        account_key=seed.account_key,
        product_key=profile.product_key,
        discovery_strategy=seed.discovery_strategy,
        investigation_status=(investigation_status if investigation_status in {"completed", "incomplete", "failed", "not_run"} else "incomplete"),
        investigation_stop_reason=investigation_stop_reason[:240],
        finalization_status=(finalization_status if finalization_status in {
            "not_run", "already_completed", "synthesized_partial", "completed", "worker_timeout", "structured_output_failure"
        } else "structured_output_failure"),
        researcher_name=str(
            _candidate_researcher_name(str(inv_json.get("researcher_name") or ""))
            or _candidate_researcher_name(seed.researcher_name)
            or seed.laboratory or seed.institution
        ),
        researcher_role=str(inv_json.get("researcher_role") or "Principal Investigator"),
        openalex_author_id=str(
            next((item.get("verified_author_id") for item in _publication_records(seed) if item.get("verified_author_id")), "")
            or inv_json.get("openalex_author_id") or ""
        ),
        contact_info=str(inv_json.get("contact_info") or ""),
        laboratory=str(inv_json.get("laboratory") or seed.laboratory or ""),
        institution=str(inv_json.get("institution") or seed.institution),
        institution_category=seed.institution_category or classify_institution_category(seed.institution),
        consortium_roles=consortium,
        previous_institution=previous_institution,
        relocation_detected=bool(relocation_facts),
        research_programme=str(inv_json.get("research_programme") or seed.project_or_programme or ""),
        materials_and_objectives=str(inv_json.get("materials_and_objectives") or ""),
        existing_experimental_processes=str(inv_json.get("existing_experimental_processes") or ""),
        scientific_requirements_or_limitations=str(inv_json.get("scientific_requirements_or_limitations") or ""),
        relevant_publications=_publication_records(seed),
        broad_scientific_enrichment_status=seed.broad_scientific_enrichment_status,
        associated_researchers=seed.related_candidates,
        consolidation_evidence=seed.consolidation_evidence,
        unattributed_topic_evidence=seed.topic_scientific_evidence,
        proposed_manufacturer_configuration=str(inv_json.get("proposed_manufacturer_configuration") or ""),
        expected_experimental_benefits=str(inv_json.get("expected_experimental_benefits") or ""),
        alternative_approaches=str(inv_json.get("alternative_approaches") or ""),
        technical_qualification=tq,  # type: ignore[arg-type]
        commercial_opportunity_type=opportunity_type,  # type: ignore[arg-type]
        emerging_demand_hypothesis=str(inv_json.get("emerging_demand_hypothesis") or seed.initial_signal),
        existing_equipment_and_facility_access=str(inv_json.get("existing_equipment_and_facility_access") or ""),
        incremental_equipment_rationale=str(inv_json.get("incremental_equipment_rationale") or ""),
        funding_and_financial_pathway=str(inv_json.get("funding_and_financial_pathway") or ""),
        commercial_timing=str(inv_json.get("commercial_timing") or ""),
        acquisition_strategy=val_report.acquisition_strategy,  # type: ignore[arg-type]
        procurement_stage=val_report.procurement_stage,  # type: ignore[arg-type]
        outreach_priority_score=val_report.outreach_priority_score or outreach_bd.total,
        outreach_priority_breakdown=outreach_bd,
        buying_confidence_score=val_report.buying_potential_score,
        buying_confidence_breakdown=val_report.breakdown,
        applied_cap=val_report.applied_cap,
        applied_cap_reasons=list(val_report.applied_cap_reasons),
        evidence_confidence=val_report.evidence_confidence,
        commercial_eligibility=elig,  # type: ignore[arg-type]
        commercial_disposition=val_report.commercial_disposition,
        supporting_evidence=list(val_report.supporting_evidence),
        contradictory_evidence=list(val_report.contradictory_evidence),
        remaining_uncertainties=list(val_report.outstanding_questions)
        + ([val_report.failure_reason] if val_report.failure_reason else []),
        temporal_evidence=temp_ev,
        decision_journal=decisions,
        recommended_sales_action=str(inv_json.get("recommended_sales_action") or val_report.recommended_sales_action),
    )


def run_scientra_v1_pipeline(
    *,
    brochure_path: str | Path,
    product_key: str,
    out_dir: Path,
    geography: str = "India",
    before_date: str | None = None,
    strategies: tuple[DiscoveryStrategy, ...] = (
        "emerging_demand_first",
        "researcher_first",
        "funding_first",
        "infrastructure_first",
        "agent_generated",
    ),
    seeds_override: list[OpportunitySeed] | None = None,
    exclude_candidates: set[str] | None = None,
    max_candidates: int = 20,
    max_investigations: int = 12,
    max_workers: int = 3,
    worker_timeout: float = 160.0,
    validator_timeout: float = 180.0,
    skip_screen: bool = False,
    allow_reinvestigate: bool = True,
) -> dict[str, Any]:
    """Canonical end-to-end Scientra V1 brochure-to-intelligence pipeline."""
    t0 = time.time()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = ResourceLedger(out_dir / "resource_ledger.json")

    # 1. Product Intelligence Layer
    t_prof = time.time()
    profile = build_product_profile_from_brochure(
        brochure_path,
        product_key=product_key,
        cache_dir=out_dir / "product_profiles",
        use_llm=True,
    )
    (out_dir / "product_profile.json").write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    profile_usage = profile.extraction_usage if profile.extraction_usage_status == "reported" else {}
    profile_usage_failed = int(
        profile.extraction_usage_status == "unknown"
        and bool(profile.extraction_usage.get("attempted_calls"))
    )
    ledger.record(
        stage="product_intelligence",
        metrics={
            "input_tokens": int(profile_usage.get("input_tokens") or 0),
            "output_tokens": int(profile_usage.get("output_tokens") or 0),
            "total_tokens": int(profile_usage.get("total_tokens") or 0),
            "model_calls": int(profile_usage.get("model_calls") or 0),
            "failed_calls": profile_usage_failed,
            "execution_time_s": time.time() - t_prof,
        },
    )

    # Initialize Hermes & runtime
    AIAgent, registry = _init_hermes()
    planner_progress_path = out_dir / "planner.gateway.progress.json"
    endpoint, api_key, model, observations, tasks, provider, web, gateway = _build_runtime(
        out_dir, before_date=before_date, progress_path=planner_progress_path
    )
    register_scientra_tools(registry, gateway)
    decision_journal = DecisionJournalStore(out_dir / "decision_journal.json")

    try:
        # 2. Level 1 — Adaptive Broad Hybrid Discovery
        if seeds_override is not None:
            seeds = list(seeds_override)
            planner_res = PlannerResult(seeds=seeds, strategies_executed=["override"], strategy_yields={"override": len(seeds)})
        else:
            planner_res = run_adaptive_planner(
                profile=profile,
                gateway=gateway,
                AIAgent=AIAgent,
                endpoint=endpoint,
                api_key=api_key,
                model=model,
                geography=geography,
                before_date=before_date,
                exclude_candidates=exclude_candidates,
                strategies=strategies,
                target_min_seeds=max(16, max_candidates),
            )
            seeds = planner_res.seeds
            ledger.record(
                stage="level_1_discovery",
                metrics={
                    "input_tokens": planner_res.prompt_tokens,
                    "output_tokens": planner_res.completion_tokens,
                    "total_tokens": planner_res.total_tokens,
                    "model_calls": planner_res.api_calls,
                    "parallel_search_calls": planner_res.provider_stats.get("parallel_search_calls", 0),
                    "parallel_search_failures": planner_res.provider_stats.get("parallel_search_failures", 0),
                    "parallel_extract_calls": planner_res.provider_stats.get("parallel_extract_calls", 0),
                    "exa_search_calls": planner_res.provider_stats.get("exa_search_calls", 0),
                    "exa_search_failures": planner_res.provider_stats.get("exa_search_failures", 0),
                    "provider_circuit_suppressions": planner_res.provider_stats.get("provider_circuit_suppressions", 0),
                    "openalex_calls": planner_res.provider_stats.get("openalex_search_calls", 0),
                    "archive_lookup_calls": planner_res.provider_stats.get("archive_lookup_calls", 0),
                    "archive_lookup_failures": planner_res.provider_stats.get("archive_lookup_failures", 0),
                    "direct_fetch_calls": planner_res.provider_stats.get("direct_fetch_calls", 0),
                    "retry_attempts": planner_res.provider_stats.get("rate_limit_errors", 0),
                    "failed_calls": (
                        planner_res.provider_stats.get("parallel_search_failures", 0)
                        + planner_res.provider_stats.get("exa_search_failures", 0)
                        + planner_res.provider_stats.get("openalex_failures", 0)
                        + planner_res.provider_stats.get("archive_lookup_failures", 0)
                        + planner_res.provider_stats.get("direct_fetch_failures", 0)
                    ),
                    "cache_hits": planner_res.provider_stats.get("cache_hits", 0),
                    "provider_usage": provider.stats,
                    "execution_time_s": planner_res.elapsed_s,
                },
            )
    finally:
        provider.close()

    (out_dir / "planner_result.json").write_text(planner_res.model_dump_json(indent=2), encoding="utf-8")
    # Deduplicate the full candidate pool before the max-candidate screen cut.
    # This lets distinct opportunities outside the raw top-N move into capacity
    # when aliases of one procurement or programme would otherwise occupy slots.
    seeds, _, opportunity_consolidations = consolidate_opportunity_aliases(seeds, {})
    candidate_prefilter_ranking = rank_seeds_for_investigation(seeds)
    seed_by_id = {seed.opportunity_id: seed for seed in seeds}
    selected_seeds = [seed_by_id[row["opportunity_id"]] for row in candidate_prefilter_ranking[:max_candidates]]

    # 3. Level 2 — Technical Screening
    screen_res: dict[str, dict[str, Any]] = {}
    if not skip_screen and selected_seeds:
        screen_res = _run_subprocess_workers(
            seeds=selected_seeds,
            stage="screen",
            profile=profile,
            out_dir=out_dir,
            tasks=tasks,
            ledger=ledger,
            before_date=before_date,
            max_workers=max_workers,
            max_iters=4,
            timeout_s=55.0,
        )
    else:
        screen_res = {seed.opportunity_id: {"verdict": "pass", "screen_status": "skipped"} for seed in selected_seeds}

    # The existing shallow technical screen supplies a compact evidence assessment
    # before the expensive investigation slots are allocated.
    selected_seeds = [
        seed_by_id[row["opportunity_id"]]
        for row in rank_seeds_for_investigation(selected_seeds, screen_res)
    ]
    promotion_ranking = rank_seeds_for_investigation(selected_seeds, screen_res)
    selected_ids = {seed.opportunity_id for seed in selected_seeds}
    deferred_ranking = rank_seeds_for_investigation(
        _deferred_waterfall_seeds(seeds, selected_ids, opportunity_consolidations)
    )
    promotion_ranking.extend(
        {**row, "rank": len(promotion_ranking) + index}
        for index, row in enumerate(deferred_ranking, start=1)
    )

    promoted_seeds, promotion_status = select_deep_investigation_seeds(
        selected_seeds,
        screen_res,
        limit=max_investigations,
        skip_screen=skip_screen,
    )

    selected_ids = {seed.opportunity_id for seed in selected_seeds}
    promoted_ids = {seed.opportunity_id for seed in promoted_seeds}
    waterfall_decisions = []
    for rank in promotion_ranking:
        opportunity_id = str(rank["opportunity_id"])
        screen_item = screen_res.get(opportunity_id) or {}
        if opportunity_id not in selected_ids:
            decision = "deferred_for_bounded_capacity"
            reason = "Candidate remains in the shared population; stronger evidence-ranked opportunities use the current deep-investigation slots."
        elif opportunity_id not in promoted_ids:
            decision = promotion_status.get(opportunity_id, "rejected_at_technical_screen")
            reason = str(screen_item.get("reason") or {
                "rejected_at_technical_screen": "Affirmative mismatch returned by the lightweight technical screen.",
                "deferred_incomplete_technical_screen": "Screening did not complete; candidate remains available for recovery and is not treated as a pass.",
                "deferred_for_bounded_investigation_capacity": "Completed screen retained; stronger evidence-ranked opportunities use the current deep-investigation slots.",
            }.get(decision, "Candidate was not promoted to deep investigation."))
        elif screen_item.get("verdict") == "uncertain":
            decision = "promoted_for_targeted_investigation"
            reason = str(screen_item.get("reason") or "Uncertain after bounded screening; inexpensive follow-up may resolve a material gap.")
        else:
            decision = "promoted_for_targeted_investigation"
            reason = str(screen_item.get("reason") or "; ".join(rank["reasons"]))
        waterfall_decisions.append({**rank, "decision": decision, "decision_reason": reason})
    waterfall_decisions = _append_consolidated_alias_rows(
        waterfall_decisions, opportunity_consolidations
    )
    (out_dir / "waterfall_decisions.json").write_text(
        json.dumps(waterfall_decisions, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Abstract-first publication intelligence is part of the canonical flow for
    # live runs. Historical evaluations deliberately skip current affiliation
    # snapshots until an archived, cutoff-safe source route is available.
    scientific_enrichment: dict[str, Any] = {"status": "skipped", "reason": "historical_temporal_snapshot_unverified" if before_date else "no_candidates"}

    # Known researchers proceed through author-ID resolution before optional
    # broad extraction, so a slow topic batch cannot gate their investigation.
    if promoted_seeds and not before_date:
        author_calls_before = int(gateway.stats.get("openalex_search_calls", 0))
        author_failures_before = int(gateway.stats.get("openalex_failures", 0))
        promoted_seeds = _retrieve_known_author_publications(
            promoted_seeds, gateway=gateway, observations=observations, profile=profile
        )
        scientific_enrichment["author_specific_publications"] = {
            seed.opportunity_id: len(seed.relevant_publications) for seed in promoted_seeds
        }
        ledger.record(
            stage="author_specific_publication_enrichment",
            metrics={
                "openalex_calls": int(gateway.stats.get("openalex_search_calls", 0)) - author_calls_before,
                "openalex_failures": int(gateway.stats.get("openalex_failures", 0)) - author_failures_before,
            },
        )

    # Identified researchers reach their researcher-specific investigation before
    # any optional broad topic extraction begins.
    identified_seeds = [
        seed for seed in promoted_seeds
        if classify_researcher_identity(seed.researcher_name) != "unresolved"
    ]
    identified_investigations: dict[str, dict[str, Any]] = {}
    if identified_seeds:
        identified_investigations = _run_subprocess_workers(
            seeds=identified_seeds,
            stage="investigate",
            profile=profile,
            out_dir=out_dir,
            tasks=tasks,
            ledger=ledger,
            before_date=before_date,
            max_workers=max_workers,
            max_iters=14,
            timeout_s=worker_timeout + 45,
        )

    if promoted_seeds and not before_date and seeds_override is None:
        from app.research_harness.paper_intelligence import run_bounded_paper_intelligence

        ranked_ids = [row["opportunity_id"] for row in promotion_ranking[: min(4, len(promoted_seeds))]]
        selected_for_papers = [
            seed
            for seed in promoted_seeds
            if (
                seed.opportunity_id in ranked_ids
                and classify_researcher_identity(seed.researcher_name) == "unresolved"
                and not _publication_records(seed)
            )
        ]
        if selected_for_papers:
            paper_dir = out_dir / "scientific_enrichment"
            queries = [paper_query_for_seed(seed) for seed in selected_for_papers]
            try:
                scientific_enrichment = run_bounded_paper_intelligence(
                    product_key=profile.product_key,
                    queries=queries,
                    out_dir=paper_dir,
                    per_page=8,
                    max_papers=12,
                    batch_size=2,
                    enable_full_text=True,
                    timeout_seconds=worker_timeout,
                )
                scientific_enrichment["status"] = str(scientific_enrichment.get("status") or "completed")
                paper_records = scientific_enrichment.get("records") or []
                updated: list[OpportunitySeed] = []
                for seed in promoted_seeds:
                    if _publication_records(seed):
                        updated.append(seed.model_copy(update={
                            "broad_scientific_enrichment_status": scientific_enrichment["status"]
                        }))
                        continue
                    matches: list[dict[str, Any]] = []
                    for record in paper_records:
                        if record.get("extraction_status") != "completed":
                            continue
                        if not publication_matches_seed(seed, record):
                            continue
                        matches.append({
                            **record,
                            "verified_author": seed.researcher_name,
                            "verified_affiliation": seed.institution,
                            "author_attribution_verified": True,
                            "product_key": profile.product_key,
                        })
                    topic_records = []
                    if classify_researcher_identity(seed.researcher_name) == "unresolved":
                        topic_records = [
                            {**record, "candidate_attribution_status": "unresolved"}
                            for record in paper_records
                            if record.get("extraction_status") == "completed"
                        ]
                        topic_records = topic_records[:4]
                    updated.append(seed.model_copy(update={
                        "relevant_publications": matches,
                        "topic_scientific_evidence": topic_records,
                        "broad_scientific_enrichment_status": scientific_enrichment["status"],
                    }))
                promoted_seeds = [
                    seed.model_copy(update={"broad_scientific_enrichment_status": str(scientific_enrichment["status"])})
                    for seed in updated
                ]
                scientific_enrichment["matched_opportunity_publications"] = {
                    seed.opportunity_id: len(seed.relevant_publications) for seed in promoted_seeds
                }
                ledger.record(
                    stage="scientific_publication_enrichment",
                    metrics={
                        "input_tokens": int(scientific_enrichment.get("prompt_tokens") or 0),
                        "output_tokens": int(scientific_enrichment.get("completion_tokens") or 0),
                        "total_tokens": int(scientific_enrichment.get("total_tokens") or 0),
                        "model_calls": int(scientific_enrichment.get("llm_calls") or 0),
                        "openalex_calls": int(scientific_enrichment.get("openalex_calls") or 0),
                        "direct_fetch_calls": int(scientific_enrichment.get("direct_fetch_calls") or 0),
                        "execution_time_s": float(scientific_enrichment.get("elapsed_seconds") or 0),
                    },
                )
            except Exception as exc:
                scientific_enrichment = {"status": "failed", "error_type": type(exc).__name__, "reason": str(exc)[:300]}
                promoted_seeds = [seed.model_copy(update={"broad_scientific_enrichment_status": "failed"}) for seed in promoted_seeds]
                (out_dir / "scientific_enrichment_status.json").write_text(
                    json.dumps(scientific_enrichment, indent=2), encoding="utf-8"
                )
        else:
            scientific_enrichment = {
                "status": "reused_seed_publications",
                "matched_opportunity_publications": {
                    seed.opportunity_id: len(seed.relevant_publications) for seed in promoted_seeds
                },
            }
            promoted_seeds = [
                seed.model_copy(update={
                    "broad_scientific_enrichment_status": (
                        "skipped"
                        if classify_researcher_identity(seed.researcher_name) != "unresolved"
                        else "not_attempted"
                    )
                })
                for seed in promoted_seeds
            ]
    elif promoted_seeds and not before_date and seeds_override is not None:
        scientific_enrichment = {
            "status": "delegated_to_named_researcher_investigations",
            "reason": "Controlled known-researcher evaluation uses verified author-specific OpenAlex retrieval in the investigator; broad topic enrichment remains for identities not yet known.",
        }

    elif promoted_seeds and before_date:
        promoted_seeds = [seed.model_copy(update={"broad_scientific_enrichment_status": "skipped"}) for seed in promoted_seeds]
    elif promoted_seeds and seeds_override is not None:
        promoted_seeds = [
            seed.model_copy(update={
                "broad_scientific_enrichment_status": "skipped"
                if _publication_records(seed) else "not_attempted"
            }) for seed in promoted_seeds
        ]

    # 4. Level 3 & 4 — Targeted Enrichment + Hypothesis-Driven Investigation (Isolated Subprocesses)
    inv_results: dict[str, dict[str, Any]] = dict(identified_investigations)
    unresolved_seeds = [
        seed for seed in promoted_seeds
        if classify_researcher_identity(seed.researcher_name) == "unresolved"
    ]
    if unresolved_seeds:
        inv_results.update(_run_subprocess_workers(
            seeds=unresolved_seeds,
            stage="investigate",
            profile=profile,
            out_dir=out_dir,
            tasks=tasks,
            ledger=ledger,
            before_date=before_date,
            max_workers=max_workers,
            max_iters=14,
            timeout_s=worker_timeout + 45,
        ))

    # Reload persisted observations, decisions, and sources
    observations._load()
    if promoted_seeds:
        # Investigator workers may have persisted exact-author publication
        # records. Rehydrate them regardless of whether unresolved candidates
        # needed a second investigation pass.
        promoted_seeds = _retrieve_known_author_publications(
            promoted_seeds, gateway=None, observations=observations, profile=profile
        )
    decision_journal._load()
    all_sources = {**web.sources, **_rehydrate_sources(out_dir / "journal")}

    # 5. Level 5 — Independent Commercial Validation (with bounded backward reinvestigation)
    dossiers: list[OpportunityDossier] = []
    profile_summary = profile.to_prompt_summary(max_chars=1400)

    for seed in promoted_seeds:
        key = seed.opportunity_id
        inv_raw = inv_results.get(key) or {}
        inv_text = str(inv_raw.get("final_response") or "")
        inv_json = _extract_json_obj(inv_text)
        investigation_name = str(inv_json.get("researcher_name") or "")
        if classify_researcher_identity(investigation_name) == "unresolved":
            investigation_name = seed.researcher_name
        if classify_researcher_identity(investigation_name) == "unresolved":
            investigation_name = ""
        name = investigation_name or seed.laboratory or seed.institution
        ckey = _candidate_key(name, seed.institution)
        cand_obs = observations.by_opportunity.get(key, {}).get("observations", [])

        prior_summary = _validator_prior_summary(
            seed=seed,
            investigation_text=inv_text,
            observations=cand_obs,
        )

        v_res = _run_validator_subprocess(
            validation_args={
                "candidate_key": ckey,
                "opportunity_id": key,
                "name": name,
                "institution": seed.institution,
                "product_key": profile.product_key,
                "prior_summary": prior_summary,
                "out_dir": out_dir,
                "before_date": before_date,
                "allow_reinvestigate": allow_reinvestigate,
                "product_summary_override": profile_summary,
                "manufacturer_override": profile.manufacturer,
                "family_override": profile.product_family,
            },
            out_dir=out_dir,
            opportunity_id=key,
            timeout_s=validator_timeout,
        )
        # Validator tools write observations and source captures independently; rehydrate them
        # before freezing the dossier so successful targeted checks are not lost.
        observations._load()
        decision_journal._load()
        cand_obs = observations.by_opportunity.get(key, {}).get("observations", [])
        all_sources = {**web.sources, **_rehydrate_sources(out_dir / "journal")}
        if not isinstance(v_res.get("report"), dict):
            timeout_report = _incomplete_validation_report(
                candidate_key=ckey,
                name=name,
                institution=seed.institution,
                product_key=profile.product_key,
                reason=(
                    "Independent validator exceeded its stage time limit; assessment remains incomplete."
                    if v_res.get("process_status") == "timeout"
                    else "Independent validator worker failed before producing a structured assessment."
                ),
            )
            v_res["report"] = timeout_report.model_dump(mode="json")
        vgw = v_res.get("gateway_stats") or {}
        ledger.record(
            stage="level_5_validation",
            strategy=seed.discovery_strategy,
            opportunity_id=key,
            metrics={
                "input_tokens": int(v_res.get("prompt_tokens") or 0),
                "output_tokens": int(v_res.get("completion_tokens") or 0),
                "total_tokens": int(v_res.get("total_tokens") or 0),
                "model_calls": int(v_res.get("api_calls") or 0),
                "parallel_search_calls": int(vgw.get("parallel_search_calls") or 0),
                "parallel_search_failures": int(vgw.get("parallel_search_failures") or 0),
                "parallel_extract_calls": int(vgw.get("parallel_extract_calls") or 0),
                "exa_search_calls": int(vgw.get("exa_search_calls") or 0),
                "exa_search_failures": int(vgw.get("exa_search_failures") or 0),
                "provider_circuit_suppressions": int(vgw.get("provider_circuit_suppressions") or 0),
                "openalex_calls": int(vgw.get("openalex_search_calls") or 0),
                "openalex_failures": int(vgw.get("openalex_failures") or 0),
                "archive_lookup_calls": int(vgw.get("archive_lookup_calls") or 0),
                "archive_lookup_failures": int(vgw.get("archive_lookup_failures") or 0),
                "direct_fetch_calls": int(vgw.get("direct_fetch_calls") or 0),
                "direct_fetch_failures": int(vgw.get("direct_fetch_failures") or 0),
                "retry_attempts": int(vgw.get("rate_limit_errors") or 0),
                "cache_hits": int(vgw.get("cache_hits") or 0),
                "access_restricted_denials": int(vgw.get("access_restricted_denials") or 0),
                "provider_usage": v_res.get("provider_stats") or {},
                "failed_calls": (
                    int(vgw.get("parallel_search_failures") or 0)
                    + int(vgw.get("exa_search_failures") or 0)
                    + int(vgw.get("openalex_failures") or 0)
                    + int(vgw.get("archive_lookup_failures") or 0)
                    + int(vgw.get("direct_fetch_failures") or 0)
                    + int(v_res.get("failed_calls") or 0)
                ),
                "unknown_usage_calls": int(v_res.get("unknown_usage_calls") or 0),
                "cancelled_calls": int(v_res.get("cancelled_calls") or 0),
                "execution_time_s": float(v_res.get("elapsed_s") or 0.0),
            },
        )
        val_report = CommercialValidationReport.model_validate(v_res["report"])
        decisions = decision_journal.for_opportunity(key)
        investigation_status, investigation_stop_reason = _investigation_completion(
            inv_raw, tasks.tasks.get(key) or {}
        )
        dossier = _build_dossier(
            seed=seed,
            profile=profile,
            inv_json=inv_json,
            inv_text=inv_text,
            val_report=val_report,
            observations_list=cand_obs,
            decisions=decisions,
            sources=all_sources,
            investigation_status=investigation_status,
            investigation_stop_reason=investigation_stop_reason,
            finalization_status=str(inv_raw.get("finalization_status") or (tasks.tasks.get(key) or {}).get("finalization_status") or "not_run"),
        )
        dossiers.append(dossier)

    # 6. Level 6 — Final Categorization & Persistence
    dossiers.sort(
        key=lambda d: (d.buying_confidence_score or 0, d.outreach_priority_score),
        reverse=True,
    )
    (out_dir / "dossiers.json").write_text(
        json.dumps([d.model_dump(mode="json") for d in dossiers], indent=2),
        encoding="utf-8",
    )

    excluded_count = 0
    excl_path = out_dir / "excluded_sources.jsonl"
    if excl_path.exists():
        excluded_count = sum(1 for ln in excl_path.read_text(encoding="utf-8").splitlines() if ln.strip())

    report = {
        "product_key": profile.product_key,
        "manufacturer": profile.manufacturer,
        "product_family": profile.product_family,
        "geography": geography,
        "before_date": before_date,
        "historical_integrity": (
            {
                "status": "not_validated_no_dossiers" if not dossiers else "unverified_evidence",
                "temporal_evidence_items": sum(len(dossier.temporal_evidence) for dossier in dossiers),
                "verified_temporal_evidence_items": sum(
                    sum(1 for evidence in dossier.temporal_evidence if evidence.public_availability_verified)
                    for dossier in dossiers
                ),
                "dossiers_with_unverified_availability": sum(
                    1
                    for dossier in dossiers
                    if any(not evidence.public_availability_verified for evidence in dossier.temporal_evidence)
                ),
                "note": "A cutoff date is not proof of historical availability. Current web pages are quarantined unless fetched from a verified pre-cutoff archive snapshot.",
            }
            if before_date
            else {"status": "not_applicable_live_research"}
        ),
        "elapsed_seconds": round(time.time() - t0, 2),
        "strategies_executed": planner_res.strategies_executed,
        "planner_decision_trace": planner_res.decision_trace,
        "planner_provider_stats": planner_res.provider_stats,
        "provider_usage": ledger.data["totals"].get("provider_usage", {}),
        "scientific_enrichment": {
            key: value for key, value in scientific_enrichment.items() if key != "records"
        },
        "strategy_yields": planner_res.strategy_yields,
        "institutional_coverage": planner_res.institutional_coverage,
        "missing_institution_categories": planner_res.missing_institution_categories,
        **_candidate_stage_counts(
            raw_count=len(planner_res.seeds), consolidated_count=len(seeds),
            screened_count=len(selected_seeds) if not skip_screen else 0,
            promotion_count=len(promoted_seeds),
        ),
        "screening_attempted": len(selected_seeds) if not skip_screen else 0,
        "max_candidates": max_candidates,
        "max_investigations": max_investigations,
        "promotion_ranking": promotion_ranking,
        "waterfall_decisions": waterfall_decisions,
        "screened_in": len(selected_seeds) if not skip_screen else 0,
        "dossiers_total": len(dossiers),
        "high_outreach_priority": [
            d.opportunity_id for d in dossiers
            if d.outreach_priority_score >= 70 and d.commercial_eligibility == "eligible"
        ],
        "qualified_buying_80_plus": [
            d.opportunity_id for d in dossiers
            if (d.buying_confidence_score or 0) >= 80 and d.commercial_disposition == "pursue_now"
        ],
        "emerging_unconfirmed": [
            d.opportunity_id for d in dossiers
            if 50 <= (d.buying_confidence_score or 0) < 80 and d.commercial_eligibility == "eligible"
        ],
        "scientific_prospects": [
            d.opportunity_id for d in dossiers if d.procurement_stage == "scientific_prospect"
        ],
        "watchlist_or_unresolved": [
            d.opportunity_id for d in dossiers if d.procurement_stage == "watchlist_or_unresolved"
        ],
        "rejected_or_late_stage": [
            d.opportunity_id for d in dossiers
            if d.commercial_disposition == "disqualify"
            or d.procurement_stage in ("formal_procurement", "supplier_selected", "purchased_or_installed", "commercially_inaccessible_or_incompatible")
        ],
        "post_cutoff_sources_excluded": excluded_count,
        "decision_journal_entries": len(decision_journal.records),
        "resource_ledger": ledger.data,
        "dossiers": [d.model_dump(mode="json") for d in dossiers],
    }
    (out_dir / "pipeline_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Scientra V1 Canonical Research Pipeline")
    parser.add_argument("--brochure", required=True, help="Path to manufacturer brochure PDF/HTML")
    parser.add_argument("--product-key", required=True, help="Product key identifier (e.g. prevac_mbe)")
    parser.add_argument("--out-dir", required=True, help="Output directory for artifacts and ledger")
    parser.add_argument("--geography", default="India")
    parser.add_argument("--before-date", default=None, help="Historical cutoff YYYY-MM-DD")
    parser.add_argument("--max-candidates", type=int, default=16)
    parser.add_argument("--max-investigations", type=int, default=12)
    parser.add_argument("--max-workers", type=int, default=3)
    parser.add_argument("--worker-timeout", type=float, default=160.0)
    parser.add_argument("--validator-timeout", type=float, default=180.0)
    parser.add_argument("--skip-screen", action="store_true")
    args = parser.parse_args()

    rep = run_scientra_v1_pipeline(
        brochure_path=args.brochure,
        product_key=args.product_key,
        out_dir=Path(args.out_dir),
        geography=args.geography,
        before_date=args.before_date,
        max_candidates=args.max_candidates,
        max_investigations=args.max_investigations,
        max_workers=args.max_workers,
        worker_timeout=args.worker_timeout,
        validator_timeout=args.validator_timeout,
        skip_screen=args.skip_screen,
    )
    print(
        f"DONE product={rep['product_key']} elapsed={rep['elapsed_seconds']}s | "
        f"seeds={rep['raw_seeds']} screened={rep['screened_candidates']} "
        f"promoted={rep['promotion_count']} dossiers={rep['dossiers_total']} | "
        f"qualified_80+={len(rep['qualified_buying_80_plus'])} outreach_70+={len(rep['high_outreach_priority'])} | "
        f"tokens={rep['resource_ledger']['totals']['total_tokens']}"
    )


if __name__ == "__main__":
    main()

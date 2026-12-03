"""Independent Commercial Intelligence Validator for Hermes + Scientra."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from app.research_harness.hermes_runner import PRODUCT_SPECS, _build_runtime, _init_hermes
from app.research_harness.hermes_gateway import register_scientra_tools
from app.commercial.adaptive_qualification import (
    CommercialValidationReport,
    parse_validation_report,
)

VALIDATOR_PROMPT = """You are an experienced, skeptical **Scientific Instrumentation Sales Intelligence Analyst**.
Our objective is **FUTURE pre-procurement sales opportunities** — identifying researchers and institutions that are potentially going to purchase equipment in the coming months BEFORE formal procurement begins.
Stop rewarding researchers simply because they needed or purchased an instrument in the past, or because an instrument is already in formal tender.

Candidate: **{name}** — **{institution}** | Product: **{manufacturer} {family}** ({product_summary})
Active opportunity: `{opportunity_id}`. Keep all observations attached to this exact research programme.

### Evidence Packet to Challenge (Treat as Unverified Until Checked)
{prior_summary}

### Your Mandate
1. **Answer the central question:** *Why is this researcher potentially going to purchase {manufacturer} {family} in the future?* Independently challenge the **weakest material claims** and explain **why the score is not higher**.
2. **Targeted Adversarial & Disqualifier Checks (3–4 focused searches max):** Do NOT repeat broad discovery. Use `scientra_read_source` (with `keywords`) on cited URLs or run targeted `scientra_web_search` / `scientra_fetch_source` queries ONLY to check:
   - Recent purchases/installations of equivalent systems for THIS researcher/lab (if completed purchase for this opportunity -> `equipment_already_purchased=true`, max 20/100; if supplier selected -> `supplier_already_selected=true`, max 25/100).
   - Active/published formal tenders tied to THIS specific opportunity (if tender published or formal procurement underway -> `formal_tender_published_or_underway=true`, max 39/100). Do NOT conflate an unrelated department's tender with this researcher unless linked.
   - Existing equivalent equipment in the researcher's own lab without a credible expansion/replacement need (`existing_equivalent_without_expansion=true`, max 39/100). NOTE: Existing *shared* equipment is NOT automatically a disqualifier if there is evidence of a distinct capability, access, configuration, or capacity requirement. Absence of equipment from a website is NOT evidence that it does not exist.
   - Scientific relevance without a credible future buying rationale (`scientific_relevance_without_buying_rationale=true`, max 49/100).
   - Emerging need with uncertain financial capacity (`uncertain_financial_capacity=true`, max 69/100). NOTE: Distinguish confirmed line-item equipment allocation from credible financial capacity; a public line-item equipment budget is NOT mandatory for an early-stage prospect if strong verified evidence supports a realistic purchasing pathway and emerging need.
   - Indigenous equipment development (`indigenous_equipment_development=true`, max 25/100 for turnkey purchase): if the lab explicitly states an acquisition strategy to build/assemble indigenous equipment in-house rather than buying a turnkey system, set `indigenous_equipment_development=true` and `acquisition_strategy="indigenous_build"`. Distinguish buying turnkey (`buy_turnkey`), building in-house (`indigenous_build`), upgrading/components (`upgrade_component`), shared facility (`shared_facility`), or outsourcing (`outsource`).
   - Consortiums & Relocations: verify whether the researcher relocated (previous-institution equipment does NOT satisfy new-lab demand) and distinguish funding hub vs spoke/equipment-destination institution.
   - Apply caps ONLY when their conditions are supported. Distinguish missing information from negative evidence, technical compatibility from emerging equipment requirement, existing shared facilities from confirmed adequate access, and scientific improvement hypotheses from actual purchasing intent.
3. **Dual Commercial Scoring (0–100 each, independent):**
   - **Buying Confidence (`breakdown`, 0–100):** `scientific_product_compatibility` (0–20), `emerging_equipment_requirement` (0–30), `future_buying_potential_and_timing` (0–35), `financial_institutional_capacity` (0–15).
   - **Sales Outreach Priority (`outreach_breakdown`, 0–100):** `scientific_and_product_compatibility` (0–30), `emerging_research_activity` (0–25), `proposed_equipment_value` (0–25), `engagement_relevance_and_timing` (0–20). A researcher with strong scientific fit and emerging research can have high outreach priority even if equipment budget is still uncertain.
4. Assess `evidence_confidence` (`high | medium | low`), `disqualifying_evidence_status` (`clean | partial_concern | disqualified | unresolved`), and `outstanding_questions` **separately**.
5. Choose `commercial_disposition`:
   - `pursue_now`: Future pre-procurement high-priority prospect (`score >= 80`, `evidence_confidence != "low"`, no disqualifier/tender cap).
   - `qualify_further`: Plausible future buyer (`50–79`) worth targeted qualification.
   - `reinvestigate`: Potentially valuable future lead with specific answerable gaps; provide `reinvestigation_instructions`.
   - `hold`: Capped <= 49, formal tender already underway, or weak future buying rationale.
   - `disqualify`: Equipment already purchased, supplier selected, or computational/field mismatch.

Budget: finish searches within 3–4 tool calls so you ALWAYS output the JSON object before turn 7. Return ONLY a valid JSON object matching:
{{
  "breakdown": {{
    "scientific_product_compatibility": 0,
    "emerging_equipment_requirement": 0,
    "future_buying_potential_and_timing": 0,
    "financial_institutional_capacity": 0,
    "dimension_justifications": {{
      "scientific_product_compatibility": "...",
      "emerging_equipment_requirement": "...",
      "future_buying_potential_and_timing": "...",
      "financial_institutional_capacity": "..."
    }}
  }},
  "outreach_breakdown": {{
    "scientific_and_product_compatibility": 0,
    "emerging_research_activity": 0,
    "proposed_equipment_value": 0,
    "engagement_relevance_and_timing": 0
  }},
  "acquisition_strategy": "buy_turnkey" | "indigenous_build" | "upgrade_component" | "shared_facility" | "outsource" | "unknown",
  "opportunity_stage_flags": {{
    "equipment_already_purchased": false,
    "supplier_already_selected": false,
    "indigenous_equipment_development": false,
    "formal_tender_published_or_underway": false,
    "existing_equivalent_without_expansion": false,
    "scientific_relevance_without_buying_rationale": false,
    "uncertain_financial_capacity": false
  }},
  "evidence_confidence": "high" | "medium" | "low",
  "disqualifying_evidence_status": "clean" | "partial_concern" | "disqualified" | "unresolved",
  "commercial_disposition": "pursue_now" | "qualify_further" | "reinvestigate" | "hold" | "disqualify",
  "supporting_evidence": ["..."],
  "weaknesses": ["..."],
  "contradictory_evidence": ["..."],
  "outstanding_questions": ["..."],
  "disqualifying_evidence": ["..."],
  "why_future_purchase": "...",
  "why_not_higher": "...",
  "why_pursue_or_not": "...",
  "recommended_sales_action": "...",
  "reinvestigation_instructions": "..."
}}"""

REINVESTIGATE_PROMPT = """Targeted follow-up investigation for **{manufacturer} {family}** ({product_summary}).
Candidate: **{name}** — **{institution}**

The independent Commercial Intelligence Validator flagged specific evidence gaps. Investigate ONLY these instructions:
{instructions}

Use `scientra_web_search`, `scientra_fetch_source`, and `scientra_read_source` (with `keywords`), record any new verbatim-quote-backed facts via `scientra_record_observations_batch`, and return a concise factual summary with exact URLs and quotes (max 8 iterations)."""


def _extract_json_obj(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def validate_candidate(
    *,
    candidate_key: str,
    opportunity_id: str = "",
    name: str,
    institution: str,
    product_key: str,
    prior_summary: str,
    out_dir: Path,
    before_date: str | None = None,
    allow_reinvestigate: bool = True,
    product_summary_override: str | None = None,
    manufacturer_override: str | None = None,
    family_override: str | None = None,
) -> dict[str, Any]:
    """Run independent Hermes Commercial Intelligence Validator (+ at most 1 bounded reinvestigation)."""
    AIAgent, registry = _init_hermes()
    endpoint, api_key, model, observations, _, provider, _, gateway = _build_runtime(
        out_dir, before_date=before_date, current_opportunity_id=opportunity_id
    )
    register_scientra_tools(registry, gateway)
    spec = PRODUCT_SPECS.get(product_key, {"manufacturer": manufacturer_override or product_key, "family": family_override or product_key, "summary": product_summary_override or ""})
    mfg = manufacturer_override or spec["manufacturer"]
    fam = family_override or spec["family"]
    psum = product_summary_override or spec["summary"]

    def _run_validator(summary_text: str, *, reinvestigated: bool) -> tuple[CommercialValidationReport, dict[str, Any]]:
        prompt = VALIDATOR_PROMPT.format(
            manufacturer=mfg,
            family=fam,
            product_summary=psum,
            opportunity_id=opportunity_id,
            name=name,
            institution=institution,
            prior_summary=summary_text[:3500],
        )
        if before_date:
            prompt += f"\n\nHISTORICAL CUTOFF ({before_date}): Challenge and exclude any evidence dated after {before_date}."
        agent = AIAgent(
            base_url=endpoint,
            api_key=api_key,
            provider="openai",
            api_mode="chat_completions",
            model=model,
            max_iterations=7,
            enabled_toolsets=["scientra"],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        res = agent.run_conversation(prompt)
        raw = _extract_json_obj(str(res.get("final_response") or ""))
        extra_calls = 0
        extra_tokens = 0
        extra_prompt_tokens = 0
        extra_completion_tokens = 0
        if not raw:
            # 1-turn tool-free synthesis fallback using final_response + recent tool observations
            msg_snippets = []
            for msg in (res.get("messages") or [])[-6:]:
                if isinstance(msg, dict) and msg.get("content"):
                    msg_snippets.append(f"[{msg.get('role', 'msg')}] {str(msg['content'])[:700]}")
            fallback_ctx = (
                str(res.get("final_response") or "").strip()
                or "\n".join(msg_snippets)
                or prior_summary
            )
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
            s_res = synth.run_conversation(
                f"Convert your findings for {name} ({institution}) into ONLY the required JSON object:\n"
                f"{fallback_ctx[:3500]}"
            )
            raw = _extract_json_obj(str(s_res.get("final_response") or ""))
            extra_calls = s_res.get("api_calls") or 0
            extra_tokens = s_res.get("total_tokens") or 0
            extra_prompt_tokens = s_res.get("prompt_tokens") or 0
            extra_completion_tokens = s_res.get("completion_tokens") or 0
        report = parse_validation_report(
            candidate_key=candidate_key,
            name=name,
            institution=institution,
            product_key=product_key,
            raw=raw,
            reinvestigated=reinvestigated,
        )
        return report, {
            "api_calls": (res.get("api_calls") or 0) + extra_calls,
            "total_tokens": (res.get("total_tokens") or 0) + extra_tokens,
            "prompt_tokens": (res.get("prompt_tokens") or 0) + extra_prompt_tokens,
            "completion_tokens": (res.get("completion_tokens") or 0) + extra_completion_tokens,
        }

    t0 = time.time()
    total_tokens = 0
    total_calls = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    reinv_summary = None
    try:
        report, usage1 = _run_validator(prior_summary, reinvestigated=False)
        total_tokens += usage1["total_tokens"]
        total_calls += usage1["api_calls"]
        total_prompt_tokens += usage1["prompt_tokens"]
        total_completion_tokens += usage1["completion_tokens"]

        if (
            allow_reinvestigate
            and report.commercial_disposition == "reinvestigate"
            and report.reinvestigation_instructions
        ):
            reinv_prompt = REINVESTIGATE_PROMPT.format(
                manufacturer=mfg,
                family=fam,
                product_summary=psum,
                name=name,
                institution=institution,
                instructions=report.reinvestigation_instructions,
            )
            if before_date:
                reinv_prompt += f"\n\nHISTORICAL CUTOFF ({before_date}): Use ONLY evidence dated on or before {before_date}."
            reinv_agent = AIAgent(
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
            r_res = reinv_agent.run_conversation(reinv_prompt)
            total_tokens += r_res.get("total_tokens") or 0
            total_calls += r_res.get("api_calls") or 0
            total_prompt_tokens += r_res.get("prompt_tokens") or 0
            total_completion_tokens += r_res.get("completion_tokens") or 0
            reinv_summary = str(r_res.get("final_response") or "")
            merged_summary = (
                f"{prior_summary[:1800]}\n\n### Targeted Reinvestigation Findings\n{reinv_summary[:1800]}"
            )
            report, usage2 = _run_validator(merged_summary, reinvestigated=True)
            total_tokens += usage2["total_tokens"]
            total_calls += usage2["api_calls"]
            total_prompt_tokens += usage2["prompt_tokens"]
            total_completion_tokens += usage2["completion_tokens"]
    finally:
        provider.close()

    return {
        "report": report.model_dump(mode="json"),
        "elapsed_s": round(time.time() - t0, 2),
        "api_calls": total_calls,
        "total_tokens": total_tokens,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "gateway_stats": gateway.stats,
        "provider_stats": provider.stats,
        "reinvestigation_summary": reinv_summary,
    }

"""Arm B (Adaptive Hermes Commercial Scout) vs Arm A (Population-First) comparison runner."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from app.research_harness.hermes_gateway import _candidate_key, register_scientra_tools

DEFAULT_EXCLUDED_CANDIDATES: set[str] = {
    "Nikhil Deep Gupta",
    "Jitendra Kumar",
    "Santanu Manna",
    "Onkar Game",
    "Ravi Prakash Srivastava",
    "Aditya Sadhanala",
    "Saurabh Lodha",
    "Pramod K.",
    "Anurag Dehingia",
    "Jitendra Bahadur",
    "Sujit Kumar",
    "Khantesh Agrawal",
    "Ajay Singh",
    "S. Chattopadhyay",
    "Bukke Ravindra Naik",
    "Bijoy Krishna Das",
    "Atheek P",
    "Vipin Kumar Singh",
    "Nimmala Arun",
    "Kusum Kumari",
    "T. R. Lenka",
    "Nilesh Gokul Saykar",
    "Monojit Bag",
    "Dinesh Kabra",
    "Sesha Sai Behara",
    "ARCI",
    "International Advanced Research Centre for Powder Metallurgy and New Materials (ARCI)",
    "MEMS and Nanofabrication Semiconductor Cleanroom Facility",
    "Indian Institute of Space Science and Technology (IIST)",
}

_ADAPTIVE_SCOUT_PROMPT = """You are an autonomous, experienced **Scientific Instrumentation Commercial Scout** researching future pre-procurement buyers in India for **{manufacturer} {family}** ({product_summary}).

You have full freedom to choose your own discovery strategy (e.g., new faculty recruitment, newly established labs/centres, recent research programmes, industrial R&D pilot expansions, external facility dependencies, or scientific papers showing experimental bottlenecks). You are NOT restricted to fixed discovery lanes.

### Rules & Priorities
1. **Focus on future demand BEFORE procurement:** Look for what researchers/labs are going to do next (new labs, new experimental programmes, capability expansions, recruitment for thin-film/PVD/perovskite/battery/OLED work, external facility dependence). Do NOT use formal tenders as positive discovery signals.
2. **Exclude previously investigated candidates:** Do NOT return any of these already-evaluated researchers/facilities: {excluded_list}.
3. **Verify primary sources:** Use `scientra_web_search`, `scientra_fetch_source`, and `scientra_read_source` (with `keywords`) to inspect real pages and record key verbatim facts with `scientra_record_observations_batch`.
4. **Return your top {top_k} strongest FRESH opportunities** as ONLY a JSON array (before turn 18):
[
  {{
    "name": "Principal Investigator / Lab Director / Facility Name",
    "laboratory": "Specific laboratory or centre name",
    "institution": "Institution or company name",
    "scientific_requirements": "...",
    "relevant_papers_and_limitations": "...",
    "recommended_configuration": "...",
    "expected_scientific_improvement": "...",
    "future_purchasing_rationale": "...",
    "financial_pathway": "...",
    "commercial_timing": "...",
    "existing_equipment_check": "...",
    "source_urls": ["https://..."]
  }}
]"""


def _extract_json_array(text: str) -> list[dict[str, Any]]:
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
        return [x for x in arr if isinstance(x, dict)]
    except json.JSONDecodeError:
        return []


def run_adaptive_scout_arm(
    *,
    product_key: str = "korvus",
    out_dir: Path,
    exclude_candidates: set[str] | None = None,
    top_k: int = 4,
    max_iterations: int = 18,
) -> dict[str, Any]:
    """Arm B: Adaptive Hermes commercial scout + identical independent Commercial Intelligence Validator."""
    from app.research_harness.hermes_runner import PRODUCT_SPECS, _init_hermes, _load_env
    from app.research_harness.hermes_validator import _build_runtime, validate_candidate
    from app.research_harness.population_pipeline import normalize_researcher

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = PRODUCT_SPECS[product_key]
    excludes = exclude_candidates if exclude_candidates is not None else DEFAULT_EXCLUDED_CANDIDATES
    norm_excludes = {normalize_researcher(x) for x in excludes if normalize_researcher(x)}

    AIAgent, registry = _init_hermes()
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    _, _, _, _, _, _, _, gateway = _build_runtime(out_dir)
    register_scientra_tools(registry, gateway)

    scout_agent = AIAgent(
        base_url=endpoint,
        api_key=api_key,
        provider="openai",
        api_mode="chat_completions",
        model=model,
        max_iterations=max_iterations,
        enabled_toolsets=["scientra"],
        quiet_mode=True,
        skip_memory=True,
        skip_context_files=True,
    )
    prompt = _ADAPTIVE_SCOUT_PROMPT.format(
        manufacturer=spec["manufacturer"],
        family=spec["family"],
        product_summary=spec["summary"],
        excluded_list=", ".join(sorted(excludes)[:30]),
        top_k=top_k,
    )
    s_res = scout_agent.run_conversation(prompt)
    scout_tokens = s_res.get("total_tokens") or 0
    scout_calls = s_res.get("api_calls") or 0
    raw_cands = _extract_json_array(str(s_res.get("final_response") or ""))

    if not raw_cands:
        # 1-turn tool-free fallback to extract JSON array from scout's messages
        msgs = "\n".join(
            str(m.get("content") or "")[:700]
            for m in (s_res.get("messages") or [])[-6:]
            if isinstance(m, dict) and m.get("content")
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
        syn_res = synth.run_conversation(
            f"Extract up to {top_k} discovered opportunities as ONLY a JSON array:\n{(str(s_res.get('final_response') or '') + '\n' + msgs)[:3500]}"
        )
        scout_tokens += syn_res.get("total_tokens") or 0
        scout_calls += syn_res.get("api_calls") or 0
        raw_cands = _extract_json_array(str(syn_res.get("final_response") or ""))

    # Filter out any excluded candidates
    filtered: list[dict[str, Any]] = []
    for c in raw_cands:
        nm = str(c.get("name") or "").strip()
        inst = str(c.get("institution") or "").strip()
        if not nm or not inst:
            continue
        if normalize_researcher(nm) in norm_excludes or normalize_researcher(inst) in norm_excludes:
            continue
        filtered.append(c)
    selected = filtered[:top_k]

    val_tokens = 0
    val_calls = 0
    validated_leads: list[dict[str, Any]] = []
    for c in selected:
        nm = str(c["name"]).strip()
        inst = str(c["institution"]).strip()
        lab = str(c.get("laboratory") or "").strip()
        packet = (
            f"Candidate: {nm} | Lab: {lab or '-'} | Institution: {inst}\n"
            f"Scientific Requirements: {c.get('scientific_requirements', '')}\n"
            f"Papers/Limitations: {c.get('relevant_papers_and_limitations', '')}\n"
            f"Product Config: {c.get('recommended_configuration', '')}\n"
            f"Expected Improvement: {c.get('expected_scientific_improvement', '')}\n"
            f"Future Purchasing Rationale: {c.get('future_purchasing_rationale', '')}\n"
            f"Financial Pathway: {c.get('financial_pathway', '')}\n"
            f"Commercial Timing: {c.get('commercial_timing', '')}\n"
            f"Existing Equipment Check: {c.get('existing_equipment_check', '')}\n"
            f"Sources: {', '.join(str(u) for u in (c.get('source_urls') or [])[:5])}"
        )
        ckey = _candidate_key(nm, inst)
        v_res = validate_candidate(
            candidate_key=ckey,
            name=nm,
            institution=inst,
            product_key=product_key,
            prior_summary=packet,
            out_dir=out_dir,
            allow_reinvestigate=False,
        )
        val_calls += v_res.get("api_calls") or 0
        val_tokens += v_res.get("total_tokens") or 0
        validated_leads.append(
            {
                "researcher": nm,
                "laboratory": lab,
                "institution": inst,
                "scout_dossier": c,
                "validation": v_res,
            }
        )

    report = {
        "arm": "B_adaptive_scout",
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "raw_candidates_returned": len(raw_cands),
        "selected_for_validation": len(selected),
        "tokens": {
            "scout_tokens": scout_tokens,
            "validation_tokens": val_tokens,
            "total_tokens": scout_tokens + val_tokens,
        },
        "llm_calls": {
            "scout_calls": scout_calls,
            "validation_calls": val_calls,
        },
        "validated_leads": validated_leads,
    }
    (out_dir / "arm_b_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def write_blinded_dossiers_markdown(
    *,
    arm_a_report: dict[str, Any],
    arm_b_report: dict[str, Any],
    out_path: Path,
) -> Path:
    """Write blinded prospect dossiers (no validator scores or dispositions) for independent human sales review."""
    lines = [
        "# Blinded Commercial Prospect Dossiers (For Independent Sales Evaluation)",
        "",
        "Validator scores, caps, and dispositions are intentionally omitted so an experienced scientific instrumentation salesperson can judge each opportunity purely on its evidence.",
        "",
    ]
    idx = 0
    for arm_label, leads in (
        ("Arm A (Population-First)", arm_a_report.get("validated_leads", [])),
        ("Arm B (Adaptive Scout)", arm_b_report.get("validated_leads", [])),
    ):
        for vl in leads:
            idx += 1
            v = vl.get("validation") or {}
            rpt = v.get("report") or {}
            sd = vl.get("scout_dossier") or {}
            th = vl.get("technical_hypothesis") or {}
            lps = vl.get("linked_papers") or []
            lp_text = "; ".join(
                f"{'DOI:' + lp['doi'] + ' ' if lp.get('doi') else ''}{lp.get('title', '')} [{lp.get('content_scope', '')}]"
                for lp in lps[:3]
            )
            lines.extend(
                [
                    f"## Opportunity {idx}: {vl.get('researcher')} — {vl.get('institution')}",
                    f"- **Discovery Arm:** {arm_label}",
                    f"- **Laboratory / Centre:** {vl.get('laboratory') or sd.get('laboratory') or 'Not specified'}",
                    f"- **Material / Sample:** {th.get('material_or_sample') or sd.get('scientific_requirements') or 'Not specified'}",
                    f"- **Existing Experimental Process:** {th.get('existing_experimental_process') or 'Not specified'}",
                    f"- **Relevant Limitation / Requirement ({th.get('claim_basis', 'inferred')}):** {th.get('limitation_or_requirement') or sd.get('relevant_papers_and_limitations') or 'See supporting evidence'}",
                    f"- **Relevant Papers (DOI & Scope):** {lp_text or sd.get('relevant_papers_and_limitations') or 'None linked'}",
                    f"- **Specific Product Configuration:** {th.get('recommended_configuration') or sd.get('recommended_configuration') or 'None verified — requires experimental workflow confirmation'}",
                    f"- **Expected Scientific Improvement:** {th.get('expected_improvement') or sd.get('expected_scientific_improvement') or 'Conditional on verified deposition gap'}",
                    f"- **Alternative Methods:** {th.get('alternative_methods') or 'Solution processing / ALD / CVD / existing shared facilities'}",
                    f"- **Expected Scientific Improvement:** {sd.get('expected_scientific_improvement') or 'Controlled thin-film deposition / glovebox integration'}",
                    f"- **Future Purchasing Rationale & Timing:** {sd.get('future_purchasing_rationale') or rpt.get('why_future_purchase')}",
                    f"- **Credible Financial Pathway:** {sd.get('financial_pathway') or 'See supporting evidence'}",
                    f"- **Existing Equipment & Contradictory Evidence:** {'; '.join(rpt.get('contradictory_evidence', [])) or sd.get('existing_equipment_check') or 'None verified'}",
                    f"- **Weaknesses / Open Questions:** {'; '.join(rpt.get('weaknesses', [])[:3])}",
                    f"- **Recommended Technical Sales Discussion:** {rpt.get('recommended_sales_action')}",
                    f"- **Original Source References:** {', '.join(sd.get('source_urls', [])) or 'Recorded in evidence journal'}",
                    "",
                ]
            )
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path

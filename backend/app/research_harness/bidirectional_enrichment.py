"""Bidirectional targeted enrichment (Paper-First <-> Commercial-First) with verified author resolution."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.providers import OpenAlexClient, ParallelClient
from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    deduplicate_works,
    screen_abstract,
)
from app.research_harness.population_pipeline import (
    CommercialSignal,
    RankedAccount,
    normalize_institution,
    normalize_researcher,
)

_ENRICH_SIGNAL_PROMPT = """Extract ONLY factual commercial/laboratory signals from the search hits below.
CRITICAL ATTRIBUTION RULES:
- Include `target_account_key` from the target header ONLY if the signal genuinely belongs to THAT target researcher/laboratory at THAT institution.
- If a signal belongs to a DIFFERENT researcher or unrelated facility, set `target_account_key` to `""`.
- Do NOT invent grants, labs, or equipment.
- Classify `signal_type`: `new_lab_or_faculty | grant_or_funding | facility_expansion | research_programme | procurement_or_award | other`.
- Set `is_already_purchased_or_awarded=true` ONLY if an equivalent system was already purchased/installed or a formal tender/contract was awarded for that specific lab.

Return ONLY a JSON array:
[
  {{
    "target_account_key": "...",
    "signal_type": "...",
    "institution": "...",
    "researcher": "...",
    "laboratory": "...",
    "title": "...",
    "url": "...",
    "published_at": "...",
    "summary": "...",
    "verbatim_snippet": "...",
    "is_already_purchased_or_awarded": false
  }}
]

### Targets & Search Hits
{hits_block}"""


def verify_openalex_author(
    candidates: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    *,
    target_name: str,
    target_institution: str,
    target_country: str = "IN",
    target_topics: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Disambiguate OpenAlex /authors candidates without blindly selecting the first hit."""
    t_name = normalize_researcher(target_name)
    t_parts = [p for p in t_name.split() if p]
    t_inst = normalize_institution(target_institution)
    t_inst_tokens = {w for w in t_inst.split() if len(w) > 2}
    t_topics = {w.lower() for t in target_topics for w in t.split() if len(w) > 3}

    if not t_parts or not candidates:
        return {
            "status": "unresolved",
            "author": None,
            "confidence_reasons": ["empty_target_or_no_candidates"],
            "candidates_evaluated": len(candidates),
        }

    scored: list[tuple[int, dict[str, Any], list[str]]] = []
    for cand in candidates:
        cname = normalize_researcher(str(cand.get("display_name") or ""))
        cparts = [p for p in cname.split() if p]
        if not cparts:
            continue

        # Name match check: exact match or matching last name + first initial
        name_pts = 0
        reasons: list[str] = []
        if cname == t_name:
            name_pts = 4
            reasons.append("exact_name_match")
        elif cparts[-1] == t_parts[-1] and cparts[0][0] == t_parts[0][0]:
            name_pts = 2
            reasons.append("last_name_and_initial_match")
        else:
            continue

        inst_pts = 0
        affs = cand.get("affiliations") or []
        country_match = False
        for aff in affs:
            aname = normalize_institution(str(aff.get("display_name") or ""))
            cc = str(aff.get("country_code") or "").upper()
            if target_country and cc == target_country.upper():
                country_match = True
            if not aname:
                continue
            if aname == t_inst or (t_inst and (t_inst in aname or aname in t_inst)):
                inst_pts = 5
                reasons.append(f"institution_match:{aff.get('display_name')}")
                break
            atoks = {w for w in aname.split() if len(w) > 2}
            if t_inst_tokens and len(t_inst_tokens & atoks) >= max(2, len(t_inst_tokens) - 1):
                inst_pts = max(inst_pts, 4)
                reasons.append(f"institution_token_match:{aff.get('display_name')}")

        if inst_pts == 0:
            # Do not resolve a researcher at a different institution!
            continue

        topic_pts = 0
        ctopics = " ".join(str(t).lower() for t in (cand.get("topics") or []))
        if t_topics and any(tk in ctopics for tk in t_topics):
            topic_pts = 2
            reasons.append("topic_overlap")
        if cand.get("orcid"):
            reasons.append("has_orcid")
        if country_match:
            reasons.append(f"country:{target_country}")

        scored.append((name_pts + inst_pts + topic_pts, cand, reasons))

    if not scored:
        return {
            "status": "unresolved",
            "author": None,
            "confidence_reasons": ["no_candidate_matched_name_and_institution"],
            "candidates_evaluated": len(candidates),
        }

    scored.sort(key=lambda x: (x[0], x[1].get("works_count", 0)), reverse=True)
    top_score, top_cand, top_reasons = scored[0]
    if len(scored) > 1 and scored[1][0] == top_score and normalize_researcher(str(scored[1][1].get("display_name") or "")) == normalize_researcher(str(top_cand.get("display_name") or "")):
        return {
            "status": "ambiguous",
            "author": None,
            "confidence_reasons": ["multiple_tied_candidates_at_same_institution"],
            "candidates_evaluated": len(candidates),
        }

    return {
        "status": "resolved",
        "author": top_cand,
        "confidence_reasons": top_reasons,
        "candidates_evaluated": len(candidates),
    }


def _signal_belongs_to_target(sig: CommercialSignal, acct: RankedAccount) -> bool:
    """Verify post-extraction that a CommercialSignal actually belongs to the target account."""
    s_inst = normalize_institution(sig.institution)
    t_inst = normalize_institution(acct.institution)
    if not s_inst or not t_inst:
        return False
    if s_inst != t_inst and t_inst not in s_inst and s_inst not in t_inst:
        return False
    if acct.lead_researcher:
        s_res = normalize_researcher(sig.researcher)
        t_res = normalize_researcher(acct.lead_researcher)
        if s_res and t_res:
            sp = s_res.split()
            tp = t_res.split()
            if s_res != t_res and not (sp[-1] == tp[-1] and sp[0][0] == tp[0][0]):
                return False
        elif not s_res:
            # Unnamed institutional signal is context, not researcher-attributed
            return False
    return True


def select_convergence_targets(
    ranked: list[RankedAccount],
    *,
    n_paper_first: int = 5,
    n_commercial_first: int = 5,
) -> tuple[list[RankedAccount], list[RankedAccount]]:
    """Select top-N paper-only accounts and top-N commercial-only accounts by evidence quality."""
    paper_only = [
        a for a in ranked
        if a.paper_count > 0
        and not a.commercial_signals
        and a.lead_researcher
        and a.institution != "Unknown Institution"
    ]
    paper_only.sort(
        key=lambda a: (
            a.own_system_pain_points,
            a.product_match_count + a.future_opportunity_papers,
            a.rank_score,
            a.full_text_papers,
        ),
        reverse=True,
    )

    commercial_only = [
        a for a in ranked
        if a.paper_count == 0
        and a.commercial_signals
        and a.institution != "Unknown Institution"
        and "negative_own_opportunity_signal" not in a.rank_reasons
    ]
    commercial_only.sort(
        key=lambda a: (
            a.rank_score,
            1 if a.lead_researcher else 0,
            len(a.commercial_signals),
        ),
        reverse=True,
    )
    return paper_only[:n_paper_first], commercial_only[:n_commercial_first]


def enrich_paper_first_accounts(
    *,
    accounts: list[RankedAccount],
    out_dir: Path,
) -> dict[str, Any]:
    """Run batched Parallel searches for paper-only accounts and enforce target-account attribution."""
    from app.research_harness.hermes_runner import _init_hermes, _load_env

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
    luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    parallel = ParallelClient(
        api_key=scientra_env["PARALLEL_API_KEY"],
        budget=SharedCallBudget(max(15, len(accounts) * 2 + 5)),
        max_retries=1,
        timeout=20,
    )

    raw_hits: list[dict[str, Any]] = []
    parallel_calls = 0
    parallel_failures = 0
    acct_by_key = {a.account_key: a for a in accounts}
    for acct in accounts:
        parallel_calls += 1
        res_words = [w for w in acct.lead_researcher.split() if len(w) > 1][:3]
        inst_words = [w for w in acct.institution.split() if len(w) > 2][:3]
        q_short = " ".join((res_words + inst_words)[:5])
        if len(q_short.split()) < 3:
            q_short = f"{q_short} research lab grant"
        objective = (
            f"Find current funded grants, new laboratory setup, equipment facilities, or recruitment for "
            f"{acct.lead_researcher} at {acct.institution}."
        )
        try:
            resp = parallel.search({"objective": objective, "search_queries": (q_short,), "mode": "fast"})
            for h in resp.hits[:4]:
                raw_hits.append(
                    {
                        "target_account_key": acct.account_key,
                        "target_researcher": acct.lead_researcher,
                        "target_institution": acct.institution,
                        "title": h.title,
                        "url": h.url,
                        "published_at": h.published_at,
                        "excerpts": list(h.excerpts[:2]),
                    }
                )
        except Exception:
            parallel_failures += 1

    AIAgent, _ = _init_hermes()
    endpoint = luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/")
    api_key = luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
    model = luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"]

    attributed_signals: list[dict[str, Any]] = []
    unrelated_pool_signals: list[CommercialSignal] = []
    llm_calls = 0
    total_tokens = 0
    for i in range(0, len(raw_hits), 12):
        chunk = raw_hits[i : i + 12]
        hits_block = "\n\n".join(
            f"- target_account_key: {h['target_account_key']}\n"
            f"  target: {h['target_researcher']} @ {h['target_institution']}\n"
            f"  title: {h['title']}\n  url: {h['url']}\n  published_at: {h['published_at']}\n"
            f"  excerpts: {' | '.join(h['excerpts'])}"
            for h in chunk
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
        res = agent.run_conversation(_ENRICH_SIGNAL_PROMPT.format(hits_block=hits_block))
        llm_calls += res.get("api_calls") or 0
        total_tokens += res.get("total_tokens") or 0
        m = re.search(r"\[.*\]", str(res.get("final_response") or ""), re.DOTALL)
        if m:
            try:
                for item in json.loads(m.group(0)):
                    if not isinstance(item, dict) or not item.get("institution") or not item.get("url"):
                        continue
                    t_key = str(item.pop("target_account_key", "") or "").strip()
                    try:
                        sig = CommercialSignal.model_validate(item)
                    except Exception:
                        continue
                    target_acct = acct_by_key.get(t_key)
                    if target_acct and _signal_belongs_to_target(sig, target_acct):
                        attributed_signals.append({"target_account_key": t_key, "signal": sig.model_dump(mode="json")})
                    else:
                        unrelated_pool_signals.append(sig)
            except json.JSONDecodeError:
                pass

    return {
        "elapsed_seconds": round(time.time() - t0, 2),
        "parallel_calls": parallel_calls,
        "parallel_failures": parallel_failures,
        "llm_calls": llm_calls,
        "total_tokens": total_tokens,
        "signals": [x["signal"] for x in attributed_signals],
        "attributed_signals": attributed_signals,
        "unrelated_pool_signals": [s.model_dump(mode="json") for s in unrelated_pool_signals],
    }


def enrich_commercial_first_accounts(
    *,
    accounts: list[RankedAccount],
    product_key: str,
    out_dir: Path,
    country_code: str = "IN",
    from_date: str = "2022-01-01",
    alex_client: OpenAlexClient | None = None,
) -> dict[str, Any]:
    """Resolve researchers via OpenAlex /authors, verify identity, and retrieve works by authorships.author.id."""
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    if alex_client is None:
        from app.research_harness.hermes_runner import _load_env

        scientra_env = _load_env("/Users/devayushrout/Desktop/scientra/.env")
        alex_client = OpenAlexClient(
            budget=SharedSearchBudget(max(30, len(accounts) * 3), openalex_limit=max(25, len(accounts) * 3), provider_limit=0),
            api_key=scientra_env.get("OPENALEX_API_KEY"),
            max_retries=1,
            timeout=15,
        )

    resolutions: list[dict[str, Any]] = []
    raw_hits_by_account: dict[str, list[dict[str, Any]]] = {}
    openalex_calls = 0

    for acct in accounts:
        if not acct.lead_researcher:
            resolutions.append(
                {
                    "target_account_key": acct.account_key,
                    "target_name": "",
                    "target_institution": acct.institution,
                    "status": "facility_needs_pi_identification",
                    "author_id": None,
                    "reasons": ["no_named_researcher_for_facility"],
                }
            )
            continue

        openalex_calls += 1
        try:
            cands = alex_client.search_authors(acct.lead_researcher, per_page=10)
        except Exception as exc:
            resolutions.append(
                {
                    "target_account_key": acct.account_key,
                    "target_name": acct.lead_researcher,
                    "target_institution": acct.institution,
                    "status": "unresolved",
                    "author_id": None,
                    "reasons": [f"author_search_error:{type(exc).__name__}"],
                }
            )
            continue

        ver = verify_openalex_author(
            cands,
            target_name=acct.lead_researcher,
            target_institution=acct.institution,
            target_country=country_code,
            target_topics=("thin film", "perovskite", "solar", "photonic", "semiconductor", "deposition", "battery"),
        )
        if ver["status"] != "resolved" or not ver["author"]:
            resolutions.append(
                {
                    "target_account_key": acct.account_key,
                    "target_name": acct.lead_researcher,
                    "target_institution": acct.institution,
                    "status": ver["status"],
                    "author_id": None,
                    "reasons": ver["confidence_reasons"],
                }
            )
            continue

        author = ver["author"]
        aid = str(author.get("author_id") or "")
        resolutions.append(
            {
                "target_account_key": acct.account_key,
                "target_name": acct.lead_researcher,
                "target_institution": acct.institution,
                "status": "resolved",
                "author_id": aid,
                "orcid": author.get("orcid"),
                "resolved_name": author.get("display_name"),
                "reasons": ver["confidence_reasons"],
            }
        )

        openalex_calls += 1
        try:
            w_resp = alex_client.search_works(
                {
                    "author_id": aid,
                    "from_publication_date": from_date,
                    "per_page": 10,
                }
            )
            hits = [h.model_dump(mode="json") for h in w_resp.hits]
            raw_hits_by_account[acct.account_key] = hits
        except Exception:
            raw_hits_by_account[acct.account_key] = []

    all_hits = [h for hs in raw_hits_by_account.values() for h in hs]
    deduped = deduplicate_works(all_hits)
    screened_in = [h for h in deduped if screen_abstract(h)[0]]

    summary = {
        "product": product_key,
        "elapsed_seconds": round(time.time() - t0, 2),
        "openalex_calls": openalex_calls,
        "target_accounts": len(accounts),
        "resolved_count": sum(1 for r in resolutions if r["status"] == "resolved"),
        "unresolved_count": sum(1 for r in resolutions if r["status"] != "resolved"),
        "resolutions": resolutions,
        "raw_hits_count": len(all_hits),
        "deduplicated_hits_count": len(deduped),
        "screened_in_count": len(screened_in),
        "hits_by_account": raw_hits_by_account,
    }
    (out_dir / "commercial_first_resolution.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def compute_convergence_metrics(
    *,
    commercial_first_resolutions: list[dict[str, Any]],
    publications_retrieved_for_target: int,
    scientifically_relevant_publications: int,
    paper_first_attributed_signals: int,
    ranked_accounts: list[RankedAccount],
    validated_leads: list[dict[str, Any]],
) -> dict[str, int]:
    """Report all 8 convergence & qualification metrics separately."""
    valid_hyp = sum(
        1
        for a in ranked_accounts
        if a.technical_qualification in ("supported_match", "plausible_hypothesis")
    )
    both_ev = sum(1 for a in ranked_accounts if a.paper_count > 0 and a.commercial_signals)
    same_req = sum(
        1
        for a in ranked_accounts
        if a.paper_count > 0
        and a.commercial_signals
        and a.technical_qualification in ("supported_match", "plausible_hypothesis")
    )
    validated_prospects = sum(
        1
        for vl in validated_leads
        if int(((vl.get("validation") or {}).get("report") or {}).get("buying_potential_score") or 0) >= 50
    )
    return {
        "target_researchers_resolved": sum(1 for r in commercial_first_resolutions if r.get("status") == "resolved"),
        "publications_retrieved_for_target": publications_retrieved_for_target,
        "scientifically_relevant_publications": scientifically_relevant_publications,
        "valid_product_specific_hypotheses": valid_hyp,
        "correctly_attributed_commercial_signals": paper_first_attributed_signals,
        "accounts_with_both_scientific_and_commercial": both_ev,
        "convergent_same_equipment_requirement": same_req,
        "independently_validated_prospects": validated_prospects,
    }

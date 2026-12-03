"""Comprehensive Scientra V1 Evaluation Suite (Canonical Pipeline)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_BACKEND_ROOT = Path(__file__).resolve().parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))
_HERMES_ROOT = "/Users/devayushrout/.hermes/hermes-agent"
if _HERMES_ROOT not in sys.path:
    sys.path.insert(0, _HERMES_ROOT)

from app.research_harness.adaptive_scout_comparison import DEFAULT_EXCLUDED_CANDIDATES
from app.research_harness.canonical_pipeline import run_scientra_v1_pipeline
from app.research_harness.hermes_gateway import ObservationStore, ScientraRetrievalGateway
from app.research_harness.hermes_runner import _build_runtime
from app.research_harness.opportunity_models import OpportunitySeed
from app.research_harness.product_profile import build_product_profile_from_brochure

BROCHURES: dict[str, Path] = {
    "prevac_mbe": Path("/Users/devayushrout/Desktop/scientra/inputs/PREVAC-MBE-Systems-v2.0.pdf"),
    "prevac_sputtering": Path("/Users/devayushrout/Desktop/scientra/inputs/PREVAC-Sputtering-Systems-v1.0.pdf"),
    "korvus": Path("/Users/devayushrout/Desktop/scientra/inputs/Korvus Brochure 2026.pdf"),
}


def run_profiles(out_root: Path) -> dict[str, Any]:
    out_dir = out_root / "profiles"
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    for pk, bp in BROCHURES.items():
        prof = build_product_profile_from_brochure(bp, product_key=pk, cache_dir=out_dir, use_llm=True)
        res[pk] = {
            "manufacturer": prof.manufacturer,
            "product_family": prof.product_family,
            "models": prof.models,
            "extraction_source": prof.extraction_source,
            "standard_count": len(prof.standard_capabilities),
            "optional_count": len(prof.optional_configurations),
            "custom_count": len(prof.custom_engineering_possibilities),
            "unsupported_count": len(prof.unsupported_or_uncertain_capabilities),
            "techniques": prof.supported_techniques[:8],
        }
    (out_dir / "profiles_summary.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res


def run_blind_historical(out_root: Path) -> dict[str, Any]:
    """Scenarios 1 & 2: Blind historical discovery for MBE-01 (Praveen Kumar) and MBE-02 (Santanu Manna)."""
    results: dict[str, Any] = {}
    configs = [
        ("scenario_1a_praveen_2026_04_30", "prevac_mbe", "2026-04-30", ("emerging_demand_first", "researcher_first", "funding_first")),
        ("scenario_1b_praveen_2026_04_01", "prevac_mbe", "2026-04-01", ("emerging_demand_first", "researcher_first")),
        ("scenario_2_manna_2026_06_01", "prevac_mbe", "2026-06-01", ("emerging_demand_first", "funding_first", "researcher_first")),
    ]
    for name, pk, cutoff, strats in configs:
        rep = run_scientra_v1_pipeline(
            brochure_path=BROCHURES[pk],
            product_key=pk,
            out_dir=out_root / "blind_historical" / name,
            before_date=cutoff,
            strategies=strats,
            max_candidates=14,
            max_workers=3,
            worker_timeout=130.0,
        )
        dossiers = rep.get("dossiers", [])
        names_found = [f"{d['researcher_name']} ({d['institution']})" for d in dossiers]
        results[name] = {
            "before_date": cutoff,
            "raw_seeds": rep["raw_seeds"],
            "dossiers_total": rep["dossiers_total"],
            "post_cutoff_sources_excluded": rep["post_cutoff_sources_excluded"],
            "praveen_recalled": any("praveen" in n.lower() or "plaksha" in n.lower() for n in names_found),
            "manna_recalled": any("manna" in n.lower() for n in names_found),
            "top_candidates": names_found[:10],
            "tokens": rep["resource_ledger"]["totals"]["total_tokens"],
            "elapsed_s": rep["elapsed_seconds"],
        }
    (out_root / "blind_historical" / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def run_strategy_comparison(out_root: Path) -> dict[str, Any]:
    """Scenario 18: Researcher-first vs Emerging-demand-first vs Hybrid."""
    results: dict[str, Any] = {}
    for arm, strats in [
        ("researcher_first", ("researcher_first",)),
        ("emerging_demand_first", ("emerging_demand_first",)),
        ("hybrid", ("emerging_demand_first", "researcher_first", "funding_first", "infrastructure_first")),
    ]:
        rep = run_scientra_v1_pipeline(
            brochure_path=BROCHURES["prevac_sputtering"],
            product_key="prevac_sputtering",
            out_dir=out_root / "strategy_comparison" / arm,
            before_date="2025-10-15",
            strategies=strats,
            max_candidates=10,
            max_workers=3,
            worker_timeout=120.0,
        )
        results[arm] = {
            "raw_seeds": rep["raw_seeds"],
            "dossiers_total": rep["dossiers_total"],
            "qualified_80_plus": len(rep["qualified_buying_80_plus"]),
            "high_outreach_70_plus": len(rep["high_outreach_priority"]),
            "institutional_coverage": rep["institutional_coverage"],
            "decision_journal_entries": rep["decision_journal_entries"],
            "tokens": rep["resource_ledger"]["totals"]["total_tokens"],
            "elapsed_s": rep["elapsed_seconds"],
        }
    (out_root / "strategy_comparison" / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def run_controls(out_root: Path) -> dict[str, Any]:
    """Scenarios 6, 7, 8, 10, 15, 16: Controlled technical, commercial, cutoff, and failure-recovery tests."""
    ctrl_dir = out_root / "controls"
    ctrl_dir.mkdir(parents=True, exist_ok=True)

    # Controlled seeds across MBE & Korvus
    mbe_seeds = [
        OpportunitySeed(
            opportunity_id="ctrl_iisc_inox_mbe",
            account_key="inox_iisc",
            discovery_strategy="infrastructure_first",
            researcher_name="INOX Quantum Materials Laboratory",
            laboratory="INOX Quantum Materials Laboratory",
            institution="IISc Bangalore",
            project_or_programme="Indigenous MBE development",
            initial_signal="Lab announcement mentioning MBE capability development.",
        ),
        OpportunitySeed(
            opportunity_id="ctrl_saurabh_lodha_ald",
            account_key="saurabh_lodha_iitb",
            discovery_strategy="researcher_first",
            researcher_name="Saurabh Lodha",
            institution="IIT Bombay",
            project_or_programme="ALD / CMOS semiconductor devices",
            initial_signal="Experimental semiconductor device fabrication.",
        ),
    ]
    mbe_rep = run_scientra_v1_pipeline(
        brochure_path=BROCHURES["prevac_mbe"],
        product_key="prevac_mbe",
        out_dir=ctrl_dir / "mbe_controls",
        seeds_override=mbe_seeds,
        max_candidates=4,
        max_workers=2,
        worker_timeout=130.0,
        skip_screen=True,
    )

    korvus_seeds = [
        OpportunitySeed(
            opportunity_id="ctrl_dhriti_relocation",
            account_key="dhriti_sundar_ghosh_iit_dharwad",
            discovery_strategy="infrastructure_first",
            researcher_name="Dhriti Sundar Ghosh",
            institution="IIT Dharwad",
            project_or_programme="Photovoltaic thin-film lab setup after relocation from IIT Bhilai",
            initial_signal="Relocated from IIT Bhilai to IIT Dharwad; continuing experimental PV research.",
        ),
        OpportunitySeed(
            opportunity_id="ctrl_dinesh_kabra_perovskite",
            account_key="dinesh_kabra_iit_bombay",
            discovery_strategy="researcher_first",
            researcher_name="Dinesh Kabra",
            institution="IIT Bombay",
            project_or_programme="Perovskite / OLED device physics",
            initial_signal="Solution-processed perovskite absorber with evaporated transport/metal contacts.",
        ),
    ]
    korvus_rep = run_scientra_v1_pipeline(
        brochure_path=BROCHURES["korvus"],
        product_key="korvus",
        out_dir=ctrl_dir / "korvus_controls",
        before_date="2025-08-01",
        seeds_override=korvus_seeds,
        max_candidates=4,
        max_workers=2,
        worker_timeout=130.0,
        skip_screen=True,
    )

    # Scenario 16: Simulated provider failure & recovery check
    fail_dir = ctrl_dir / "provider_failure_test"
    _, _, _, obs, _, prov, web, gw = _build_runtime(fail_dir, before_date="2025-01-01")
    try:
        # Force a post-cutoff observation rejection
        rej = gw.record_observation(
            candidate_name="Test Researcher",
            institution="IIT Test",
            dimension="funding",
            status="supported",
            summary="Future grant",
            source_id="nonexistent",
            quote="future",
            source_date="2026-05-01",
        )
        # Force an invalid fetch URL / failure
        bad_fetch = gw.fetch_source("http://127.0.0.1:9/internal")
        # Force a post-cutoff date check
        allows_future = gw._allows_date("Awarded on 2026-05-18")
    finally:
        prov.close()

    summary = {
        "mbe_controls": [
            {
                "id": d["opportunity_id"],
                "acquisition_strategy": d["acquisition_strategy"],
                "procurement_stage": d["procurement_stage"],
                "outreach_priority": d["outreach_priority_score"],
                "buying_confidence": d["buying_confidence_score"],
                "disposition": d["commercial_disposition"],
                "decisions": len(d["decision_journal"]),
            }
            for d in mbe_rep.get("dossiers", [])
        ],
        "korvus_controls": [
            {
                "id": d["opportunity_id"],
                "relocation_detected": d["relocation_detected"],
                "procurement_stage": d["procurement_stage"],
                "outreach_priority": d["outreach_priority_score"],
                "buying_confidence": d["buying_confidence_score"],
                "disposition": d["commercial_disposition"],
                "decisions": len(d["decision_journal"]),
            }
            for d in korvus_rep.get("dossiers", [])
        ],
        "failure_and_cutoff_checks": {
            "unknown_source_status": rej.get("status"),
            "ssrf_blocked_status": bad_fetch.get("status"),
            "allows_future_date": allows_future,
        },
    }
    (ctrl_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def run_live_three_product(out_root: Path, *, max_candidates: int = 15) -> dict[str, Any]:
    """Scenario 19 & 20: Live prospective 3-product discovery with frozen dossiers."""
    live_dir = out_root / "live_prospective"
    results: dict[str, Any] = {}
    for pk, bp in BROCHURES.items():
        rep = run_scientra_v1_pipeline(
            brochure_path=bp,
            product_key=pk,
            out_dir=live_dir / pk,
            geography="India",
            before_date=None,
            exclude_candidates=DEFAULT_EXCLUDED_CANDIDATES,
            max_candidates=max_candidates,
            max_workers=3,
            worker_timeout=150.0,
        )
        results[pk] = {
            "elapsed_seconds": rep["elapsed_seconds"],
            "raw_seeds": rep["raw_seeds"],
            "screened_in": rep["screened_in"],
            "dossiers_total": rep["dossiers_total"],
            "high_outreach_priority": len(rep["high_outreach_priority"]),
            "qualified_buying_80_plus": len(rep["qualified_buying_80_plus"]),
            "emerging_unconfirmed": len(rep["emerging_unconfirmed"]),
            "scientific_prospects": len(rep["scientific_prospects"]),
            "watchlist_or_unresolved": len(rep["watchlist_or_unresolved"]),
            "rejected_or_late_stage": len(rep["rejected_or_late_stage"]),
            "institutional_coverage": rep["institutional_coverage"],
            "decision_journal_entries": rep["decision_journal_entries"],
            "tokens": rep["resource_ledger"]["totals"]["total_tokens"],
        }
    (live_dir / "three_product_summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--suite",
        choices=["profiles", "blind_historical", "strategy_comparison", "controls", "live_three_product"],
        required=True,
    )
    parser.add_argument("--out-root", default="/Users/devayushrout/Desktop/scientra-exp-hermes/evaluations/v1_runs")
    parser.add_argument("--max-candidates", type=int, default=15)
    args = parser.parse_args()
    out_root = Path(args.out_root)
    if args.suite == "profiles":
        out = run_profiles(out_root)
    elif args.suite == "blind_historical":
        out = run_blind_historical(out_root)
    elif args.suite == "strategy_comparison":
        out = run_strategy_comparison(out_root)
    elif args.suite == "controls":
        out = run_controls(out_root)
    else:
        out = run_live_three_product(out_root, max_candidates=args.max_candidates)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

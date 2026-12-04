"""No-search direct-vs-Hermes and local PREVAC profile diagnostic harness."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.research_harness.hermes_runner import _load_env
from app.scientra_v2.budget import V2ExecutionBudget
from app.scientra_v2.direct_transport import DirectChatCompletionsTransport
from app.scientra_v2.hermes_adapter import (
    HermesCoordinatorModel,
    _HermesTurnTransport,
)
from app.scientra_v2.models import ResearchStateV2
from app.scientra_v2.tools import load_product_profile

BASE = Path(__file__).resolve().parent
V2_FAILURE = (
    REPO
    / "evaluations/scientra_v2/first_autonomous_sputtering_2026-12-04/run/v2_state.json"
)
V1_DOSSIERS = (
    REPO
    / "evaluations/v1_runs/bounded_live_validation_2026-12-04/prevac_sputtering/dossiers.json"
)
BROCHURE = REPO / "inputs/PREVAC-Sputtering-Systems-v1.0.pdf"
PROMPT = 'Return exactly this JSON object and no prose: {"diagnostic":"ok","schema_version":1}'


def _write(path: Path, value: Any) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def _legacy_probe(out: Path, prompt: str) -> int:
    limits = {"max_calls": 20, "max_tokens": 300_000, "max_tool_calls": 1}
    budget = V2ExecutionBudget(out / "resource_ledger.json", **limits)
    transport = _HermesTurnTransport(
        budget=budget,
        max_output_tokens=300,
        per_request_timeout_s=40,
    )
    started = time.monotonic()
    try:
        response = transport.invoke(
            prompt, role="legacy_hermes_comparison", deadline=time.monotonic() + 40
        )
        result = {
            "status": "completed",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "response": response,
        }
        _write(out / "legacy_hermes_result.json", result)
        return 0
    except Exception as exc:  # noqa: BLE001 - persist all transport/provider failures
        result = {
            "status": "failed_or_interrupted",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
        }
        _write(out / "legacy_hermes_result.json", result)
        return 1


def _record_result(out: Path, result: dict[str, Any]) -> None:
    current_path = out / "diagnostics.json"
    current = json.loads(current_path.read_text()) if current_path.exists() else {}
    current.update(result)
    _write(current_path, current)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--legacy-probe", action="store_true")
    parser.add_argument("--profile-only", action="store_true")
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.legacy_probe:
        return _legacy_probe(out, PROMPT)

    began = time.monotonic()
    deadline = began + 880  # 20 seconds remain for the external supervisor to reap us.
    limits = {"max_calls": 20, "max_tokens": 300_000, "max_tool_calls": 1}
    budget = V2ExecutionBudget(out / "resource_ledger.json", **limits)
    if args.profile_only:
        direct = DirectChatCompletionsTransport(
            budget=budget,
            max_output_tokens=1600,
            role_output_token_caps={"brochure_profile": 6000},
            per_request_timeout_s=40,
        )
        started = time.monotonic()
        profile = load_product_profile(
            BROCHURE,
            product_key="prevac_sputtering",
            cache_dir=out / "profile_retry_cache",
            use_llm=True,
            transport=direct,
            deadline=started + 850,
        )
        _write(
            out / "prevac_product_profile_retry.json", profile.model_dump(mode="json")
        )
        _record_result(
            out,
            {
                "brochure_profile_retry": {
                    "status": "completed"
                    if profile.is_usable_for_research()
                    else "incomplete",
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "is_usable_for_research": profile.is_usable_for_research(),
                    "source_evidence_count": len(profile.source_evidence),
                    "extraction_source": profile.extraction_source,
                    "extraction_usage_status": profile.extraction_usage_status,
                    "extraction_usage": profile.extraction_usage,
                }
            },
        )
        _write(out / "resource_ledger_snapshot.json", budget.snapshot())
        return 0 if profile.is_usable_for_research() else 1
    direct = DirectChatCompletionsTransport(
        budget=budget, max_output_tokens=1600, per_request_timeout_s=40
    )
    env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
    model_metadata = {
        "configured_model_deployment": env.get("VALIDATION_JUDGE_FOUNDRY_MODEL", ""),
        "endpoint_configured": bool(env.get("VALIDATION_JUDGE_FOUNDRY_ENDPOINT")),
        "credential_configured": bool(env.get("VALIDATION_JUDGE_FOUNDRY_API_KEY")),
        "model_service_cost_or_credit": "not exposed by configured endpoint credentials",
    }
    _write(
        out / "preflight.json",
        {
            "started_at": datetime.now(UTC).isoformat(),
            "limits": {**limits, "absolute_wall_seconds": 900},
            "model": model_metadata,
            "brochure_exists": BROCHURE.is_file(),
            "v1_retained_evidence_exists": V1_DOSSIERS.is_file(),
            "live_retrieval_enabled": False,
            "tinyfish_enabled": False,
        },
    )

    try:
        t0 = time.monotonic()
        short_response = direct.invoke(
            PROMPT, role="direct_transport_short", deadline=deadline
        )
        try:
            short_json = json.loads(short_response)
            short_valid = (
                isinstance(short_json, dict) and short_json.get("schema_version") == 1
            )
        except json.JSONDecodeError:
            short_valid = False
        _record_result(
            out,
            {
                "direct_short": {
                    "status": "completed",
                    "elapsed_seconds": round(time.monotonic() - t0, 3),
                    "response": short_response,
                    "valid_structured_response": short_valid,
                    "usage": direct.last_usage,
                }
            },
        )

        profile = load_product_profile(
            BROCHURE,
            product_key="prevac_sputtering",
            cache_dir=out / "profile_cache",
            use_llm=True,
            transport=direct,
            deadline=deadline,
        )
        _write(out / "prevac_product_profile.json", profile.model_dump(mode="json"))
        _record_result(
            out,
            {
                "brochure_profile": {
                    "status": "completed"
                    if profile.is_usable_for_research()
                    else "incomplete",
                    "elapsed_seconds": round(time.monotonic() - began, 3),
                    "is_usable_for_research": profile.is_usable_for_research(),
                    "source_evidence_count": len(profile.source_evidence),
                    "extraction_source": profile.extraction_source,
                    "extraction_usage_status": profile.extraction_usage_status,
                    "extraction_usage": profile.extraction_usage,
                }
            },
        )

        retained = ResearchStateV2.model_validate_json(V2_FAILURE.read_text())
        retained = retained.model_copy(deep=True)
        retained.manufacturer = profile.manufacturer
        retained.product_family = profile.product_family
        retained.product_profile_summary = profile.to_prompt_summary(max_chars=4000)
        retained.manufacturer_profile = profile.model_dump(mode="json")
        retained.status = "interrupted"
        retained.execution_status = "interrupted"
        retained.stopping_reason = (
            "retained failed campaign state used for offline model diagnostic"
        )
        t0 = time.monotonic()
        decision = HermesCoordinatorModel(direct).decide(
            retained, budget_snapshot=budget.snapshot(), deadline=deadline
        )
        _record_result(
            out,
            {
                "coordinator_packet": {
                    "status": "completed",
                    "elapsed_seconds": round(time.monotonic() - t0, 3),
                    "action": decision.action.model_dump(mode="json"),
                    "comparative_rationale": decision.comparative_rationale,
                    "dossier_count": len(decision.dossiers),
                }
            },
        )

        dossiers = json.loads(V1_DOSSIERS.read_text())
        pamu = dossiers[0]
        packet = {
            key: pamu.get(key)
            for key in (
                "researcher_name",
                "institution",
                "research_programme",
                "materials_and_objectives",
                "existing_experimental_processes",
                "scientific_requirements_or_limitations",
                "existing_equipment_and_facility_access",
                "funding_and_financial_pathway",
                "commercial_timing",
                "commercial_disposition",
                "supporting_evidence",
                "contradictory_evidence",
                "material_uncertainties",
            )
        }
        packet_prompt = (
            "Assess only the supplied retained scientific-commercial evidence. Return JSON with "
            "historical_or_current_status, verified_product_relevance, documented_need, "
            "commercial_disposition, next_research_question, and unsupported_claims. Do not "
            "search or invent information. Evidence packet:\n"
            + json.dumps(packet, ensure_ascii=False)
        )
        t0 = time.monotonic()
        packet_response = direct.invoke(
            packet_prompt, role="direct_retained_evidence", deadline=deadline
        )
        try:
            packet_valid = isinstance(json.loads(packet_response), dict)
        except json.JSONDecodeError:
            packet_valid = False
        _record_result(
            out,
            {
                "retained_evidence_packet": {
                    "status": "completed",
                    "elapsed_seconds": round(time.monotonic() - t0, 3),
                    "response": packet_response,
                    "valid_structured_response": packet_valid,
                    "usage": direct.last_usage,
                    "source_artifact": str(V1_DOSSIERS.relative_to(REPO)),
                    "source_dossier_opportunity_id": pamu.get("opportunity_id"),
                }
            },
        )

        before_legacy = budget.snapshot()
        try:
            legacy = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--legacy-probe",
                    "--out-dir",
                    str(out),
                ],
                cwd=BACKEND,
                capture_output=True,
                text=True,
                timeout=55,
                check=False,
            )
            legacy_result_path = out / "legacy_hermes_result.json"
            if legacy_result_path.exists():
                _record_result(
                    out, {"legacy_hermes": json.loads(legacy_result_path.read_text())}
                )
            elif legacy.returncode != 0:
                _record_result(
                    out,
                    {
                        "legacy_hermes": {
                            "status": "child_failed",
                            "exit_code": legacy.returncode,
                        }
                    },
                )
            if legacy.stdout:
                (out / "legacy_stdout.log").write_text(legacy.stdout[-12000:])
            if legacy.stderr:
                (out / "legacy_stderr.log").write_text(legacy.stderr[-12000:])
        except subprocess.TimeoutExpired:
            after_legacy = budget.snapshot()
            reserved_ids = [
                row["reservation_id"]
                for row in after_legacy["requests"]
                if row["status"] == "reserved"
                and row["reservation_id"] > before_legacy["calls_reserved"]
            ]
            budget.mark_unknown(reserved_ids)
            _record_result(
                out,
                {
                    "legacy_hermes": {
                        "status": "locally_terminated_after_55s",
                        "outstanding_provider_cancellation": "unknown",
                        "usage_unknown_reservation_ids": reserved_ids,
                    }
                },
            )

        _record_result(
            out,
            {
                "campaign": {
                    "status": "completed_diagnostics",
                    "elapsed_seconds": round(time.monotonic() - began, 3),
                    "live_retrieval_calls": 0,
                    "live_commercial_research": False,
                }
            },
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - preserve any diagnostic failure details
        _record_result(
            out,
            {
                "diagnostic_failure": {
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:500],
                    "elapsed_seconds": round(time.monotonic() - began, 3),
                }
            },
        )
        return 1
    finally:
        _write(out / "resource_ledger_snapshot.json", budget.snapshot())


if __name__ == "__main__":
    raise SystemExit(main())

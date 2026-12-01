"""Offline evaluation of saved AJA extraction inputs; makes no provider calls."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from app.fixture_paths import historical_fixture_root
from app.foundation_activation.documents import extract_document
from app.foundation_activation.parameter_candidates import generate_parameter_candidates
from app.foundation_activation.product import plan_product_extraction
from app.product_intelligence.models import ParameterObservation, SourceEvidence

RETAINED_RUN_ID = "activation-20261128T131529Z-7c2f0cef"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _saved_parameter_observations(
    run_dir: Path,
) -> tuple[tuple[ParameterObservation, ...], tuple[ParameterObservation, ...]]:
    saved = _read_json(run_dir / "parameter_alignments.json")
    records = {row["alignment_key"]: row for row in saved["alignments"]}
    diameter = records["iitbnf-substrate-diameter-vs-aja-accommodation"]
    temperature = records["hbn-nickel-substrate-temperature-vs-aja-heater-range"]
    research = [
        ParameterObservation.model_validate(diameter["research_observation"]),
        ParameterObservation.model_validate(temperature["research_observation"]),
    ]
    hbn_cvd_data = dict(temperature["research_observation"])
    hbn_cvd_data.update(
        {
            "original_value": 950.0,
            "original_unit": "°C",
            "original_term": "hBN CVD growth temperature",
            "technique_context": "CVD growth on separate Aixtron equipment",
            "conditions": "hBN CVD growth, not Ni sputter preparation",
        }
    )
    hbn_cvd = ParameterObservation.model_validate(hbn_cvd_data)
    research.append(hbn_cvd)
    products = [
        ParameterObservation.model_validate(diameter["product_observation"]),
        ParameterObservation.model_validate(temperature["product_observation"]).model_copy(
            update={"technique_context": "sputtering substrate heater capability"}
        ),
    ]
    return tuple(research), tuple(products)


def _negative_control_observation(
    *, parameter_id: str, subject: str, excerpt: str, source_url: str
) -> ParameterObservation:
    return ParameterObservation(
        parameter_id=parameter_id,
        quantity_kind="length",
        subject=subject,
        original_term=parameter_id.replace("_", " "),
        original_value=4.0,
        original_unit="in",
        technique_context="sputtering",
        evidence=SourceEvidence(
            source_url=source_url,
            source_type="saved_negative_control",
            retrieval_route="saved_replay",
            retrieval_date=date(2026, 11, 28),
            retrieval_date_precision="day",
            locator="saved abstention case",
            excerpt=excerpt,
            allowed_use="research_replay_only",
        ),
    )


def evaluate() -> dict[str, Any]:
    root = historical_fixture_root()
    fixture_root = root / "experiments/foundation_activation"
    run_dir = fixture_root / "runs" / RETAINED_RUN_ID
    source_dir = fixture_root / "sources" / RETAINED_RUN_ID
    expected = _read_json(run_dir / "expected_product_claims.json")
    baseline = _read_json(run_dir / "foundation_scorecard.json")
    source = expected["source"]
    pdf = source_dir / "brochure-bounded-retry.pdf"
    document = extract_document(pdf, source_url=source["url"])
    if document.sha256 != source["sha256"]:
        raise ValueError("Saved brochure hash differs from the frozen reference")

    plan = plan_product_extraction(
        document, manufacturer="AJA International", model_name="ATC Flagship Series"
    )
    pages = [page for page in document.pages]
    layout_blocks = [block for page in pages for block in page.layout_blocks]
    text_blocks = [block for block in layout_blocks if block.text.strip()]
    visual_blocks = [block for block in layout_blocks if block.block_type == "visual_region"]
    table_candidates = [block for block in layout_blocks if block.block_type == "table_candidate"]

    research, products = _saved_parameter_observations(run_dir)
    reviewed = frozenset(
        {
            ("specimen_diameter", "specimen_diameter"),
            ("substrate_temperature", "substrate_temperature"),
        }
    )
    candidates = generate_parameter_candidates(research, products, manually_reviewed_pairs=reviewed)
    saved_alignment_data = _read_json(run_dir / "parameter_alignments.json")
    abstentions = saved_alignment_data["llm_abstention_records"]
    wafer_holder = generate_parameter_candidates(
        (
            _negative_control_observation(
                parameter_id="specimen_diameter",
                subject="wafer",
                excerpt=abstentions[0]["candidate"],
                source_url="https://www.iitbnf.iitb.ac.in/iitbnf/infrastructure/equipment_details.php?machid=196",
            ),
        ),
        (
            _negative_control_observation(
                parameter_id="specimen_diameter",
                subject="holder",
                excerpt=abstentions[0]["candidate"],
                source_url="https://www.ajaint.com/s/ATC-Series-Brochure.pdf",
            ),
        ),
    )
    target_source = generate_parameter_candidates(
        (
            _negative_control_observation(
                parameter_id="target_diameter",
                subject="target",
                excerpt=abstentions[1]["candidate"],
                source_url="https://pmc.ncbi.nlm.nih.gov/articles/PMC12278833/",
            ),
        ),
        (
            _negative_control_observation(
                parameter_id="target_diameter",
                subject="magnetron source",
                excerpt=abstentions[1]["candidate"],
                source_url="https://www.ajaint.com/s/ATC-Series-Brochure.pdf",
            ),
        ),
    )
    auto_submit = [row for row in candidates.candidates if not row.manual_review_exists]
    excluded_reason_counts: dict[str, int] = {}
    for pair in candidates.excluded_pairs:
        for reason in pair.reasons:
            excluded_reason_counts[reason] = excluded_reason_counts.get(reason, 0) + 1

    historical = baseline["new_product_case"]
    frozen_groups = len(expected["claims"])
    return {
        "evaluation_kind": "offline_saved_input_plan_and_candidate_generation",
        "run_id": expected["run_id"],
        "source": {
            "path": str(pdf.relative_to(root)),
            "sha256": document.sha256,
            "expected_sha256": source["sha256"],
            "hash_match": document.sha256 == source["sha256"],
            "pages": document.page_count,
        },
        "document_processing": {
            "layout_blocks": len(layout_blocks),
            "layout_extracted_text_blocks": len(text_blocks),
            "processable_text_blocks": plan["processable_text_block_count"],
            "ambiguous_text_blocks": plan["ambiguous_text_block_count"],
            "image_only_blocks": len(visual_blocks),
            "ambiguous_table_candidates": len(table_candidates),
            "planned_for_extraction_text_blocks": len(plan["covered_text_block_ids"]),
            "omitted_text_blocks": len(plan["omitted_text_block_ids"]),
            "offline_plan_source_block_status_counts": {
                "planned_text": len(plan["covered_text_block_ids"]),
                "ambiguous_text": plan["ambiguous_text_block_count"],
                "image_only_visual_region": len(visual_blocks),
                "failed_text": 0,
            },
            "omitted_text_count_is_ambiguous_text_subset": True,
            "model_processed_blocks": 0,
            "failed_blocks": 0,
            "visual_region_omission_reason": (
                "image-only native PDF regions are tracked; OCR was not requested or attempted"
            ),
            "table_candidate_omission_reason": (
                "heuristic table detections may be schematic/layout artifacts; "
                "preserved as ambiguous and excluded from inference"
            ),
            "ambiguous_block_ids": plan["ambiguous_block_ids"],
            "omitted_text_block_ids": plan["omitted_text_block_ids"],
            "processable_text_coverage": plan["text_block_coverage"],
            "planned_windows": plan["planned_window_count"],
            "selected_windows": plan["selected_window_count"],
            "window_cap": plan["request_cap"],
            "max_request_bytes": max(plan["request_bytes"], default=0),
            "request_byte_cap": plan["byte_cap"],
            "overlap_block_references": plan["overlap_block_reference_count"],
            "oversize_windows": len(plan["oversize_window_ids"]),
            "max_output_tokens_per_request": plan["output_token_cap_per_call"],
            "worst_case_reserved_cost_usd": plan["worst_case_reserved_cost_usd"],
        },
        "frozen_product_reference": {
            "group_count": frozen_groups,
            "historical_fully_covered_groups": historical["strict_fully_covered_expected_groups"],
            "historical_citation_valid_candidates": historical["citation_valid_candidates"],
            "semantic_supported_precision": {
                "status": "not_measured",
                "reason": (
                    "No new extraction output or independent atomic adjudication was "
                    "produced in this no-call evaluation."
                ),
            },
            "atomic_claim_recall": {
                "status": "not_measured",
                "reason": (
                    "No new extraction output or independently adjudicated atomic "
                    "claim set was produced."
                ),
            },
            "configuration_errors": {
                "status": "not_measured",
                "reason": (
                    "No new extracted candidate set was available to adjudicate "
                    "model/configuration errors."
                ),
            },
            "llm_accuracy_improvement_claimed": False,
        },
        "parameter_candidates": {
            "source_inputs": (
                "saved IITBNF/AJA and hBN/AJA manual observation records "
                "plus saved CVD context control"
            ),
            "input_research_parameters": candidates.input_research_count,
            "input_product_parameters": candidates.input_product_count,
            "eligible_candidates": len(candidates.candidates),
            "manually_reviewed_candidates_excluded_from_autosubmit": sum(
                row.manual_review_exists for row in candidates.candidates
            ),
            "autonomous_submission_candidates": len(auto_submit),
            "llm_alignment_calls_made": 0,
            "future_alignment_call_cap_for_this_saved_case": len(auto_submit),
            "eligible_pair_ids": [
                {
                    "research": row.research_parameter_id,
                    "product": row.product_parameter_id,
                    "manual_review_exists": row.manual_review_exists,
                    "configuration_dependent": row.configuration_dependent,
                }
                for row in candidates.candidates
            ],
            "excluded_pair_count": len(candidates.excluded_pairs),
            "excluded_pair_reasons": excluded_reason_counts,
            "excluded_pairs": [
                {
                    "research": row.research_parameter_id,
                    "product": row.product_parameter_id,
                    "reasons": list(row.reasons),
                }
                for row in candidates.excluded_pairs
            ],
            "manual_alignments_are_autonomous": False,
            "saved_negative_control_pairs": [
                {
                    "case": "holder vs wafer",
                    "eligible_candidates": len(wafer_holder.candidates),
                    "excluded_reasons": [list(row.reasons) for row in wafer_holder.excluded_pairs],
                    "manual_abstention_preserved": abstentions[0]["decision"] == "abstain",
                },
                {
                    "case": "source vs target",
                    "eligible_candidates": len(target_source.candidates),
                    "excluded_reasons": [list(row.reasons) for row in target_source.excluded_pairs],
                    "manual_abstention_preserved": abstentions[1]["decision"] == "abstain",
                },
            ],
        },
        "provider_calls": 0,
    }


if __name__ == "__main__":
    result = evaluate()
    print(json.dumps(result, indent=2, ensure_ascii=False))

"""Offline, provenance-preserving integrated CP2/CP4 vertical-slice replay."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

from app.discovery.queries import (
    DiscoveryProfile,
    institution_first_queries,
    publication_first_queries,
)
from app.product_intelligence.methods import assess_method_relevance, method_observation_from_cp4
from app.product_intelligence.models import (
    AlignmentProposal,
    ParameterObservation,
    ProductProfile,
    SourceEvidence,
    VerificationState,
)
from app.product_intelligence.parameters import align_parameters
from app.product_intelligence.profiles import (
    load_cp4_profiles,
    profile_method_terms,
)
from app.product_intelligence.terminology import TerminologyRegistry, default_registry
from app.scientific_tools import (
    DocumentInput,
    extract_product_profile,
    ingest_document,
    verify_claims,
)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _input_hashes(root: Path) -> list[dict[str, Any]]:
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hashes = []
    for item in manifest["inputs"]:
        path = root.parent.parent / item["path"]
        actual = _hash(path)
        if actual != item["sha256"]:
            raise ValueError(f"frozen input hash mismatch: {path}")
        hashes.append({"path": item["path"], "sha256": actual, "bytes": item["bytes"]})
    return hashes


def _attach_document(profile: ProductProfile, document: Any) -> ProductProfile:
    if str(profile.source.canonical_url or profile.source.source_url) != document.canonical_url:
        raise ValueError("brochure URL does not match the frozen product profile source")
    source_updates = {
        "content_hash": document.content_sha256,
        "retrieved_at": document.retrieved_at,
        "retrieval_date": document.retrieved_at.date(),
        "retrieval_date_precision": "second",
        "retrieval_route": document.retrieval_route,
        "allowed_use": document.allowed_use,
    }
    capabilities = tuple(
        capability.model_copy(
            update={"source": capability.source.model_copy(update=source_updates)}
        )
        for capability in profile.capabilities
    )
    return profile.model_copy(
        update={
            "source": profile.source.model_copy(update=source_updates),
            "capabilities": capabilities,
        }
    )


def _select_researcher_cases(cohort_path: Path, limit: int = 8) -> list[dict[str, Any]]:
    cohort = sorted(_jsonl(cohort_path), key=lambda row: row.get("frozen_rank", 10**9))
    selected: list[dict[str, Any]] = []
    seen_people: set[str] = set()
    for person in cohort:
        stable_id = str(person.get("candidate_id") or "")
        work_id = str(person.get("rank_support_work_id") or "")
        direct = next(
            (
                evidence
                for evidence in person.get("evidence", [])
                if evidence.get("directness") == "direct"
                and evidence.get("source_url")
                and evidence.get("excerpt")
                and evidence.get("locator")
            ),
            None,
        )
        if not person.get("eligible") or not stable_id or not work_id or direct is None:
            continue
        if stable_id in seen_people:
            continue
        identity = person.get("identity", {})
        publications = person.get("publication_records", [])
        publication = next(
            (row for row in publications if row.get("work_id") == work_id),
            publications[0] if publications else {},
        )
        selected.append(
            {
                "researcher_id": stable_id,
                "name": (identity.get("exact_names") or [None])[0],
                "orcid": (identity.get("orcids") or [None])[0],
                "openalex_author_id": (identity.get("bibliographic_ids") or [None])[0],
                "identity_status": identity.get("identity_status", "unknown"),
                "publication_id": work_id,
                "publication_title": publication.get("title"),
                "publication_date": publication.get("date") or publication.get("source_date"),
                "publication_time_institutions": person.get("publication_institutions", []),
                "affiliation_scope": "publication_time_only",
                "current_affiliation": None,
                "scientific_relevance": person.get("scientific_class", "candidate"),
                "evidence": {
                    "source_url": direct.get("source_url"),
                    "route": direct.get("route"),
                    "retrieved_at": direct.get("retrieved_at"),
                    "source_date": direct.get("source_date"),
                    "locator": direct.get("locator"),
                    "excerpt": direct.get("excerpt"),
                    "supports_claim": direct.get("supports_claim"),
                },
                "purchase_intent": None,
                "available_purchasing_budget": None,
            }
        )
        seen_people.add(stable_id)
        if len(selected) == limit:
            break
    return selected


def _institution_first_cases(people_path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for person in _jsonl(people_path):
        identity = person.get("identity_evidence") or {}
        claims = person.get("research_claims") or []
        cases.append(
            {
                "person_id": person.get("person_id"),
                "name": person.get("name"),
                "institution": person.get("institution"),
                "identity_status": person.get("identity_status"),
                "identity_source": {
                    "url": identity.get("source_url"),
                    "retrieved_at": identity.get("retrieved_at"),
                    "locator": identity.get("locator"),
                    "excerpt": identity.get("excerpt"),
                },
                "research_claims": [
                    {
                        "value": claim.get("value"),
                        "evidence_url": (claim.get("evidence") or {}).get("source_url"),
                        "locator": (claim.get("evidence") or {}).get("locator"),
                        "excerpt": (claim.get("evidence") or {}).get("excerpt"),
                    }
                    for claim in claims
                ],
                "identity_merge_to_openalex": "unresolved_without_corrobating_identifier",
                "current_affiliation": "not established from saved undated/temporal evidence",
                "commercial_demand": "unknown",
            }
        )
    return cases


def _verify_saved_product_claims(cp4_root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    path = cp4_root / "results/expected_specification_review.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    claims = []
    decisions: dict[str, str] = {}
    for row in rows:
        claim_id = row["claim_id"]
        source_locator = row.get("original_source_and_locator") or ""
        claims.append(
            {
                "claim_id": claim_id,
                "status": row.get("prediction_status", "unknown"),
                "field": row.get("field"),
                "candidate_value": row.get("frozen_prediction"),
                "source_locator_key": source_locator,
                "evidence_refs": [source_locator] if source_locator else [],
            }
        )
        decisions[claim_id] = row.get("independent_result") or "not_reviewed"
    result = verify_claims(tuple(claims), decisions)
    counts: dict[str, int] = {}
    for decision in decisions.values():
        counts[decision] = counts.get(decision, 0) + 1
    return (
        {
            "reviewed_claim_count": len(rows),
            "independent_decision_counts": counts,
            "quality_gate_status": result.status,
            "failed_claim_ids": list(result.unknowns),
            "evidence_linked_claims": sum(bool(claim["evidence_refs"]) for claim in claims),
            "acceptance_scope": (
                "31 accessible audited claims plus five unclear; "
                "not a random sample of 118 candidates"
            ),
        },
        [item for item in result.data or ()],
    )


def _source_evidence(
    *, url: str, retrieved_on: str | None, source_date: date | None, locator: str, excerpt: str
) -> SourceEvidence:
    retrieval_date = date.fromisoformat(retrieved_on) if retrieved_on else None
    return SourceEvidence(
        source_url=url,
        canonical_url=url,
        source_type="scientific_publication",
        retrieval_route="frozen_cp4_replay",
        retrieved_at=None,
        retrieval_date=retrieval_date,
        retrieval_date_precision="day" if retrieval_date else None,
        source_date=source_date,
        source_date_precision="year" if source_date else None,
        locator=locator,
        excerpt=excerpt[:2000],
        allowed_use="research_replay_only",
        verification=VerificationState.CANDIDATE,
    )


def _method_cases(
    cp4_root: Path, profiles: tuple[ProductProfile, ...], registry: TerminologyRegistry
) -> list[dict[str, Any]]:
    research = json.loads((cp4_root / "evidence/research.json").read_text(encoding="utf-8"))
    selected_ids = {
        "springer-a-rf-zns-thin-film-2026",
        "springer-b-solgel-spincoat-nbdoped-tio2-2026",
        "springer-c-sputtered-niobium-xrr-gixrd-afm-2025",
        "springer-d-cristobalite-silica-characterization-facilities-2024",
    }
    selected = [row for row in research if row.get("id") in selected_ids]
    reviews = {
        "springer-a-rf-zns-thin-film-2026": "independently_confirmed",
        "springer-b-solgel-spincoat-nbdoped-tio2-2026": "independently_confirmed",
        "springer-c-sputtered-niobium-xrr-gixrd-afm-2025": "independently_confirmed",
        "springer-d-cristobalite-silica-characterization-facilities-2024": "unclear_not_scored",
    }
    cases: list[dict[str, Any]] = []
    for paper in selected:
        methods: list[dict[str, Any]] = []
        for method in paper.get("method_evidence", []):
            verification = (
                VerificationState.SUPPORTED
                if reviews[paper["id"]] == "independently_confirmed"
                else VerificationState.CANDIDATE
            )
            observation = method_observation_from_cp4(
                paper,
                method,
                retrieval_date=None,
                verification=verification,
            )
            product_assessments: list[dict[str, Any]] = []
            for product_profile in profiles:
                assessments = assess_method_relevance(
                    observation, profile_method_terms(product_profile), registry
                )
                relevant = [
                    item
                    for item in assessments
                    if item.relevance not in {"no_match", "insufficient_evidence"}
                ]
                if product_profile.product_id == "prod-korvus-hex" or relevant:
                    product_assessments.extend(
                        {
                            "product_id": product_profile.product_id,
                            "product_model": product_profile.model_name,
                            "product_term": item.product_term,
                            "relation": item.relation,
                            "relevance": item.relevance,
                            "reason": item.reason,
                        }
                        for item in relevant
                    )
            methods.append(
                {
                    "observation": observation.model_dump(mode="json"),
                    "product_assessments": product_assessments,
                    "independent_review": reviews[paper["id"]],
                }
            )
        cases.append(
            {
                "publication_id": paper["id"],
                "title": paper["title"],
                "doi": paper.get("doi"),
                "source_url": paper["url"],
                "source_level": paper.get("source_level"),
                "limitations": paper.get("limitations"),
                "methods": methods,
                "commercial_demand": "unknown",
            }
        )
    return cases


def _parameter_alignment(
    cp4_root: Path, hex_profile: ProductProfile, hex_l_profile: ProductProfile
) -> list[dict[str, Any]]:
    research = json.loads((cp4_root / "evidence/research.json").read_text(encoding="utf-8"))
    paper = next(
        row
        for row in research
        if row.get("id") == "anatase-tio2-reactive-sputtering-thickness-2025"
    )
    wafer = next(
        row
        for row in paper.get("research_parameters", [])
        if "substrate diameter" in row.get("name", "")
    )
    evidence = _source_evidence(
        url=paper["url"],
        retrieved_on=paper.get("retrieved_on"),
        source_date=date(int(paper["year"]), 1, 1),
        locator=str(wafer.get("locator") or "§2 Materials and Methods"),
        excerpt=f"{wafer.get('value')} {wafer.get('unit')}: {wafer.get('condition')}",
    )
    research_observation = ParameterObservation(
        parameter_id="specimen_diameter",
        quantity_kind="length",
        subject="specimen",
        original_term=str(wafer["name"]),
        original_value=13,
        original_unit="cm",
        normalized_value=130,
        normalized_unit="mm",
        operator="=",
        conditions=str(wafer.get("condition") or ""),
        technique_context="reactive DC magnetron sputtering",
        verification=VerificationState.SUPPORTED,
        evidence=evidence,
    )
    proposal = AlignmentProposal(
        observed_parameter_id="specimen_diameter",
        product_parameter_id="specimen_diameter",
        confidence=0.95,
        rationale=(
            "Fixed CP4 regression fixture: manually specified mapping from the stated "
            "deposited-on substrate diameter to specimen diameter; not model-generated."
        ),
    )
    results: list[dict[str, Any]] = []
    for profile in (hex_profile, hex_l_profile):
        capability = next(c for c in profile.capabilities if c.field == "sample_diameter_max")
        product_observation = ParameterObservation(
            parameter_id="specimen_diameter",
            quantity_kind="length",
            subject="specimen",
            original_term="maximum sample size (diameter)",
            original_value=float(capability.normalized_value),
            original_unit="mm",
            normalized_value=float(capability.normalized_value),
            normalized_unit="mm",
            operator="<=",
            conditions=None,
            technique_context="sample stage geometry",
            product_model_scope=profile.model_name,
            verification=VerificationState.CANDIDATE,
            evidence=capability.source,
        )
        result = align_parameters(research_observation, product_observation, proposal)
        results.append(
            {
                "product_model": profile.model_name,
                "publication_key": str(paper.get("doi") or paper.get("id") or ""),
                "research_value": "13 cm = 130 mm",
                "normalized_research_value": 130,
                "product_ceiling": f"{capability.normalized_value} mm",
                "status": result.status.value,
                "reason": result.reason,
                "performance_guarantee": result.performance_guarantee,
                "alignment_source": (
                    "fixed CP4 regression fixture; manually specified mapping; not model-generated"
                ),
                "conditions_status": result.conditions_status,
                "scope": (
                    "dimensional assessment only; no overall equipment compatibility conclusion"
                ),
                "source_evidence": [
                    {
                        "url": str(research_observation.evidence.source_url),
                        "locator": research_observation.evidence.locator,
                    },
                    {
                        "url": str(capability.source.source_url),
                        "locator": capability.source.locator,
                    },
                ],
            }
        )
    return results


def run_integrated_replay(
    *,
    inputs_root: str | Path,
    brochure_path: str | Path,
    retrieved_at: str,
    output_path: str | Path,
) -> dict[str, Any]:
    """Run the bounded, offline Korvus HEX scientific vertical slice."""
    inputs = Path(inputs_root).resolve()
    cp2_root = inputs / "cp2_r4"
    cp4_root = inputs / "cp4"
    input_hashes = _input_hashes(inputs)
    brochure = Path(brochure_path).resolve()
    staged = ingest_document(
        DocumentInput(
            local_path=str(brochure),
            source_url="https://korvustech.com/wp-content/uploads/2025/08/Korvus-Brochure-2025_LR.pdf",
            retrieved_at=datetime_from_iso(retrieved_at),
            source_date=None,
            source_date_precision=None,
        )
    )
    if staged.data is None:
        raise ValueError(
            staged.error.message if staged.error else "manufacturer brochure staging failed"
        )
    product_result = extract_product_profile(
        str(cp4_root / "results/product_intelligence_profiles.jsonl"),
        product_id="prod-korvus-hex",
        staged_document=staged.data,
    )
    if product_result.data is None:
        raise ValueError(
            product_result.error.message if product_result.error else "HEX profile missing"
        )
    profile = product_result.data
    hex_l_profile = next(
        item
        for item in load_cp4_profiles(cp4_root / "results/product_intelligence_profiles.jsonl")
        if item.product_id == "prod-korvus-hex-l"
    )
    profile = _attach_document(profile, staged.data)
    method_terms = profile_method_terms(profile)
    query_profile = DiscoveryProfile(
        product_name=f"{profile.manufacturer} {profile.model_name}",
        techniques=method_terms,
        country="India",
    )
    queries = {
        "publication_first": list(publication_first_queries(query_profile)),
        "institution_first": list(institution_first_queries(query_profile)),
    }
    researcher_cases = _select_researcher_cases(
        cp2_root / "frozen_researcher_cohort.jsonl", limit=8
    )
    if not 5 <= len(researcher_cases) <= 10:
        raise ValueError(
            f"expected 5–10 evidence-backed CP2 researcher cases; found {len(researcher_cases)}"
        )
    method_cases = _method_cases(
        cp4_root,
        load_cp4_profiles(cp4_root / "results/product_intelligence_profiles.jsonl"),
        default_registry(),
    )
    parameter_cases = _parameter_alignment(cp4_root, profile, hex_l_profile)
    institution_cases = _institution_first_cases(cp2_root / "institution_lane/people.jsonl")
    claim_verification, verified_claim_rows = _verify_saved_product_claims(cp4_root)
    input_hashes.extend(
        [
            {
                "path": str(brochure),
                "sha256": staged.data.content_sha256,
                "bytes": staged.data.byte_length,
            },
        ]
    )
    report = {
        "workflow": "Korvus HEX scientific vertical slice",
        "execution_mode": "offline_replay",
        "replay_label": (
            "All saved CP2/CP4 data are replay inputs; no live researcher discovery was performed."
        ),
        "provider_calls": 0,
        "llm_calls": 0,
        "inputs": input_hashes,
        "staged_document": staged.data.model_dump(mode="json"),
        "product_profile": {
            "product_id": profile.product_id,
            "manufacturer": profile.manufacturer,
            "model": profile.model_name,
            "source_sha256": profile.source.content_hash,
            "profile_status": "saved_cp4_extraction_replay",
            "capability_count": len(profile.capabilities),
            "configuration_dependencies": [
                {
                    "capability_id": dep.capability_id,
                    "module_id": dep.requires_module_id,
                    "condition": dep.condition,
                }
                for dep in profile.dependencies
            ],
            "unknowns": [
                "installed modules",
                "current customer configuration",
                "commercial demand",
            ],
        },
        "discovery_queries": queries,
        "replay_search": {
            "publication_profile_count": len(
                _jsonl(cp4_root / "results/publication_first_query_profiles.jsonl")
            ),
            "institution_profile_count": len(
                _jsonl(cp4_root / "results/institution_first_query_profiles.jsonl")
            ),
            "researcher_candidate_count": len(researcher_cases),
            "provider_calls": 0,
            "commercial_qualification": "unknown",
        },
        "researcher_cases": researcher_cases,
        "institution_first_cases": institution_cases,
        "methodology_regression_cases": method_cases,
        "parameter_assessments": parameter_cases,
        "fixture_disclosures": {
            "method_case_selection": "four frozen CP4 regression cases A–D",
            "method_review_state": (
                "replayed from frozen CP4 case adjudications; not a generalized classifier score"
            ),
            "parameter_alignment": (
                "fixed manual mapping fixture for the 13 cm wafer observation; not model-generated"
            ),
        },
        "independent_product_claim_review": claim_verification,
        "product_claim_review_rows": verified_claim_rows,
        "verification_summary": {
            "cp2_direct_original_evidence": "8/50 (16%), original gate remains unmet",
            "cp4_model_profile_count": 8,
            "cp4_candidate_product_paper_pairs": 80,
            "cp4_method_exact_matches": 6,
            "cp4_benchmark_holdout": "not established",
            "material_claim_gate": (
                "candidate observations remain unpublished unless independently supported"
            ),
        },
        "commercial_demand": "unknown",
        "unknowns": [
            "current researcher affiliations except where dated direct evidence exists",
            "individual operation and equipment ownership",
            "available grant balance and purchasing budget",
            "purchase intent, sales qualification, and installed HEX configuration",
            "overall technical compatibility beyond the parameter-level comparisons above",
        ],
    }
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def datetime_from_iso(value: str):
    from datetime import datetime

    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("retrieval timestamp requires timezone")
    return result

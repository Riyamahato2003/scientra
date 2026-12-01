from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

import pytest

from app.fixture_paths import historical_fixture_root
from app.product_intelligence.profiles import load_cp4_profiles
from app.scientific_tools import (
    DocumentInput,
    IdentityCandidate,
    VerificationStatus,
    generate_discovery_queries,
    ingest_document,
    resolve_identity,
    verify_claims,
)


def test_stage_document_records_hash_and_keeps_date_unknown(tmp_path) -> None:
    content = b"%PDF-1.7\nsynthetic test-only PDF fixture\n%%EOF\n"
    path = tmp_path / "test-only.pdf"
    path.write_bytes(content)
    result = ingest_document(
        DocumentInput(
            local_path=str(path),
            source_url="https://example.org/test-only.pdf#page=2",
            retrieved_at=datetime(2026, 11, 28, 11, 22, 44, tzinfo=UTC),
        )
    )
    assert result.status == "staged"
    assert result.data is not None
    assert result.data.canonical_url == "https://example.org/test-only.pdf"
    assert result.data.content_sha256 == sha256(content).hexdigest()
    assert result.data.source_date is None
    assert result.data.source_date_precision is None
    assert result.data.allowed_use == "research_replay_only"


def test_identity_resolution_requires_exact_stable_identifier() -> None:
    candidate = IdentityCandidate(
        source_entity_id="openalex:A-123",
        name="Same Name",
        openalex_author_id="A-123",
        institution_name="Example Institute",
        affiliation_scope="publication_time",
    )
    name_only = IdentityCandidate(source_entity_id="institutional:person-1", name="Same Name")
    unresolved = resolve_identity(candidate, (name_only,))
    assert unresolved.status == "unresolved"
    assert unresolved.data is not None
    assert unresolved.data.canonical_researcher_id is None
    exact = resolve_identity(candidate, (candidate,))
    assert exact.status == "confirmed_identifier_match"
    assert exact.data is not None
    assert exact.data.matched_identifiers == ("openalex_author_id",)
    assert exact.data.current_affiliation is None


def test_identity_resolution_abstains_when_identifiers_match_distinct_people() -> None:
    candidate = IdentityCandidate(
        source_entity_id="candidate:1",
        orcid="0000-0001-1111-1111",
        openalex_author_id="A123",
    )
    researcher_a = IdentityCandidate(source_entity_id="researcher-A", orcid="0000-0001-1111-1111")
    researcher_b = IdentityCandidate(source_entity_id="researcher-B", openalex_author_id="A123")
    result = resolve_identity(candidate, (researcher_a, researcher_b))
    assert result.status == "conflicting_identifier_matches"
    assert result.data is not None
    assert result.data.canonical_researcher_id is None
    assert result.entity_ids == ("researcher-A", "researcher-B")


def test_material_claim_quality_gate_rejects_unknown_and_unlinked_claims() -> None:
    claims = (
        {"claim_id": "confirmed", "status": "candidate", "evidence_refs": ["source#locator"]},
        {"claim_id": "unsupported", "evidence_refs": ["source#locator"]},
        {"claim_id": "unlinked", "evidence_refs": []},
    )
    result = verify_claims(
        claims,
        {"confirmed": "confirmed", "unsupported": "unclear", "unlinked": "confirmed"},
    )
    assert result.status == "quality_gate_failed"
    assert result.verification == VerificationStatus.INSUFFICIENT
    assert result.unknowns == (
        "claim_not_publishable:unsupported",
        "claim_not_publishable:unlinked",
    )


def test_claim_gate_preserves_supported_state_and_rejects_unknown_or_empty_sets() -> None:
    supported = verify_claims(
        ({"claim_id": "supported", "status": "candidate", "evidence_ids": ["e1"]},),
        {"supported": "supported"},
    )
    assert supported.status == "quality_gate_passed"
    assert supported.verification == VerificationStatus.SUPPORTED
    for row in (
        {"claim_id": "unknown", "status": "unknown", "evidence_ids": ["e1"]},
        {"claim_id": "rejected", "status": "rejected", "evidence_ids": ["e1"]},
        {"claim_id": "disputed", "status": "disputed", "evidence_ids": ["e1"]},
    ):
        result = verify_claims((row,), {row["claim_id"]: "supported"})
        assert result.status == "quality_gate_failed"
    empty = verify_claims((), {})
    assert empty.status == "quality_gate_failed"


def test_saved_profile_generates_separate_query_routes() -> None:
    root = historical_fixture_root() / "experiments/integration_inputs/cp4"
    if not root.is_dir():
        pytest.skip("Retained CP4 corpus unavailable")
    profiles = load_cp4_profiles(root / "results/product_intelligence_profiles.jsonl")
    profile = next(row for row in profiles if row.product_id == "prod-korvus-hex")
    result = generate_discovery_queries(profile)
    assert result.data is not None
    assert result.data["publication_first"]
    assert result.data["institution_first"]
    assert "experimental methods" in result.data["publication_first"][0]
    assert "faculty research India" in result.data["institution_first"][0]
    assert result.replay
    assert result.resource_usage.provider_calls == 0

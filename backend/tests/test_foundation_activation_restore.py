"""Offline restore safety checks and disposable-PostgreSQL replay integration."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from app.fixture_paths import historical_fixture_root
from app.foundation_activation.budget import ActivationBudget
from app.foundation_activation.persistence import (
    load_saved_activation_bundle,
    persist_activation,
    redact_contact_fields,
)
from app.foundation_activation.runner import ActivationSession, _cp4_product_absence_scan
from app.product_intelligence.models import (
    ParameterObservation,
    SourceEvidence,
    VerificationState,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = (
    "001_foundation.sql",
    "002_scientific_intelligence.sql",
    "003_activation_budget_events.sql",
    "004_equipment_parameters.sql",
    "005_activation_restore_semantics.sql",
)


def _saved_run_dir() -> Path:
    configured = os.environ.get("SCIENTRA_RESTORE_RUN_DIR")
    if configured:
        return Path(configured)
    return historical_fixture_root() / (
        "experiments/foundation_activation/runs/activation-20261128T131529Z-7c2f0cef"
    )


def test_saved_activation_bundle_checks_frozen_hashes() -> None:
    source = _saved_run_dir()
    if not source.is_dir():
        pytest.skip("frozen activation artifacts are not present in this checkout")
    bundle = load_saved_activation_bundle(source)
    assert bundle.run_id == source.name

    with pytest.raises(ValueError, match="run_id|hash"):
        altered = Path(os.environ.get("TMPDIR", "/tmp")) / f"activation-tamper-{uuid4()}"
        shutil.copytree(source, altered)
        try:
            expected_claims = altered / "expected_product_claims.json"
            expected_claims.write_text(expected_claims.read_text() + " ", encoding="utf-8")
            load_saved_activation_bundle(altered)
        finally:
            shutil.rmtree(altered)


def test_cp4_absence_result_is_backed_by_scoped_corpus_scan() -> None:
    result = _cp4_product_absence_scan(historical_fixture_root())
    if not result["files_scanned"]:
        pytest.skip("Retained CP4 source corpus unavailable")
    assert result["files_scanned"] > 0
    assert result["scope"]
    assert result["result"] in {
        "matches_found",
        "no_matching_AJA_ATC_product_records",
    }
    assert (result["result"] == "matches_found") == bool(result["matches"])


def test_default_and_approved_extraction_caps_are_explicit() -> None:
    from app.foundation_activation.budget import ProviderLimit

    default = ActivationBudget()
    assert default._limits["azure_llm"].calls == 12
    approved = ActivationBudget(
        ceiling_usd=Decimal("0.07"),
        limits={"azure_llm": ProviderLimit(calls=48, units=48)},
    )
    assert approved._limits["azure_llm"].calls == 48
    assert approved.snapshot().ceiling_usd == Decimal("0.07")


def test_contact_redaction_keeps_scientific_values_and_redacts_contact_lines() -> None:
    text = (
        "Substrate temperature: 500 °C; pressure: -10 mTorr; specimen diameter: 2 in.\n"
        "Tel: +1 415 555 0100\nContact number: 555-0101\nOwner: A. Researcher\n"
        "email: operator@example.org"
    )
    redacted, changed = redact_contact_fields(text)
    assert changed
    assert "500 °C" in redacted and "-10 mTorr" in redacted and "2 in." in redacted
    assert "555 0100" not in redacted and "555-0101" not in redacted
    assert "operator@example.org" not in redacted


def test_approved_bounded_mode_rejects_discovery_and_source_retrieval() -> None:
    session = object.__new__(ActivationSession)
    session.bounded_brochure_validation = True
    with pytest.raises(RuntimeError, match="discovery is disabled"):
        session.run_discovery()
    with pytest.raises(RuntimeError, match="source staging is disabled"):
        session.stage_official_sources()
    with pytest.raises(RuntimeError, match="provider extraction is disabled"):
        session.extract_official_source_text()
    with pytest.raises(RuntimeError, match="live source retrieval is disabled"):
        session.retry_public_brochure_with_bounded_size()


def test_runner_parameter_gate_is_offline_and_requires_approved_submission() -> None:
    evidence = SourceEvidence(
        source_url="https://example.org/spec",
        source_type="official_document",
        retrieval_route="direct_http",
        locator="page 2",
        excerpt="Thin-film deposition uses a specimen diameter of 100 mm.",
        verification=VerificationState.SUPPORTED,
    )
    research = ParameterObservation(
        parameter_id="specimen_diameter",
        quantity_kind="length",
        subject="specimen",
        original_term="wafer diameter",
        original_value=130,
        original_unit="mm",
        product_model_scope="HEX",
        verification=VerificationState.SUPPORTED,
        evidence=evidence,
    )
    product = research.model_copy(update={"original_value": 100})
    session = object.__new__(ActivationSession)
    session.bounded_brochure_validation = False
    session.parameter_proposal_calls = 0

    generated = session.generate_parameter_candidates((research,), (product,))
    proposed = session.propose_alignment(research, product)

    assert generated["candidates"][0]["disposition"] == "submit"
    assert proposed["submitted"] is False
    assert "--approve-bounded-brochure-validation" in proposed["reason"]


def test_bounded_session_copies_legacy_sources_to_validated_sanitized_pages(
    tmp_path: Path,
) -> None:
    source_run = _saved_run_dir()
    if not source_run.is_dir():
        pytest.skip("frozen activation artifacts are not present in this checkout")
    source_id = source_run.name
    output_root = tmp_path / "activation"
    (output_root / "runs" / source_id).mkdir(parents=True)
    (output_root / "sources").mkdir(parents=True)
    shutil.copy2(
        source_run / "source_manifest.json",
        output_root / "runs" / source_id / "source_manifest.json",
    )
    shutil.copytree(
        source_run.parents[1] / "sources" / source_id,
        output_root / "sources" / source_id,
    )
    session = object.__new__(ActivationSession)
    session.output_root = output_root
    session.source_run_id = source_id
    session.run_id = "activation-bounded-copy-test"
    session.run_dir = output_root / "runs" / session.run_id
    session.sources_dir = output_root / "sources" / session.run_id
    session.run_dir.mkdir()
    session.sources_dir.mkdir()
    session.bounded_brochure_validation = True
    session.staged_documents = {}

    session._load_frozen_sources()

    assert session.staged_documents
    copied_manifest = json.loads((session.run_dir / "source_manifest.json").read_text())
    assert copied_manifest["source_run_id"] == source_id
    accepted = [row for row in copied_manifest["sources"] if row.get("accepted_as_evidence")]
    assert accepted
    for row in accepted:
        snapshot = output_root / row["snapshot_file"]
        assert snapshot.suffix == ".json"
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == row["stored_snapshot_sha256"]


def _counts(conn: psycopg.Connection) -> tuple[int, ...]:
    row = conn.execute(
        """SELECT (SELECT count(*) FROM evidence),
                  (SELECT count(*) FROM claim),
                  (SELECT count(*) FROM product_model),
                  (SELECT count(*) FROM product_capability),
                  (SELECT count(*) FROM publication),
                  (SELECT count(*) FROM research_method),
                  (SELECT count(*) FROM research_parameter),
                  (SELECT count(*) FROM equipment_parameter),
                  (SELECT count(*) FROM institution),
                  (SELECT count(*) FROM equipment_listing),
                  (SELECT count(*) FROM parameter_alignment),
                  (SELECT count(*) FROM match_assessment),
                  (SELECT count(*) FROM tool_call),
                  (SELECT count(*) FROM activation_budget_event),
                  (SELECT count(*) FROM verification)"""
    ).fetchone()
    return tuple(row)


@pytest.mark.integration
def test_saved_run_reconstructs_idempotently_without_new_spend() -> None:
    database_url = os.environ.get("SCIENTRA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("set SCIENTRA_TEST_DATABASE_URL to a disposable local PostgreSQL database")
    run_dir = _saved_run_dir()
    if not run_dir.is_dir():
        pytest.skip("retained activation run is not available in this checkout")
    bundle = load_saved_activation_bundle(run_dir)
    schema = f"restore_test_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        conn.execute(f'SET search_path TO "{schema}"')
        try:
            for name in MIGRATIONS:
                sql = (REPO_ROOT / "database/migrations" / name).read_text(encoding="utf-8")
                conn.execute(sql, prepare=False)
            first = persist_activation(conn, bundle)
            after_first = _counts(conn)
            second = persist_activation(conn, bundle)
            after_replay = _counts(conn)

            assert after_first == after_replay
            assert first["entity_counts"]["equipment_parameter"] >= 2
            assert first["entity_counts"]["parameter_alignment"] >= 2
            assert first["entity_counts"]["tool_call_events"] > 0
            assert first["reconstruction_replay"] is True
            assert first["provider_spend_during_restore_usd"] == "0"
            assert second["reconstruction_replay"] is True
            assert (
                conn.execute(
                    "SELECT count(*) FROM activation_budget_event "
                    "WHERE provider_spend_during_restore_usd <> 0 OR NOT reconstruction_replay"
                ).fetchone()[0]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM parameter_alignment WHERE replay_only IS TRUE"
                ).fetchone()[0]
                >= 2
            )
        finally:
            conn.execute("SET search_path TO public")
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')

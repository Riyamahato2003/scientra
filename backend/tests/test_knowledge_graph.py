from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from app.fixture_paths import historical_fixture_root
from app.knowledge_graph.importer import CP2_FILES, _jsonl
from app.knowledge_graph.models import ManufacturerProduct, ResearchRecord

ROOT = Path(__file__).resolve().parents[2]
CP2_ROOT = historical_fixture_root() / "experiments/integration_inputs/cp2_r4"
CP4_ROOT = historical_fixture_root() / "experiments/integration_inputs/cp4"


def test_cp2_frozen_inputs_have_required_artifacts_and_preserve_unknowns() -> None:
    if not CP2_ROOT.is_dir():
        pytest.skip("Retained CP2-R4 corpus unavailable")
    assert all((CP2_ROOT / path).is_file() for path in CP2_FILES)
    candidates = _jsonl(CP2_ROOT / "frozen_researcher_cohort.jsonl")
    assert len(candidates) == 50
    first = candidates[0][1]
    assert first["current_affiliation"] is None
    assert first["available_purchasing_budget"] is None
    assert first["purchase_intent"] is None


def test_cp4_product_and_research_contracts_accept_frozen_records() -> None:
    if not CP4_ROOT.is_dir():
        pytest.skip("Retained CP4 corpus unavailable")
    manufacturer_data = json.loads((CP4_ROOT / "evidence/manufacturers.json").read_text())
    research_data = json.loads((CP4_ROOT / "evidence/research.json").read_text())
    products = [ManufacturerProduct.model_validate(item) for item in manufacturer_data["products"]]
    research = [ResearchRecord.model_validate(item) for item in research_data]
    assert len(products) == 8
    assert len(research) == 10
    hex_base = next(product for product in products if product.id == "prod-korvus-hex")
    diameter = next(claim for claim in hex_base.claims if claim.field == "sample_diameter_max")
    assert diameter.status == "documented"
    assert diameter.value == "4 in / 100 mm"
    assert diameter.locator and diameter.quote


def test_migration_keeps_claim_review_separate_from_evidence_and_configuration() -> None:
    migration = (ROOT / "database/migrations/002_scientific_intelligence.sql").read_text()
    for table in (
        "source_registry",
        "source_snapshot",
        "retrieval_attempt",
        "evidence",
        "claim_evidence",
        "verification",
        "researcher_identifier",
        "identity_link",
        "affiliation",
        "research_method",
        "research_parameter",
        "product_model",
        "model_module",
        "product_capability",
        "ingestion_run",
        "imported_artifact",
        "match_assessment",
        "parameter_alignment",
        "compatibility_assessment",
        "tool_call",
        "budget_ledger",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in migration
    assert "verified_at timestamptz" in migration
    assert "canonical_key text UNIQUE" in migration


@pytest.mark.integration
def test_cp2_cp4_import_replay_is_idempotent() -> None:
    if not CP2_ROOT.is_dir() or not CP4_ROOT.is_dir():
        pytest.skip("Retained CP2/CP4 corpus unavailable")
    database_url = os.getenv("SCIENTRA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(
            "Set SCIENTRA_TEST_DATABASE_URL to a disposable database with "
            "migrations 001 through 005 applied"
        )
    psycopg = pytest.importorskip("psycopg")
    from app.discovery.budget import BudgetExceeded, PersistentCallBudget
    from app.knowledge_graph import import_cp2_r4, import_cp4
    from app.knowledge_graph.persistence import persist_replay_assessments

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version FROM schema_versions ORDER BY version")
            assert [row[0] for row in cur.fetchall()] == [1, 2, 3, 4, 5]
        import_cp2_r4(conn, CP2_ROOT)
        import_cp4(conn, CP4_ROOT)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT (SELECT count(*) FROM researcher),
                          (SELECT count(*) FROM publication),
                          (SELECT count(*) FROM product_model),
                          (SELECT count(*) FROM imported_artifact),
                          (SELECT count(*) FROM institution),
                          (SELECT count(*) FROM affiliation),
                          (SELECT count(*) FROM evidence),
                          (SELECT count(*) FROM claim),
                          (SELECT count(*) FROM verification),
                          (SELECT count(*) FROM funding_observation),
                          (SELECT count(*) FROM equipment_listing),
                          (SELECT count(*) FROM facility),
                          (SELECT count(*) FROM research_method rm
                           JOIN publication p ON p.id=rm.publication_id
                           WHERE p.metadata ? 'cp4_record_id'),
                          (SELECT count(*) FROM research_parameter rp
                           JOIN publication p ON p.id=rp.publication_id
                           WHERE p.metadata ? 'cp4_record_id'),
                          (SELECT count(*) FROM product_capability)"""
            )
            first = cur.fetchone()
            cur.execute(
                """SELECT count(*) FILTER (WHERE retrieved_at IS NOT NULL),
                          count(*) FILTER (
                              WHERE retrieval_date_precision='day' AND retrieved_at IS NULL
                          )
                   FROM evidence WHERE evidence_key LIKE 'cp4:%'"""
            )
            assert cur.fetchone() == (0, 189)
            cur.execute(
                """SELECT decision,count(*) FROM verification
                   WHERE verifier_type='cp4_frozen_independent_specification_review'
                   GROUP BY decision ORDER BY decision"""
            )
            assert cur.fetchall() == [("confirmed", 27), ("incorrect", 3), ("unresolved", 5)]
            assert first[4] > 0  # institutions normalized from CP2 institutional and OpenAlex lanes
            assert first[5] > 0  # publication-time and undated affiliation observations
            assert first[9] > 0 and first[10] > 0 and first[11] > 0
            assert first[12:14] == (44, 48)
            assert first[14] > 0
            cur.execute(
                """SELECT count(*) FROM product_capability pc
                   JOIN product_model pm ON pm.id=pc.model_id
                   WHERE pm.name IN ('HEX','HEX-L','HEX-XL')
                     AND pc.capability_key='magnetron_power_modes'
                     AND pc.conditions->>'configuration_dependency' LIKE 'FISSION%'"""
            )
            assert cur.fetchone()[0] == 3
            cur.execute(
                """SELECT count(*) FILTER (WHERE mm.availability='optional'),
                          count(*) FILTER (WHERE mm.availability='supported')
                   FROM model_module mm JOIN product_module pm ON pm.id=mm.module_id
                   WHERE pm.name LIKE 'FISSION%'"""
            )
            assert cur.fetchone() == (6, 0)
        replay_report = {
            "inputs": [{"sha256": "synthetic-test-fixture"}],
            "provider_calls": 0,
            "llm_calls": 0,
            "parameter_assessments": [
                {
                    "product_model": "HEX",
                    "publication_key": "",
                    "research_value": "13 cm = 130 mm",
                    "normalized_research_value": 130,
                    "product_ceiling": "100 mm",
                    "status": "documented_incompatibility",
                    "reason": "fixture: requirement exceeds fixture ceiling",
                    "scope": "fixture only",
                    "source_evidence": [],
                }
            ],
        }
        assert persist_replay_assessments(conn, replay_report) == {
            "match_assessments": 1,
            "parameter_alignments": 1,
            "compatibility_assessments": 1,
            "tool_calls": 1,
        }
        ledger_key = f"integration-test:{uuid4()}"
        budget = PersistentCallBudget(
            conn, ledger_key=ledger_key, provider="parallel_test", limit=2
        )
        budget.reserve()
        budget.reserve()
        with pytest.raises(BudgetExceeded):
            budget.reserve()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT call_limit,reserved_calls FROM budget_ledger WHERE ledger_key=%s",
                (ledger_key,),
            )
            assert cur.fetchone() == (2, 2)
        assert persist_replay_assessments(conn, replay_report) == {
            "match_assessments": 1,
            "parameter_alignments": 1,
            "compatibility_assessments": 1,
            "tool_calls": 1,
        }
        import_cp2_r4(conn, CP2_ROOT)
        import_cp4(conn, CP4_ROOT)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT (SELECT count(*) FROM researcher),
                          (SELECT count(*) FROM publication),
                          (SELECT count(*) FROM product_model),
                          (SELECT count(*) FROM imported_artifact),
                          (SELECT count(*) FROM institution),
                          (SELECT count(*) FROM affiliation),
                          (SELECT count(*) FROM evidence),
                          (SELECT count(*) FROM claim),
                          (SELECT count(*) FROM verification),
                          (SELECT count(*) FROM funding_observation),
                          (SELECT count(*) FROM equipment_listing),
                          (SELECT count(*) FROM facility),
                          (SELECT count(*) FROM research_method rm
                           JOIN publication p ON p.id=rm.publication_id
                           WHERE p.metadata ? 'cp4_record_id'),
                          (SELECT count(*) FROM research_parameter rp
                           JOIN publication p ON p.id=rp.publication_id
                           WHERE p.metadata ? 'cp4_record_id'),
                          (SELECT count(*) FROM product_capability)"""
            )
            second = cur.fetchone()
        assert first == second


@pytest.mark.integration
def test_conflicting_institution_identifiers_remain_separate() -> None:
    database_url = os.getenv("SCIENTRA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(
            "Set SCIENTRA_TEST_DATABASE_URL to a disposable database with migrations applied"
        )
    psycopg = pytest.importorskip("psycopg")
    from app.knowledge_graph.importer import _institution

    suffix = uuid4().hex
    first_key = f"integration-test:{suffix}:first"
    second_key = f"integration-test:{suffix}:second"
    first_value = f"first-{suffix}"
    second_value = f"second-{suffix}"
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO institution(institution_key,display_name,country_code)
                   VALUES (%s,'Shared test institution','ZZ') RETURNING id""",
                (first_key,),
            )
            first_id = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO institution(institution_key,display_name,country_code)
                   VALUES (%s,'Shared test institution','ZZ') RETURNING id""",
                (second_key,),
            )
            second_id = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO institution_identifier(institution_id,scheme,value)
                   VALUES (%s,'integration_test_a',%s),(%s,'integration_test_b',%s)""",
                (first_id, first_value, second_id, second_value),
            )

            identifiers = (
                ("integration_test_a", first_value),
                ("integration_test_b", second_value),
            )
            candidate_id = _institution(
                cur,
                "Shared test institution",
                country_code="ZZ",
                identifiers=identifiers,
            )
            repeated_candidate_id = _institution(
                cur,
                "Shared test institution",
                country_code="ZZ",
                identifiers=identifiers,
            )

            assert candidate_id not in {first_id, second_id}
            assert repeated_candidate_id == candidate_id
            cur.execute(
                """SELECT scheme,value,institution_id FROM institution_identifier
                   WHERE value IN (%s,%s) ORDER BY scheme""",
                (first_value, second_value),
            )
            assert cur.fetchall() == [
                ("integration_test_a", first_value, first_id),
                ("integration_test_b", second_value, second_id),
            ]
            cur.execute(
                """SELECT attributes->>'identity_status' FROM institution WHERE id=%s""",
                (candidate_id,),
            )
            assert cur.fetchone() == ("conflicting_identifiers",)
            # Links store stable institution keys rather than transient UUIDs.
            cur.execute("SELECT institution_key FROM institution WHERE id=%s", (candidate_id,))
            candidate_key = cur.fetchone()[0]
            cur.execute(
                """UPDATE identity_link SET decision='rejected'
                   WHERE left_type='institution' AND right_type='institution'
                     AND ((left_key=%s AND right_key=%s) OR (left_key=%s AND right_key=%s))""",
                (candidate_key, first_key, first_key, candidate_key),
            )
            assert cur.rowcount == 1
            assert (
                _institution(
                    cur,
                    "Shared test institution",
                    country_code="ZZ",
                    identifiers=identifiers,
                )
                == candidate_id
            )
            cur.execute(
                """SELECT decision FROM identity_link
                   WHERE left_type='institution' AND right_type='institution'
                     AND ((left_key=%s AND right_key=%s) OR (left_key=%s AND right_key=%s)
                       OR (left_key=%s AND right_key=%s) OR (left_key=%s AND right_key=%s))
                   ORDER BY decision""",
                (
                    candidate_key,
                    first_key,
                    first_key,
                    candidate_key,
                    candidate_key,
                    second_key,
                    second_key,
                    candidate_key,
                ),
            )
            assert cur.fetchall() == [("conflicting",), ("rejected",)]
        # Keep the regression isolated from the disposable database's baseline.
        conn.rollback()


@pytest.mark.integration
def test_cp2_import_rolls_back_all_rows_after_late_failure(tmp_path: Path) -> None:
    database_url = os.getenv("SCIENTRA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(
            "Set SCIENTRA_TEST_DATABASE_URL to a disposable database with migrations applied"
        )
    psycopg = pytest.importorskip("psycopg")
    from app.knowledge_graph import import_cp2_r4

    synthetic_root = tmp_path / "synthetic_cp2"
    for relative_path in CP2_FILES:
        path = synthetic_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    candidate_key = f"synthetic:rollback:{uuid4().hex}"
    (synthetic_root / "frozen_researcher_cohort.jsonl").write_text(
        json.dumps(
            {
                "candidate_id": candidate_key,
                "identity": {"exact_names": ["Synthetic Rollback Person"]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (synthetic_root / "temporal_evidence.jsonl").write_text(
        json.dumps(
            {
                "researcher_id": candidate_key,
                "record": {
                    "affiliation_history": [
                        {
                            "institution_name": "Synthetic Rollback Institute",
                            "publication_date": "not-a-date",
                            "source_url": "https://example.test/synthetic-publication",
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    with psycopg.connect(database_url) as conn:
        with pytest.raises(psycopg.Error):
            import_cp2_r4(conn, synthetic_root)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM researcher WHERE canonical_key=%s", (candidate_key,))
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT count(*) FROM ingestion_run WHERE source_root=%s",
                (str(synthetic_root.resolve()),),
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT count(*) FROM institution WHERE display_name='Synthetic Rollback Institute'"
            )
            assert cur.fetchone()[0] == 0

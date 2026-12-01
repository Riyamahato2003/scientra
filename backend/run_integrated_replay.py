"""Reproduce the offline CP2/CP4 Korvus HEX vertical slice."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg

from app.integrated_replay import run_integrated_replay
from app.knowledge_graph import import_cp2_r4, import_cp4
from app.knowledge_graph.persistence import persist_replay_assessments


def _parse_args() -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inputs",
        default=str(repo_root / "experiments/integration_inputs"),
        help="directory holding the frozen CP2-R4 and CP4 replay inputs",
    )
    parser.add_argument(
        "--brochure",
        required=True,
        help="local path to the official Korvus HEX Series PDF snapshot",
    )
    parser.add_argument(
        "--retrieved-at",
        required=True,
        help="timezone-aware retrieval timestamp for the provided brochure file",
    )
    parser.add_argument(
        "--output",
        default=str(repo_root / "experiments/integration_results/korvus_hex_vertical_slice.json"),
    )
    parser.add_argument(
        "--database-url",
        help=(
            "optional disposable PostgreSQL URL; applies migration 002 "
            "and imports both frozen datasets"
        ),
    )
    return parser.parse_args()


def _import_database(
    database_url: str, inputs: Path, repo_root: Path, replay_report: dict[str, object]
) -> dict[str, object]:
    migration = (repo_root / "database/migrations/002_scientific_intelligence.sql").read_text(
        encoding="utf-8"
    )
    with psycopg.connect(database_url) as conn:
        conn.execute(migration, prepare=False)
        cp2 = import_cp2_r4(conn, inputs / "cp2_r4")
        cp4 = import_cp4(conn, inputs / "cp4")
        persisted = persist_replay_assessments(conn, replay_report)
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT (SELECT count(*) FROM researcher),
                          (SELECT count(*) FROM publication),
                          (SELECT count(*) FROM product_model),
                          (SELECT count(*) FROM imported_artifact)"""
            )
            counts = cursor.fetchone()
    return {
        "cp2": cp2.model_dump(mode="json"),
        "cp4": cp4.model_dump(mode="json"),
        "persisted_replay_assessments": persisted,
        "database_counts_after_import": {
            "researchers": counts[0],
            "publications": counts[1],
            "product_models": counts[2],
            "archived_artifacts": counts[3],
        },
    }


def main() -> int:
    args = _parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    inputs = Path(args.inputs).resolve()
    report = run_integrated_replay(
        inputs_root=inputs,
        brochure_path=args.brochure,
        retrieved_at=args.retrieved_at,
        output_path=args.output,
    )
    if args.database_url:
        report["database_import"] = _import_database(args.database_url, inputs, repo_root, report)
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            {
                "output": str(Path(args.output).resolve()),
                "researcher_cases": len(report["researcher_cases"]),
                "methodology_regression_cases": len(report["methodology_regression_cases"]),
                "parameter_assessments": [
                    item["status"] for item in report["parameter_assessments"]
                ],
                "provider_calls": report["provider_calls"],
                "llm_calls": report["llm_calls"],
                "database_import": report.get("database_import"),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

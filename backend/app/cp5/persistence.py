"""Optional replay-only persistence using the existing match-assessment contract."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.cp5.evidence import Journal
from app.knowledge_graph.persistence import persist_scientific_replay_findings

KORVUS_SHA256 = "f93f837538fbc20f0f6cb7d8a2664471b058da5d65b80bad5099531fcc24de00"
KORVUS_URL = "https://korvustech.com/wp-content/uploads/2025/08/Korvus-Brochure-2025_LR.pdf"


def korvus_replay_persister(document: Path, source_url: str, journal: Journal, run_key: str):
    """Only persist against the pre-imported, matching frozen Korvus model.

    No migrations, imports, or database creation here. Never attach arbitrary
    manufacturer documents to a product key. The caller explicitly opts in.
    """
    if (
        source_url != KORVUS_URL
        or hashlib.sha256(document.read_bytes()).hexdigest() != KORVUS_SHA256
    ):
        raise ValueError("persistence requires the exact saved Korvus source and model binding")
    db = os.environ.get("SCIENTRA_CP5_TEST_DATABASE_URL", "")
    if not db:
        raise ValueError("SCIENTRA_CP5_TEST_DATABASE_URL is required")
    options = conninfo_to_dict(db)
    if options.get("host") not in {"127.0.0.1", "localhost", "::1"} or options.get("hostaddr"):
        raise ValueError("CP5 replay persistence requires an explicit loopback test database")

    def persist(accepted: list[dict[str, Any]], usage: dict[str, Any]) -> dict[str, Any]:
        findings = []
        for item in accepted:
            if item["status"] != "supported" or item["review"]["verdict"] != "supported":
                raise ValueError("unverified finding cannot enter the persistence port")
            c = item["candidate"]
            research = journal.evidence[item["evidence_ids"][0]]
            product = journal.evidence[item["evidence_ids"][1]]
            findings.append(
                {
                    "finding_id": item["finding_id"],
                    "candidate_id": c["candidate_id"],
                    "publication_key": c["work_id"],
                    "product_model_key": "prod-korvus-hex",
                    "scientific_relevance": item["relevance"],
                    "verification_status": "supported",
                    "source_evidence_id": research.evidence_id,
                    "source_evidence": {
                        "source_url": research.source_url,
                        "locator": research.locator,
                        "excerpt": item["quote"],
                        "retrieved_at": research.retrieved_at,
                        "directness": "saved_original_excerpt",
                        "route": research.route,
                    },
                    "product_evidence": {
                        "evidence_id": product.evidence_id,
                        "source_url": product.source_url,
                        "locator": product.locator,
                        "excerpt": item["capability"]["quote"],
                        "source_hash": product.source_hash,
                        "retrieved_at": product.retrieved_at,
                        "availability": item["capability"]["availability"],
                        "scope": item["capability"]["scope"],
                    },
                    "unknowns": item["unknowns"],
                }
            )
        with psycopg.connect(db, connect_timeout=5) as conn:
            return persist_scientific_replay_findings(
                conn,
                findings,
                run_key=run_key,
                resource_usage=usage,
            )

    return persist

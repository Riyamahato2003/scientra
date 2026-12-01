from __future__ import annotations

import json
from collections import Counter
from urllib.parse import urlparse

import pytest

from app.fixture_paths import historical_fixture_root

CP2_ROOT = historical_fixture_root() / "experiments/integration_inputs/cp2_r4"


def test_frozen_cp2_direct_methods_coverage_uses_unique_candidates_and_source_provenance() -> None:
    cohort_path = CP2_ROOT / "frozen_researcher_cohort.jsonl"
    if not CP2_ROOT.is_dir():
        pytest.skip("Retained CP2-R4 corpus unavailable; set SCIENTRA_HISTORICAL_FIXTURE_ROOT")
    cohort = [json.loads(line) for line in cohort_path.read_text().splitlines() if line.strip()]
    candidate_ids = {row["candidate_id"] for row in cohort}

    assert len(cohort) == 50
    assert len(candidate_ids) == 50

    candidate_evidence: dict[str, tuple[int, str]] = {}
    for row in cohort:
        provenance: set[str] = set()
        for evidence in row.get("evidence", []):
            if (
                evidence.get("category") != "full_methods_publication"
                or evidence.get("directness") != "direct"
            ):
                continue

            host = urlparse(evidence["source_url"]).hostname
            route = evidence.get("route")
            if host == "iopscience.iop.org" and route == "direct_pdf":
                provenance.add("publisher")
            elif host == "pmc.ncbi.nlm.nih.gov" and route == "official_repository_article":
                provenance.add("repository")
            else:
                raise AssertionError(
                    f"Unclassified direct Methods source for {row['candidate_id']}: {route} {host}"
                )

        if provenance:
            assert len(provenance) == 1
            candidate_evidence[row["candidate_id"]] = (
                row["rubric_class"],
                next(iter(provenance)),
            )

    by_class_and_source = Counter(candidate_evidence.values())
    assert by_class_and_source == Counter(
        {
            (1, "publisher"): 3,
            (1, "repository"): 3,
            (2, "publisher"): 2,
        }
    )
    assert len(candidate_evidence) == 8
    class_one_count = sum(
        count for (rubric_class, _), count in by_class_and_source.items() if rubric_class == 1
    )
    assert class_one_count == 6

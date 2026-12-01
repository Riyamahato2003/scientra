"""Frozen CP2-R4 adversarial regressions for CP5 replay retrieval.

These tests exercise only the local replay transport. They never contact
OpenAlex, Parallel, Codex App Server, or another external service.
"""

from __future__ import annotations

import json
import math
import os
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from app.cp5.evidence import Capability, Journal
from app.cp5.replay import ReplayDiscovery, rank, read_rows, tokens
from app.cp5.workflow import Plan
from app.discovery.models import SearchRequest
from app.fixture_paths import historical_fixture_root
from app.scientific_tools import search_institutions

DEFAULT_FIXTURE_ROOT = historical_fixture_root() / "experiments/integration_inputs/cp2_r4"
FIXTURE_ROOT = Path(os.environ.get("SCIENTRA_CP2_R4_FIXTURE_ROOT", DEFAULT_FIXTURE_ROOT))
HISTORICAL_PUBLICATION_QUERIES = (
    "magnetron sputtering thin films Indian researchers",
    "PVD thin film deposition perovskite India",
    "organic thin film evaporation OLED India",
)
DEPTHS = (20, 30, 40, 60)


def _fixture_root() -> Path:
    if not FIXTURE_ROOT.is_dir():
        reason = (
            "Frozen CP2-R4 fixtures unavailable; set SCIENTRA_CP2_R4_FIXTURE_ROOT "
            "to the read-only fixture directory."
        )
        if "SCIENTRA_CP2_R4_FIXTURE_ROOT" in os.environ:
            pytest.fail(reason)
        pytest.skip(reason)
    return FIXTURE_ROOT


def _plan(
    publication_queries: tuple[str, ...],
    institution_queries: tuple[str, ...] = ("plasma thin film materials",),
) -> Plan:
    return Plan(
        manufacturer="Saved fixture replay",
        family="physical vapor deposition",
        capabilities=(
            Capability(
                technology="thin-film deposition",
                scope="manufacturer document capability used only to construct the replay plan",
                availability="optional",
                evidence_id="ev:fixture-plan-only",
                quote="thin-film deposition using magnetron sputtering",
            ),
        ),
        publication_queries=publication_queries,
        institution_queries=institution_queries,
    )


def _eligible_works(discovery: ReplayDiscovery) -> list[dict[str, Any]]:
    return [
        work
        for work in discovery.works
        if any(
            institution.get("country_code") == "IN"
            for authorship in work.get("authorships", [])
            for institution in authorship.get("institutions", [])
        )
    ]


def _known_method_pairs(fixture_root: Path, works: list[dict[str, Any]]) -> set[tuple[str, str]]:
    by_work = {work["work_id"]: work for work in works if work.get("work_id")}
    pairs: set[tuple[str, str]] = set()
    for person in read_rows(fixture_root / "frozen_researcher_cohort.jsonl"):
        author_ids = set(person.get("identity", {}).get("bibliographic_ids", []))
        for record in person.get("publication_records", []):
            if (
                record.get("is_review")
                or not record.get("full_method_excerpt")
                or not record.get("byline_attribution_basis")
                or record.get("source_title_match") is False
            ):
                continue
            work_id = record.get("work_id")
            work = by_work.get(work_id)
            if not work:
                continue
            author = next(
                (
                    item
                    for item in work.get("authorships", [])
                    if item.get("author_id") in author_ids
                    and item.get("name")
                    and tokens(item["name"]) == tokens(record.get("byline_name") or "")
                ),
                None,
            )
            if author:
                pairs.add((work_id, author["author_id"]))
    return pairs


def _depth_metrics(discovery: ReplayDiscovery, fixture_root: Path) -> dict[int, dict[str, int]]:
    eligible = _eligible_works(discovery)
    known_pairs = _known_method_pairs(fixture_root, eligible)
    metrics: dict[int, dict[str, int]] = {}
    for depth in DEPTHS:
        query_results = [
            rank(
                query,
                eligible,
                lambda work: (work.get("title") or "") + " " + (work.get("abstract") or ""),
            )[:depth]
            for query in HISTORICAL_PUBLICATION_QUERIES
        ]
        retrieved = [work for results in query_results for work in results]
        retrieved_ids = {work.get("work_id") for work in retrieved}
        author_ids = {
            author.get("author_id")
            for work in retrieved
            for author in work.get("authorships", [])
            if author.get("author_id")
        }
        institution_ids = {
            institution.get("id") or institution.get("display_name")
            for work in retrieved
            for author in work.get("authorships", [])
            for institution in author.get("institutions", [])
            if institution.get("country_code") == "IN"
            and (institution.get("id") or institution.get("display_name"))
        }
        matched_pairs = {pair for pair in known_pairs if pair[0] in retrieved_ids}
        metrics[depth] = {
            "screened_hit_rows": len(retrieved),
            "unique_works": len(retrieved_ids),
            "unique_people": len(author_ids),
            "unique_indian_institutions": len(institution_ids),
            "saved_evidence_claim_pairs": len(matched_pairs),
            "saved_evidence_work_coverage": len({work_id for work_id, _ in matched_pairs}),
        }
    return metrics


def _weighted_rank(
    query: str, rows: list[dict[str, Any]], *, title_weight: int
) -> list[dict[str, Any]]:
    query_tokens = tokens(query)
    token_sets = [
        tokens(" ".join((row.get("title") or "", row.get("abstract") or ""))) for row in rows
    ]
    document_frequency = Counter(token for row_tokens in token_sets for token in row_tokens)
    document_count = max(1, len(rows))
    scored = []
    for index, (row, row_tokens) in enumerate(zip(rows, token_sets, strict=True)):
        overlap = query_tokens & row_tokens
        if not overlap:
            continue
        idf_score = sum(
            math.log((document_count + 1) / (document_frequency[token] + 1)) + 1
            for token in overlap
        )
        title_overlap = len(query_tokens & tokens(row.get("title") or ""))
        scored.append((idf_score + title_weight * title_overlap, index, row))
    return [row for _score, _index, row in sorted(scored, key=lambda item: (-item[0], item[1]))]


def test_parallel_replay_handles_frozen_list_claim_and_keeps_evidence_verbatim(
    tmp_path: Path,
) -> None:
    fixture_root = _fixture_root()
    discovery = ReplayDiscovery(fixture_root)
    source_person = next(
        person for person in discovery.people if person.get("name") == "Sankar Moni Borah"
    )
    list_claim = next(
        claim for claim in source_person["research_claims"] if isinstance(claim.get("value"), list)
    )
    expected_excerpts = {
        claim["evidence"]["excerpt"]
        for claim in source_person["research_claims"]
        if claim.get("evidence", {}).get("route")
        in {"direct", "direct_pdf", "official_repository_article"}
    }
    assert list_claim["value"] == [
        "Plasma Physics",
        "Thin film deposition",
        "Material Science",
    ]
    assert expected_excerpts

    # Isolate the real frozen list-valued claim while retaining its original
    # source excerpts and the normal provider/client/journal path. Add null and
    # nested malformed ranking-only values in memory; they reuse the actual
    # source evidence and are never written back to the frozen fixture.
    test_person = deepcopy(source_person)
    list_evidence = deepcopy(list_claim["evidence"])
    test_person["research_claims"].extend(
        [
            {"value": None, "evidence": deepcopy(list_evidence)},
            {"value": {"topics": ["thin films", None]}, "evidence": deepcopy(list_evidence)},
        ]
    )
    discovery.people = [test_person]
    institution_search = search_institutions(
        SearchRequest(
            objective="Find a named researcher with attributable evidence of thin-film work.",
            search_queries=("plasma thin film materials",),
            mode="fast",
        ),
        discovery.parallel,
    )
    assert institution_search.status == "succeeded", (
        "the saved list/null/nested claim values should not break offline Parallel ranking: "
        f"{institution_search.error.code if institution_search.error else 'unknown'} "
        f"{institution_search.error.message if institution_search.error else ''}"
    )
    assert institution_search.data is not None
    sankar_hits = [
        hit
        for hit in institution_search.data.hits
        if hit.url == source_person["identity_evidence"]["source_url"]
    ]
    assert sankar_hits
    assert any(
        all(topic in excerpt for topic in list_claim["value"])
        for hit in sankar_hits
        for excerpt in hit.excerpts
    ), "list-valued ranking claims should become safe string excerpts, not disappear"

    journal = Journal(tmp_path / "a1-replay")
    cases = discovery.discover(
        _plan((HISTORICAL_PUBLICATION_QUERIES[0],)),
        journal,
    )

    sankar_cases = [case for case in cases if case.name == "Sankar Moni Borah"]
    actual_excerpts = {
        evidence.text
        for case in sankar_cases
        for evidence in case.evidence
        if evidence.source_kind == "institution_profile"
    }
    assert sankar_cases, "the list-valued saved claim should not break Parallel replay ranking"
    assert expected_excerpts <= actual_excerpts, (
        "provider-safe search text may be normalized, but retained source evidence must remain "
        "the exact frozen excerpt"
    )


def test_publication_replay_depth_covers_saved_methods_and_reports_diversity(
    tmp_path: Path,
) -> None:
    fixture_root = _fixture_root()
    discovery = ReplayDiscovery(fixture_root)
    # Keep this comparison on the publication lane. A1 separately exercises
    # the frozen institution profile and the Parallel claim serializer.
    discovery.people = []

    metrics = _depth_metrics(discovery, fixture_root)
    print("A2 frozen retrieval metrics:", json.dumps(metrics, sort_keys=True))
    assert metrics == {
        20: {
            "screened_hit_rows": 60,
            "unique_works": 40,
            "unique_people": 196,
            "unique_indian_institutions": 56,
            "saved_evidence_claim_pairs": 3,
            "saved_evidence_work_coverage": 1,
        },
        30: {
            "screened_hit_rows": 90,
            "unique_works": 56,
            "unique_people": 259,
            "unique_indian_institutions": 69,
            "saved_evidence_claim_pairs": 8,
            "saved_evidence_work_coverage": 3,
        },
        40: {
            "screened_hit_rows": 120,
            "unique_works": 72,
            "unique_people": 322,
            "unique_indian_institutions": 81,
            "saved_evidence_claim_pairs": 8,
            "saved_evidence_work_coverage": 3,
        },
        60: {
            "screened_hit_rows": 180,
            "unique_works": 91,
            "unique_people": 381,
            "unique_indian_institutions": 94,
            "saved_evidence_claim_pairs": 8,
            "saved_evidence_work_coverage": 3,
        },
    }

    journal = Journal(tmp_path / "a2-replay")
    cases = discovery.discover(
        _plan(HISTORICAL_PUBLICATION_QUERIES),
        journal,
    )
    actual_queries = [call["query"] for call in discovery.calls if call["provider"] == "openalex"]
    actual_work_ids = {
        case.work_id for case in cases if case.lane == "publication" and case.work_id
    }
    known_work_ids = {
        work_id for work_id, _ in _known_method_pairs(fixture_root, _eligible_works(discovery))
    }
    assert actual_queries == list(HISTORICAL_PUBLICATION_QUERIES)
    assert actual_work_ids == known_work_ids, (
        "with the same historical query set, the replay must reach the three saved "
        "method-supported works by increasing retrieval depth; this is a frozen-corpus "
        "regression, not a recall claim for unseen science"
    )


def test_weighted_ranking_variants_are_reported_separately_from_baseline() -> None:
    fixture_root = _fixture_root()
    discovery = ReplayDiscovery(fixture_root)
    discovery.people = []
    eligible = _eligible_works(discovery)
    known_pairs = _known_method_pairs(fixture_root, eligible)
    output = {}
    for title_weight in (1, 3):
        for depth in (20, 30):
            query_results = [
                _weighted_rank(query, eligible, title_weight=title_weight)[:depth]
                for query in HISTORICAL_PUBLICATION_QUERIES
            ]
            retrieved = [work for results in query_results for work in results]
            retrieved_ids = {work.get("work_id") for work in retrieved}
            matched = {pair for pair in known_pairs if pair[0] in retrieved_ids}
            output[f"title_weight_{title_weight}_k{depth}"] = {
                "screened_hit_rows": len(retrieved),
                "unique_works": len(retrieved_ids),
                "saved_evidence_work_coverage": len({work_id for work_id, _ in matched}),
                "saved_evidence_claim_pairs": len(matched),
            }
    print("A2 weighted ranking variants:", json.dumps(output, sort_keys=True))
    assert output == {
        "title_weight_1_k20": {
            "screened_hit_rows": 60,
            "unique_works": 47,
            "saved_evidence_work_coverage": 2,
            "saved_evidence_claim_pairs": 6,
        },
        "title_weight_1_k30": {
            "screened_hit_rows": 90,
            "unique_works": 63,
            "saved_evidence_work_coverage": 3,
            "saved_evidence_claim_pairs": 8,
        },
        "title_weight_3_k20": {
            "screened_hit_rows": 60,
            "unique_works": 45,
            "saved_evidence_work_coverage": 2,
            "saved_evidence_claim_pairs": 6,
        },
        "title_weight_3_k30": {
            "screened_hit_rows": 90,
            "unique_works": 64,
            "saved_evidence_work_coverage": 2,
            "saved_evidence_claim_pairs": 6,
        },
    }

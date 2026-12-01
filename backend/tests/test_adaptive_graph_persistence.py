"""Disposable PostgreSQL tests using synthetic offline adaptive journals only."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import Connection

from app.cp5.evidence import Journal, canonical, key
from app.knowledge_graph.adaptive_persistence import load_adaptive_run, persist_adaptive_run

_TABLES = (
    "ingestion_run",
    "imported_artifact",
    "researcher",
    "researcher_identifier",
    "institution",
    "affiliation",
    "publication",
    "authorship",
    "research_method",
    "funding_observation",
    "equipment_listing",
    "claim",
    "evidence",
    "claim_evidence",
    "verification",
    "match_assessment",
)
_TEST_DATABASES = "SCIENTRA_TEST_DATABASE_URL"
_NAME = "Test Example Researcher"
_OLD_INSTITUTION = "Synthetic Institute One"
_NEW_INSTITUTION = "Synthetic Institute Two"
_TITLE = "Synthetic Article About Fixture Materials"
_METHOD = "Fixture spectroscopy"
_DEFAULT_ORCID = "fixture-default"
_DOI = "10.1038/s41598-024-62192-y"


def _test_orcid(path: Path) -> str:
    # Reuse a valid-format synthetic identifier inside one test, isolating separate test runs.
    number = int(hashlib.sha256(str(path).encode()).hexdigest()[:12], 16)
    digits = f"{number % 10**15:015d}"
    total = 0
    for digit in digits:
        total = (total + int(digit)) * 2
    check = (12 - total % 11) % 11
    digits += str(check) if check < 10 else "X"
    return "-".join(digits[pos : pos + 4] for pos in range(0, 16, 4))


@pytest.fixture()
def conn() -> Iterator[Connection]:
    url = os.getenv(_TEST_DATABASES)
    if not url:
        pytest.skip("Set SCIENTRA_TEST_DATABASE_URL to a disposable migrated PostgreSQL database")
    with psycopg.connect(url, autocommit=True) as connection:
        yield connection


def _count(conn: Connection) -> tuple[int, ...]:
    return tuple(conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in _TABLES)


def _source(
    journal: Journal,
    name: str,
    text: str,
    *,
    direct: bool = True,
    url: str | None = None,
) -> dict[str, str]:
    digest = hashlib.sha256(text.encode()).hexdigest()
    namespace = hashlib.sha256(str(journal.path).encode()).hexdigest()[:16]
    fields = {
        "url": url or f"https://fixture.example/{namespace}/{name}",
        "route": "direct_public_source" if direct else "fixture_provider_text",
        "locator": "HTML block: synthetic fixture",
        "retrieved_at": "2026-11-04T05:10:00+00:00",
        "text": text,
        "retained_sha256": digest,
        "original_sha256": digest if direct else None,
        "truncated": False,
        "original_length": len(text),
    }
    identifier = key("source", fields)
    journal.event("web_source", {"source_id": identifier, **fields})
    return {"source_id": identifier, "quote": text}


def _source_url(path: Path, name: str) -> str:
    namespace = hashlib.sha256(str(path).encode()).hexdigest()[:16]
    return f"https://fixture.example/{namespace}/{name}"


def _read(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    result = json.loads((path / "result.json").read_text())
    events = [json.loads(line) for line in (path / "events.jsonl").read_text().splitlines()]
    return result, events


def _rehash(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    previous = "0" * 64
    rebuilt = []
    for sequence, event in enumerate(events, start=1):
        body = {
            **{field: value for field, value in event.items() if field != "event_hash"},
            "sequence": sequence,
            "previous_hash": previous,
        }
        digest = hashlib.sha256(canonical(body).encode()).hexdigest()
        rebuilt.append({**body, "event_hash": digest})
        previous = digest
    return rebuilt


def _new_run(
    path: Path,
    *,
    current_institution: str = _NEW_INSTITUTION,
    stable_orcid: str | None = _DEFAULT_ORCID,
    openalex: str | None = None,
    conflict: bool = False,
    missing_method_quote: bool = False,
    independent_validation: bool = True,
    contradictory_publication_affiliation: bool = False,
    repeat_followup_url: bool = False,
    byline_url: str | None = None,
    byline_text: str | None = None,
    byline_claim_quote: str | None = None,
    byline_doi: str | None = _DOI,
    candidate_name: str = _NAME,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    journal = Journal(path)
    fixture_token = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    byline_source_url = byline_url or (
        f"https://doi.org/{byline_doi}?fixture={fixture_token}"
        if byline_doi
        else "https://arxiv.org/pdf/2001.08974"
    )
    default_byline = (
        f"{_TITLE}. Authors: {candidate_name} and Collaborator Example. "
        f"Affiliation: {_OLD_INSTITUTION}." + (f" DOI: {byline_doi}" if byline_doi else "")
    )
    byline = _source(
        journal,
        "publication",
        byline_text or default_byline,
        url=byline_source_url,
    )
    identity_quote = byline_claim_quote or byline["quote"]
    method = (
        byline
        if not byline_doi
        else _source(
            journal,
            "method",
            f"{_TITLE}. DOI: {_DOI}. Methods: {_METHOD} was performed.",
        )
    )
    affiliation = _source(
        journal,
        current_institution.replace(" ", "-"),
        f"2026-11-01: {candidate_name} is a faculty member of {current_institution}.",
    )
    unrelated = _source(
        journal,
        "unverified",
        f"Unreviewed provider snippet concerning {candidate_name} and possible laboratory needs.",
        direct=False,
    )
    funding = _source(
        journal,
        "funding",
        f"{current_institution} lists the independently verified project funding record.",
    )
    equipment = _source(
        journal,
        "equipment",
        f"{current_institution} lists a facility-owned system for demonstration experiments.",
    )
    publication = {"title": _TITLE, "doi": byline_doi}
    claims = [
        {
            "kind": "research_identity",
            "statement": "Candidate is listed as an author in the synthetic article byline.",
            "citation": {**byline, "quote": identity_quote},
            "publication": publication,
            "identity_basis": "publication_byline",
            "source_year": 2025,
        },
        {
            "kind": "publication_affiliation",
            "statement": "Candidate was affiliated with the old institution at publication.",
            "institution": _OLD_INSTITUTION,
            "citation": byline,
            "publication": publication,
            "source_year": 2025,
        },
        {
            "kind": "performed_method",
            "statement": "Study reports the method was performed.",
            "citation": {**method, "quote": "The absent direct-source excerpt."}
            if missing_method_quote
            else method,
            "publication": {**publication, "method": _METHOD},
        },
        {
            "kind": "current_affiliation",
            "statement": "The current faculty notice names a different institution.",
            "institution": current_institution,
            "citation": affiliation,
            "source_date": "2026-11-01",
        },
        {
            "kind": "equipment_requirement",
            "statement": "An unverified provider hinted at a possible equipment need.",
            "citation": unrelated,
        },
        {
            "kind": "procurement_signal",
            "statement": "A restricted source leaves the proposition unresolved.",
            "citation": {"source_id": "unavailable", "quote": "A missing source quote."},
        },
        {
            "kind": "funding",
            "statement": "An institutional source lists a funding record.",
            "institution": current_institution,
            "citation": funding,
        },
        {
            "kind": "equipment_listing",
            "statement": "An institutional source lists equipment.",
            "institution": current_institution,
            "citation": equipment,
        },
    ]
    verdicts = [
        "supported",
        "supported",
        "supported",
        "supported",
        "supported",
        "unresolved",
        "supported",
        "supported",
    ]
    if conflict:
        other = _source(
            journal,
            "contradiction",
            f"Correction for {_TITLE}. The referenced researcher was incorrectly attributed.",
        )
        claims.append(
            {
                "kind": "research_identity",
                "statement": "The byline attribution is disputed.",
                "citation": other,
            }
        )
        verdicts.append("contradicted")
    if contradictory_publication_affiliation:
        verdicts[1] = "contradicted"
    identities = []
    if stable_orcid == _DEFAULT_ORCID:
        stable_orcid = _test_orcid(path.parent)
    if stable_orcid:
        identity = _source(journal, "identity", f"Name: {candidate_name}. ORCID: {stable_orcid}.")
        identities = [{"scheme": "orcid", "value": stable_orcid, "citation": identity}]
    if openalex:
        identity = _source(journal, "openalex", f"Name: {candidate_name}. OpenAlex: {openalex}.")
        identities.append({"scheme": "openalex", "value": openalex, "citation": identity})
    identifier = uuid4().hex
    candidate = {
        "lead_id": identifier,
        "name": candidate_name,
        "institution": current_institution,
        "capability_index": 0,
        "relevance": "direct_relevance",
        "rationale": "Synthetic fixture for offline graph relationship checks.",
        "claims": claims,
        "unresolved": ["Restricted source"],
        "unresolved_sources": [
            {"url": "https://fixture.example/unavailable", "status": "source_denied"}
        ],
    }
    journal.event("lead_candidate", candidate)
    if repeat_followup_url:
        duplicate_text = f"{byline['quote']} A second retained capture."
        duplicate_fields = {
            "url": byline_source_url,
            "route": "direct_public_source",
            "locator": "second synthetic capture",
            "retrieved_at": "2026-11-04T06:10:00+00:00",
            "text": duplicate_text,
            "retained_sha256": hashlib.sha256(duplicate_text.encode()).hexdigest(),
            "original_sha256": hashlib.sha256(duplicate_text.encode()).hexdigest(),
            "truncated": False,
            "original_length": len(duplicate_text),
        }
        journal.event(
            "web_source",
            {"source_id": key("source", duplicate_fields), **duplicate_fields},
        )
    source_urls = {
        byline["source_id"]: byline_source_url,
        method["source_id"]: (byline_source_url if not byline_doi else _source_url(path, "method")),
        affiliation["source_id"]: _source_url(path, current_institution.replace(" ", "-")),
        funding["source_id"]: _source_url(path, "funding"),
        equipment["source_id"]: _source_url(path, "equipment"),
    }
    followup = (
        ((byline, "publication"),)
        if independent_validation and not byline_doi
        else ((byline, "publication"), (method, "method"))
        if independent_validation
        else ()
    )
    for citation, _source_name in followup:
        journal.event(
            "independent_candidate_source",
            {
                "lead_id": identifier,
                "source_id": citation["source_id"],
                "validation_round": 1,
                "url": source_urls[citation["source_id"]],
            },
        )
    claim_ids = [key("lead-claim", {"lead_id": identifier, "claim": claim}) for claim in claims]
    independent_source_ids = [citation["source_id"] for citation, _ in followup]
    source_texts = {
        byline["source_id"]: byline["quote"],
        method["source_id"]: method["quote"],
        affiliation["source_id"]: affiliation["quote"],
        funding["source_id"]: funding["quote"],
        equipment["source_id"]: equipment["quote"],
    }
    material_kinds = {
        "research_identity",
        "publication_affiliation",
        "current_affiliation",
        "performed_method",
    }
    independently_supported_claim_ids = [
        claim_id
        for claim_id, claim, verdict in zip(claim_ids, claims, verdicts, strict=True)
        if claim["kind"] in material_kinds
        and claim["citation"]["source_id"] in independent_source_ids
        and verdict == "supported"
        and claim["citation"]["quote"] in source_texts.get(claim["citation"]["source_id"], "")
    ]
    supported_direct_urls = {
        source_urls[claim["citation"]["source_id"]]
        for claim, verdict in zip(claims, verdicts, strict=True)
        if verdict == "supported"
        and claim["citation"]["source_id"] in source_urls
        and claim["citation"]["quote"] in source_texts[claim["citation"]["source_id"]]
    }
    independent_direct_urls = {
        source_urls[claim["citation"]["source_id"]]
        for claim, verdict in zip(claims, verdicts, strict=True)
        if verdict == "supported"
        and claim["kind"] in material_kinds
        and claim["citation"]["source_id"] in independent_source_ids
        and claim["citation"]["quote"] in source_texts.get(claim["citation"]["source_id"], "")
    }
    reviewed = {
        **candidate,
        "review": {
            "lead_id": identifier,
            "claim_verdicts": verdicts,
            "rationale": "Synthetic fixture adjudication for offline graph checks.",
            "identity_supported": not conflict,
            "institution_supported": True,
            "capability_supported": True,
            "scientific_relevance_supported": True,
        },
        "researcher_identity": "contradicted" if conflict else "supported",
        "scientific_relevance": "supported",
        "publication_affiliation": (
            "contradicted" if contradictory_publication_affiliation else "supported"
        ),
        "current_affiliation_assessment": "supported",
        "research_currency": "unresolved",
        "commercial_demand": "unresolved",
        "verified_researcher_identifiers": identities,
        "claim_ids": claim_ids,
        "independent_validation_policy": "fresh-direct-material-claim-v1",
        "independent_followup_source_ids": independent_source_ids,
        "independently_supported_claim_ids": independently_supported_claim_ids,
        "independent_validation_satisfied": bool(independently_supported_claim_ids),
        "independent_direct_document_count": len(independent_direct_urls),
        "supported_direct_document_count": len(supported_direct_urls),
        "commercial_qualification": "L4",
        "qualification": {
            "account_id": "synthetic-fixture-account",
            "product_id": "synthetic-fixture-product",
            "level": "L4",
            "evidence_ids": ["synthetic-fixture-evidence"],
            "signal_ids": ["synthetic-fixture-signal"],
            "explanation": "Synthetic qualification payload for persistence boundary coverage.",
            "procurement_eligibility": "unknown",
            "bid_ready": False,
            "unknowns": ["synthetic-only fixture"],
            "next_action": "Review synthetic fixture data.",
        },
        "disposition": "withheld" if conflict else "supported_scientific_candidate",
    }
    journal.event("independent_lead_review", reviewed)
    source_events = [
        json.loads(line) for line in (journal.path / "events.jsonl").read_text().splitlines()
    ]
    source_rows = [event["data"] for event in source_events if event["kind"] == "web_source"]
    journal.report(
        {
            "status": "no_supported_leads" if conflict else "partial_supported",
            "engine": "hermes_inspired_adaptive",
            "mode": "synthetic_offline",
            "research_planner": "structured",
            "source_evidence": {
                source["source_id"]: {
                    field: value
                    for field, value in source.items()
                    if field not in {"source_id", "text"}
                }
                for source in source_rows
            },
            "supported": [] if conflict else [reviewed],
            "withheld": [reviewed] if conflict else [],
            "as_of": "2026-11-29",
        }
    )
    return _read(path)


@pytest.mark.integration
def test_adaptive_receipt_replay_and_fresh_connection(conn: Connection, tmp_path: Path) -> None:
    path = tmp_path / "retained"
    result, events = _new_run(path)
    run_id = uuid4().hex
    before = _count(conn)
    receipt = persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    after = _count(conn)
    assert receipt["status"] == "partial_supported"
    assert receipt["candidate_count"] == 1 and receipt["claim_count"] == 8
    assert receipt["evidence_count"] == 7
    assert receipt["replayed"] is False
    assert receipt["journal_head_sha256"] == events[-1]["event_hash"]
    assert after[0] - before[0] == 1
    assert after[1] - before[1] == 1
    assert after[10] - before[10] == 1
    assert after[11] - before[11] == 8
    assert after[12] - before[12] == 8  # seven claim citations plus identifier citation
    assert after[14] - before[14] == 8

    # A fresh connection reads the same report after the file directory is away.
    path.rename(tmp_path / "moved")
    with psycopg.connect(os.environ[_TEST_DATABASES]) as restart:
        saved = load_adaptive_run(restart, run_id)
        assert saved == {"receipt": receipt, "result": result}
    reconstructed, retained_events = _read(tmp_path / "moved")
    replay = persist_adaptive_run(
        conn, run_id=run_id, result=reconstructed, events=iter(retained_events)
    )
    assert replay == {**receipt, "replayed": True}
    assert after == _count(conn)

    with pytest.raises(ValueError, match="different artifacts"):
        persist_adaptive_run(conn, run_id=run_id, result={**result, "extra": True}, events=events)
    assert after == _count(conn)


@pytest.mark.integration
def test_adaptive_graph_preserves_relationships_and_evidence_boundaries(
    conn: Connection, tmp_path: Path
) -> None:
    source_title = _TITLE.replace("Materials", "\u00ad Materials")
    byline_text = (
        f"{source_title}. Authors: {_NAME} and Collaborator Example. "
        f"Affiliation: {_OLD_INSTITUTION}. DOI: {_DOI}"
    )
    result, events = _new_run(
        tmp_path / "graph",
        byline_url="https://www.nature.com/articles/s41598-024-62192-y.pdf?fixture=graph",
        byline_text=byline_text,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assess = key("adaptive-assessment", [run_id, lead["lead_id"]])
    model = conn.execute(
        """SELECT researcher_id, publication_id, replay_only, scientific_relevance,
                  commercial_qualification,unknowns->>'commercial_qualification',
                  unknowns->'qualification'
           FROM match_assessment WHERE assessment_key=%s""",
        (assess,),
    ).fetchone()
    (
        researcher_id,
        publication_id,
        replay,
        science,
        commercial,
        qualification_level,
        qualification,
    ) = model
    assert replay and science == "direct_relevance" and commercial == "unknown"
    assert qualification_level == "L4"
    assert qualification["level"] == "L4"
    assert conn.execute(
        """SELECT author_name FROM authorship WHERE publication_id=%s AND researcher_id=%s""",
        (publication_id, researcher_id),
    ).fetchone() == (_NAME,)
    assert {
        (row[0], row[1])
        for row in conn.execute(
            """SELECT experimental_role, attribution FROM research_method
               WHERE publication_id=%s""",
            (publication_id,),
        )
    } == {("performed", "study_level_only")}
    affiliations = conn.execute(
        """SELECT i.display_name, a.temporal_scope, a.valid_from, a.valid_to,
                  e.source_date::text,e.source_date_precision,e.locator,e.retrieved_at::text,
                  e.provenance->>'source_year'
             FROM affiliation a JOIN institution i ON i.id=a.institution_id
             JOIN evidence e ON e.id=a.evidence_id WHERE a.researcher_id=%s""",
        (researcher_id,),
    ).fetchall()
    assert {row[:7] for row in affiliations} == {
        (
            _OLD_INSTITUTION,
            "publication_time",
            None,
            None,
            None,
            "year",
            "HTML block: synthetic fixture",
        ),
        (
            _NEW_INSTITUTION,
            "current",
            None,
            None,
            "2026-11-01",
            "day",
            "HTML block: synthetic fixture",
        ),
    }

    expected_retrieval = datetime(2026, 11, 4, 5, 10, tzinfo=UTC)
    assert all(datetime.fromisoformat(row[7]) == expected_retrieval for row in affiliations)
    assert {row[8] for row in affiliations} == {"2025", None}

    claims = conn.execute(
        """SELECT c.predicate, c.state, v.decision, ce.support_role
           FROM claim c JOIN verification v ON c.id=v.claim_id
           LEFT JOIN claim_evidence ce ON ce.claim_id=c.id WHERE c.subject_id=%s""",
        (researcher_id,),
    ).fetchall()
    assert ("equipment_requirement", "insufficient_evidence", "unresolved", "context") in claims
    assert ("procurement_signal", "insufficient_evidence", "unresolved", None) in claims

    assert conn.execute(
        """SELECT status,amount,equipment_allocation FROM funding_observation f
           JOIN evidence e ON f.evidence_id=e.id
           WHERE e.id IN (SELECT (jsonb_array_elements_text(evidence_set))::uuid
                 FROM match_assessment WHERE assessment_key=%s)""",
        (assess,),
    ).fetchone() == ("documented_observation", None, None)
    assert conn.execute(
        """SELECT manufacturer,model,installation_date,attributes->>'operating_status'
           FROM equipment_listing l JOIN evidence e ON l.evidence_id=e.id
           WHERE e.id IN (SELECT (jsonb_array_elements_text(evidence_set))::uuid
                 FROM match_assessment WHERE assessment_key=%s)""",
        (assess,),
    ).fetchone() == (None, None, None, "unknown")


@pytest.mark.integration
def test_canonical_arxiv_work_locator_persists_authorship_without_doi(
    conn: Connection, tmp_path: Path
) -> None:
    header_quote = f"{_TITLE}\nAuthors: {_NAME}, Collaborator Example."
    result, events = _new_run(
        tmp_path / "arxiv-byline",
        byline_url="https://arxiv.org/pdf/2001.08974",
        byline_text=f"{header_quote}\nMethods: {_METHOD} was performed.",
        byline_claim_quote=header_quote,
        byline_doi=None,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT doi FROM publication WHERE id=%s", (publication_id,)
    ).fetchone() == (None,)
    assert conn.execute(
        "SELECT author_name FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (_NAME,)


@pytest.mark.integration
def test_profile_quote_with_byline_basis_does_not_persist_authorship(
    conn: Connection, tmp_path: Path
) -> None:
    profile_sentence = f"Faculty profile for {_NAME}: studies fixture spectroscopy."
    profile_text = f"{_TITLE}. DOI: {_DOI}. Authors: {profile_sentence}"
    result, events = _new_run(
        tmp_path / "profile-byline-negative",
        byline_url=f"https://attacker.example/articles/{_DOI.split('/', 1)[1]}",
        byline_text=profile_text,
        byline_claim_quote=profile_sentence,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
def test_separate_byline_quote_does_not_join_title_and_doi_from_same_page(
    conn: Connection, tmp_path: Path
) -> None:
    byline = f"Authors: {_NAME} and Collaborator Example."
    result, events = _new_run(
        tmp_path / "unbound-byline-quote",
        byline_claim_quote=byline,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
@pytest.mark.parametrize(
    "case",
    [
        "References",
        "References (continued)",
        "I. References",
        "List of References",
        "Cited References",
        "Citations",
        "Cited by",
        "Works consulted",
        "Cited literature",
        "Literature",
        "Related work",
        "Selected works",
        "Related articles card",
        "Related articles abstract card",
        "Related articles long structured abstract card",
        "Similar articles card",
        "Related content card",
        "Recommended reading card",
        "Suggested reading card",
        "Related publications card",
        "unlabeled prose",
        "DOI inside affiliation",
        "DOI label inside affiliation",
        "second paper title",
        "cropped reference DOI",
        "cropped reference arXiv",
    ],
)
def test_unrelated_blocks_do_not_bind_title_and_doi_to_article_byline(
    conn: Connection, tmp_path: Path, case: str
) -> None:
    byline_url = None
    byline_doi = _DOI
    byline_claim_quote = None
    if case == "DOI inside affiliation":
        reference_quote = (
            f"{_TITLE}\n"
            f"Authors: {_NAME} and Collaborator Example.\n"
            f"Affiliations: Department of Physics, Example University, {_DOI}"
        )
    elif case == "DOI label inside affiliation":
        reference_quote = (
            f"{_TITLE}\n"
            f"Authors: {_NAME} and Collaborator Example.\n"
            f"Affiliations: Department of Physics, DOI: {_DOI}"
        )
    elif case == "second paper title":
        reference_quote = (
            f"{_TITLE}\n"
            f"Authors: {_NAME} and Collaborator Example.\n"
            "Affiliations: Example University\n"
            f"Other paper title.\nDOI: {_DOI}"
        )
    elif case == "unlabeled prose":
        reference_quote = (
            f"{_TITLE} was cited in an unrelated article. "
            f"Authors: {_NAME} and Collaborator Example. "
            f"This page also discusses other studies. DOI: {_DOI}"
        )
    elif case == "cropped reference DOI":
        byline_claim_quote = f"{_TITLE}\nAuthors: {_NAME} and Collaborator Example.\nDOI: {_DOI}"
        reference_quote = f"References\n{byline_claim_quote}"
    elif case == "cropped reference arXiv":
        byline_url = "https://arxiv.org/pdf/2001.08974"
        byline_doi = None
        byline_claim_quote = f"{_TITLE}\nAuthors: {_NAME} and Collaborator Example."
        reference_quote = f"References\n{byline_claim_quote}\nMethods: {_METHOD} was performed."
    elif case in {
        "References",
        "References (continued)",
        "I. References",
        "List of References",
        "Cited References",
        "Citations",
        "Cited by",
        "Works consulted",
        "Cited literature",
        "Literature",
        "Related work",
        "Selected works",
    }:
        byline_claim_quote = f"{_TITLE}\nAuthors: {_NAME} and Collaborator Example.\nDOI: {_DOI}"
        reference_quote = f"{case}\n{byline_claim_quote}"
    elif case.endswith(" card"):
        byline_url = "https://www.nature.com/articles/parent-article-2025"
        byline_claim_quote = f"{_TITLE}\nAuthors: {_NAME} and Collaborator Example.\nDOI: {_DOI}"
        heading = case.replace(" long structured abstract card", "")
        heading = heading.replace(" abstract card", "").removesuffix(" card")
        reference_quote = f"{heading}\nOther paper title\n{byline_claim_quote}"
        if "long structured abstract card" in case:
            reference_quote += "\nAbstract\nA recommended summary.\nMethods\n"
            reference_quote += "Sputtering was applied across glass and silicon samples. " * 8
        elif "abstract card" in case:
            reference_quote += "\nAbstract\nA recommended work summary."
    else:
        reference_quote = (
            f"Authors: {_NAME} and Collaborator Example.\n{case}: {_TITLE}. DOI: {_DOI}"
        )
    result, events = _new_run(
        tmp_path / "separate-reference-block",
        byline_url=byline_url,
        byline_text=reference_quote,
        byline_claim_quote=byline_claim_quote or reference_quote,
        byline_doi=byline_doi,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
def test_related_articles_navigation_before_header_keeps_authorship(
    conn: Connection, tmp_path: Path
) -> None:
    header_quote = f"{_TITLE}\nAuthors: {_NAME} and Collaborator Example.\nDOI: {_DOI}"
    article_body = "Copper was deposited on glass and silicon substrates under argon. " * 8
    result, events = _new_run(
        tmp_path / "related-articles-navigation",
        byline_text=(
            f"Related articles\nOther paper title\n{header_quote}\nIntroduction\n{article_body}"
        ),
        byline_claim_quote=header_quote,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (1,)


@pytest.mark.integration
def test_publisher_suffix_with_mismatched_source_doi_does_not_persist_authorship(
    conn: Connection, tmp_path: Path
) -> None:
    suffix = _DOI.split("/", 1)[1]
    result, events = _new_run(
        tmp_path / "mismatched-source-doi",
        byline_url=f"https://www.nature.com/articles/{suffix}",
        byline_text=(
            f"{_TITLE}. DOI: 10.9999/{suffix}. Authors: {_NAME} and Collaborator Example."
        ),
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
def test_roster_name_prefix_does_not_persist_candidate_authorship(
    conn: Connection, tmp_path: Path
) -> None:
    byline = "Authors: Test Example Researcher-Chowdhury and Collaborator Example."
    quote = f"{_TITLE}. {byline} DOI: {_DOI}"
    result, events = _new_run(
        tmp_path / "roster-name-prefix-negative",
        byline_text=quote,
        byline_claim_quote=quote,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("candidate_name", "roster_name"),
    [
        ("Masse Person", "Maße Person"),
        ("J. Smith", "J. Smith"),
    ],
)
def test_ambiguous_name_does_not_persist_candidate_authorship(
    conn: Connection, tmp_path: Path, candidate_name: str, roster_name: str
) -> None:
    byline = f"Authors: {roster_name} and Collaborator Example."
    quote = f"{_TITLE}. {byline} DOI: {_DOI}"
    result, events = _new_run(
        tmp_path / f"ambiguous-name-{candidate_name.replace(' ', '-')}",
        candidate_name=candidate_name,
        byline_text=quote,
        byline_claim_quote=quote,
    )
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["supported"][0]
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    researcher_id, publication_id = conn.execute(
        "SELECT researcher_id, publication_id FROM match_assessment WHERE assessment_key=%s",
        (assessment_key,),
    ).fetchone()
    assert conn.execute(
        "SELECT count(*) FROM authorship WHERE publication_id=%s AND researcher_id=%s",
        (publication_id, researcher_id),
    ).fetchone() == (0,)


@pytest.mark.integration
def test_mixed_supported_and_unqualified_withheld_candidates_persist(
    conn: Connection, tmp_path: Path
) -> None:
    supported, supported_events = _new_run(tmp_path / "mixed_supported")
    withheld, withheld_events = _new_run(
        tmp_path / "mixed_withheld", conflict=True, independent_validation=False
    )
    events = _rehash(supported_events + withheld_events)
    result = {
        **supported,
        "status": "partial_supported",
        "supported": supported["supported"],
        "withheld": withheld["withheld"],
        "source_evidence": {**supported["source_evidence"], **withheld["source_evidence"]},
        "journal_head_sha256": events[-1]["event_hash"],
    }

    receipt = persist_adaptive_run(conn, run_id=uuid4().hex, result=result, events=events)

    assert receipt["candidate_count"] == 2
    saved_withheld = result["withheld"][0]
    state = conn.execute(
        """SELECT unknowns->>'commercial_qualification',unknowns->'qualification',
                  unknowns->>'independent_validation_satisfied',
                  unknowns->>'independent_direct_document_count'
           FROM match_assessment WHERE assessment_key=%s""",
        (key("adaptive-assessment", [receipt["run_id"], saved_withheld["lead_id"]]),),
    ).fetchone()
    assert state == ("unknown", None, "false", "0")


@pytest.mark.integration
def test_contradicted_publication_affiliation_rejects_supported_graph_write(
    conn: Connection, tmp_path: Path
) -> None:
    result, events = _new_run(
        tmp_path / "contradicted_publication_affiliation",
        contradictory_publication_affiliation=True,
    )
    run_id = uuid4().hex
    before = _count(conn)

    with pytest.raises(ValueError, match="failed graph evidence gates"):
        persist_adaptive_run(conn, run_id=run_id, result=result, events=events)

    assert load_adaptive_run(conn, run_id) is None
    assert _count(conn) == before


@pytest.mark.integration
def test_stable_identity_links_but_ambiguous_names_stay_separate(
    conn: Connection, tmp_path: Path
) -> None:
    def save(suffix: str, **kwargs: Any) -> tuple[Any, Any]:
        run_id = uuid4().hex
        result, events = _new_run(tmp_path / suffix, **kwargs)
        persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
        lead_id = (result["supported"] or result["withheld"])[0]["lead_id"]
        return conn.execute(
            """SELECT researcher_id, unknowns->>'graph_identity_resolution'
               FROM match_assessment WHERE assessment_key=%s""",
            (key("adaptive-assessment", [run_id, lead_id]),),
        ).fetchone()

    first_id, first_basis = save("first")
    second_id, second_basis = save("second", current_institution="Synthetic Institute Three")
    same_name_id, ambiguous_basis = save("same_name", stable_orcid=None)
    assert first_id == second_id and first_basis == second_basis == "supported_identifier"
    assert same_name_id != first_id and ambiguous_basis == "run_scoped"
    assert conn.execute(
        "SELECT verified FROM researcher_identifier WHERE researcher_id=%s AND scheme=%s",
        (first_id, "adaptive_offline:orcid"),
    ).fetchone() == (True,)


@pytest.mark.integration
def test_contradictory_claim_persists_and_unreviewed_candidate_stays_unresolved(
    conn: Connection, tmp_path: Path
) -> None:
    result, events = _new_run(tmp_path / "conflict", conflict=True)
    run_id = uuid4().hex
    persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    lead = result["withheld"][0]
    conflicts = conn.execute(
        """SELECT c.state,v.decision,ce.support_role
           FROM match_assessment m JOIN claim c ON m.researcher_id=c.subject_id
           JOIN verification v ON v.claim_id=c.id JOIN claim_evidence ce ON ce.claim_id=c.id
           WHERE m.assessment_key=%s AND c.predicate='research_identity'""",
        (key("adaptive-assessment", [run_id, lead["lead_id"]]),),
    ).fetchall()
    assert set(conflicts) == {
        ("supported", "confirmed", "supports"),
        ("disputed", "incorrect", "contradicts"),
    }

    journal = Journal(tmp_path / "cancelled")
    claim = {
        "kind": "research_identity",
        "statement": "Unreviewed fixture candidate from interrupted investigation.",
        "citation": _source(journal, "candidate", f"Candidate identity claim for {_NAME}."),
    }
    candidate = {"lead_id": "unreviewed", "name": _NAME, "claims": [claim]}
    journal.event("lead_candidate", candidate)
    pending = {**candidate, "review": None, "disposition": "unresolved"}
    journal.event("candidate_review_incomplete", pending)
    journal.report(
        {"status": "cancelled", "mode": "synthetic_offline", "supported": [], "withheld": [pending]}
    )
    cancelled, truncated_events = _read(journal.path)
    cancel_id = uuid4().hex
    before = _count(conn)
    receipt = persist_adaptive_run(
        conn, run_id=cancel_id, result=cancelled, events=truncated_events
    )
    assert receipt["candidate_count"] == receipt["claim_count"] == 1
    assert _count(conn)[14] == before[14]
    verdict = conn.execute(
        """SELECT c.state,ce.support_role FROM claim c
           JOIN claim_evidence ce ON ce.claim_id=c.id WHERE c.claim_key=%s""",
        (key("adaptive-claim", [cancel_id, "unreviewed", 0, claim]),),
    ).fetchone()
    assert verdict == ("insufficient_evidence", "context")


@pytest.mark.integration
def test_late_gate_failure_rolls_back_entire_graph(conn: Connection, tmp_path: Path) -> None:
    result, events = _new_run(tmp_path / "bad_gate", missing_method_quote=True)
    run_id = uuid4().hex
    before = _count(conn)
    with pytest.raises(ValueError, match="failed graph evidence gates"):
        persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
    assert load_adaptive_run(conn, run_id) is None
    assert before == _count(conn)


def test_tampered_source_or_result_fails_before_database_is_used(tmp_path: Path) -> None:
    from app.knowledge_graph.adaptive_persistence import _verified_events

    result, events = _new_run(tmp_path / "mismatch")
    with pytest.raises(ValueError, match="match its journal"):
        _verified_events({**result, "journal_head_sha256": "f" * 64}, events)
    with pytest.raises(ValueError, match="failed integrity"):
        _verified_events(result, [{**events[0], "data": {"text": "tampered"}}, *events[1:]])
    bad = {**result["supported"][0], "name": "Changed researcher"}
    with pytest.raises(ValueError, match="does not match"):
        _verified_events({**result, "supported": [bad]}, events)


def test_summary_cannot_claim_independent_support_without_journaled_source(tmp_path: Path) -> None:
    from app.knowledge_graph.adaptive_persistence import _verified_events

    result, events = _new_run(tmp_path / "missing_independent_source")
    candidate = {**result["supported"][0], "independent_followup_source_ids": []}
    contradictory = {**result, "supported": [candidate]}
    events = [
        {**event, "data": candidate} if event["kind"] == "independent_lead_review" else event
        for event in events
        if event["kind"] != "independent_candidate_source"
    ]
    events = _rehash(events)
    contradictory["journal_head_sha256"] = events[-1]["event_hash"]

    with pytest.raises(ValueError, match="independently supported claim IDs"):
        _verified_events(contradictory, events)


def test_v2_rejects_same_publication_as_independent_support(tmp_path: Path) -> None:
    from app.knowledge_graph.adaptive_persistence import _verified_events
    from app.knowledge_graph.validation_policy import CURRENT_POLICY

    result, events = _new_run(tmp_path / "same_work_v2")
    candidate = {**result["supported"][0], "independent_validation_policy": CURRENT_POLICY}
    events = _rehash(
        [
            {**event, "data": candidate} if event["kind"] == "independent_lead_review" else event
            for event in events
        ]
    )
    result = {
        **result,
        "supported": [candidate],
        "journal_head_sha256": events[-1]["event_hash"],
    }
    with pytest.raises(ValueError, match="independently supported claim IDs"):
        _verified_events(result, events)


def test_repeated_direct_url_does_not_count_as_fresh_candidate_source(tmp_path: Path) -> None:
    from app.knowledge_graph.adaptive_persistence import _verified_events

    result, events = _new_run(tmp_path / "repeated_source_url", repeat_followup_url=True)

    with pytest.raises(ValueError, match="not journal-backed"):
        _verified_events(result, events)


def test_source_evidence_summary_must_match_journal_capture(tmp_path: Path) -> None:
    from app.knowledge_graph.adaptive_persistence import _verified_events

    result, events = _new_run(tmp_path / "source_summary_mismatch")
    candidate = result["supported"][0]
    source_id = candidate["claims"][0]["citation"]["source_id"]
    summary = {
        **result["source_evidence"],
        source_id: {**result["source_evidence"][source_id], "locator": "tampered locator"},
    }

    with pytest.raises(ValueError, match="summary does not match"):
        _verified_events({**result, "source_evidence": summary}, events)


@pytest.mark.integration
def test_concurrent_same_run_returns_one_durable_receipt(conn: Connection, tmp_path: Path) -> None:
    result, events = _new_run(tmp_path / "concurrent")
    run_id = uuid4().hex

    def run() -> dict[str, Any]:
        with psycopg.connect(os.environ[_TEST_DATABASES]) as connection:
            return persist_adaptive_run(connection, run_id=run_id, result=result, events=events)

    before = _count(conn)
    with ThreadPoolExecutor(max_workers=2) as workers:
        saved = [job.result() for job in (workers.submit(run), workers.submit(run))]
    after = _count(conn)
    assert {item["replayed"] for item in saved} == {False, True}
    assert {item["record_sha256"] for item in saved} == {saved[0]["record_sha256"]}
    assert after[0] - before[0] == 1 and after[1] - before[1] == 1


@pytest.mark.integration
def test_two_conflicting_verified_identifiers_do_not_merge(
    conn: Connection, tmp_path: Path
) -> None:
    suffix = int(hashlib.sha256(str(tmp_path).encode()).hexdigest()[:10], 16)
    openalex = f"A{suffix}"

    def save(subdir: str, **kwargs: Any) -> tuple[UUID, dict[str, Any]]:
        run_id = uuid4().hex
        result, events = _new_run(tmp_path / subdir, **kwargs)
        receipt = persist_adaptive_run(conn, run_id=run_id, result=result, events=events)
        lead_id = result["supported"][0]["lead_id"]
        researcher_id = conn.execute(
            "SELECT researcher_id FROM match_assessment WHERE assessment_key=%s",
            (key("adaptive-assessment", [run_id, lead_id]),),
        ).fetchone()[0]
        return researcher_id, receipt

    orcid_id, _ = save("orcid")
    openalex_id, _ = save("openalex", stable_orcid=None, openalex=openalex)
    conflict_id, receipt = save("mixed", openalex=openalex)
    assert len({orcid_id, openalex_id, conflict_id}) == 3
    assert len(receipt["identity_conflict_lead_ids"]) == 1
    assert conn.execute(
        "SELECT count(*) FROM researcher_identifier WHERE researcher_id=%s",
        (conflict_id,),
    ).fetchone() == (0,)
    state = conn.execute(
        """SELECT unknowns->>'graph_identity_resolution', scientific_relevance,
                  commercial_qualification,unknowns->>'commercial_qualification',
                  unknowns->'qualification'
           FROM match_assessment WHERE researcher_id=%s""",
        (conflict_id,),
    ).fetchone()
    assert state == ("conflicting_identifiers", "unknown", "unknown", "unknown", None)

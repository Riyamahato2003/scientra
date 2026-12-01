"""Offline, idempotent import of frozen CP2-R4 and CP4 evidence artifacts.

The archive layer stores each input record byte-equivalently as parsed JSON plus a
SHA-256 of its original line/file. Normalized rows are additive views: they never
upgrade a source candidate to a verified claim and never merge people by name.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.knowledge_graph.models import ImportSummary, ManufacturerProduct, ResearchRecord


class Cursor(Protocol):
    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> Any: ...

    def fetchone(self) -> tuple[Any, ...] | None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


CP2_FILES = (
    "frozen_researcher_cohort.jsonl",
    "consolidated_candidate_registry.jsonl",
    "scholarly_lane/works.jsonl",
    "institution_lane/people.jsonl",
    "identity_resolution_registry.jsonl",
    "funding_evidence.jsonl",
    "equipment_evidence.jsonl",
    "temporal_evidence.jsonl",
    "independent_review_results.jsonl",
)


def _jsonl(path: Path) -> list[tuple[str, dict[str, Any]]]:
    records: list[tuple[str, dict[str, Any]]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL at {path}:{line_no}: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"Expected a JSON object at {path}:{line_no}")
        records.append((line, value))
    return records


def _artifact_key(record: Mapping[str, Any], line_no: int) -> str:
    for field in ("candidate_id", "person_id", "work_id", "id", "doi", "record_id"):
        value = record.get(field)
        if value is not None:
            return str(value)
    return f"line:{line_no}"


def _archive_jsonl(cur: Cursor, run_id: Any, root: Path, relative_path: str) -> int:
    rows = _jsonl(root / relative_path)
    for line_no, (original_line, record) in enumerate(rows, start=1):
        cur.execute(
            """INSERT INTO imported_artifact
                   (ingestion_run_id, artifact_path, record_key, record_sha256, payload)
               VALUES (%s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (artifact_path, record_key, record_sha256) DO NOTHING""",
            (
                run_id,
                relative_path,
                _artifact_key(record, line_no),
                hashlib.sha256(original_line.encode("utf-8")).hexdigest(),
                json.dumps(record, ensure_ascii=False, separators=(",", ":")),
            ),
        )
    return len(rows)


def _archive_json(cur: Cursor, run_id: Any, root: Path, relative_path: str) -> int:
    raw = (root / relative_path).read_bytes()
    value = json.loads(raw)
    if isinstance(value, list):
        records = [(str(i), item) for i, item in enumerate(value) if isinstance(item, dict)]
    elif isinstance(value, dict):
        items = value.get("products") if isinstance(value.get("products"), list) else None
        records = [
            (_artifact_key(item, i), item)
            for i, item in enumerate(items or [value], 1)
            if isinstance(item, dict)
        ]
    else:
        raise ValueError(f"Expected JSON object or array in {root / relative_path}")
    for key, record in records:
        cur.execute(
            """INSERT INTO imported_artifact
                   (ingestion_run_id, artifact_path, record_key, record_sha256, payload)
               VALUES (%s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (artifact_path, record_key, record_sha256) DO NOTHING""",
            (
                run_id,
                relative_path,
                str(key),
                hashlib.sha256(raw).hexdigest(),
                json.dumps(record, ensure_ascii=False, separators=(",", ":")),
            ),
        )
    return len(records)


def _archive_csv(cur: Cursor, run_id: Any, root: Path, relative_path: str) -> int:
    raw = (root / relative_path).read_bytes()
    text = raw.decode("utf-8-sig")
    rows = list(csv.DictReader(text.splitlines()))
    for line_no, record in enumerate(rows, start=2):
        cur.execute(
            """INSERT INTO imported_artifact
                   (ingestion_run_id, artifact_path, record_key, record_sha256, payload)
               VALUES (%s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (artifact_path, record_key, record_sha256) DO NOTHING""",
            (
                run_id,
                relative_path,
                str(record.get("id") or record.get("claim_id") or f"line:{line_no}"),
                hashlib.sha256(
                    json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest(),
                json.dumps(record, ensure_ascii=False, separators=(",", ":")),
            ),
        )
    return len(rows)


def _begin_run(cur: Cursor, dataset: str, root: Path) -> Any:
    cur.execute(
        """INSERT INTO ingestion_run(source_dataset, source_root)
           VALUES (%s, %s)
           ON CONFLICT (source_dataset, source_root) DO UPDATE
             SET status = 'running', started_at = now(), completed_at = NULL,
                 error_summary = NULL
           RETURNING id""",
        (dataset, str(root.resolve())),
    )
    row = cur.fetchone()
    if row is None:
        raise RuntimeError("Database did not return an ingestion run ID")
    return row[0]


def _finish_run(cur: Cursor, run_id: Any, record_count: int) -> None:
    cur.execute(
        """UPDATE ingestion_run SET status='completed', completed_at=now(), record_count=%s
           WHERE id=%s""",
        (record_count, run_id),
    )


def _upsert_researchers(cur: Cursor, root: Path) -> int:
    candidates = _jsonl(root / "consolidated_candidate_registry.jsonl")
    frozen = _jsonl(root / "frozen_researcher_cohort.jsonl")
    normalized_researcher_ids: set[Any] = set()
    for _, item in candidates + frozen:
        identity = item.get("identity") if isinstance(item.get("identity"), dict) else {}
        candidate_id = str(item.get("candidate_id") or "")
        exact_names = identity.get("exact_names") or []
        display_name = exact_names[0] if exact_names else candidate_id or "Unknown identity"
        identity_status = str(identity.get("identity_status") or "unknown")
        identifiers: set[tuple[str, str]] = set()
        if candidate_id.startswith("https://orcid.org/"):
            identifiers.add(("orcid", candidate_id.rsplit("/", 1)[-1]))
        if candidate_id.startswith("https://openalex.org/A"):
            identifiers.add(("openalex_author", candidate_id.rsplit("/", 1)[-1]))
        # Cross-identifier links are added only when the frozen registry calls the
        # bibliographic identity stable; conflicted ORCID proposals remain separate.
        if identity_status == "stable_bibliographic_id":
            identifiers.update(
                ("openalex_author", value.rsplit("/", 1)[-1])
                for value in identity.get("bibliographic_ids", [])
                if isinstance(value, str) and value.startswith("https://openalex.org/A")
            )
            identifiers.update(
                ("orcid", value.rsplit("/", 1)[-1])
                for value in identity.get("orcids", [])
                if isinstance(value, str) and value.startswith("https://orcid.org/")
            )
        matched_researcher_ids: set[Any] = set()
        for scheme, value in identifiers:
            cur.execute(
                "SELECT researcher_id FROM researcher_identifier WHERE scheme=%s AND value=%s",
                (scheme, value),
            )
            row = cur.fetchone()
            if row:
                matched_researcher_ids.add(row[0])
        researcher_id = (
            next(iter(matched_researcher_ids)) if len(matched_researcher_ids) == 1 else None
        )
        if researcher_id is None:
            cur.execute(
                """INSERT INTO researcher(canonical_key,display_name,attributes)
                   VALUES (%s,%s,%s::jsonb)
                   ON CONFLICT (canonical_key) DO UPDATE SET
                     display_name=EXCLUDED.display_name,
                     attributes=researcher.attributes || EXCLUDED.attributes
                   RETURNING id""",
                (
                    candidate_id or None,
                    str(display_name),
                    json.dumps(
                        {
                            "candidate_id": candidate_id,
                            "identity_status": identity_status,
                            "cohort_status": item.get("cohort_status"),
                            "control_status": item.get("control_status"),
                            "eligible_under_cp2_r4_rubric": item.get("eligible"),
                        }
                    ),
                ),
            )
            row = cur.fetchone()
            researcher_id = row[0] if row else None
        for scheme, value in identifiers:
            cur.execute(
                """INSERT INTO researcher_identifier(researcher_id,scheme,value,verified)
                   VALUES (%s,%s,%s,true) ON CONFLICT (scheme,value) DO NOTHING""",
                (researcher_id, scheme, value),
            )
        if len(matched_researcher_ids) > 1:
            for matched_id in matched_researcher_ids:
                cur.execute(
                    "SELECT canonical_key FROM researcher WHERE id=%s",
                    (matched_id,),
                )
                matched_key = cur.fetchone()[0]
                cur.execute(
                    """INSERT INTO identity_link(
                           left_type,left_key,right_type,right_key,decision,basis)
                       VALUES ('researcher',%s,'researcher',%s,'conflicting',%s::jsonb)
                       ON CONFLICT DO NOTHING""",
                    (
                        candidate_id,
                        matched_key,
                        json.dumps(
                            {"reason": "candidate identifiers already resolve to distinct entities"}
                        ),
                    ),
                )
        if researcher_id is not None:
            normalized_researcher_ids.add(researcher_id)
    return len(normalized_researcher_ids)


def _upsert_publications(cur: Cursor, root: Path) -> int:
    path = root / "scholarly_lane/works.jsonl"
    works = _jsonl(path)
    count = 0
    for _, item in works:
        work_key = str(item.get("work_id") or item.get("doi") or item.get("work_key") or "")
        if not work_key:
            continue
        publication_date = item.get("publication_date")
        cur.execute(
            """INSERT INTO publication(
                   publication_key, title, publication_date, date_precision, doi, metadata)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (publication_key) DO UPDATE SET
                 title=EXCLUDED.title, doi=COALESCE(publication.doi, EXCLUDED.doi),
                 metadata=publication.metadata || EXCLUDED.metadata
               RETURNING id""",
            (
                work_key,
                str(item.get("title") or "Untitled publication"),
                publication_date,
                "day" if publication_date and len(str(publication_date)) == 10 else None,
                item.get("doi"),
                json.dumps(
                    {
                        "source_artifacts": item.get("source_artifacts", []),
                        "saved_record_sha256": item.get("saved_record_sha256"),
                    }
                ),
            ),
        )
        row = cur.fetchone()
        publication_id = row[0] if row else None
        landing_url = (
            f"https://api.openalex.org/works/{work_key.rsplit('/', 1)[-1]}"
            if work_key.startswith("https://openalex.org/W")
            else str(
                item.get("publisher_landing_url")
                or item.get("doi")
                or (item.get("locations") or [{}])[0].get("landing_page_url")
                or ""
            )
        )
        publication_evidence_id = None
        if landing_url.startswith(("https://", "http://")):
            publication_evidence_id = _evidence(
                cur,
                key=f"cp2:work-metadata:{work_key}",
                source_url=landing_url,
                evidence_type="bibliographic_metadata",
                directness="provider_mediated",
                route="saved_openalex_record",
                retrieved_at=None,
                source_date=publication_date,
                source_date_precision=(
                    "day" if publication_date and len(str(publication_date)) == 10 else "year"
                ),
                locator="saved OpenAlex authorship and institution metadata",
                excerpt=None,
                allowed_use="research_replay_only",
                provenance={
                    "work_id": work_key,
                    "saved_record_sha256": item.get("saved_record_sha256"),
                },
            )
        for position, author in enumerate(item.get("authorships", []), start=1):
            if not isinstance(author, dict):
                continue
            name = author.get("name") or author.get("raw_author_name")
            if not name:
                continue
            researcher_id = None
            author_id = author.get("author_id")
            if isinstance(author_id, str) and author_id.startswith("https://openalex.org/A"):
                cur.execute(
                    """SELECT researcher_id FROM researcher_identifier
                       WHERE scheme='openalex_author' AND value=%s""",
                    (author_id.rsplit("/", 1)[-1],),
                )
                researcher_row = cur.fetchone()
                researcher_id = researcher_row[0] if researcher_row else None
            if researcher_id is None:
                orcid = author.get("orcid")
                if isinstance(orcid, str) and orcid.startswith("https://orcid.org/"):
                    cur.execute(
                        """SELECT researcher_id FROM researcher_identifier
                           WHERE scheme='orcid' AND value=%s""",
                        (orcid.rsplit("/", 1)[-1],),
                    )
                    researcher_row = cur.fetchone()
                    researcher_id = researcher_row[0] if researcher_row else None
            cur.execute(
                """INSERT INTO authorship(
                       publication_id, researcher_id, author_name, position, raw_affiliation)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (publication_id, author_name, position) DO UPDATE SET
                     researcher_id=COALESCE(authorship.researcher_id, EXCLUDED.researcher_id),
                     raw_affiliation=COALESCE(authorship.raw_affiliation,
                                              EXCLUDED.raw_affiliation)""",
                (
                    publication_id,
                    researcher_id,
                    str(name),
                    position,
                    "; ".join(author.get("raw_affiliations", [])) or None,
                ),
            )
            institutions = author.get("institutions", [])
            if not institutions:
                for affiliation in author.get("affiliations", []):
                    if not isinstance(affiliation, dict):
                        continue
                    for institution_url in affiliation.get("institution_ids", []):
                        institutions.append(
                            {"id": institution_url, "display_name": institution_url}
                        )
            for institution in institutions:
                if not isinstance(institution, dict):
                    continue
                institution_name = str(
                    institution.get("display_name") or institution.get("id") or ""
                )
                if not institution_name:
                    continue
                institution_ids: list[tuple[str, str]] = []
                if institution.get("id"):
                    institution_ids.append(
                        ("openalex_institution", str(institution["id"]).rsplit("/", 1)[-1])
                    )
                if institution.get("ror"):
                    institution_ids.append(
                        ("ror", str(institution["ror"]).rstrip("/").rsplit("/", 1)[-1])
                    )
                institution_id = _institution(
                    cur,
                    institution_name,
                    country_code=institution.get("country_code"),
                    identifiers=tuple(institution_ids),
                )
                if researcher_id and publication_evidence_id:
                    cur.execute(
                        """INSERT INTO affiliation(
                               researcher_id,institution_id,role,valid_from,valid_to,
                               temporal_scope,evidence_id)
                           SELECT %s,%s,'authorship_affiliation',%s,%s,'publication_time',%s
                           WHERE NOT EXISTS (
                               SELECT 1 FROM affiliation WHERE researcher_id=%s
                                 AND institution_id=%s AND temporal_scope='publication_time'
                                 AND evidence_id=%s)""",
                        (
                            researcher_id,
                            institution_id,
                            publication_date,
                            publication_date,
                            publication_evidence_id,
                            researcher_id,
                            institution_id,
                            publication_evidence_id,
                        ),
                    )
        count += 1
    return count


def _source_id(cur: Cursor, source_key: str, name: str, source_type: str = "unknown") -> Any:
    cur.execute(
        """INSERT INTO source_registry(source_key,name,source_type,access_status,rights_status)
           VALUES (%s,%s,%s,'unknown','unknown')
           ON CONFLICT (source_key) DO UPDATE SET name=EXCLUDED.name
           RETURNING id""",
        (source_key, name, source_type),
    )
    row = cur.fetchone()
    return row[0] if row else None


def _institution(
    cur: Cursor,
    display_name: str,
    *,
    country_code: str | None = None,
    identifiers: tuple[tuple[str, str], ...] = (),
) -> Any:
    """Upsert only by exact source identifier or exact normalized name."""
    normalized = " ".join(display_name.split())
    if not normalized:
        raise ValueError("institution name cannot be empty")

    stable_identifiers = tuple(
        sorted(
            {
                (str(scheme).strip(), str(value).strip())
                for scheme, value in identifiers
                if str(scheme).strip() and str(value).strip()
            }
        )
    )
    identifier_matches: dict[tuple[str, str], Any] = {}
    for scheme, value in stable_identifiers:
        cur.execute(
            "SELECT institution_id FROM institution_identifier WHERE scheme=%s AND value=%s",
            (scheme, value),
        )
        row = cur.fetchone()
        if row:
            identifier_matches[(scheme, value)] = row[0]

    matched_institution_ids = set(identifier_matches.values())
    if len(matched_institution_ids) > 1:
        # A source row that brings together identifiers already assigned to
        # different institutions is not sufficient evidence to merge them. Keep
        # a deterministic unresolved observation entity and make the conflict
        # explicit for later adjudication.
        conflict_basis = {
            "reason": "incoming institution identifiers already resolve to distinct entities",
            "display_name": normalized,
            "country_code": country_code,
            "identifiers": [
                {"scheme": scheme, "value": value} for scheme, value in stable_identifiers
            ],
        }
        conflict_digest = hashlib.sha256(
            json.dumps(conflict_basis, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        conflict_key = f"identity-conflict:{conflict_digest}"
        cur.execute(
            """INSERT INTO institution(institution_key,display_name,country_code,attributes)
               VALUES (%s,%s,%s,%s::jsonb)
               ON CONFLICT (institution_key) DO UPDATE SET
                 attributes=institution.attributes || EXCLUDED.attributes
               RETURNING id""",
            (
                conflict_key,
                normalized,
                country_code,
                json.dumps({"identity_status": "conflicting_identifiers", **conflict_basis}),
            ),
        )
        row = cur.fetchone()
        if row is None:
            raise RuntimeError("Database did not return a conflicting institution candidate ID")
        conflict_institution_id = row[0]
        for existing_institution_id in sorted(matched_institution_ids, key=str):
            cur.execute(
                "SELECT institution_key FROM institution WHERE id=%s",
                (existing_institution_id,),
            )
            existing = cur.fetchone()
            if existing is None:
                raise RuntimeError("Matched institution identifier refers to a missing entity")
            existing_key = str(existing[0])
            left_key, right_key = sorted((conflict_key, existing_key))
            cur.execute(
                """INSERT INTO identity_link(
                       left_type,left_key,right_type,right_key,decision,basis)
                   VALUES ('institution',%s,'institution',%s,'conflicting',%s::jsonb)
                   ON CONFLICT (left_type,left_key,right_type,right_key) DO UPDATE SET
                     decision=CASE WHEN identity_link.decision='proposed'
                                   THEN 'conflicting' ELSE identity_link.decision END,
                     basis=CASE WHEN identity_link.decision='proposed'
                                THEN EXCLUDED.basis ELSE identity_link.basis END""",
                (
                    left_key,
                    right_key,
                    json.dumps(conflict_basis, ensure_ascii=False),
                ),
            )
        return conflict_institution_id

    if matched_institution_ids:
        institution_id = next(iter(matched_institution_ids))
        for scheme, value in stable_identifiers:
            cur.execute(
                """INSERT INTO institution_identifier(institution_id,scheme,value)
                   VALUES (%s,%s,%s) ON CONFLICT (scheme,value) DO NOTHING""",
                (institution_id, scheme, value),
            )
        return institution_id

    cur.execute(
        """SELECT id FROM institution
           WHERE lower(display_name)=lower(%s)
             AND COALESCE(country_code,'')=COALESCE(%s,'')
           ORDER BY id LIMIT 1""",
        (normalized, country_code),
    )
    row = cur.fetchone()
    if row:
        institution_id = row[0]
    else:
        key = f"name:{(country_code or '').casefold()}:{normalized.casefold()}"
        cur.execute(
            """INSERT INTO institution(institution_key,display_name,country_code)
               VALUES (%s,%s,%s) ON CONFLICT (institution_key) DO UPDATE SET
                 display_name=EXCLUDED.display_name RETURNING id""",
            (key, normalized, country_code),
        )
        institution_id = cur.fetchone()[0]
    for scheme, value in stable_identifiers:
        cur.execute(
            """INSERT INTO institution_identifier(institution_id,scheme,value)
               VALUES (%s,%s,%s) ON CONFLICT (scheme,value) DO NOTHING""",
            (institution_id, scheme, value),
        )
    return institution_id


def _evidence(
    cur: Cursor,
    *,
    key: str,
    source_url: str | None,
    evidence_type: str,
    directness: str,
    route: str,
    locator: str | None = None,
    excerpt: str | None = None,
    retrieved_at: str | datetime | None = None,
    retrieval_date: str | date | None = None,
    retrieval_date_precision: str | None = None,
    source_date: str | date | None = None,
    source_date_precision: str | None = None,
    allowed_use: str = "unknown",
    provenance: Mapping[str, Any] | None = None,
) -> Any:
    host = urlsplit(source_url or "").hostname
    source_id = _source_id(
        cur, f"host:{host}" if host else f"record:{key}", host or key, evidence_type
    )
    cur.execute(
        """INSERT INTO evidence(
               source_id,evidence_key,evidence_type,directness,source_url,canonical_url,
               retrieval_route,retrieved_at,retrieval_date,retrieval_date_precision,
               locator,excerpt,source_date,source_date_precision,access_status,allowed_use,
               access_scope,provenance)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'public',%s,'public',%s::jsonb)
           ON CONFLICT (evidence_key) DO UPDATE SET evidence_key=EXCLUDED.evidence_key
           RETURNING id""",
        (
            source_id,
            key,
            evidence_type,
            directness,
            source_url,
            source_url,
            route,
            retrieved_at,
            retrieval_date,
            retrieval_date_precision,
            locator,
            excerpt,
            source_date,
            source_date_precision,
            allowed_use,
            json.dumps(dict(provenance or {}), ensure_ascii=False),
        ),
    )
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("SELECT id FROM evidence WHERE evidence_key=%s", (key,))
    row = cur.fetchone()
    return row[0] if row else None


def _researcher_for_key(cur: Cursor, key: str) -> Any:
    cur.execute("SELECT id FROM researcher WHERE canonical_key=%s", (key,))
    row = cur.fetchone()
    return row[0] if row else None


def _claim(
    cur: Cursor,
    *,
    claim_key: str,
    subject_type: str,
    subject_id: Any,
    predicate: str,
    object_value: Any,
    state: str = "candidate",
    scope: str = "public",
    evidence_id: Any = None,
) -> Any:
    cur.execute(
        """INSERT INTO claim(claim_key,subject_type,subject_id,predicate,object_value,state,scope)
           VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)
           ON CONFLICT (claim_key) DO UPDATE SET object_value=EXCLUDED.object_value
           RETURNING id""",
        (
            claim_key,
            subject_type,
            subject_id,
            predicate,
            json.dumps(object_value, ensure_ascii=False),
            state,
            scope,
        ),
    )
    row = cur.fetchone()
    claim_id = row[0] if row else None
    if evidence_id and claim_id:
        cur.execute(
            """INSERT INTO claim_evidence(claim_id,evidence_id,support_role)
               VALUES (%s,%s,'supports') ON CONFLICT DO NOTHING""",
            (claim_id, evidence_id),
        )
    return claim_id


def _import_cp2_evidence(cur: Cursor, root: Path) -> int:
    """Store frozen cohort excerpts as observations, never as invented snapshots."""
    count = 0
    for _, item in _jsonl(root / "frozen_researcher_cohort.jsonl"):
        candidate = str(item.get("candidate_id") or "unknown-candidate")
        observations = item.get("evidence", [])
        if not isinstance(observations, list):
            continue
        for index, observation in enumerate(observations):
            if not isinstance(observation, dict) or not observation.get("source_url"):
                continue
            url = str(observation["source_url"])
            evidence_key = (
                f"cp2:{candidate}:{index}:{hashlib.sha256(url.encode()).hexdigest()[:12]}"
            )
            directness = observation.get("directness", "unknown")
            if directness not in {"direct", "provider_mediated", "indexed", "unknown"}:
                directness = "unknown"
            evidence_id = _evidence(
                cur,
                key=evidence_key,
                source_url=url,
                evidence_type=str(observation.get("category") or "research_observation"),
                directness=directness,
                route=str(observation.get("route") or "unknown"),
                retrieved_at=observation.get("retrieved_at"),
                retrieval_date=observation.get("retrieval_date"),
                retrieval_date_precision=observation.get("retrieval_date_precision"),
                locator=observation.get("locator"),
                excerpt=observation.get("excerpt"),
                source_date=observation.get("source_date"),
                source_date_precision=observation.get("source_date_precision"),
                provenance={
                    "candidate_id": candidate,
                    "supports_claim": observation.get("supports_claim"),
                    "work_id": observation.get("work_id"),
                },
            )
            researcher_id = _researcher_for_key(cur, candidate)
            if researcher_id:
                _claim(
                    cur,
                    claim_key=f"{evidence_key}:claim",
                    subject_type="researcher",
                    subject_id=researcher_id,
                    predicate=str(
                        observation.get("supports_claim")
                        or observation.get("category")
                        or "observation"
                    ),
                    object_value={
                        "excerpt": observation.get("excerpt"),
                        "work_id": observation.get("work_id"),
                    },
                    state="candidate",
                    evidence_id=evidence_id,
                )
            count += 1
    return count


def _import_cp2_identity_links(cur: Cursor, root: Path) -> int:
    count = 0
    for _, item in _jsonl(root / "identity_resolution_registry.jsonl"):
        candidate = str(item.get("candidate_id") or "")
        bibliographic = [
            str(value)
            for value in item.get("bibliographic_ids", [])
            if isinstance(value, str) and value.startswith("https://openalex.org/A")
        ]
        orcids = [
            str(value)
            for value in item.get("orcids", [])
            if isinstance(value, str) and value.startswith("https://orcid.org/")
        ]
        status = str(item.get("identity_status") or "unknown")
        if status == "stable_bibliographic_id":
            for orcid in orcids:
                for author_id in bibliographic:
                    cur.execute(
                        """INSERT INTO identity_link(
                               left_type,left_key,right_type,right_key,decision,basis,decided_at)
                           VALUES ('orcid',%s,'openalex_author',%s,'confirmed',%s::jsonb,now())
                           ON CONFLICT DO NOTHING""",
                        (
                            orcid.rsplit("/", 1)[-1],
                            author_id.rsplit("/", 1)[-1],
                            json.dumps({"basis": "frozen CP2 stable identifier registry"}),
                        ),
                    )
                    count += 1
        elif status == "strong_identifier_conflict":
            subject = candidate or (orcids[0] if orcids else "unknown")
            for author_id in bibliographic:
                cur.execute(
                    """INSERT INTO identity_link(
                           left_type,left_key,right_type,right_key,decision,basis,decided_at)
                       VALUES ('researcher_candidate',%s,'openalex_author',%s,
                               'conflicting',%s::jsonb,now())
                       ON CONFLICT DO NOTHING""",
                    (
                        subject,
                        author_id.rsplit("/", 1)[-1],
                        json.dumps(
                            {
                                "identity_status": status,
                                "unresolved_links": item.get("unresolved_links", []),
                            }
                        ),
                    ),
                )
                count += 1
        for source in item.get("institutional_person_sources", []):
            if not isinstance(source, dict) or not source.get("url"):
                continue
            for author_id in bibliographic:
                cur.execute(
                    """INSERT INTO identity_link(
                           left_type,left_key,right_type,right_key,decision,basis)
                       VALUES ('openalex_author',%s,'institutional_profile',%s,'proposed',%s::jsonb)
                       ON CONFLICT DO NOTHING""",
                    (
                        author_id.rsplit("/", 1)[-1],
                        str(source["url"]),
                        json.dumps(
                            {
                                "reason": (
                                    "institutional page observed; no corroborating person "
                                    "identifier supplied"
                                ),
                                "locator": source.get("locator"),
                                "retrieved_at": source.get("retrieved_at"),
                            }
                        ),
                    ),
                )
                count += 1
    return count


def _import_cp2_institution_people(cur: Cursor, root: Path) -> tuple[int, int, int]:
    people_count = 0
    claim_count = 0
    evidence_count = 0
    for _, person in _jsonl(root / "institution_lane/people.jsonl"):
        person_key = str(person.get("person_id") or "")
        name = str(person.get("name") or person_key or "Unknown identity")
        institution_name = str(person.get("institution") or "Unknown institution")
        institution_id = _institution(cur, institution_name, country_code="IN")
        identity = person.get("identity_evidence") or {}
        source_url = identity.get("source_url")
        identifiers: list[tuple[str, str]] = []
        for external in person.get("external_identifiers", []):
            if not isinstance(external, dict):
                continue
            scheme = str(external.get("scheme") or "").casefold()
            value = str(external.get("value") or "")
            if scheme in {"orcid", "openalex_author"} and value:
                identifiers.append((scheme, value.rsplit("/", 1)[-1]))
        matched: set[Any] = set()
        for scheme, value in identifiers:
            cur.execute(
                "SELECT researcher_id FROM researcher_identifier WHERE scheme=%s AND value=%s",
                (scheme, value),
            )
            row = cur.fetchone()
            if row:
                matched.add(row[0])
        researcher_id = next(iter(matched)) if len(matched) == 1 else None
        if researcher_id is None:
            cur.execute(
                """INSERT INTO researcher(canonical_key,display_name,attributes)
                   VALUES (%s,%s,%s::jsonb) ON CONFLICT (canonical_key) DO UPDATE SET
                     display_name=EXCLUDED.display_name,
                     attributes=researcher.attributes || EXCLUDED.attributes RETURNING id""",
                (
                    person_key or None,
                    name,
                    json.dumps(
                        {
                            "identity_status": person.get("identity_status"),
                            "source_type": "institution_first_observation",
                            "current_affiliation": None,
                            "commercial_demand": "unknown",
                        }
                    ),
                ),
            )
            researcher_id = cur.fetchone()[0]
        for scheme, value in identifiers:
            cur.execute(
                """INSERT INTO researcher_identifier(researcher_id,scheme,value,verified)
                   VALUES (%s,%s,%s,true) ON CONFLICT (scheme,value) DO NOTHING""",
                (researcher_id, scheme, value),
            )
        evidence_id = _evidence(
            cur,
            key=f"cp2:institution:{person_key}:identity",
            source_url=str(source_url) if source_url else None,
            evidence_type="institutional_identity_observation",
            directness="direct",
            route=str(identity.get("route") or "saved_institution_source"),
            locator=identity.get("locator"),
            excerpt=identity.get("excerpt"),
            retrieved_at=identity.get("retrieved_at"),
            source_date=identity.get("source_date"),
            source_date_precision=identity.get("source_date_precision"),
            allowed_use="research_replay_only",
            provenance={"person_id": person_key, "institution": institution_name},
        )
        evidence_count += 1
        # A saved page may name a role, but undated institutional evidence is not
        # promoted to current employment.
        role_claim = person.get("role_claim")
        affiliation_role = (
            str(role_claim.get("value") or role_claim.get("role") or "")
            if isinstance(role_claim, dict)
            else str(role_claim or "")
        ) or None
        cur.execute(
            """INSERT INTO affiliation(researcher_id,institution_id,role,temporal_scope,evidence_id)
               SELECT %s,%s,%s,'unknown',%s WHERE NOT EXISTS (
                 SELECT 1 FROM affiliation WHERE researcher_id=%s AND institution_id=%s
                   AND temporal_scope='unknown' AND evidence_id=%s)""",
            (
                researcher_id,
                institution_id,
                affiliation_role,
                evidence_id,
                researcher_id,
                institution_id,
                evidence_id,
            ),
        )
        _claim(
            cur,
            claim_key=f"cp2:institution:{person_key}:identity-claim",
            subject_type="researcher",
            subject_id=researcher_id,
            predicate="institution_page_names_person",
            object_value={"name": name, "institution": institution_name},
            state="supported",
            evidence_id=evidence_id,
        )
        claim_count += 1
        for index, research_claim in enumerate(person.get("research_claims", [])):
            if not isinstance(research_claim, dict):
                continue
            claim_evidence = research_claim.get("evidence") or {}
            claim_evidence_id = _evidence(
                cur,
                key=f"cp2:institution:{person_key}:research:{index}",
                source_url=claim_evidence.get("source_url"),
                evidence_type="institution_reported_research_area",
                directness="direct",
                route=str(claim_evidence.get("route") or "saved_institution_source"),
                locator=claim_evidence.get("locator"),
                excerpt=claim_evidence.get("excerpt"),
                retrieved_at=claim_evidence.get("retrieved_at"),
                source_date=claim_evidence.get("source_date"),
                source_date_precision=claim_evidence.get("source_date_precision"),
                allowed_use="research_replay_only",
                provenance={
                    "person_id": person_key,
                    "product_relevance_note": research_claim.get("product_relevance"),
                },
            )
            evidence_count += 1
            _claim(
                cur,
                claim_key=f"cp2:institution:{person_key}:research-claim:{index}",
                subject_type="researcher",
                subject_id=researcher_id,
                predicate="institution_reported_research_area",
                object_value=research_claim.get("value"),
                state="supported",
                evidence_id=claim_evidence_id,
            )
            claim_count += 1
        people_count += 1
    return people_count, claim_count, evidence_count


def _listed_amount(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    digits = "".join(character for character in text if character.isdigit() or character == ".")
    if not digits or digits.count(".") > 1:
        return None
    try:
        return float(digits)
    except ValueError:
        return None


def _import_cp2_funding_and_equipment(cur: Cursor, root: Path) -> dict[str, int]:
    funding_count = 0
    project_count = 0
    equipment_count = 0
    facility_count = 0
    evidence_count = 0
    claim_count = 0
    for index, (_, item) in enumerate(_jsonl(root / "funding_evidence.jsonl")):
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        institution_name = str(item.get("institution") or record.get("institution") or "")
        institution_id = (
            _institution(cur, institution_name, country_code="IN") if institution_name else None
        )
        evidence_record = record.get("evidence") if isinstance(record.get("evidence"), dict) else {}
        cells = evidence_record.get("cells")
        excerpt = " | ".join(str(cell) for cell in cells) if isinstance(cells, list) else None
        source_url = str(record.get("source_url") or "") or None
        source_date = record.get("retrieved_at")
        evidence_id = _evidence(
            cur,
            key=(
                f"cp2:funding:{index}:"
                f"{hashlib.sha256((source_url or '').encode()).hexdigest()[:12]}"
            ),
            source_url=source_url,
            evidence_type="institution_listed_funding_observation",
            directness="direct",
            route="saved_cp2_funding_source",
            locator=evidence_record.get("locator"),
            excerpt=excerpt,
            retrieved_at=source_date,
            allowed_use="research_replay_only",
            provenance={"record": record, "scope": item.get("scope")},
        )
        evidence_count += 1
        project_title = str(record.get("project_title") or "") or None
        project_key = (
            "funding:"
            + hashlib.sha256(
                json.dumps(
                    [source_url, institution_name, project_title, evidence_record.get("locator")],
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
        )
        cur.execute(
            """INSERT INTO research_project(project_key,title,status,start_date,end_date,attributes)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT (project_key) DO UPDATE SET
                 title=EXCLUDED.title,status=COALESCE(research_project.status,EXCLUDED.status),
                 attributes=research_project.attributes || EXCLUDED.attributes RETURNING id""",
            (
                project_key,
                project_title,
                record.get("published_status"),
                record.get("project_start_date")
                if isinstance(record.get("project_start_date"), str)
                and len(record["project_start_date"]) == 10
                else None,
                record.get("project_end_date")
                if isinstance(record.get("project_end_date"), str)
                and len(record["project_end_date"]) == 10
                else None,
                json.dumps(
                    {
                        "record_type": record.get("record_type"),
                        "reported_period": record.get("reported_period"),
                        "listed_amount": record.get("listed_amount"),
                        "listed_amount_unit": record.get("amount_unit"),
                        "investigator_list": record.get("investigator_list"),
                        "principal_investigator": record.get("principal_investigator"),
                        "amount_confidence": "reported_source_value_not_remaining_budget",
                        "source_status_conflict": record.get("status_conflict"),
                        "available_purchasing_budget": None,
                    }
                ),
            ),
        )
        project_id = cur.fetchone()[0]
        project_count += 1
        cur.execute(
            """INSERT INTO funding_observation(
                   project_id,institution_id,funder,amount,amount_unit,currency,
                   equipment_allocation,status,evidence_id,source_scope)
               VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,'institution_project_listing')
               ON CONFLICT DO NOTHING""",
            (
                project_id,
                institution_id,
                record.get("funding_agency"),
                _listed_amount(record.get("listed_amount")),
                record.get("amount_unit") or record.get("amount_unit"),
                record.get("currency"),
                json.dumps(record.get("equipment_specific_allocation")),
                record.get("published_status"),
                evidence_id,
            ),
        )
        _claim(
            cur,
            claim_key=f"cp2:funding:{index}:listed-project-claim",
            subject_type="research_project",
            subject_id=project_id,
            predicate="institution_listed_project_and_funding",
            object_value={
                "title": project_title,
                "listed_amount": record.get("listed_amount"),
                "amount_unit": record.get("amount_unit"),
                "remaining_budget": None,
                "equipment_allocation": record.get("equipment_specific_allocation"),
            },
            state="candidate",
            evidence_id=evidence_id,
        )
        funding_count += 1
        claim_count += 1

    for index, (_, item) in enumerate(_jsonl(root / "equipment_evidence.jsonl")):
        equipment_count += 1
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        institution_name = str(item.get("institution") or record.get("institution") or "")
        institution_id = (
            _institution(cur, institution_name, country_code="IN") if institution_name else None
        )
        facility_name = str(item.get("facility") or record.get("laboratory_facility") or "")
        facility_id = None
        if facility_name:
            facility_key = f"{institution_id}:{' '.join(facility_name.split()).casefold()}"
            cur.execute(
                """INSERT INTO facility(facility_key,institution_id,name,attributes)
                   VALUES (%s,%s,%s,%s::jsonb)
                   ON CONFLICT (facility_key) DO UPDATE SET name=EXCLUDED.name RETURNING id""",
                (
                    facility_key,
                    institution_id,
                    facility_name,
                    json.dumps({"source_scope": item.get("scope")}),
                ),
            )
            facility_id = cur.fetchone()[0]
            facility_count += 1
        evidence_ids: list[Any] = []
        source_url = record.get("source_url")
        for evidence_index, observation in enumerate(record.get("evidence", [])):
            if not isinstance(observation, dict):
                continue
            evidence_ids.append(
                _evidence(
                    cur,
                    key=f"cp2:equipment:{index}:evidence:{evidence_index}",
                    source_url=source_url,
                    evidence_type="public_facility_equipment_listing",
                    directness="direct",
                    route="saved_cp2_equipment_source",
                    locator=observation.get("locator"),
                    excerpt=observation.get("excerpt"),
                    retrieved_at=record.get("retrieved_at"),
                    allowed_use="research_replay_only",
                    provenance={
                        "scope": item.get("scope"),
                        "uncertainty": record.get("uncertainty"),
                    },
                )
            )
            evidence_count += 1
        primary_evidence_id = evidence_ids[0] if evidence_ids else None
        manufacturer = record.get("manufacturer")
        model = record.get("model")
        equipment_class = record.get("equipment_category")
        cur.execute(
            """INSERT INTO equipment_listing(
                   institution_id,facility_id,manufacturer,model,equipment_class,
                   observed_at,installation_date,person_owner_id,evidence_id,attributes)
               VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,%s,%s::jsonb)
               ON CONFLICT DO NOTHING RETURNING id""",
            (
                institution_id,
                facility_id,
                manufacturer,
                model,
                equipment_class,
                record.get("retrieved_at"),
                primary_evidence_id,
                json.dumps(
                    {
                        "equipment_name": record.get("equipment_name"),
                        "operating_status": record.get("operating_status"),
                        "scientific_applications": record.get("scientific_applications"),
                        "responsible_faculty_or_staff": record.get("responsible_faculty_or_staff"),
                        "scope": item.get("scope"),
                        "uncertainty": record.get("uncertainty"),
                        "ownership": None,
                        "installation_date": None,
                    }
                ),
            ),
        )
        equipment_row = cur.fetchone()
        if equipment_row:
            equipment_id = equipment_row[0]
            for evidence_id in evidence_ids:
                _claim(
                    cur,
                    claim_key=f"cp2:equipment:{index}:listing-claim:{evidence_id}",
                    subject_type="equipment_listing",
                    subject_id=equipment_id,
                    predicate="facility_lists_equipment",
                    object_value={"equipment_name": record.get("equipment_name"), "model": model},
                    state="candidate",
                    evidence_id=evidence_id,
                )
                claim_count += 1
    return {
        "projects": project_count,
        "funding_observations": funding_count,
        "facilities": facility_count,
        "equipment_listings": equipment_count,
        "evidence": evidence_count,
        "claims": claim_count,
    }


def _import_cp2_temporal(cur: Cursor, root: Path) -> dict[str, int]:
    affiliations = 0
    evidence_count = 0
    for _, (_, item) in enumerate(_jsonl(root / "temporal_evidence.jsonl")):
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        researcher_key = str(item.get("researcher_id") or record.get("researcher_id") or "")
        researcher_id = _researcher_for_key(cur, researcher_key)
        if not researcher_id:
            continue
        for row_index, history in enumerate(record.get("affiliation_history", [])):
            if not isinstance(history, dict):
                continue
            institution_name = str(
                history.get("institution_name") or history.get("institution_id") or ""
            )
            if not institution_name:
                continue
            identifiers = ()
            institution_key = history.get("institution_id")
            if isinstance(institution_key, str) and institution_key.startswith(
                "https://openalex.org/I"
            ):
                identifiers = (("openalex_institution", institution_key.rsplit("/", 1)[-1]),)
            institution_id = _institution(
                cur, institution_name, country_code="IN", identifiers=identifiers
            )
            work_id = str(history.get("work_id") or "")
            source_url = str(history.get("source_url") or "")
            publication_date = history.get("publication_date")
            evidence_id = _evidence(
                cur,
                key=f"cp2:temporal:{researcher_key}:{work_id}:{row_index}",
                source_url=source_url or None,
                evidence_type="publication_time_affiliation_metadata",
                directness="provider_mediated",
                route="saved_temporal_openalex_metadata",
                source_date=publication_date,
                source_date_precision=(
                    "day" if publication_date and len(str(publication_date)) == 10 else None
                ),
                locator="saved OpenAlex work authorship affiliation metadata",
                excerpt=None,
                allowed_use="research_replay_only",
                provenance={"researcher_id": researcher_key, "work_id": work_id},
            )
            evidence_count += 1
            cur.execute(
                """INSERT INTO affiliation(
                       researcher_id,institution_id,role,valid_from,valid_to,temporal_scope,evidence_id)
                   VALUES (%s,%s,'publication affiliation',%s,%s,'publication_time',%s)
                   ON CONFLICT DO NOTHING""",
                (researcher_id, institution_id, publication_date, publication_date, evidence_id),
            )
            affiliations += 1
        temporal_class = record.get("temporal_classification")
        if temporal_class:
            source_observation = record.get("historical_relevance_evidence") or {}
            if isinstance(source_observation, dict) and source_observation.get("source_url"):
                evidence_id = _evidence(
                    cur,
                    key=f"cp2:temporal:{researcher_key}:classification",
                    source_url=str(source_observation["source_url"]),
                    evidence_type="temporal_relevance_observation",
                    directness="direct"
                    if source_observation.get("route") == "direct"
                    else "provider_mediated",
                    route=str(source_observation.get("route") or "saved_temporal_source"),
                    locator=source_observation.get("locator"),
                    excerpt=source_observation.get("excerpt"),
                    retrieved_at=source_observation.get("retrieved_at"),
                    source_date=source_observation.get("source_date"),
                    source_date_precision=source_observation.get("source_date_precision"),
                    allowed_use="research_replay_only",
                    provenance={
                        "classification": temporal_class,
                        "uncertainty": record.get("uncertainty"),
                    },
                )
                evidence_count += 1
                _claim(
                    cur,
                    claim_key=f"cp2:temporal:{researcher_key}:classification-claim",
                    subject_type="researcher",
                    subject_id=researcher_id,
                    predicate="historical_temporal_relevance_assessment",
                    object_value={
                        "classification": temporal_class,
                        "reasoning": record.get("classification_reasoning"),
                        "uncertainty": record.get("uncertainty"),
                    },
                    state="candidate",
                    evidence_id=evidence_id,
                )
    return {"publication_time_affiliations": affiliations, "evidence": evidence_count}


def _import_cp2_reviews(cur: Cursor, root: Path) -> int:
    decisions = {"supported": "confirmed", "unsupported": "incorrect", "partial": "unresolved"}
    count = 0
    for _, item in _jsonl(root / "independent_review_results.jsonl"):
        candidate = str(item.get("candidate_id") or "")
        researcher_id = _researcher_for_key(cur, candidate)
        if not researcher_id:
            continue
        for dimension in ("scientific_relevance", "identity_accuracy", "source_attribution"):
            value = item.get(dimension)
            if not value:
                continue
            claim_key = f"cp2-review:{item.get('review_case_id')}:{dimension}"
            claim_id = _claim(
                cur,
                claim_key=claim_key,
                subject_type="researcher",
                subject_id=researcher_id,
                predicate=f"independent_{dimension}_review",
                object_value={"decision": value, "reviewer_notes": item.get("reviewer_notes")},
                state="candidate",
            )
            decision = decisions.get(str(value), "unresolved")
            cur.execute(
                """INSERT INTO verification(
                       claim_id,decision,verifier_type,verified_at,rationale,evidence_set)
                   VALUES (%s,%s,'cp2_frozen_independent_review',now(),%s,%s::jsonb)
                   ON CONFLICT DO NOTHING""",
                (
                    claim_id,
                    decision,
                    item.get("uncertainty"),
                    json.dumps(
                        {
                            "review_case_id": item.get("review_case_id"),
                            "source_locators": item.get("source_locators", []),
                            "direct_original_evidence_adequate": item.get(
                                "direct_original_evidence_adequate"
                            ),
                            "recorded_from_frozen_review_artifact": True,
                        }
                    ),
                ),
            )
            count += 1
    return count


def import_cp2_r4(conn: Connection, results_dir: str | Path) -> ImportSummary:
    """Archive all required CP2-R4 artifacts and normalize conservative identity/work rows.

    The function is offline. It reads only the saved result files and performs all SQL
    changes in a single transaction. Existing experiment files are never modified.
    """
    root = Path(results_dir)
    missing = [name for name in CP2_FILES if not (root / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing CP2-R4 inputs: {', '.join(missing)}")
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            run_id = _begin_run(cur, "cp2_r4", root)
            archived = sum(_archive_jsonl(cur, run_id, root, name) for name in CP2_FILES)
            researchers = _upsert_researchers(cur, root)
            publications = _upsert_publications(cur, root)
            evidence_count = _import_cp2_evidence(cur, root)
            identity_links = _import_cp2_identity_links(cur, root)
            institution_people, institution_claims, institution_evidence = (
                _import_cp2_institution_people(cur, root)
            )
            funding_equipment = _import_cp2_funding_and_equipment(cur, root)
            temporal = _import_cp2_temporal(cur, root)
            review_decisions = _import_cp2_reviews(cur, root)
            _finish_run(cur, run_id, archived)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return ImportSummary(
        dataset="cp2_r4",
        archived_records=archived,
        normalized_entities={
            "researchers": researchers,
            "publications": publications,
            "evidence": evidence_count,
            "identity_links": identity_links,
            "institution_people": institution_people,
            "institution_claims": institution_claims,
            "institution_evidence": institution_evidence,
            **funding_equipment,
            "temporal_publication_affiliations": temporal["publication_time_affiliations"],
            "temporal_evidence": temporal["evidence"],
            "review_decisions": review_decisions,
        },
    )


def _source_id_for_product(cur: Cursor, source: Mapping[str, Any]) -> Any:
    url = str(source.get("url") or "")
    if not url:
        return None
    key = f"manufacturer:{url}"
    return _source_id(cur, key, str(source.get("title") or url), "manufacturer_document")


def _import_product(cur: Cursor, raw: Mapping[str, Any]) -> None:
    product = ManufacturerProduct.model_validate(raw)
    cur.execute(
        """INSERT INTO manufacturer(name) VALUES (%s)
           ON CONFLICT (name) DO UPDATE SET name=EXCLUDED.name
           RETURNING id""",
        (product.manufacturer,),
    )
    manufacturer_id = cur.fetchone()[0]
    cur.execute(
        """INSERT INTO product_family(manufacturer_id, name) VALUES (%s,%s)
           ON CONFLICT (manufacturer_id, name) DO UPDATE SET name=EXCLUDED.name RETURNING id""",
        (manufacturer_id, product.product_family),
    )
    family_id = cur.fetchone()[0]
    cur.execute(
        """INSERT INTO product_model(family_id, model_key, name, attributes)
           VALUES (%s,%s,%s,%s::jsonb)
           ON CONFLICT (model_key) DO UPDATE SET name=EXCLUDED.name, attributes=EXCLUDED.attributes
           RETURNING id""",
        (family_id, product.id, product.model, json.dumps({"category": product.category})),
    )
    model_id = cur.fetchone()[0]
    source_id = _source_id_for_product(cur, product.source)
    for claim in product.claims:
        status = claim.status
        retrieved_on = product.source.get("retrieved_on")
        cur.execute(
            """INSERT INTO evidence(source_id, evidence_key, evidence_type, directness, source_url,
                                    canonical_url, retrieval_route, retrieved_at, retrieval_date,
                                    retrieval_date_precision, locator, excerpt, source_date,
                                    source_date_precision, access_status,
                                    allowed_use, provenance)
               VALUES (%s,%s,'manufacturer_excerpt','direct',%s,%s,
                       'saved_experiment_excerpt',NULL,%s,'day',%s,%s,%s,%s,'public','unknown',%s::jsonb)
               ON CONFLICT (evidence_key) DO UPDATE SET excerpt=EXCLUDED.excerpt
               RETURNING id""",
            (
                source_id,
                f"cp4:{product.id}:{claim.field}:{claim.locator or ''}",
                product.source.get("url"),
                product.source.get("url"),
                date.fromisoformat(str(retrieved_on)) if retrieved_on else None,
                claim.locator,
                claim.quote,
                product.source.get("document_date"),
                "day" if product.source.get("document_date") else None,
                json.dumps(
                    {
                        "product_id": product.id,
                        "source_title": product.source.get("title"),
                        "format": product.source.get("format"),
                        "retrieved_on": product.source.get("retrieved_on"),
                        "original_snapshot_preserved": False,
                    }
                ),
            ),
        )
        evidence_row = cur.fetchone()
        evidence_id = evidence_row[0] if evidence_row else None
        value = {"value": claim.value}
        for key in (
            "original_value",
            "original_unit",
            "normalized_value",
            "normalized_unit",
            "comparison_operator",
            "minimum",
            "maximum",
        ):
            if key in claim.model_extra:
                value[key] = claim.model_extra[key]
        dependency = claim.configuration_dependency
        if (
            dependency is None
            and product.manufacturer == "Korvus Technology"
            and product.model in {"HEX", "HEX-L", "HEX-XL"}
            and claim.field == "magnetron_power_modes"
        ):
            # CP4's own source-reviewed regression found this dependency omitted
            # from the frozen rows: these modes are part of the optional FISSION
            # source, not a bare model capability.
            dependency = "FISSION magnetron source (selection/installation required)"
        conditions = {
            "measurement_conditions": claim.measurement_conditions,
            "configuration_dependency": dependency,
        }
        module_id = None
        if dependency:
            module_name = dependency.strip()
            module_key = f"{product.id}:{module_name.casefold().replace(' ', '_')}"
            cur.execute(
                """INSERT INTO product_module(family_id, module_key, name, attributes)
                   VALUES (%s,%s,%s,'{}'::jsonb)
                   ON CONFLICT (module_key) DO UPDATE SET name=EXCLUDED.name
                   RETURNING id""",
                (family_id, module_key, module_name),
            )
            module_id = cur.fetchone()[0]
            # A documented capability dependent on an unconfirmed module does
            # not imply that the module is present on the customer's instrument.
            availability = "optional"
            cur.execute(
                """INSERT INTO model_module(model_id,module_id,availability,dependency,evidence_id)
                   VALUES (%s,%s,%s,%s::jsonb,%s)
                   ON CONFLICT (model_id,module_id) DO UPDATE SET
                     availability=EXCLUDED.availability,
                     dependency=COALESCE(model_module.dependency,EXCLUDED.dependency),
                     evidence_id=COALESCE(model_module.evidence_id,EXCLUDED.evidence_id)""",
                (
                    model_id,
                    module_id,
                    availability,
                    json.dumps({"reason": dependency}),
                    evidence_id,
                ),
            )
        # The extracted status records what the brochure says. Verification remains
        # candidate until a separate, source-level decision is imported.
        cur.execute(
            """INSERT INTO product_capability(model_id, capability_key, value, status,
                                              conditions, module_id, evidence_id)
               VALUES (%s,%s,%s::jsonb,%s,%s::jsonb,%s,%s)
               ON CONFLICT (model_id, capability_key, module_id, evidence_id) DO NOTHING""",
            (
                model_id,
                claim.field,
                json.dumps(value),
                status,
                json.dumps(conditions),
                module_id,
                evidence_id,
            ),
        )
        _claim(
            cur,
            claim_key=f"cp4:product:{product.id}:{claim.field}:{claim.locator or ''}",
            subject_type="product_model",
            subject_id=model_id,
            predicate=f"manufacturer_documented:{claim.field}",
            object_value={"value": claim.value, "status": status, "conditions": conditions},
            state="candidate",
            scope="manufacturer_private",
            evidence_id=evidence_id,
        )


def _upsert_technique(cur: Cursor, original_term: str) -> Any:
    canonical = " ".join(original_term.split()).casefold()
    cur.execute(
        """SELECT technique_id FROM technique_alias
           WHERE lower(alias)=lower(%s) AND relation IN ('exact_synonym','abbreviation')
           ORDER BY technique_id LIMIT 1""",
        (canonical,),
    )
    alias_row = cur.fetchone()
    if alias_row:
        return alias_row[0]
    cur.execute(
        """INSERT INTO technique(canonical_name, registry_version) VALUES (%s,'cp4-import-v1')
           ON CONFLICT (canonical_name) DO UPDATE SET canonical_name=EXCLUDED.canonical_name
           RETURNING id""",
        (canonical,),
    )
    row = cur.fetchone()
    return row[0] if row else None


def _import_terminology_registry(cur: Cursor, root: Path) -> int:
    rows = list(
        csv.DictReader((root / "evidence/terminology_registry.csv").read_text().splitlines())
    )
    count = 0
    for row in rows:
        canonical = " ".join(str(row.get("canonical") or "").split()).casefold()
        term = " ".join(str(row.get("term") or "").split()).casefold()
        relation = str(row.get("relationship") or "related").casefold()
        if not canonical or not term or relation == "distinct":
            continue
        canonical_id = _upsert_technique(cur, canonical)
        if relation in {"exact", "synonym", "spelling", "exact_synonym"}:
            alias_relation = "exact_synonym"
        elif relation in {"abbreviation", "acronym"}:
            alias_relation = "abbreviation"
        elif relation in {"narrower", "broader", "related", "complementary"}:
            alias_relation = relation
        else:
            alias_relation = "related"
        cur.execute(
            """INSERT INTO technique_alias(technique_id,alias,relation)
               VALUES (%s,%s,%s) ON CONFLICT (alias,technique_id)
               DO UPDATE SET relation=EXCLUDED.relation""",
            (canonical_id, term, alias_relation),
        )
        if (
            alias_relation in {"narrower", "broader", "related", "complementary"}
            and term != canonical
        ):
            other_id = _upsert_technique(cur, term)
            cur.execute(
                """INSERT INTO technique_relation(source_technique_id,target_technique_id,relation)
                   VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                (canonical_id, other_id, alias_relation),
            )
        count += 1
    return count


def _import_research_record(cur: Cursor, raw: Mapping[str, Any]) -> None:
    record = ResearchRecord.model_validate(raw)
    publication_key = str(record.doi or record.id or record.url or record.title)
    metadata: dict[str, Any] = {
        "cp4_record_id": record.id,
        "limitations": raw.get("limitations"),
        "source_level": raw.get("source_level"),
    }
    if record.year is not None:
        metadata["year"] = record.year
    cur.execute(
        """INSERT INTO publication(publication_key,title,doi,metadata)
           VALUES (%s,%s,%s,%s::jsonb)
           ON CONFLICT (publication_key) DO UPDATE SET
             title=EXCLUDED.title, doi=COALESCE(publication.doi,EXCLUDED.doi),
             metadata=publication.metadata || EXCLUDED.metadata
           RETURNING id""",
        (publication_key, record.title, record.doi, json.dumps(metadata)),
    )
    row = cur.fetchone()
    publication_id = row[0] if row else None
    source_url = str(record.url or "")
    for evidence_type, rows in (
        ("method", record.method_evidence),
        ("parameter", record.research_parameters),
    ):
        for index, observation in enumerate(rows):
            if not isinstance(observation, dict):
                continue
            locator = observation.get("locator")
            quote = observation.get("quote")
            evidence_key = f"cp4:research:{publication_key}:{evidence_type}:{index}"
            evidence_id = None
            if source_url:
                source_id = _source_id(
                    cur, f"research:{source_url}", record.title, "scientific_publication"
                )

                cur.execute(
                    """INSERT INTO evidence(source_id,evidence_key,evidence_type,directness,
                                            source_url,canonical_url,retrieval_route,retrieved_at,
                                            retrieval_date,retrieval_date_precision,
                                            locator,excerpt,access_status,allowed_use,provenance)
                       VALUES (%s,%s,%s,'unknown',%s,%s,'saved_cp4_excerpt',NULL,%s,'day',%s,%s,
                               'unknown','unknown',%s::jsonb)
                       ON CONFLICT (evidence_key) DO UPDATE SET
                         excerpt=COALESCE(evidence.excerpt,EXCLUDED.excerpt)
                       RETURNING id""",
                    (
                        source_id,
                        evidence_key,
                        f"cp4_{evidence_type}_observation",
                        source_url,
                        source_url,
                        record.retrieved_on,
                        locator,
                        quote,
                        json.dumps(
                            {"attribution": observation.get("attribution"), "raw": observation}
                        ),
                    ),
                )
                evidence_row = cur.fetchone()
                evidence_id = evidence_row[0] if evidence_row else None
            if evidence_type == "method":
                term = str(observation.get("technique") or "unknown")
                technique_id = _upsert_technique(cur, term)
                attribution = str(observation.get("attribution") or "unknown").casefold()
                performer = str(observation.get("performer") or "").casefold()
                role_map = {
                    "performed": "performed",
                    "mentioned": "background",
                    "background": "background",
                    "literature_review": "literature_review",
                    "reference-only": "reference_only",
                    "facility": "collaborator_or_facility",
                    "collaborator": "collaborator_or_facility",
                    "proposed": "proposed_future_work",
                    "future work": "proposed_future_work",
                }
                role = role_map.get(attribution, "unknown")
                if any(
                    term in performer
                    for term in ("shared facility", "facility-based", "facility use")
                ):
                    role = "collaborator_or_facility"
                if role not in {
                    "performed",
                    "abstract_supported",
                    "background",
                    "literature_review",
                    "reference_only",
                    "collaborator_or_facility",
                    "proposed_future_work",
                    "unknown",
                }:
                    role = "unknown"
                cur.execute(
                    """INSERT INTO research_method(publication_id,technique_id,original_term,
                                                   experimental_role,method_context,attribution,
                                                   verification_state,evidence_id)
                       SELECT %s,%s,%s,%s,%s,%s,'candidate',%s
                       WHERE NOT EXISTS (SELECT 1 FROM research_method
                         WHERE publication_id=%s AND original_term=%s
                           AND experimental_role=%s AND evidence_id IS NOT DISTINCT FROM %s)""",
                    (
                        publication_id,
                        technique_id,
                        term,
                        role,
                        observation.get("context"),
                        observation.get("performer") or observation.get("attribution"),
                        evidence_id,
                        publication_id,
                        term,
                        role,
                        evidence_id,
                    ),
                )
            else:
                value = {key: observation.get(key) for key in ("value", "unit")}
                cur.execute(
                    """INSERT INTO research_parameter(
                           publication_id,canonical_parameter,original_term,
                                                       original_value,conditions,verification_state,evidence_id)
                       SELECT %s,%s,%s,%s::jsonb,%s::jsonb,'candidate',%s
                       WHERE NOT EXISTS (SELECT 1 FROM research_parameter WHERE publication_id=%s
                         AND original_term=%s AND evidence_id IS NOT DISTINCT FROM %s)""",
                    (
                        publication_id,
                        None,
                        str(observation.get("name") or "unspecified parameter"),
                        json.dumps(value),
                        json.dumps({"condition": observation.get("condition")}),
                        evidence_id,
                        publication_id,
                        str(observation.get("name") or "unspecified parameter"),
                        evidence_id,
                    ),
                )


def _import_cp4_specification_reviews(cur: Cursor, root: Path) -> dict[str, int]:
    decisions = {"confirmed": "confirmed", "incorrect": "incorrect", "unclear": "unresolved"}
    counts = {"confirmed": 0, "incorrect": 0, "unresolved": 0}
    with (root / "results/expected_specification_review.csv").open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        for row in csv.DictReader(handle):
            product_name = str(row.get("product") or "")
            cur.execute(
                """SELECT pm.id FROM product_model pm
                       JOIN product_family pf ON pf.id=pm.family_id
                       JOIN manufacturer m ON m.id=pf.manufacturer_id
                       WHERE lower(pm.name)=lower(%s)
                          OR lower(m.name || ' ' || pm.name)=lower(%s)
                          OR lower(pm.name)=lower(regexp_replace(%s,'^.* ',''))
                       ORDER BY pm.model_key LIMIT 1""",
                (product_name, product_name, product_name),
            )
            model_row = cur.fetchone()
            if not model_row:
                raise ValueError(f"CP4 review refers to unknown product model {product_name!r}")
            model_id = model_row[0]
            decision = decisions.get(str(row.get("independent_result") or ""), "unresolved")
            claim_id = _claim(
                cur,
                claim_key=f"cp4:spec-review:{row.get('claim_id')}",
                subject_type="product_model",
                subject_id=model_id,
                predicate=f"independent_specification_review:{row.get('field')}",
                object_value={
                    "frozen_claim_id": row.get("claim_id"),
                    "field": row.get("field"),
                    "frozen_prediction": row.get("frozen_prediction"),
                    "source_first_expectation": row.get("source_first_expectation"),
                    "independent_result": row.get("independent_result"),
                    "original_source_and_locator": row.get("original_source_and_locator"),
                    "review_note": row.get("review_note"),
                },
                state="candidate",
                scope="manufacturer_private",
            )
            cur.execute(
                """INSERT INTO verification(
                       claim_id,decision,verifier_type,verified_at,rationale,evidence_set)
                   VALUES (%s,%s,'cp4_frozen_independent_specification_review',now(),%s,%s::jsonb)
                   ON CONFLICT DO NOTHING""",
                (
                    claim_id,
                    decision,
                    row.get("review_note") or row.get("independent_result"),
                    json.dumps(
                        {
                            "claim_id": row.get("claim_id"),
                            "original_source_and_locator": row.get("original_source_and_locator"),
                            "recorded_from_frozen_cp4_review": True,
                        }
                    ),
                ),
            )
            counts[decision] += 1
    return counts


def import_cp4(conn: Connection, experiment_dir: str | Path) -> ImportSummary:
    """Archive CP4 inputs and stage model-scoped manufacturer claims as unverified candidates."""
    root = Path(experiment_dir)
    manufacturer_path = root / "evidence/manufacturers.json"
    research_path = root / "evidence/research.json"
    mapping_path = root / "mapping.json"
    supplementary = (
        root / "evidence/compatibility_controls.json",
        root / "evidence/terminology_registry.csv",
        root / "results/expected_specification_review.csv",
        root / "results/product_intelligence_profiles.jsonl",
    )
    for path in (manufacturer_path, research_path, mapping_path, *supplementary):
        if not path.is_file():
            raise FileNotFoundError(path)
    manufacturer_data = json.loads(manufacturer_path.read_text(encoding="utf-8"))
    research_data = json.loads(research_path.read_text(encoding="utf-8"))
    products = manufacturer_data.get("products", [])
    parsed_products = [ManufacturerProduct.model_validate(item) for item in products]
    parsed_research = [ResearchRecord.model_validate(item) for item in research_data]
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            run_id = _begin_run(cur, "cp4", root)
            archived = _archive_json(cur, run_id, root, "evidence/manufacturers.json")
            archived += _archive_json(cur, run_id, root, "evidence/research.json")
            archived += _archive_json(cur, run_id, root, "mapping.json")
            archived += _archive_json(cur, run_id, root, "evidence/compatibility_controls.json")
            archived += _archive_csv(cur, run_id, root, "evidence/terminology_registry.csv")
            archived += _archive_csv(cur, run_id, root, "results/expected_specification_review.csv")
            archived += _archive_jsonl(
                cur, run_id, root, "results/product_intelligence_profiles.jsonl"
            )
            for product in parsed_products:
                _import_product(cur, product.model_dump(mode="json"))
            terminology_rows = _import_terminology_registry(cur, root)
            for record in parsed_research:
                _import_research_record(cur, record.model_dump(mode="json"))
            specification_reviews = _import_cp4_specification_reviews(cur, root)
            _finish_run(cur, run_id, archived)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return ImportSummary(
        dataset="cp4",
        archived_records=archived,
        normalized_entities={
            "product_models": len(parsed_products),
            "research_publications": len(parsed_research),
            "terminology_rows": terminology_rows,
            "specification_reviews_confirmed": specification_reviews["confirmed"],
            "specification_reviews_incorrect": specification_reviews["incorrect"],
            "specification_reviews_unresolved": specification_reviews["unresolved"],
        },
    )

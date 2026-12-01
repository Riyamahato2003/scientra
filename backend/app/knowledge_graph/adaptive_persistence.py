"""Project durable adaptive research artifacts into the relational knowledge graph."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb

from app.cp5.evidence import canonical, exact_quote, key
from app.discovery.urls import canonicalize_url
from app.knowledge_graph.publication_evidence import (
    doi_url_identifies_work,
    is_stable_arxiv_work_url,
    publication_header_binds_byline,
)
from app.knowledge_graph.validation_policy import (
    CURRENT_POLICY,
    LEGACY_POLICY,
    MATERIAL_CLAIM_KINDS,
    duplicate_publication_source,
)

_DATASET = "adaptive_scientific_research_v1"
_MODE_LIVE = {"authorized_keyless_experiment", "authorized_live"}
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_HEX = re.compile(r"[a-f0-9]{64}")
_INDEPENDENT_CLAIM_KINDS = MATERIAL_CLAIM_KINDS
_RECENT_CLAIM_KINDS = {
    "current_affiliation",
    "recent_activity",
    "dated_event_role",
    "commercial_demand",
    "equipment_requirement",
    "procurement_signal",
}
_AXES = (
    "researcher_identity",
    "scientific_relevance",
    "publication_affiliation",
    "current_affiliation_assessment",
    "research_currency",
    "commercial_demand",
)
_DECISIONS = {
    "supported": ("supported", "confirmed", "supports"),
    "contradicted": ("disputed", "incorrect", "contradicts"),
    "partial": ("candidate", "unresolved", "context"),
    "unresolved": ("insufficient_evidence", "unresolved", "context"),
}


@dataclass(frozen=True)
class CapturedSource:
    source_id: str
    url: str
    route: str
    locator: str
    retrieved_at: datetime
    text: str
    retained_sha256: str
    original_sha256: str | None
    allowed_use: str
    truncated: bool

    @property
    def direct(self) -> bool:
        return self.route == "direct_public_source"

    @classmethod
    def from_event(cls, data: dict[str, Any]) -> CapturedSource:
        fields = dict(data)
        source_id = fields.pop("source_id")
        if source_id != key("source", fields):
            raise ValueError("captured source ID mismatch")
        retained_digest = _digest(fields["text"])
        if retained_digest != fields.get("retained_sha256"):
            raise ValueError("captured source digest mismatch")
        original_digest = fields.get("original_sha256")
        if original_digest is not None and not _HEX.fullmatch(original_digest):
            raise ValueError("captured original digest is malformed")
        return cls(
            source_id=source_id,
            url=canonicalize_url(fields["url"]),
            route=fields["route"],
            locator=fields["locator"],
            retrieved_at=_timestamp(fields["retrieved_at"]),
            text=fields["text"],
            retained_sha256=retained_digest,
            original_sha256=original_digest,
            allowed_use=fields.get("allowed_use") or "unknown",
            truncated=fields["truncated"],
        )


@dataclass(frozen=True)
class Assessment:
    lead: dict[str, Any]
    review_at: datetime | None
    supported: bool


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("journal timestamps require a timezone")
    return parsed


def _verified_events(
    result: dict[str, Any], events: Iterable[dict[str, Any]]
) -> tuple[str, dict[str, CapturedSource], list[Assessment]]:
    previous = "0" * 64
    sources: dict[str, CapturedSource] = {}
    reviews: dict[str, tuple[dict[str, Any], datetime]] = {}
    pending: dict[str, dict[str, Any]] = {}
    incomplete: dict[str, dict[str, Any]] = {}
    independent_sources: dict[str, dict[str, CapturedSource]] = {}
    for sequence, event in enumerate(events, start=1):
        body = {field: value for field, value in event.items() if field != "event_hash"}
        digest = _digest(canonical(body))
        if (
            event.get("sequence") != sequence
            or event.get("previous_hash") != previous
            or event.get("event_hash") != digest
        ):
            raise ValueError("adaptive research journal failed integrity checking")
        previous = digest
        kind = event["kind"]
        data = event["data"]
        if kind == "web_source":
            source = CapturedSource.from_event(data)
            if source.source_id in sources:
                raise ValueError("journal duplicated a captured source")
            sources[source.source_id] = source
        elif kind == "lead_candidate":
            pending[data["lead_id"]] = data
        elif kind == "independent_candidate_source":
            lead_id = data["lead_id"]
            source = sources.get(data.get("source_id", ""))
            if (
                lead_id not in pending
                or source is None
                or not source.direct
                or data.get("url") != source.url
                or any(
                    source_id != source.source_id and earlier.url == source.url
                    for source_id, earlier in sources.items()
                )
                or not isinstance(data.get("validation_round"), int)
                or isinstance(data.get("validation_round"), bool)
                or data["validation_round"] < 1
            ):
                raise ValueError("independent candidate source is not journal-backed")
            candidate_sources = independent_sources.setdefault(lead_id, {})
            if source.source_id in candidate_sources:
                raise ValueError("journal duplicated an independent candidate source")
            candidate_sources[source.source_id] = source
        elif kind == "candidate_review_incomplete":
            lead_id = data["lead_id"]
            if lead_id in incomplete:
                raise ValueError("journal duplicated an incomplete assessment")
            incomplete[lead_id] = data
        elif kind == "independent_lead_review":
            lead_id = data["lead_id"]
            if lead_id in reviews:
                raise ValueError("independent review duplicated a candidate")
            reviews[lead_id] = (data, _timestamp(event["at"]))

    if "journal_head_sha256" in result and result["journal_head_sha256"] != previous:
        raise ValueError("adaptive result does not match its journal")
    seen: set[str] = set()
    assessments: list[Assessment] = []
    for lane in ("supported", "withheld"):
        rows = result.get(lane, [])
        if not isinstance(rows, list):
            raise ValueError("adaptive result candidate lane must be a list")
        for row in rows:
            lead_id = row["lead_id"]
            if lead_id in seen:
                raise ValueError("adaptive result duplicated a candidate")
            if lane == "withheld" and row.get("review") is None:
                if lead_id in reviews or row.get("disposition") != "unresolved":
                    raise ValueError("incomplete assessment conflicts with independent review")
                if lead_id in incomplete:
                    if canonical(incomplete[lead_id]) != canonical(row):
                        raise ValueError("incomplete assessment does not match its journal")
                elif lead_id not in pending or row.get("name") != pending[lead_id].get("name"):
                    raise ValueError("incomplete assessment has no captured candidate")
                seen.add(lead_id)
                assessments.append(Assessment(row, None, False))
                continue
            review_entry = reviews.get(lead_id)
            journaled = review_entry[0] if review_entry else None
            if journaled is None or canonical(journaled) != canonical(row):
                raise ValueError("candidate assessment does not match its independent review")
            review = row["review"]
            if review.get("lead_id") != lead_id or len(review["claim_verdicts"]) != len(
                row["claims"]
            ):
                raise ValueError("independent review is incomplete")
            _verify_independent_validation(
                row,
                sources,
                independent_sources.get(lead_id, {}),
                result,
                require_support=lane == "supported",
                require_policy=(
                    result.get("research_planner") == "deep_agents"
                    or row.get("independent_validation_policy") is not None
                    or bool(independent_sources.get(lead_id))
                ),
            )
            seen.add(lead_id)
            assessments.append(Assessment(row, review_entry[1], lane == "supported"))
    seen_reviewed = set(reviews) - seen
    if seen_reviewed and result.get("status") not in {"blocked", "failed", "cancelled"}:
        raise ValueError("adaptive result omitted a journaled independent assessment")
    for lead_id in sorted(seen_reviewed):
        row, at = reviews[lead_id]
        assessments.append(Assessment(row, at, False))
    if set(incomplete) - seen:
        raise ValueError("adaptive result omitted an incomplete assessment")
    for lead_id, row in pending.items():
        if lead_id not in seen and lead_id not in reviews:
            assessments.append(Assessment(row, None, False))
    if assessments and previous == "0" * 64:
        raise ValueError("candidate assessments require a journal")
    return previous, sources, assessments


def _claim_id(lead_id: str, claim: dict[str, Any]) -> str:
    return key("lead-claim", {"lead_id": lead_id, "claim": claim})


def _date_is_explicit(source_date: date, quote: str) -> bool:
    text = " ".join(quote.casefold().split())
    month = source_date.strftime("%B").casefold()
    month_abbrev = source_date.strftime("%b").casefold().rstrip(".")
    candidates = {
        source_date.isoformat(),
        f"{month} {source_date.day}, {source_date.year}",
        f"{month} {source_date.day:02d}, {source_date.year}",
        f"{source_date.day} {month} {source_date.year}",
        f"{source_date.day:02d} {month} {source_date.year}",
        f"{month_abbrev} {source_date.day}, {source_date.year}",
        f"{source_date.day} {month_abbrev} {source_date.year}",
    }
    return any(candidate in text for candidate in candidates)


def _claim_is_date_qualified(claim: dict[str, Any], as_of: date) -> bool:
    kind = claim.get("kind")
    quote = claim.get("citation", {}).get("quote", "")
    if kind == "historical_activity":
        if claim.get("source_date"):
            try:
                source_date = date.fromisoformat(claim["source_date"])
            except (TypeError, ValueError):
                return False
            return source_date < as_of - timedelta(days=730) and _date_is_explicit(
                source_date, quote
            )
        source_year = claim.get("source_year")
        return (
            isinstance(source_year, int)
            and source_year < as_of.year - 1
            and re.search(rf"(?<!\d){source_year}(?!\d)", quote) is not None
        )
    if kind not in _RECENT_CLAIM_KINDS:
        return True
    raw = claim.get("source_date")
    if raw:
        try:
            source_date = date.fromisoformat(raw)
        except (TypeError, ValueError):
            source_date = None
        if (
            source_date is not None
            and as_of - timedelta(days=730) <= source_date <= as_of
            and _date_is_explicit(source_date, quote)
        ):
            return True
    source_year = claim.get("source_year")
    return (
        kind in {"recent_activity", "dated_event_role"}
        and isinstance(source_year, int)
        and as_of.year - 1 <= source_year <= as_of.year
        and re.search(rf"(?<!\d){source_year}(?!\d)", quote) is not None
    )


def _verify_independent_validation(
    row: dict[str, Any],
    sources: dict[str, CapturedSource],
    independent_sources: dict[str, CapturedSource],
    result: dict[str, Any],
    *,
    require_support: bool,
    require_policy: bool,
) -> None:
    policy = row.get("independent_validation_policy")
    if policy is None and not require_policy:
        return  # Pre-policy artifacts did not journal candidate-scoped source events.
    if policy not in {LEGACY_POLICY, CURRENT_POLICY}:
        raise ValueError("unsupported or missing independent validation policy")

    lead_id = row["lead_id"]
    claims = row.get("claims", [])
    claim_ids = row.get("claim_ids")
    expected_claim_ids = [_claim_id(lead_id, claim) for claim in claims]
    if claim_ids != expected_claim_ids:
        raise ValueError("independent validation claim IDs do not match candidate claims")

    source_ids = row.get("independent_followup_source_ids")
    if (
        not isinstance(source_ids, list)
        or not all(isinstance(source_id, str) for source_id in source_ids)
        or len(source_ids) != len(set(source_ids))
        or set(source_ids) != set(independent_sources)
    ):
        raise ValueError("independent follow-up source IDs do not match the journal")
    for source_id in source_ids:
        source = sources.get(source_id)
        if source is None or not source.direct:
            raise ValueError("independent follow-up source is not a direct captured source")

    raw_as_of = result.get("as_of")
    try:
        as_of = date.fromisoformat(raw_as_of) if raw_as_of else date.today()
    except (TypeError, ValueError) as exc:
        raise ValueError("adaptive result has an invalid as-of date") from exc

    review = row.get("review") or {}
    verdicts = review.get("claim_verdicts", [])
    expected_supported: list[str] = []
    supported_urls: set[str] = set()
    independently_supported_urls: set[str] = set()
    source_records = {sid: asdict(source) for sid, source in sources.items()}
    for index, (claim, verdict) in enumerate(zip(claims, verdicts, strict=True)):
        source = _capture(claim.get("citation") or {}, sources)
        if source:
            _verify_source_evidence_summary(result, claim, source)
        if not source or not source.direct or verdict != "supported":
            continue
        if not _claim_is_date_qualified(claim, as_of):
            continue
        supported_urls.add(source.url)
        if (
            claim.get("kind") in _INDEPENDENT_CLAIM_KINDS
            and source.source_id in independent_sources
            and (
                policy == LEGACY_POLICY
                or not duplicate_publication_source(
                    row, claim, source_records[source.source_id], source_records
                )
            )
        ):
            expected_supported.append(expected_claim_ids[index])
            independently_supported_urls.add(source.url)

    supplied_claim_ids = row.get("independently_supported_claim_ids")
    if supplied_claim_ids != expected_supported:
        raise ValueError("independently supported claim IDs do not match direct journal evidence")
    if row.get("independent_validation_satisfied") is not bool(expected_supported):
        raise ValueError("independent validation status does not match supported evidence")
    independent_count = row.get("independent_direct_document_count")
    if type(independent_count) is not int or independent_count != len(independently_supported_urls):
        raise ValueError("independent direct document count does not match supported evidence")
    direct_count = row.get("supported_direct_document_count")
    if type(direct_count) is not int or direct_count != len(supported_urls):
        raise ValueError("supported direct document count does not match reviewed evidence")
    if require_support and not independently_supported_urls:
        raise ValueError("supported candidate lacks independently supported direct evidence")


def _verify_source_evidence_summary(
    result: dict[str, Any], claim: dict[str, Any], source: CapturedSource
) -> None:
    source_id = claim.get("citation", {}).get("source_id")
    summaries = result.get("source_evidence")
    summary = summaries.get(source_id) if isinstance(summaries, dict) else None
    expected = {
        "url": source.url,
        "route": source.route,
        "locator": source.locator,
        "retrieved_at": source.retrieved_at.isoformat(),
    }
    if not isinstance(summary, dict) or any(
        summary.get(field) != value for field, value in expected.items()
    ):
        raise ValueError("source evidence summary does not match its journal capture")


def _phrase(phrase: str, text: str) -> bool:
    """Literal phrase check with word edges and whitespace normalization."""
    needle = " ".join(phrase.casefold().split())
    return bool(
        needle
        and re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", " ".join(text.casefold().split()))
    )


def _normalized_title(value: str) -> str:
    return re.sub(
        r"[\u2010-\u2015\u2212]",
        "-",
        " ".join(value.replace("\u00ad", "").casefold().split()),
    )


def _publication_byline_claim_supported(
    lead: dict[str, Any], claim: dict[str, Any], source: CapturedSource
) -> bool:
    publication = claim.get("publication")
    doi = publication.get("doi") if isinstance(publication, dict) else None
    title = publication.get("title") if isinstance(publication, dict) else None
    quote = claim.get("citation", {}).get("quote")
    statement = " ".join(str(claim.get("statement", "")).casefold().split())
    if (
        lead.get("researcher_identity") != "supported"
        or claim.get("kind") != "research_identity"
        or (doi is not None and not isinstance(doi, str))
        or not isinstance(title, str)
        or not isinstance(quote, str)
        or not _phrase(lead.get("name", ""), quote)
        or not re.search(
            r"\b(?:listed|named|identified)\s+as\s+(?:an?\s+)?author\b|"
            r"\b(?:named|listed)\s+authors?\s+of\b|"
            r"\b(?:is|was|are|were)\s+(?:an?\s+)?author\s+of\b|"
            r"\bco-?authored\b|\bauthored\b",
            statement,
        )
        or re.search(
            r"\b(?:not|never|no|cannot|doesn't|does not|didn't|did not|unknown|unverified)\b",
            statement,
        )
    ):
        return False
    locator_valid = (
        doi_url_identifies_work(doi, source.url)
        if isinstance(doi, str) and doi
        else is_stable_arxiv_work_url(source.url)
    )
    if not locator_valid:
        return False
    normalized_source = _normalized_title(source.text.replace("\u00ad", ""))
    normalized_quote = _normalized_title(quote.replace("\u00ad", ""))
    normalized_title = _normalized_title(title.replace("\u00ad", ""))
    resolver_host = (urlsplit(source.url).hostname or "").casefold().rstrip(".")
    if (
        not normalized_title
        or normalized_title not in normalized_source
        or (
            isinstance(doi, str)
            and resolver_host not in {"doi.org", "dx.doi.org"}
            and doi.casefold() not in normalized_source
        )
        or not publication_header_binds_byline(
            quote,
            str(lead.get("name", "")),
            title,
            doi,
            source_url=source.url,
            source_text=source.text,
        )
    ):
        return False
    quote_start = normalized_source.find(normalized_quote)
    if quote_start < 0:
        return False
    return True


def _capture(citation: dict[str, Any], sources: dict[str, CapturedSource]) -> CapturedSource | None:
    source = sources.get(citation.get("source_id", ""))
    quote = citation.get("quote")
    if source and isinstance(quote, str) and exact_quote(quote, source.text):
        return source
    return None


def _claim_date(claim: dict[str, Any]) -> tuple[date | None, str | None]:
    if raw := claim.get("source_date"):
        return date.fromisoformat(raw), "day"
    if claim.get("source_year"):
        return None, "year"
    return None, None


def _one(cur: Cursor[tuple[Any, ...]]) -> UUID:
    row = cur.fetchone()
    if row is None:
        raise RuntimeError("knowledge graph write returned no ID")
    return row[0]


def _save_evidence(
    cur: Cursor[tuple[Any, ...]],
    source: CapturedSource,
    quote: str,
    kind: str,
    when: date | None = None,
    precision: str | None = None,
    source_year: int | None = None,
) -> UUID:
    evidence_key = key(
        "adaptive-evidence",
        [source.source_id, quote, kind, when and str(when), precision, source_year],
    )
    host = urlsplit(source.url).hostname
    cur.execute(
        """INSERT INTO source_registry(source_key,name,source_type,access_status,rights_status)
           VALUES (%s,%s,'adaptive_research','public','unknown')
           ON CONFLICT (source_key) DO UPDATE SET source_key=EXCLUDED.source_key
           RETURNING id""",
        (f"host:{host}", host),
    )
    source_db_id = _one(cur)
    source_provenance = {
        "journal_source_id": source.source_id,
        "retained_sha256": source.retained_sha256,
        "original_sha256": source.original_sha256,
        "truncated": source.truncated,
    }
    cur.execute(
        """INSERT INTO source_snapshot(
               source_id,source_url,canonical_url,retrieved_at,retrieval_date,
               retrieval_date_precision,content_hash,locator,extraction_status,
               access_status,allowed_use,provenance)
           VALUES (%s,%s,%s,%s,%s,'timestamp',%s,%s,'captured','public',%s,%s)
           ON CONFLICT (source_id,source_url,content_hash,locator)
           DO UPDATE SET locator=EXCLUDED.locator RETURNING id""",
        (
            source_db_id,
            source.url,
            source.url,
            source.retrieved_at,
            source.retrieved_at.date(),
            source.original_sha256 or source.retained_sha256,
            source.locator,
            source.allowed_use,
            Jsonb(source_provenance),
        ),
    )
    snapshot_id = _one(cur)
    cur.execute(
        """INSERT INTO evidence(
               source_id,snapshot_id,evidence_key,evidence_type,directness,source_url,
               canonical_url,retrieval_route,retrieved_at,retrieval_date,
               retrieval_date_precision,content_hash,locator,excerpt,source_date,
               source_date_precision,access_status,allowed_use,provenance)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'timestamp',%s,%s,%s,%s,%s,'public',%s,%s)
           ON CONFLICT (evidence_key) DO UPDATE SET evidence_key=EXCLUDED.evidence_key
           RETURNING id""",
        (
            source_db_id,
            snapshot_id,
            evidence_key,
            kind,
            "direct" if source.direct else "provider_mediated",
            source.url,
            source.url,
            source.route,
            source.retrieved_at,
            source.retrieved_at.date(),
            source.original_sha256 or source.retained_sha256,
            source.locator,
            quote,
            when,
            precision,
            source.allowed_use,
            Jsonb({**source_provenance, "source_year": source_year}),
        ),
    )
    return _one(cur)


def _identifier(scheme: str, value: str) -> str | None:
    val = value.strip().rsplit("/", 1)[-1]
    if scheme == "openalex" and re.fullmatch(r"A[0-9]+", val, re.IGNORECASE):
        return val.upper()
    if scheme == "orcid" and re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dXx]", val):
        val = val.upper()
        digits = val.replace("-", "")
        total = 0
        for digit in digits[:-1]:
            total = (total + int(digit)) * 2
        check = (12 - total % 11) % 11
        if digits[-1] == ("X" if check == 10 else str(check)):
            return val
    return None


def _researcher(
    cur: Cursor[tuple[Any, ...]],
    record: Assessment,
    run_id: str,
    sources: dict[str, CapturedSource],
    replay_only: bool,
) -> tuple[UUID, str]:
    lead = record.lead
    # Separate runs even for same-name, same-institution researchers unless
    # direct, independently corroborated identifiers link them.
    fallback = key("adaptive-researcher", [run_id, lead["lead_id"]])
    verified: dict[tuple[str, str], tuple[CapturedSource, str]] = {}
    if record.review_at and lead.get("researcher_identity") == "supported":
        for item in lead.get("verified_researcher_identifiers", ()):
            scheme = item["scheme"]
            value = _identifier(scheme, item["value"])
            source = _capture(item["citation"], sources)
            quote = item["citation"]["quote"]
            if (
                value
                and source
                and source.direct
                and _phrase(value, quote)
                and _phrase(lead["name"], quote)
            ):
                graph_scheme = {"openalex": "openalex_author"}.get(scheme, scheme)
                if replay_only:
                    graph_scheme = f"adaptive_offline:{graph_scheme}"
                verified[(graph_scheme, value)] = (source, quote)
    if len({scheme for scheme, _ in verified}) != len(verified):
        verified.clear()
    matched: dict[tuple[str, str], UUID] = {}
    unverified_collision = False
    for scheme, value in sorted(verified):
        cur.execute(
            """SELECT researcher_id,verified FROM researcher_identifier
               WHERE scheme=%s AND value=%s""",
            (scheme, value),
        )
        row = cur.fetchone()
        if row is not None and row[1]:
            matched[scheme, value] = row[0]
        elif row is not None:
            unverified_collision = True
    conflicts = set(matched.values())
    if unverified_collision or len(conflicts) > 1:
        state = "conflicting_identifiers"
    elif verified:
        state = "supported_identifier"
    else:
        state = "run_scoped"
    if state == "supported_identifier" and conflicts:
        researcher_id = next(iter(conflicts))
    else:
        researcher_key = (
            key("adaptive-researcher-identifier", sorted(verified))
            if state == "supported_identifier"
            else fallback
        )
        cur.execute(
            """INSERT INTO researcher(canonical_key,display_name,attributes)
               VALUES (%s,%s,%s) ON CONFLICT (canonical_key)
               DO UPDATE SET canonical_key=EXCLUDED.canonical_key RETURNING id""",
            (
                researcher_key,
                lead["name"],
                Jsonb({"identity_resolution": state, "replay_only": replay_only}),
            ),
        )
        researcher_id = _one(cur)
    if state == "supported_identifier":
        for (scheme, value), (source, quote) in verified.items():
            if (scheme, value) in matched:
                continue
            evidence_id = _save_evidence(cur, source, quote, "researcher_identifier")
            cur.execute(
                """INSERT INTO researcher_identifier(
                       researcher_id,scheme,value,source_evidence_id,verified)
                   VALUES (%s,%s,%s,%s,true)""",
                (researcher_id, scheme, value, evidence_id),
            )
    if state == "conflicting_identifiers":
        for other_id in sorted(conflicts):
            cur.execute("SELECT canonical_key FROM researcher WHERE id=%s", (other_id,))
            row = cur.fetchone()
            if row and row[0]:
                left, right = sorted((fallback, row[0]))
                cur.execute(
                    """INSERT INTO identity_link(
                           left_type,left_key,right_type,right_key,decision,basis)
                       VALUES ('researcher',%s,'researcher',%s,'conflicting',%s)
                       ON CONFLICT DO NOTHING""",
                    (left, right, Jsonb({"reason": state, "identifiers": sorted(verified)})),
                )
    return researcher_id, state


def _documented_institution(cur: Cursor[tuple[Any, ...]], name: str, replay_only: bool) -> UUID:
    institution_key = key("adaptive-institution", [replay_only, " ".join(name.casefold().split())])
    cur.execute(
        """INSERT INTO institution(institution_key,display_name,attributes)
           VALUES (%s,%s,%s) ON CONFLICT (institution_key)
           DO UPDATE SET institution_key=EXCLUDED.institution_key RETURNING id""",
        (institution_key, name, Jsonb({"replay_only": replay_only})),
    )
    return _one(cur)


def _affiliation(
    cur: Cursor[tuple[Any, ...]],
    researcher_id: UUID,
    claim: dict[str, Any],
    lead: dict[str, Any],
    evidence_id: UUID,
    replay_only: bool,
) -> None:
    if claim["kind"] not in {"publication_affiliation", "current_affiliation", "dated_event_role"}:
        return
    name = claim.get("institution") or lead.get("institution")
    if not isinstance(name, str):
        return
    quote = claim["citation"]["quote"]
    if not _phrase(lead["name"], quote) or not _phrase(name, quote):
        return
    _, precision = _claim_date(claim)
    # A dated listing or publication establishes an observation at that date,
    # not commencement dates or enduring affiliation.
    scope = (
        "publication_time"
        if claim["kind"] == "publication_affiliation"
        else "current"
        if claim["kind"] == "current_affiliation"
        and lead.get("current_affiliation_assessment") == "supported"
        and precision == "day"
        else "unknown"
    )
    institution_id = _documented_institution(cur, name, replay_only)
    cur.execute(
        """INSERT INTO affiliation(researcher_id,institution_id,temporal_scope,evidence_id)
           VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (researcher_id, institution_id, scope, evidence_id),
    )


def _commercial_observation(
    cur: Cursor[tuple[Any, ...]],
    claim: dict[str, Any],
    evidence_id: UUID,
    replay_only: bool,
) -> None:
    kind = claim["kind"]
    name = claim.get("institution")
    if (
        kind not in {"funding", "equipment_listing"}
        or not name
        or not _phrase(name, claim["citation"]["quote"])
    ):
        return
    institution_id = _documented_institution(cur, name, replay_only)
    if kind == "funding":
        # Preserve the observation, not an inferred award, amount or equipment allocation.
        cur.execute(
            """INSERT INTO funding_observation(institution_id,evidence_id,status,source_scope)
               VALUES (%s,%s,'documented_observation','institution')
               ON CONFLICT DO NOTHING""",
            (institution_id, evidence_id),
        )
    else:
        cur.execute(
            """INSERT INTO equipment_listing(institution_id,evidence_id,attributes)
               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                institution_id,
                evidence_id,
                Jsonb(
                    {
                        "listing_status": "documented_equipment_listing",
                        "operating_status": "unknown",
                        "replay_only": replay_only,
                    }
                ),
            ),
        )


def _publication(
    cur: Cursor[tuple[Any, ...]],
    researcher_id: UUID,
    lead: dict[str, Any],
    claim: dict[str, Any],
    source: CapturedSource,
    evidence_id: UUID,
    replay_only: bool,
) -> UUID | None:
    publication = claim.get("publication")
    quote = claim.get("citation", {}).get("quote")
    if not isinstance(publication, dict):
        return None
    title = publication.get("title")
    if not isinstance(title, str) or _normalized_title(title) not in _normalized_title(source.text):
        return None
    raw_doi = publication.get("doi")
    doi = None
    if isinstance(raw_doi, str):
        raw_doi = raw_doi.strip().lower()
        if _DOI.fullmatch(raw_doi) and (
            _phrase(raw_doi, source.text) or _phrase(raw_doi, unquote(source.url))
        ):
            doi = raw_doi
    publication_key = (
        key("adaptive-offline-publication", doi)
        if doi and replay_only
        else f"doi:{doi}"
        if doi
        else key(
            "adaptive-publication", [replay_only, source.url, " ".join(title.casefold().split())]
        )
    )
    # Claim dates remain on the evidence. Only a DOI or retained document URL
    # establishes the publication key, and neither implies its publication date.
    cur.execute(
        """INSERT INTO publication(publication_key,title,doi,metadata) VALUES (%s,%s,%s,%s)
           ON CONFLICT (publication_key)
           DO UPDATE SET publication_key=EXCLUDED.publication_key RETURNING id""",
        (publication_key, title, None if replay_only else doi, Jsonb({"replay_only": replay_only})),
    )
    publication_id = _one(cur)
    if _publication_byline_claim_supported(lead, claim, source):
        cur.execute(
            """INSERT INTO authorship(publication_id,researcher_id,author_name,evidence_id)
               SELECT %s,%s,%s,%s WHERE NOT EXISTS (
                   SELECT 1 FROM authorship WHERE publication_id=%s AND researcher_id=%s)""",
            (
                publication_id,
                researcher_id,
                lead["name"],
                evidence_id,
                publication_id,
                researcher_id,
            ),
        )
    method = publication.get("method")
    if (
        claim["kind"] == "performed_method"
        and isinstance(method, str)
        and isinstance(quote, str)
        and _phrase(method, quote)
    ):
        cur.execute(
            """INSERT INTO research_method(
                   publication_id,original_term,experimental_role,attribution,
                   verification_state,evidence_id)
               SELECT %s,%s,'performed','study_level_only','supported',%s
               WHERE NOT EXISTS (
                   SELECT 1 FROM research_method WHERE publication_id=%s
                   AND original_term=%s AND evidence_id=%s)""",
            (publication_id, method, evidence_id, publication_id, method, evidence_id),
        )
    return publication_id


def _save_assessment(
    cur: Cursor[tuple[Any, ...]],
    run_id: str,
    assessment: Assessment,
    sources: dict[str, CapturedSource],
    replay_only: bool,
) -> tuple[int, set[UUID], str]:
    lead = assessment.lead
    researcher_id, identity = _researcher(cur, assessment, run_id, sources, replay_only)
    evidence_ids: set[UUID] = set()
    publication_ids: set[UUID] = set()
    support_kinds: set[str] = set()
    contradictions: set[str] = set()
    claims = lead.get("claims", [])
    review = lead.get("review") or {}
    claim_ids = lead.get("claim_ids") or []
    verdicts = review.get("claim_verdicts", ["unresolved"] * len(claims))
    for idx, (claim, raw_verdict) in enumerate(zip(claims, verdicts, strict=True)):
        kind = claim["kind"]
        source = _capture(claim["citation"], sources)
        verdict = raw_verdict if source and source.direct and assessment.review_at else "unresolved"
        state, decision, role = _DECISIONS[verdict]
        when, precision = _claim_date(claim)
        evidence_id = (
            _save_evidence(
                cur,
                source,
                claim["citation"]["quote"],
                kind,
                when,
                precision,
                source_year=claim.get("source_year"),
            )
            if source
            else None
        )
        if evidence_id:
            evidence_ids.add(evidence_id)
        claim_key = key("adaptive-claim", [run_id, lead["lead_id"], idx, claim])
        cur.execute(
            """INSERT INTO claim(
                   claim_key,subject_type,subject_id,predicate,object_value,state)
               VALUES (%s,'researcher',%s,%s,%s,%s) RETURNING id""",
            (
                claim_key,
                researcher_id,
                kind,
                Jsonb(
                    {
                        **claim,
                        "review_verdict": raw_verdict,
                        "journal_claim_id": claim_ids[idx] if idx < len(claim_ids) else None,
                    }
                ),
                state,
            ),
        )
        claim_id = _one(cur)
        if evidence_id:
            cur.execute(
                """INSERT INTO claim_evidence(claim_id,evidence_id,support_role)
                   VALUES (%s,%s,%s)""",
                (claim_id, evidence_id, role),
            )
        if assessment.review_at:
            cur.execute(
                """INSERT INTO verification(
                       claim_id,decision,verifier_type,verified_at,rationale,evidence_set)
                   VALUES (%s,%s,'adaptive_independent_model_review',%s,%s,%s)""",
                (
                    claim_id,
                    decision,
                    assessment.review_at,
                    review.get("rationale"),
                    Jsonb([str(evidence_id)] if evidence_id else []),
                ),
            )
        if verdict == "contradicted":
            contradictions.add(kind)
        if verdict == "supported" and evidence_id and source:
            support_kinds.add(kind)
            _commercial_observation(cur, claim, evidence_id, replay_only)
            if identity != "conflicting_identifiers":
                if lead.get("researcher_identity") == "supported":
                    _affiliation(cur, researcher_id, claim, lead, evidence_id, replay_only)
                # The study may document the method independently of authorship.
                publication_id = _publication(
                    cur, researcher_id, lead, claim, source, evidence_id, replay_only
                )
                if publication_id:
                    publication_ids.add(publication_id)

    if assessment.supported and (
        not review.get("capability_supported")
        or not review.get("identity_supported")
        or not review.get("institution_supported")
        or not review.get("scientific_relevance_supported")
        or not {"research_identity"} <= support_kinds
        or not {"publication_affiliation", "current_affiliation"} & support_kinds
        or not {"performed_method", "profile_interest"} & support_kinds
        or (lead.get("relevance") == "direct_relevance" and "performed_method" not in support_kinds)
        or contradictions & {"research_identity", "publication_affiliation", "performed_method"}
    ):
        raise ValueError("supported adaptive candidate failed graph evidence gates")
    assessment_key = key("adaptive-assessment", [run_id, lead["lead_id"]])
    unknowns = {
        "disposition": lead.get("disposition", "unresolved"),
        "graph_identity_resolution": identity,
        "independent_validation_policy": lead.get("independent_validation_policy"),
        "independent_validation_satisfied": lead.get("independent_validation_satisfied", False),
        "independently_supported_claim_ids": lead.get("independently_supported_claim_ids", []),
        "independent_followup_source_ids": lead.get("independent_followup_source_ids", []),
        "independent_direct_document_count": lead.get("independent_direct_document_count", 0),
        "supported_direct_document_count": lead.get("supported_direct_document_count", 0),
        "commercial_qualification": (
            lead.get("commercial_qualification", "unknown")
            if assessment.supported and identity != "conflicting_identifiers"
            else "unknown"
        ),
        "qualification": (
            lead.get("qualification")
            if assessment.supported and identity != "conflicting_identifiers"
            else None
        ),
        "axes": {axis: lead.get(axis, "unresolved") for axis in _AXES},
        "unresolved": lead.get("unresolved", []),
        "unresolved_sources": lead.get("unresolved_sources", []),
        "unresolved_evidence_claims": lead.get("unresolved_evidence_claims", []),
    }
    cur.execute(
        """INSERT INTO match_assessment(
               assessment_key,researcher_id,publication_id,scientific_relevance,
               temporal_relevance,evidence_set,unknowns,replay_only)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            assessment_key,
            researcher_id,
            next(iter(publication_ids)) if len(publication_ids) == 1 else None,
            lead["relevance"]
            if assessment.supported and identity != "conflicting_identifiers"
            else "unknown",
            lead.get("research_currency", "unknown"),
            Jsonb(sorted(str(item) for item in evidence_ids)),
            Jsonb(unknowns),
            replay_only,
        ),
    )
    return len(claims), evidence_ids, identity


def _check_run_id(run_id: str) -> None:
    if not _RUN_ID.fullmatch(run_id) or ".." in run_id:
        raise ValueError("invalid local adaptive run ID")


def load_adaptive_run(conn: Connection, run_id: str) -> dict[str, Any] | None:
    """Return the transactionally stored report without reading the run directory."""
    _check_run_id(run_id)
    row = conn.execute(
        """SELECT artifact.payload,artifact.record_sha256 FROM imported_artifact artifact
           JOIN ingestion_run run ON run.id=artifact.ingestion_run_id
           WHERE run.source_dataset=%s AND run.source_root=%s AND run.status='completed'
             AND artifact.record_key='result'""",
        (_DATASET, run_id),
    ).fetchone()
    if row is None:
        return None
    saved, digest = row
    if saved["receipt"]["record_sha256"] != digest or _digest(canonical(saved["result"])) != digest:
        raise ValueError("persisted adaptive run failed integrity checking")
    return saved


def persist_adaptive_run(
    conn: Connection,
    *,
    run_id: str,
    result: dict[str, Any],
    events: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Persist a journaled run atomically using the existing knowledge graph.

    This accepts server-owned artifacts only. The SHA-256 chain detects changed
    artifacts but does not authenticate an externally supplied report. A
    connection already in a transaction retains ownership of its commit.
    """
    _check_run_id(run_id)
    status = result.get("status")
    if not isinstance(status, str) or not status:
        raise ValueError("adaptive result must declare a status")
    journal_head, sources, assessments = _verified_events(result, events)
    raw = {**result, "journal_head_sha256": journal_head}
    fingerprint = _digest(canonical(raw))
    replay_only = result.get("mode") not in _MODE_LIVE
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (_DATASET,),
        )
        previous = load_adaptive_run(conn, run_id)
        if previous:
            receipt = previous["receipt"]
            if receipt["record_sha256"] != fingerprint:
                raise ValueError("adaptive run ID already belongs to different artifacts")
            return {**receipt, "replayed": True}
        cur.execute(
            """INSERT INTO ingestion_run(source_dataset,source_root)
               VALUES (%s,%s) RETURNING id""",
            (_DATASET, run_id),
        )
        ingestion_id = _one(cur)
        claims = 0
        evidence: set[UUID] = set()
        conflicting_lead_ids: list[str] = []
        for item in assessments:
            count, evidence_ids, identity = _save_assessment(
                cur, run_id, item, sources, replay_only
            )
            claims += count
            evidence.update(evidence_ids)
            if identity == "conflicting_identifiers":
                conflicting_lead_ids.append(item.lead["lead_id"])
        receipt = {
            "run_id": run_id,
            "record_sha256": fingerprint,
            "journal_head_sha256": journal_head,
            "status": status,
            "candidate_count": len(assessments),
            "claim_count": claims,
            "evidence_count": len(evidence),
            "identity_conflict_lead_ids": conflicting_lead_ids,
            "replayed": False,
        }
        cur.execute(
            """INSERT INTO imported_artifact(
                   ingestion_run_id,artifact_path,record_key,record_sha256,payload)
               VALUES (%s,%s,'result',%s,%s)""",
            (
                ingestion_id,
                f"adaptive:{run_id}:result.json",
                fingerprint,
                Jsonb({"receipt": receipt, "result": raw}),
            ),
        )
        cur.execute(
            """UPDATE ingestion_run SET status='completed',completed_at=now(),record_count=%s
               WHERE id=%s""",
            (len(assessments), ingestion_id),
        )
    return receipt

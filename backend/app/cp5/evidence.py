"""Host-owned immutable run journal; model outputs are never the source of truth."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def canonical(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def key(prefix: str, value: Any) -> str:
    return prefix + ":" + hashlib.sha256(canonical(value).encode()).hexdigest()


def exact_quote(quote: str, source: str) -> bool:
    """Normalize whitespace and discretionary soft hyphens for exact matching."""
    normalized = " ".join(quote.replace("\u00ad", "").split())
    normalized_source = " ".join(source.replace("\u00ad", "").split())
    return len(normalized) >= 12 and normalized in normalized_source


class Evidence(Record):
    source_url: str
    locator: str
    route: str
    retrieved_at: str
    text: str = Field(min_length=1)
    source_hash: str | None = None
    source_kind: Literal[
        "product_page",
        "publication_methods",
        "institution_profile",
        "identity",
        "funding_record",
        "equipment_record",
        "procurement_record",
        "commercial_activity",
        "purchase_award",
    ]

    # ID binds the exact retained text and metadata; source_hash is separate.
    # A saved excerpt ID is not the hash of an original article PDF.
    @property
    def evidence_id(self) -> str:
        return key("ev", self)


class Capability(Record):
    technology: str = Field(min_length=2, max_length=160)
    scope: str = Field(min_length=1, max_length=220)
    availability: Literal["core", "optional", "configuration_dependent", "unknown"]
    evidence_id: str = Field(
        description="Must exactly match the ID of the supplied manufacturer page containing quote."
    )
    quote: str = Field(
        min_length=12,
        max_length=600,
        description="A contiguous verbatim excerpt from that page; do not paraphrase.",
    )

    @property
    def capability_id(self) -> str:
        return key("cap", self)


class Candidate(Record):
    candidate_id: str
    name: str
    lane: Literal["publication", "institution"]
    work_id: str | None = None
    title: str | None = None
    publication_date: str | None = None
    institutions: tuple[str, ...] = ()
    affiliation_scope: Literal["publication_time_only", "profile_scope_only"]
    evidence: tuple[Evidence, ...]
    identity_basis: str

    @property
    def case_id(self) -> str:
        return key(
            "case",
            {
                "candidate": self.candidate_id,
                "work": self.work_id,
                "lane": self.lane,
                "evidence": [e.evidence_id for e in self.evidence],
            },
        )


class FindingProposal(Record):
    case_id: str
    capability_id: str
    evidence_id: str
    quote: str = Field(min_length=12, max_length=700)
    method: str = Field(min_length=2, max_length=180)
    method_role: Literal["performed", "background", "profile_research", "uncertain"]
    relevance: Literal[
        "direct_relevance", "potential_relevance", "no_match", "insufficient_evidence"
    ]
    rationale: str = Field(min_length=5, max_length=700)


class Review(Record):
    finding_id: str
    verdict: Literal["supported", "partial", "contradicted", "unresolved"]
    attribution_supported: bool
    method_supported: bool
    product_scope_supported: bool
    relevance_supported: bool
    reason: str = Field(min_length=3, max_length=700)


class Journal:
    """Append-on-capture, stable IDs, atomic report; one directory per run."""

    def __init__(self, path: Path):
        path.mkdir(parents=True, exist_ok=False)
        self.path = path
        self._lock = RLock()
        self.evidence: dict[str, Evidence] = {}
        self.findings: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._last_event_hash = "0" * 64

    @property
    def event_hash_head(self) -> str:
        with self._lock:
            return self._last_event_hash

    def event(self, kind: str, data: Any) -> None:
        with self._lock:
            self._seq += 1
            body = {
                "sequence": self._seq,
                "at": datetime.now(UTC).isoformat(),
                "kind": kind,
                "data": data,
                "previous_hash": self._last_event_hash,
            }
            event_hash = hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
            row = {**body, "event_hash": event_hash}
            with (self.path / "events.jsonl").open("a", encoding="utf-8") as f:
                f.write(canonical(row) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._last_event_hash = event_hash

    def add_evidence(self, evidence: Evidence) -> str:
        with self._lock:
            eid = evidence.evidence_id
            if eid not in self.evidence:
                self.event("evidence", {"evidence_id": eid, **evidence.model_dump(mode="json")})
                self.evidence[eid] = evidence
            return eid

    def add_finding(self, proposal: FindingProposal) -> str:
        with self._lock:
            fid = key("finding", proposal)
            if fid not in self.findings:
                row = {"finding_id": fid, **proposal.model_dump(mode="json")}
                self.event("candidate_finding", row)
                self.findings[fid] = row
            return fid

    def report(self, data: dict[str, Any]) -> None:
        target = self.path / "result.json"
        temp = self.path / "result.json.tmp"
        report = {**data, "journal_head_sha256": self.event_hash_head, "artifact_schema_version": 2}
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, target)

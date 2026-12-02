"""Typed contracts shared by discovery adapters and evidence review."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceGrade(StrEnum):
    CANDIDATE = "candidate"
    SUPPORTED = "supported"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    REJECTED = "rejected"
    INSUFFICIENT = "insufficient_evidence"


class AccessStatus(StrEnum):
    PUBLIC = "public"
    RESTRICTED = "restricted"
    CHALLENGE = "challenge"
    UNKNOWN = "unknown"


class SearchRequest(StrictModel):
    objective: str = Field(min_length=1, max_length=4000)
    search_queries: tuple[str, ...] = Field(min_length=1, max_length=3)
    mode: str | None = None

    @field_validator("search_queries")
    @classmethod
    def validate_query_text(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(
            not value.strip() or len(value) > 300 or not 3 <= len(value.split()) <= 6
            for value in values
        ):
            raise ValueError("search queries must contain 3-6 words and be at most 300 characters")
        return values

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, value: str | None) -> str | None:
        if value is not None and value not in {"turbo", "fast", "basic", "advanced"}:
            raise ValueError("unsupported Parallel Search mode")
        return value


class ExtractRequest(StrictModel):
    urls: tuple[str, ...] = Field(min_length=1, max_length=20)
    objective: str | None = Field(default=None, max_length=4000)
    search_queries: tuple[str, ...] | None = Field(default=None, max_length=3)
    max_chars_total: int | None = Field(default=None, ge=1, le=1_000_000)
    advanced_settings: dict[str, Any] | None = None

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            parsed = urlparse(value)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise ValueError("Extract URLs must be credential-free HTTPS URLs")
        return values

    @field_validator("search_queries")
    @classmethod
    def validate_queries(cls, values: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if values is not None and any(not 3 <= len(value.split()) <= 6 for value in values):
            raise ValueError("search queries must contain 3-6 words")
        return values

    @field_validator("advanced_settings")
    @classmethod
    def validate_advanced_settings(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if set(value) - {"fetch_policy", "excerpt_settings", "full_content", "links"}:
            raise ValueError("unsupported Parallel Extract advanced setting")
        if value.get("full_content") not in (None, False, True):
            raise ValueError("activation permits only boolean full_content settings")
        if value.get("full_content") is not True:
            raise ValueError("activation Extract requests must explicitly enable full_content")
        return value


class OpenAlexWorksRequest(StrictModel):
    search: str | None = Field(default=None, min_length=1, max_length=500)
    per_page: int = Field(default=25, ge=1, le=100)
    cursor: str = Field(default="*", max_length=300)
    from_publication_date: date | None = None
    to_publication_date: date | None = None
    institution_id: str | None = Field(default=None, max_length=40)
    author_id: str | None = Field(default=None, max_length=60)
    institution_country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")

    @model_validator(mode="after")
    def require_search_or_author_id(self) -> OpenAlexWorksRequest:
        if not self.search and not self.author_id:
            raise ValueError("OpenAlexWorksRequest requires either search or author_id")
        return self


class SearchHit(StrictModel):
    url: str
    title: str | None = None
    excerpts: tuple[str, ...] = ()
    published_at: date | None = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("url")
    @classmethod
    def validate_result_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("provider result must include an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("provider result URL cannot contain credentials")
        return value


class ProviderResponse(StrictModel):
    provider: str
    request_fingerprint: str
    status_code: int
    hits: tuple[SearchHit, ...] = ()
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class SourceObservation(StrictModel):
    source_url: str
    canonical_url: str
    source_type: str
    retrieval_route: str
    retrieved_at: datetime
    source_date: date | None = None
    date_precision: str = "unknown"
    locator: str | None = None
    excerpt: str | None = None
    content_sha256: str | None = None
    extraction_status: str
    access_status: AccessStatus = AccessStatus.UNKNOWN
    allowed_use: str = "unknown"
    grade: EvidenceGrade = EvidenceGrade.CANDIDATE
    attribution: str | None = None

    @field_validator("retrieved_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("retrieved_at must include a timezone")
        return value

"""Typed boundary models for archived observations and product evidence."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class EvidenceObservation(BaseModel):
    model_config = ConfigDict(extra="allow")

    source_url: HttpUrl
    locator: str | None = None
    excerpt: str | None = None
    retrieved_at: datetime | None = None
    source_date: date | None = None
    route: str | None = None
    directness: Literal["direct", "provider_mediated", "indexed", "unknown"] = "unknown"
    evidence_type: str = "source_observation"


class ManufacturerClaim(BaseModel):
    model_config = ConfigDict(extra="allow")

    field: str
    value: Any = None
    status: Literal["documented", "optional", "excluded", "unknown", "candidate", "disputed"] = (
        "candidate"
    )
    quote: str | None = None
    locator: str | None = None
    configuration_dependency: str | None = None
    measurement_conditions: str | None = None


class ManufacturerProduct(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    manufacturer: str
    model: str
    product_family: str
    category: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    claims: list[ManufacturerClaim] = Field(default_factory=list)


class ResearchRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    title: str
    year: int | None = None
    doi: str | None = None
    url: HttpUrl | None = None
    retrieved_on: date | None = None
    method_evidence: list[dict[str, Any]] = Field(default_factory=list)
    research_parameters: list[dict[str, Any]] = Field(default_factory=list)


class ImportSummary(BaseModel):
    dataset: str
    archived_records: int
    normalized_entities: dict[str, int] = Field(default_factory=dict)
    replay: Literal[True] = True
    paid_provider_calls: int = 0

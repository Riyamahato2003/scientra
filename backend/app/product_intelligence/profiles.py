"""Offline reader for the frozen CP4 product-profile JSONL records."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from app.product_intelligence.models import (
    ClaimStatus,
    ConfigurationDependency,
    ProductCapability,
    ProductModule,
    ProductProfile,
    SourceEvidence,
    VerificationState,
)


def _status(value: str) -> ClaimStatus:
    try:
        return ClaimStatus(value)
    except ValueError as exc:
        raise ValueError(f"unknown CP4 claim status: {value}") from exc


def _source_evidence(source: dict[str, Any], claim: dict[str, Any] | None = None) -> SourceEvidence:
    retrieved = source.get("retrieved_on")
    retrieved_date = date.fromisoformat(retrieved) if retrieved else None
    locator = (
        (claim or {}).get("locator")
        or source.get("locator")
        or source.get("title")
        or "Source record locator unavailable"
    )
    excerpt = (claim or {}).get("quote")
    return SourceEvidence(
        source_url=source["url"],
        canonical_url=source["url"],
        source_type="manufacturer_catalogue",
        retrieval_route="saved_cp4_source_observation",
        retrieval_date=retrieved_date,
        retrieval_date_precision="day" if retrieved_date else None,
        source_date=date.fromisoformat(source["document_date"])
        if source.get("document_date")
        else None,
        source_date_precision="day" if source.get("document_date") else None,
        locator=locator,
        excerpt=excerpt,
        access_status="public_or_authorized_source_record",
        allowed_use="research_replay_only",
        verification=VerificationState.CANDIDATE,
    )


def profile_from_cp4_record(record: dict[str, Any]) -> ProductProfile:
    source = record["source"]
    product_id = record["product_id"]
    model_name = record["model"]
    capabilities: list[ProductCapability] = []
    modules: dict[str, ProductModule] = {}
    dependencies: list[ConfigurationDependency] = []
    for category, claims in record.get("claims", {}).items():
        for index, claim in enumerate(claims):
            status = _status(claim.get("status", category))
            field = claim.get("field", "unknown_field")
            capability_id = f"{product_id}:{field}:{claim.get('claim_index', index)}"
            dependency = claim.get("configuration_dependency")
            # CP4 omitted this dependency in three replicated power-mode rows. The cited
            # locator itself names FISSION; retain the claim and restore the source condition.
            if (
                product_id in {"prod-korvus-hex", "prod-korvus-hex-l", "prod-korvus-hex-xl"}
                and model_name in {"HEX", "HEX-L", "HEX-XL"}
                and field == "magnetron_power_modes"
            ):
                dependency = (
                    dependency or "Requires selection/installation of the FISSION magnetron source."
                )
                # The source documents these modes for FISSION, while the frozen
                # profile does not establish that source on every HEX configuration.
                status = ClaimStatus.OPTIONAL
            capability = ProductCapability(
                capability_id=capability_id,
                product_id=product_id,
                model_name=model_name,
                field=field,
                value=claim.get("value"),
                original_value=claim.get("original_value"),
                original_unit=claim.get("original_unit"),
                normalized_value=claim.get("normalized_value"),
                normalized_unit=claim.get("normalized_unit"),
                operator=claim.get("comparison_operator"),
                conditions=claim.get("measurement_conditions"),
                status=status,
                configuration_dependency=dependency,
                source=_source_evidence(source, claim),
            )
            capabilities.append(capability)
            if dependency:
                module_name = (
                    "FISSION"
                    if "FISSION" in dependency.upper() or field == "magnetron_power_modes"
                    else dependency
                )
                module_id = f"{product_id}:module:{module_name.casefold().replace(' ', '-')[:48]}"
                modules.setdefault(
                    module_id,
                    ProductModule(
                        module_id=module_id,
                        product_id=product_id,
                        name=module_name,
                        status=ClaimStatus.OPTIONAL,
                        source=_source_evidence(source, claim),
                    ),
                )
                dependencies.append(
                    ConfigurationDependency(
                        capability_id=capability_id,
                        requires_module_id=module_id,
                        condition=dependency,
                        source=_source_evidence(source, claim),
                    )
                )
    return ProductProfile(
        product_id=product_id,
        manufacturer=record["manufacturer"],
        model_name=model_name,
        category=record["category"],
        source=_source_evidence(source),
        capabilities=tuple(capabilities),
        modules=tuple(modules.values()),
        dependencies=tuple(dependencies),
        profile_version=str(record.get("document_revision") or "cp4-replay-1"),
    )


def load_cp4_profiles(path: str | Path) -> tuple[ProductProfile, ...]:
    """Load frozen profiles without external calls or changing their source artifacts."""
    profiles: list[ProductProfile] = []
    seen: set[str] = set()
    with Path(path).open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                profile = profile_from_cp4_record(record)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid CP4 profile at line {line_number}: {exc}") from exc
            if profile.product_id in seen:
                raise ValueError(f"duplicate product profile id: {profile.product_id}")
            seen.add(profile.product_id)
            profiles.append(profile)
    return tuple(profiles)


def profile_method_terms(profile: ProductProfile) -> tuple[str, ...]:
    return tuple(
        str(capability.value)
        for capability in profile.capabilities
        if capability.field == "technique"
        and capability.status in {ClaimStatus.DOCUMENTED, ClaimStatus.OPTIONAL}
    )


def profile_capability(profile: ProductProfile, field: str) -> tuple[ProductCapability, ...]:
    return tuple(capability for capability in profile.capabilities if capability.field == field)

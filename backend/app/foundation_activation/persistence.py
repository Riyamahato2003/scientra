"""Idempotent persistence and source-grounded database verification."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from app.discovery.models import SourceObservation
from app.discovery.urls import canonicalize_url
from app.foundation_activation.research import ActivationClaim, ResearchActivationResult


class Cursor(Protocol):
    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> Any: ...

    def fetchone(self) -> tuple[Any, ...] | None: ...

    def fetchall(self) -> list[tuple[Any, ...]]: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


@dataclass(frozen=True)
class SavedActivationBundle:
    """Validated, local-only inputs for reconstructing one saved activation run."""

    run_id: str
    run_dir: Path
    artifacts: Mapping[str, Any]
    observations: tuple[SourceObservation, ...]
    claims: tuple[ActivationClaim, ...]


VERIFIER_TYPE = "activation_source_grounding_v1"
PERMITTED_USE = {"permitted", "public_reference_only", "research_replay_only"}
ALLOWED_ACCESS = {"public", "authorized"}
DIRECT_ROUTES = {"direct_http", "direct_https", "direct_official_download"}
SAVED_ACTIVATION_ARTIFACTS = (
    "activation_observations.json",
    "claim_review.json",
    "discovery_candidates.json",
    "direct_original_snapshots.json",
    "direct_retrieval_outcomes.json",
    "expected_product_claims.json",
    "frozen_work_sample.json",
    "methodology_assessment.json",
    "parameter_alignments.json",
    "product_extraction_pages.json",
    "persistence_report.json",
    "source_manifest.json",
    "usage_ledger.json",
    "azure_call_summary.json",
)


def load_saved_activation_bundle(run_dir: Path | str) -> SavedActivationBundle:
    """Load only the allowlisted JSON artifacts required for local reconstruction."""
    directory = Path(run_dir).resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("saved activation run directory is not a directory")
    artifacts: dict[str, Any] = {}
    for name in SAVED_ACTIVATION_ARTIFACTS:
        path = directory / name
        if not path.is_file():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        artifacts[name] = payload
    required = {
        "activation_observations.json",
        "methodology_assessment.json",
        "parameter_alignments.json",
        "product_extraction_pages.json",
        "source_manifest.json",
        "direct_retrieval_outcomes.json",
        "usage_ledger.json",
    }
    missing = sorted(required - artifacts.keys())
    if missing:
        raise ValueError(f"saved activation run is missing required artifacts: {missing}")
    manifest = artifacts["source_manifest.json"]
    run_id = str(manifest.get("run_id") or "")
    if not run_id:
        raise ValueError("source manifest has no run_id")
    for name, payload in artifacts.items():
        if isinstance(payload, dict) and payload.get("run_id") not in (None, run_id):
            raise ValueError(f"saved artifact {name} belongs to a different activation run")
    _validate_saved_activation_hashes(directory, artifacts)
    raw_observations = artifacts["activation_observations.json"]
    if not isinstance(raw_observations, list):
        raise ValueError("activation_observations.json must contain a JSON array")
    observations = tuple(SourceObservation.model_validate(item) for item in raw_observations)
    claims = _claims_from_saved_artifacts(run_id, artifacts)
    return SavedActivationBundle(
        run_id=run_id,
        run_dir=directory,
        artifacts=artifacts,
        observations=observations,
        claims=claims,
    )


def _validate_saved_activation_hashes(run_dir: Path, artifacts: Mapping[str, Any]) -> None:
    manifest = artifacts["source_manifest.json"]
    expected = manifest.get("frozen_expected_claims") or {}
    if expected.get("sha256"):
        claims_path = run_dir / "expected_product_claims.json"
        if not claims_path.is_file():
            raise ValueError("frozen expected product claims file is missing")
        digest = hashlib.sha256(claims_path.read_bytes()).hexdigest()
        if digest != expected["sha256"]:
            raise ValueError("frozen expected product claims hash does not match source manifest")
    expected_claim_hash = artifacts.get("claim_review.json", {}).get("expected_claims_sha256")
    if expected_claim_hash and expected.get("sha256") != expected_claim_hash:
        raise ValueError("claim review and source manifest frozen-claim hashes disagree")
    product_hashes = {
        str(result.get("source_sha256"))
        for result in artifacts["product_extraction_pages.json"]
        if result.get("source_sha256")
    }
    if len(product_hashes) > 1:
        raise ValueError("product extraction pages contain mixed source hashes")

    output_root = run_dir.parent.parent.resolve(strict=True)
    source_hash_to_row = {
        str(row.get("sha256")): row
        for row in manifest.get("sources", [])
        if row.get("sha256") and row.get("accepted_as_evidence")
    }
    if product_hashes and next(iter(product_hashes)) not in source_hash_to_row:
        raise ValueError("product extraction source hash is absent from the source manifest")
    for source in manifest.get("sources", []):
        if not source.get("accepted_as_evidence"):
            continue
        relative = source.get("snapshot_file")
        if not relative:
            raise ValueError("accepted source has no retained sanitized snapshot path")
        path = (output_root / str(relative)).resolve(strict=True)
        try:
            path.relative_to(output_root)
        except ValueError:
            raise ValueError("source snapshot path escapes the configured artifact root") from None
        if path.is_symlink() or not path.is_file():
            raise ValueError("accepted source snapshot must be a regular local file")
        stored_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        expected_stored_sha = source.get("stored_snapshot_sha256")
        if expected_stored_sha and stored_sha != expected_stored_sha:
            raise ValueError(f"stored source snapshot hash mismatch: {relative}")
        if path.suffix == ".json":
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            document_sha = str((snapshot.get("document") or {}).get("sha256") or "")
            if document_sha != str(source.get("sha256")):
                raise ValueError(f"original source hash mismatch in page snapshot: {relative}")
        elif not expected_stored_sha and stored_sha != str(source.get("sha256")):
            source_hash = str(source.get("sha256"))
            matching_observation = any(
                observation.content_sha256 == source_hash
                and _source_identity(observation.canonical_url)
                == _source_identity(str(source.get("final_url") or source.get("requested_url")))
                for observation in (
                    SourceObservation.model_validate(item)
                    for item in artifacts["activation_observations.json"]
                )
            )
            if source_hash not in source_hash_to_row or not matching_observation:
                raise ValueError(f"original source hash cannot be checked: {relative}")

    if "direct_original_snapshots.json" in artifacts:
        snapshot_hashes: set[str] = set()
        for snapshot in artifacts["direct_original_snapshots.json"]:
            relative = snapshot.get("snapshot_file")
            if not relative:
                raise ValueError("direct original source snapshot has no path")
            path = (output_root / str(relative)).resolve(strict=True)
            try:
                path.relative_to(output_root)
            except ValueError:
                raise ValueError("direct original snapshot path escapes artifact root") from None
            if hashlib.sha256(path.read_bytes()).hexdigest() != snapshot.get("sha256"):
                raise ValueError(f"direct original snapshot hash mismatch: {relative}")
            snapshot_hashes.add(str(snapshot.get("sha256")))
        for outcome in artifacts["direct_retrieval_outcomes.json"].get(
            "selected_original_fetches", []
        ):
            if (
                outcome.get("accepted_as_evidence")
                and outcome.get("body_sha256") not in snapshot_hashes
            ):
                raise ValueError(
                    "accepted direct retrieval is missing its frozen original snapshot"
                )


def persist_saved_activation_run(conn: Connection, run_dir: Path | str) -> dict[str, Any]:
    """Reconstruct one saved activation through the public transactional writer."""
    return persist_activation(conn, load_saved_activation_bundle(run_dir))


def _claims_from_saved_artifacts(
    run_id: str, artifacts: Mapping[str, Any]
) -> tuple[ActivationClaim, ...]:
    """Rebuild only claims represented by retained candidate/source artifacts."""
    observations = artifacts["activation_observations.json"]
    methodology = artifacts["methodology_assessment.json"]
    pages = artifacts["product_extraction_pages.json"]
    cases = {str(row.get("source_url")): row for row in methodology.get("cases", [])}
    direct_urls = {
        str(row.get("requested_url"))
        for row in artifacts["source_manifest.json"].get("sources", [])
        if row.get("accepted_as_evidence")
    }
    direct_urls.update(
        str(row.get("final_url"))
        for row in artifacts["direct_retrieval_outcomes.json"].get("selected_original_fetches", [])
        if row.get("accepted_as_evidence")
    )

    def resolve_direct_url(url: str) -> str:
        for row in artifacts["direct_retrieval_outcomes.json"].get("selected_original_fetches", []):
            if _source_identity(str(row.get("requested_url") or "")) == _source_identity(url):
                if row.get("accepted_as_evidence"):
                    return str(row.get("final_url") or url)
        for row in artifacts["source_manifest.json"].get("sources", []):
            if _source_identity(str(row.get("requested_url") or "")) == _source_identity(url):
                return str(row.get("final_url") or url)
        return url

    prefix = "activation-" + re.sub(r"[^0-9]", "", run_id)[:8] + "_"
    claims: list[ActivationClaim] = []

    product_type = next(
        (
            candidate
            for result in pages
            for candidate in result.get("candidates", [])
            if candidate.get("attribute", "").casefold() == "product type"
            and candidate.get("excerpt_valid")
            and candidate.get("locator_valid")
        ),
        None,
    )
    brochure_url = next(
        (
            observation["canonical_url"]
            for observation in observations
            if "static1.squarespace.com" in observation.get("canonical_url", "").casefold()
            and "atc" in observation.get("canonical_url", "").casefold()
        ),
        None,
    )
    if product_type and brochure_url:
        claims.append(
            ActivationClaim(
                claim_key=prefix + "aja_product_type",
                subject_type="product_family",
                predicate="manufacturer_documented_product_type",
                object_value={"value": product_type.get("value")},
                evidence_urls=(brochure_url,),
            )
        )

    for result in pages:
        for candidate in result.get("candidates", []):
            model_name = str(candidate.get("model_name") or result.get("model_name") or "")
            attribute = str(candidate.get("attribute") or "")
            if not model_name or not attribute:
                continue
            source_excerpt = candidate.get("source_excerpt")
            valid_quote = bool(
                candidate.get("excerpt_valid")
                and candidate.get("locator_valid")
                and candidate.get("model_scope_valid")
            )
            if not valid_quote:
                continue
            candidate_fingerprint = _sha(
                {
                    "model": model_name,
                    "attribute": attribute,
                    "value": candidate.get("value"),
                    "locator": candidate.get("page_locator"),
                    "quote": source_excerpt,
                }
            )[:16]
            claims.append(
                ActivationClaim(
                    claim_key=f"{prefix}product_{candidate_fingerprint}",
                    subject_type="product_model",
                    predicate=f"manufacturer_documented:{attribute}",
                    object_value={
                        "value": candidate.get("value"),
                        "candidate_state": candidate.get("state"),
                        "configuration_dependency": candidate.get("configuration_dependency"),
                        "verification_status": "candidate",
                    },
                    evidence_urls=(brochure_url,) if valid_quote and brochure_url else (),
                )
            )

    method_specs = (
        (
            "iop_method",
            "https://iopscience.iop.org/article/10.1088/1361-6463/aea861",
            "RF sputtering",
        ),
        ("aps_method", "https://link.aps.org/doi/10.1103/cqk9-d247", "magnetron sputtering"),
        (
            "pmc_aja_substrate",
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC12278833",
            "AJA ATC sputtering",
        ),
    )
    for suffix, url, technique in method_specs:
        case = cases.get(url)
        if not case:
            continue
        direct_url = resolve_direct_url(url)
        matching_observation = next(
            (
                observation
                for observation in observations
                if _source_identity(observation["canonical_url"]) == _source_identity(direct_url)
                and observation.get("retrieval_route") in DIRECT_ROUTES
            ),
            None,
        )
        if not matching_observation:
            continue
        claims.append(
            ActivationClaim(
                claim_key=prefix + suffix,
                subject_type="publication",
                predicate="performed_method",
                object_value={"technique": technique, "role": "performed"},
                evidence_urls=(direct_url,),
            )
        )
    hbn_url = "https://pmc.ncbi.nlm.nih.gov/articles/PMC12278833"
    if hbn_url in cases:
        claims.append(
            ActivationClaim(
                claim_key=prefix + "pmc_hbn_growth",
                subject_type="publication",
                predicate="performed_method",
                object_value={"technique": "hBN growth", "role": "performed"},
                evidence_urls=(resolve_direct_url(hbn_url),),
            )
        )

    iit_url = next(
        (
            row["canonical_url"]
            for row in observations
            if "iitbnf.iitb.ac.in" in row.get("canonical_url", "")
            and row.get("retrieval_route") in DIRECT_ROUTES
        ),
        None,
    )
    if iit_url and iit_url in direct_urls:
        for suffix, predicate, value in (
            ("iit_model", "facility_equipment_model", "AJA International, Inc./ATC 2200"),
            ("iit_substrate_max", "facility_maximum_substrate_diameter", "4 inch"),
            ("iit_target_diameter", "facility_target_diameter", "2 inch"),
        ):
            claims.append(
                ActivationClaim(
                    claim_key=prefix + suffix,
                    subject_type="facility_equipment",
                    predicate=predicate,
                    object_value=value,
                    evidence_urls=(iit_url,),
                )
            )
    return tuple(claims)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


_CONTACT_LINE = re.compile(
    r"(?im)^([^\n]{0,80}(?:owner(?:\s+name)?|dealer\s+contact|contact\s+person|"
    r"contact\s*(?:no\.?|number)|operator\s+name|phone(?:\s+(?:number|no\.?))?|"
    r"telephone|tel\.?|mobile|e-?mail)\s*[:=\-]\s*)[^\n]+"
)
_EMAIL_ADDRESS = re.compile(r"(?i)\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b")


def redact_contact_fields(value: str) -> tuple[str, bool]:
    """Remove labeled contact lines and email addresses without masking measurements."""
    redacted, label_count = _CONTACT_LINE.subn(lambda match: match.group(1) + "[redacted]", value)
    redacted, email_count = _EMAIL_ADDRESS.subn("[redacted email]", redacted)
    return redacted, bool(label_count or email_count)


def _sanitized_observation(observation: SourceObservation) -> tuple[SourceObservation, bool]:
    excerpt, was_redacted = redact_contact_fields(observation.excerpt or "")
    if not was_redacted:
        return observation, False
    return observation.model_copy(update={"excerpt": excerpt}), True


def _source_key(observation: SourceObservation) -> tuple[str, str]:
    host = (urlsplit(observation.canonical_url).hostname or "unknown").lower()
    return f"activation:{host}", host


def _source_identity(url: str) -> str:
    """Normalize a path's optional trailing slash for source artifact joins."""
    return canonicalize_url(url).rstrip("/")


def _directness(route: str) -> str:
    if route in DIRECT_ROUTES:
        return "direct"
    if route == "openalex_indexed":
        return "indexed"
    if route.startswith("parallel_"):
        return "provider_mediated"
    return "unknown"


def _source_observation_id(conn: Connection, observation: SourceObservation) -> UUID | str:
    observation, redacted = _sanitized_observation(observation)
    source_key, source_name = _source_key(observation)
    access = observation.access_status.value
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(
                """INSERT INTO source_registry(source_key,name,source_type,access_status,
                                               rights_status,allowed_use)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (source_key) DO NOTHING RETURNING id""",
                (
                    source_key,
                    source_name,
                    observation.source_type,
                    access,
                    "unknown",
                    observation.allowed_use,
                ),
            )
            result = cur.fetchone()
            if result:
                source_id = result[0]
            else:
                cur.execute("SELECT id FROM source_registry WHERE source_key=%s", (source_key,))
                saved = cur.fetchone()
                if not saved:
                    raise RuntimeError("source registry upsert did not return a source")
                source_id = saved[0]

            cur.execute(
                """SELECT id FROM source_snapshot
                   WHERE source_id=%s AND source_url=%s
                     AND content_hash IS NOT DISTINCT FROM %s
                     AND locator IS NOT DISTINCT FROM %s
                   ORDER BY created_at LIMIT 1""",
                (
                    source_id,
                    observation.source_url,
                    observation.content_sha256,
                    observation.locator,
                ),
            )
            snapshot = cur.fetchone()
            if snapshot:
                snapshot_id = snapshot[0]
            else:
                cur.execute(
                    """INSERT INTO source_snapshot(
                           source_id,source_url,canonical_url,source_date,source_date_precision,
                           retrieved_at,retrieval_date,retrieval_date_precision,content_hash,locator,
                           excerpt,extraction_status,access_status,allowed_use,provenance,access_scope)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,'public')
                       RETURNING id""",
                    (
                        source_id,
                        observation.source_url,
                        observation.canonical_url,
                        observation.source_date,
                        observation.date_precision,
                        observation.retrieved_at,
                        observation.retrieved_at.date(),
                        "day",
                        observation.content_sha256,
                        observation.locator,
                        observation.excerpt,
                        observation.extraction_status,
                        access,
                        observation.allowed_use,
                        _json(
                            {
                                "retrieval_route": observation.retrieval_route,
                                "attribution": observation.attribution,
                                "observation_key": _sha(observation.model_dump(mode="json")),
                                "contact_fields_redacted": redacted,
                            }
                        ),
                    ),
                )
                saved_snapshot = cur.fetchone()
                if not saved_snapshot:
                    raise RuntimeError("source snapshot insert did not return an id")
                snapshot_id = saved_snapshot[0]

            observation_payload = observation.model_dump(mode="json")
            evidence_key = _sha(observation_payload)
            cur.execute(
                """INSERT INTO evidence(
                       source_id,snapshot_id,evidence_key,evidence_type,directness,source_url,
                       canonical_url,retrieval_route,retrieved_at,retrieval_date,
                       retrieval_date_precision,content_hash,locator,excerpt,observed_at,
                       source_date,source_date_precision,access_status,allowed_use,access_scope,
                       provenance)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'day',%s,%s,%s,%s,%s,%s,%s,%s,
                           'public',%s::jsonb)
                   ON CONFLICT (evidence_key) DO NOTHING RETURNING id""",
                (
                    source_id,
                    snapshot_id,
                    evidence_key,
                    observation.source_type,
                    _directness(observation.retrieval_route),
                    observation.source_url,
                    observation.canonical_url,
                    observation.retrieval_route,
                    observation.retrieved_at,
                    observation.retrieved_at.date(),
                    observation.content_sha256,
                    observation.locator,
                    observation.excerpt,
                    observation.retrieved_at,
                    observation.source_date,
                    observation.date_precision,
                    access,
                    observation.allowed_use,
                    _json(
                        {
                            "attribution": observation.attribution,
                            "grade": observation.grade.value,
                            "snapshot_id": str(snapshot_id),
                            "contact_fields_redacted": redacted,
                        }
                    ),
                ),
            )
            saved_evidence = cur.fetchone()
            if saved_evidence:
                return saved_evidence[0]
            cur.execute("SELECT id FROM evidence WHERE evidence_key=%s", (evidence_key,))
            existing = cur.fetchone()
            if not existing:
                raise RuntimeError("evidence insert did not return an id")
            return existing[0]
    except Exception:
        raise


def persist_activation(
    conn: Connection,
    result: ResearchActivationResult | SavedActivationBundle,
    claims: tuple[ActivationClaim, ...] = (),
) -> dict[str, Any]:
    """Persist a live result or reconstruct a saved run, without overwrites.

    Source observations are content-addressed; evidence keys include retrieval time
    and route. A :class:`SavedActivationBundle` also persists supported knowledge-graph
    entities, artifact provenance and historical budget events in the same transaction.
    Replaying identical input is idempotent; later evidence versions remain separate.
    """
    bundle = result if isinstance(result, SavedActivationBundle) else None
    research_result = (
        ResearchActivationResult(observations=bundle.observations) if bundle else result
    )
    claims = bundle.claims if bundle else claims
    observation_ids: dict[str, list[UUID | str]] = defaultdict(list)
    evidence_by_locator: dict[tuple[str, str], list[tuple[UUID | str, str | None]]] = defaultdict(
        list
    )
    try:
        for observation in research_result.observations:
            evidence_id = _source_observation_id(conn, observation)
            observation_ids[_source_identity(observation.canonical_url)].append(evidence_id)
            evidence_by_locator[
                (_source_identity(observation.canonical_url), observation.locator or "")
            ].append((evidence_id, observation.excerpt))

        entity_ids: dict[str, Any] = {}
        if bundle:
            with conn.cursor() as cur:  # type: ignore[attr-defined]
                entity_ids = _persist_saved_entities(cur, bundle, evidence_by_locator)

        claim_ids: dict[str, UUID | str] = {}
        for claim in claims:
            subject_id = claim.subject_id or entity_ids.get(claim.claim_key)
            with conn.cursor() as cur:  # type: ignore[attr-defined]
                cur.execute(
                    """INSERT INTO claim(claim_key,subject_type,subject_id,predicate,object_value,
                                          fact_or_inference,state,temporal_start,temporal_end,scope)
                       VALUES (%s,%s,%s,%s,%s::jsonb,'fact','candidate',%s,%s,'public')
                       ON CONFLICT (claim_key) DO NOTHING RETURNING id""",
                    (
                        claim.claim_key,
                        claim.subject_type,
                        subject_id,
                        claim.predicate,
                        _json(claim.object_value),
                        claim.temporal_start,
                        claim.temporal_end,
                    ),
                )
                saved = cur.fetchone()
                if not saved:
                    cur.execute("SELECT id FROM claim WHERE claim_key=%s", (claim.claim_key,))
                    saved = cur.fetchone()
                if not saved:
                    raise RuntimeError("claim insert did not return an id")
                claim_id = saved[0]
                claim_ids[claim.claim_key] = claim_id
                for url in claim.evidence_urls:
                    canonical = _source_identity(url)
                    for evidence_id in observation_ids.get(canonical, []):
                        cur.execute(
                            """INSERT INTO claim_evidence(claim_id,evidence_id,support_role)
                               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                            (claim_id, evidence_id, claim.evidence_role),
                        )
        verification_results: tuple[dict[str, Any], ...] = ()
        if bundle:
            if claim_ids:
                verification_results = verify_persisted_claims(
                    conn,
                    claim_ids=tuple(claim_ids.values()),
                    commit=False,
                )
                _assert_saved_verifications(bundle, verification_results)
            with conn.cursor() as cur:  # type: ignore[attr-defined]
                accounting_counts = _persist_activation_accounting(cur, bundle)
                artifact_count = _archive_activation_artifacts(cur, bundle)
            entity_ids.setdefault("_counts", {}).update(accounting_counts)
            entity_ids["_counts"]["imported_artifact"] = artifact_count
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    accounting_summary = entity_ids.get("_counts", {}) if bundle else {}
    return {
        "run_id": bundle.run_id if bundle else None,
        "observations_persisted": len(research_result.observations),
        "claims_persisted": len(claims),
        "evidence_ids_by_url": {
            url: [str(evidence_id) for evidence_id in evidence_ids]
            for url, evidence_ids in observation_ids.items()
        },
        "claim_ids": {key: str(value) for key, value in claim_ids.items()},
        "verification_results": list(verification_results),
        "entity_counts": accounting_summary,
        "reconstruction_replay": bool(bundle),
        "provider_spend_during_restore_usd": (
            accounting_summary.get("provider_spend_during_restore_usd", "0") if bundle else None
        ),
        "replayed_accounting_usd": accounting_summary.get("replayed_accounting_usd", "0"),
        "historical_settled_usd": accounting_summary.get("historical_settled_usd", "0"),
        "historical_source_run_new_provider_expenditure_usd": accounting_summary.get(
            "historical_source_run_new_provider_expenditure_usd", "0"
        ),
    }


def _record_id(cur: Cursor, table: str, select_sql: str, params: tuple[Any, ...]) -> Any:
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute(select_sql, params)
    row = cur.fetchone()
    if not row:
        raise RuntimeError(f"could not resolve id for {table}")
    return row[0]


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def _find_evidence(
    evidence_by_locator: Mapping[tuple[str, str], list[tuple[UUID | str, str | None]]],
    *,
    source_url: str,
    locator: str | None,
    quote: str | None = None,
) -> UUID | str | None:
    canonical = _source_identity(source_url)
    possible: list[tuple[UUID | str, str | None]] = []
    for (candidate_url, candidate_locator), rows in evidence_by_locator.items():
        if _source_identity(candidate_url) != canonical:
            continue
        if locator and candidate_locator != locator:
            continue
        possible.extend(rows)
    if quote:
        for evidence_id, excerpt in possible:
            if excerpt and _normalize_text(quote) in _normalize_text(excerpt):
                return evidence_id
        return None
    return possible[0][0] if possible else None


def _find_context_evidence(
    evidence_by_locator: Mapping[tuple[str, str], list[tuple[UUID | str, str | None]]],
    *,
    source_url: str,
    locator: str | None,
    context_terms: tuple[str, ...],
) -> UUID | str | None:
    """Choose the strongest same-source block for a contextual measurement record."""
    canonical = _source_identity(source_url)
    terms = {
        token
        for context in context_terms
        for token in re.findall(r"[a-z0-9µμ]+", context.casefold())
        if len(token) > 2 or token.isdigit()
    }
    scored: list[tuple[int, UUID | str]] = []
    for (candidate_url, candidate_locator), rows in evidence_by_locator.items():
        if _source_identity(candidate_url) != canonical:
            continue
        if locator and candidate_locator != locator:
            continue
        for evidence_id, excerpt in rows:
            if not excerpt:
                continue
            words = set(re.findall(r"[a-z0-9µμ]+", excerpt.casefold()))
            score = len(terms & words)
            if score:
                scored.append((score, evidence_id))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], str(item[1])))
    if len(scored) > 1 and scored[0][0] == scored[1][0] and scored[0][1] != scored[1][1]:
        return None
    return scored[0][1]


def _safe_payload(value: Any) -> Any:
    if isinstance(value, str):
        return redact_contact_fields(value)[0]
    if isinstance(value, list):
        return [_safe_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: _safe_payload(item) for key, item in value.items()}
    return value


def _archive_activation_artifacts(cur: Cursor, bundle: SavedActivationBundle) -> int:
    root = bundle.run_dir
    cur.execute(
        """INSERT INTO ingestion_run(source_dataset,source_root,status,record_count)
           VALUES ('foundation_activation',%s,'running',0)
           ON CONFLICT (source_dataset,source_root) DO NOTHING RETURNING id""",
        (str(root),),
    )
    row = cur.fetchone()
    if row:
        ingestion_run_id = row[0]
    else:
        cur.execute(
            """SELECT id FROM ingestion_run
               WHERE source_dataset='foundation_activation' AND source_root=%s""",
            (str(root),),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("could not resolve activation ingestion run")
        ingestion_run_id = row[0]

    stored = 0
    for name, payload in sorted(bundle.artifacts.items()):
        raw = (root / name).read_bytes()
        safe_payload = _safe_payload(payload)
        cur.execute(
            """INSERT INTO imported_artifact(ingestion_run_id,artifact_path,record_key,
                                               record_sha256,payload)
               VALUES (%s,%s,'whole-file',%s,%s::jsonb)
               ON CONFLICT (artifact_path,record_key,record_sha256) DO NOTHING""",
            (
                ingestion_run_id,
                name,
                hashlib.sha256(raw).hexdigest(),
                _json(
                    {
                        "run_id": bundle.run_id,
                        "artifact": safe_payload,
                        "contact_fields_redacted_before_storage": True,
                    }
                ),
            ),
        )
        stored += 1
    cur.execute(
        """UPDATE ingestion_run SET status='completed',completed_at=COALESCE(completed_at,now()),
                                      record_count=GREATEST(record_count,%s)
           WHERE id=%s""",
        (stored, ingestion_run_id),
    )
    return stored


def _persist_activation_accounting(cur: Cursor, bundle: SavedActivationBundle) -> dict[str, int]:
    usage = bundle.artifacts["usage_ledger.json"]
    history = usage.get("reservation_history", [])
    if not isinstance(history, list):
        raise ValueError("usage ledger reservation_history must be a JSON array")
    provider_limits = {
        "parallel_search": (3, 3),
        "parallel_extract": (5, 5),
        "openalex": (6, 6),
        "azure_llm": (
            int(usage.get("azure_llm_call_limit", 12)),
            int(usage.get("azure_llm_call_limit", 12)),
        ),
        "direct_http": (15, 15),
    }
    if provider_limits["azure_llm"][0] not in {12, 48} or (
        provider_limits["azure_llm"][0] == 48
        and (
            usage.get("bounded_brochure_validation") is not True
            or Decimal(str(usage.get("ceiling_usd", "0"))) > Decimal("0.07")
        )
    ):
        raise ValueError("saved Azure budget exceeds the normal or separately approved cap")
    units_by_provider: dict[str, int] = defaultdict(int)
    inserted_events = 0
    historical_settled = Decimal("0")
    replayed_accounting_total = Decimal("0")
    historical_new_spend_total = Decimal("0")
    for item in history:
        provider = str(item["provider"])
        units = int(item["units"])
        reservation_id = str(item["reservation_id"])
        settlement = str(item["settlement"])
        reserved = Decimal(str(item.get("reserved_usd") or "0"))
        actual = Decimal(str(item.get("actual_usd") or "0"))
        if provider not in provider_limits or settlement not in {
            "prior_accounted",
            "conservative_charge",
            "settled",
        }:
            raise ValueError("saved usage ledger contains an unsupported provider or settlement")
        if units < 1 or reserved < 0 or actual < 0:
            raise ValueError("saved usage ledger contains an invalid budget event")
        units_by_provider[provider] += units
        replayed_accounting = settlement == "prior_accounted"
        historical_settled += actual
        if replayed_accounting:
            replayed_accounting_total += actual
        event_key = f"{bundle.run_id}:{provider}:{reservation_id}"
        is_live_history = not bool(usage.get("replay", False))
        provider_requests = units if provider == "direct_http" else 1
        cost_basis = (
            "prior_accounted_from_source_manifest"
            if replayed_accounting
            else "conservative_budget_settlement_not_invoice"
            if settlement == "conservative_charge"
            else "token_or_provider_usage_settlement_not_invoice"
        )
        historical_new_spend = bool(is_live_history and not replayed_accounting and actual > 0)
        if historical_new_spend:
            historical_new_spend_total += actual
        cur.execute(
            """INSERT INTO activation_budget_event(
                   event_key,run_id,provider,reservation_id,units,reserved_cost_usd,
                   settled_cost_usd,settlement,replayed_accounting,provider_requests,
                   new_provider_expenditure,cost_basis,source_payload,reconstruction_replay,
                   provider_spend_during_restore_usd)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,true,0)
               ON CONFLICT (event_key) DO NOTHING""",
            (
                event_key,
                bundle.run_id,
                provider,
                reservation_id,
                units,
                reserved,
                actual,
                settlement,
                replayed_accounting,
                provider_requests,
                historical_new_spend,
                cost_basis,
                _json(
                    {
                        "entry": item,
                        "source_run_replay": bool(usage.get("replay", False)),
                        "provider_spend_during_restore_usd": "0",
                    }
                ),
            ),
        )
        cur.execute(
            """INSERT INTO tool_call(call_key,tool_name,request_fingerprint,status,
                                     resource_usage,replay_only)
               VALUES (%s,%s,%s,%s,%s::jsonb,%s)
               ON CONFLICT (call_key) DO NOTHING""",
            (
                event_key,
                provider,
                _sha(item),
                settlement,
                _json(
                    {
                        "reservation_id": reservation_id,
                        "units": units,
                        "reserved_cost_usd": str(reserved),
                        "settled_cost_usd": str(actual),
                        "cost_basis": cost_basis,
                        "provider_request_count": provider_requests,
                        "replayed_accounting": replayed_accounting,
                        "historical_source_run_new_provider_expenditure": historical_new_spend,
                        "reconstruction_replay": True,
                        "provider_spend_during_restore_usd": "0",
                    }
                ),
                bool(usage.get("replay", False)),
            ),
        )
        inserted_events += 1
    for provider, (call_limit, unit_limit) in provider_limits.items():
        calls = int(usage.get("provider_calls", {}).get(provider, 0))
        units = int(usage.get("provider_units", {}).get(provider, 0))
        if units > unit_limit or calls > call_limit or units_by_provider[provider] != units:
            raise ValueError(f"saved usage for {provider} does not match the configured limit")
        ledger_key = f"activation:{bundle.run_id}:{provider}"
        cur.execute(
            """INSERT INTO budget_ledger(ledger_key,provider,call_limit,reserved_calls)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (ledger_key) DO UPDATE SET
                 reserved_calls=GREATEST(budget_ledger.reserved_calls,EXCLUDED.reserved_calls)
               RETURNING id""",
            (ledger_key, provider, call_limit, calls),
        )
    return {
        "tool_call_events": inserted_events,
        "budget_providers": len(provider_limits),
        "replayed_accounting_events": sum(
            1 for item in history if item.get("settlement") == "prior_accounted"
        ),
        "replayed_accounting_usd": str(replayed_accounting_total),
        "historical_settled_usd": str(historical_settled),
        "historical_source_run_new_provider_expenditure_usd": str(historical_new_spend_total),
        "reconstruction_replay": True,
        "provider_spend_during_restore_usd": "0",
    }


def _persist_saved_entities(
    cur: Cursor,
    bundle: SavedActivationBundle,
    evidence_by_locator: Mapping[tuple[str, str], list[tuple[UUID | str, str | None]]],
) -> dict[str, Any]:
    """Insert normalized entity views without changing source hashes or decisions."""
    counts: dict[str, int] = defaultdict(int)
    subject_by_claim: dict[str, Any] = {}
    manifest = bundle.artifacts["source_manifest.json"]
    manifest_sources = manifest.get("sources", [])
    source_by_hash = {
        str(item.get("sha256")): item
        for item in manifest_sources
        if item.get("sha256") and item.get("accepted_as_evidence")
    }
    brochure_source = source_by_hash.get(
        next(
            (
                str(result.get("source_sha256"))
                for result in bundle.artifacts["product_extraction_pages.json"]
                if result.get("source_sha256")
            ),
            "",
        )
    )
    brochure_url = str((brochure_source or {}).get("final_url") or "")

    cur.execute(
        "INSERT INTO manufacturer(name) VALUES ('AJA International') ON CONFLICT DO NOTHING"
    )
    cur.execute("SELECT id FROM manufacturer WHERE name='AJA International'")
    manufacturer_id = cur.fetchone()[0]
    family_name = "ATC Flagship Series"
    cur.execute(
        """INSERT INTO product_family(manufacturer_id,name) VALUES (%s,%s)
           ON CONFLICT (manufacturer_id,name) DO NOTHING""",
        (manufacturer_id, family_name),
    )
    cur.execute(
        "SELECT id FROM product_family WHERE manufacturer_id=%s AND name=%s",
        (manufacturer_id, family_name),
    )
    family_id = cur.fetchone()[0]
    counts["manufacturer"] = 1
    counts["product_family"] = 1
    for claim in bundle.claims:
        if claim.claim_key.endswith("aja_product_type"):
            subject_by_claim[claim.claim_key] = family_id
    model_ids: dict[str, Any] = {}
    candidates_by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for result in bundle.artifacts["product_extraction_pages.json"]:
        for candidate in result.get("candidates", []):
            model_name = str(candidate.get("model_name") or result.get("model_name") or "")
            if (
                model_name
                and candidate.get("model_scope_valid")
                and candidate.get("locator_valid")
                and candidate.get("excerpt_valid")
            ):
                candidates_by_model[model_name].append(candidate)
    for model_name in sorted(candidates_by_model):
        model_key = f"aja:atc:{_slug(model_name)}"
        cur.execute(
            """INSERT INTO product_model(family_id,model_key,name,attributes)
               VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT (model_key) DO NOTHING""",
            (family_id, model_key, model_name, _json({"model_scope": model_name})),
        )
        cur.execute("SELECT id FROM product_model WHERE model_key=%s", (model_key,))
        model_id = cur.fetchone()[0]
        model_ids[model_name] = model_id
        counts["product_model"] += 1
        dedup: set[tuple[str, str, str]] = set()
        for candidate in candidates_by_model[model_name]:
            attribute = str(candidate.get("attribute") or "unspecified")
            locator = str(candidate.get("page_locator") or "")
            quote = candidate.get("source_excerpt")
            citation_valid = bool(
                candidate.get("excerpt_valid")
                and candidate.get("locator_valid")
                and candidate.get("model_scope_valid")
            )
            evidence_id = (
                _find_evidence(
                    evidence_by_locator,
                    source_url=brochure_url,
                    locator=locator,
                    quote=quote,
                )
                if citation_valid and brochure_url
                else None
            )
            dedup_key = (attribute, locator, _sha(candidate))
            if dedup_key in dedup:
                continue
            dedup.add(dedup_key)
            state = str(candidate.get("state") or "documented_candidate")
            status = (
                {"documented_candidate": "documented", "optional_candidate": "optional"}.get(
                    state, "unknown"
                )
                if citation_valid
                else "candidate"
            )
            conditions = {
                "configuration_dependency": candidate.get("configuration_dependency"),
                "model_scope_valid": bool(candidate.get("model_scope_valid")),
                "locator_valid": bool(candidate.get("locator_valid")),
                "excerpt_valid": bool(candidate.get("excerpt_valid")),
                "source_locator": locator,
                "source_excerpt": quote,
            }
            cur.execute(
                """INSERT INTO product_capability(model_id,capability_key,value,status,
                                                   verification_state,conditions,evidence_id,scope)
                   VALUES (%s,%s,%s::jsonb,%s,'candidate',%s::jsonb,%s,'public')
                   ON CONFLICT (model_id,capability_key,module_id,evidence_id) DO NOTHING""",
                (
                    model_id,
                    attribute,
                    _json({"value": candidate.get("value"), "model_name": model_name}),
                    status,
                    _json(conditions),
                    evidence_id,
                ),
            )
            counts["product_capability"] += 1
            if attribute.casefold() in {"maximum substrate diameter", "substrate temperature"}:
                counts["_numeric_capabilities"] += 1
            candidate_fingerprint = _sha(
                {
                    "model": model_name,
                    "attribute": attribute,
                    "value": candidate.get("value"),
                    "locator": locator,
                    "quote": quote,
                }
            )[:16]
            for claim in bundle.claims:
                if claim.claim_key.endswith("product_" + candidate_fingerprint):
                    subject_by_claim[claim.claim_key] = model_id

    pub_ids: dict[str, Any] = {}
    frozen = bundle.artifacts.get("frozen_work_sample.json", {}).get("sample", [])
    sample_by_url = {str(item.get("url")): item for item in frozen}
    methodology = bundle.artifacts["methodology_assessment.json"]
    methodology_cases = methodology.get("cases", [])
    accepted_urls = {
        row.canonical_url for row in bundle.observations if row.retrieval_route in DIRECT_ROUTES
    }
    direct_fetches = bundle.artifacts["direct_retrieval_outcomes.json"].get(
        "selected_original_fetches", []
    )

    def resolve_direct_url(url: str) -> str:
        for row in direct_fetches:
            if _source_identity(str(row.get("requested_url") or "")) == _source_identity(url):
                if row.get("accepted_as_evidence"):
                    return str(row.get("final_url") or url)
        for row in manifest_sources:
            if _source_identity(str(row.get("requested_url") or "")) == _source_identity(url):
                return str(row.get("final_url") or url)
        return url

    for case in methodology_cases:
        url = str(case.get("source_url") or "")
        direct_url = resolve_direct_url(url)
        doi = str(case.get("doi") or "")
        sample = sample_by_url.get(url, {})
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:20]
        key = f"activation:{bundle.run_id}:publication:{url_hash}"
        metadata = {
            "identifier_status": "provisional",
            "identifier_basis": sample.get("identifier_basis", "discovery record"),
            "source_access": case.get("source_access"),
            "source_url": url,
            "run_id": bundle.run_id,
        }
        if "PMC DOI from directly retrieved original HTML" in str(sample.get("identifier_basis")):
            metadata["identifier_status"] = "source_page_reported"
        pub_date = sample.get("published_at")
        cur.execute(
            """INSERT INTO publication(
                   publication_key,title,publication_date,date_precision,doi,metadata)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT (publication_key) DO NOTHING""",
            (
                key,
                case.get("title") or "Untitled saved work",
                pub_date,
                "day" if pub_date else "unknown",
                doi or None,
                _json(metadata),
            ),
        )
        cur.execute("SELECT id FROM publication WHERE publication_key=%s", (key,))
        pub_id = cur.fetchone()[0]
        pub_ids[url] = pub_id
        counts["publication"] += 1
        if (
            _source_identity(direct_url) not in {_source_identity(item) for item in accepted_urls}
            or case.get("evidence_excerpt") is None
        ):
            continue
        locator = str(case.get("evidence_locator") or "")
        evidence_id = _find_evidence(
            evidence_by_locator,
            source_url=direct_url,
            locator=locator,
            quote=str(case.get("evidence_excerpt") or ""),
        )
        if not evidence_id:
            evidence_id = _find_evidence(
                evidence_by_locator,
                source_url=direct_url,
                locator=None,
                quote=str(case.get("evidence_excerpt") or ""),
            )
        methodology_text = str(case.get("methodology") or "")
        source_access = str(case.get("source_access") or "")
        methods: list[tuple[str, str, str, str]] = []
        if "RF sputtering" in methodology_text:
            methods.append(
                (
                    "RF sputtering",
                    "abstract_supported",
                    "Cu-O thin film synthesis",
                    "reactive RF sputtering",
                )
            )
        elif "magnetron sputtering" in methodology_text:
            methods.append(
                (
                    "magnetron sputtering",
                    "abstract_supported",
                    "Al-Si-O-N thin-film deposition",
                    "reactive magnetron sputtering",
                )
            )
        elif "Ni(111) substrate prepared" in methodology_text:
            methods.append(
                ("sputtering", "performed", "Ni substrate preparation", "AJA ATC sputtering")
            )
            methods.append(
                (
                    "chemical vapor deposition",
                    "performed",
                    "hBN growth on Ni(111)",
                    "Aixtron BM CVD",
                )
            )
        for technique, role, context, original_term in methods:
            cur.execute(
                """INSERT INTO technique(canonical_name) VALUES (%s) ON CONFLICT DO NOTHING""",
                (technique,),
            )
            cur.execute("SELECT id FROM technique WHERE canonical_name=%s", (technique,))
            technique_id = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO research_method(publication_id,technique_id,original_term,
                                                experimental_role,method_context,material_or_specimen,
                                                attribution,verification_state,evidence_id)
                   SELECT %s,%s,%s,%s,%s,%s,%s,'candidate',%s
                   WHERE NOT EXISTS (
                       SELECT 1 FROM research_method WHERE publication_id=%s
                         AND technique_id=%s AND original_term=%s
                         AND evidence_id IS NOT DISTINCT FROM %s
                   )""",
                (
                    pub_id,
                    technique_id,
                    original_term,
                    role,
                    context,
                    context,
                    source_access,
                    evidence_id,
                    pub_id,
                    technique_id,
                    original_term,
                    evidence_id,
                ),
            )
            counts["research_method"] += 1
        for claim in bundle.claims:
            if claim.subject_type == "publication" and any(
                _source_identity(allowed_url) == _source_identity(direct_url)
                for allowed_url in claim.evidence_urls
            ):
                subject_by_claim[claim.claim_key] = pub_id

    # Save only parameter values explicitly present in the reviewed alignment artifact.
    parameter_artifact = bundle.artifacts["parameter_alignments.json"]
    for row in parameter_artifact.get("alignments", []):
        for side in ("research_observation", "product_observation"):
            observation = row.get(side) or {}
            raw_value = observation.get("original_value")
            if raw_value is None:
                continue
            evidence = observation.get("evidence") or {}
            evidence_id = _find_evidence(
                evidence_by_locator,
                source_url=str(evidence.get("canonical_url") or evidence.get("source_url") or ""),
                locator=evidence.get("locator"),
                quote=evidence.get("excerpt"),
            )
            canonical_parameter = str(observation.get("parameter_id") or "")
            if not evidence_id:
                evidence_id = _find_context_evidence(
                    evidence_by_locator,
                    source_url=str(
                        evidence.get("canonical_url") or evidence.get("source_url") or ""
                    ),
                    locator=evidence.get("locator"),
                    context_terms=(
                        str(observation.get("original_term") or ""),
                        str(observation.get("subject") or ""),
                        str(observation.get("original_value") or ""),
                        str(observation.get("original_unit") or ""),
                        str(evidence.get("excerpt") or ""),
                    ),
                )
            if side == "research_observation":
                publication_url = str(evidence.get("canonical_url") or "")
                publication_id = next(
                    (
                        pid
                        for url, pid in pub_ids.items()
                        if _source_identity(url) == _source_identity(publication_url)
                    ),
                    None,
                )
                if not publication_id and "iitbnf" in publication_url:
                    publication_id = None
                if not publication_id:
                    continue
                cur.execute(
                    """INSERT INTO research_parameter(publication_id,canonical_parameter,
                           quantity_kind,subject_component,original_term,original_value,
                           normalized_value,comparison_operator,conditions,scope,
                           verification_state,evidence_id)
                       SELECT %s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s::jsonb,%s,'candidate',%s
                       WHERE NOT EXISTS (SELECT 1 FROM research_parameter
                         WHERE publication_id=%s AND canonical_parameter=%s
                           AND original_term=%s AND evidence_id IS NOT DISTINCT FROM %s)""",
                    (
                        publication_id,
                        canonical_parameter,
                        observation.get("quantity_kind"),
                        observation.get("subject"),
                        observation.get("original_term") or canonical_parameter,
                        _json(
                            {
                                "value": raw_value,
                                "unit": observation.get("original_unit"),
                                "operator": observation.get("operator"),
                            }
                        ),
                        _json(
                            {
                                "value": observation.get("normalized_value"),
                                "unit": observation.get("normalized_unit"),
                                "operator": observation.get("operator"),
                            }
                        ),
                        observation.get("operator"),
                        _json(
                            {
                                "conditions": observation.get("conditions"),
                                "technique_context": observation.get("technique_context"),
                                "source_scope": observation.get("product_model_scope"),
                            }
                        ),
                        "source_observation",
                        evidence_id,
                        publication_id,
                        canonical_parameter,
                        observation.get("original_term") or canonical_parameter,
                        evidence_id,
                    ),
                )
                counts["research_parameter"] += 1
            else:
                model_name = str(observation.get("product_model_scope") or family_name)
                model_id = model_ids.get(model_name)
                if not model_id:
                    continue
                cur.execute(
                    """INSERT INTO product_specification(model_id,parameter_key,value,unit,
                                                          conditions,evidence_id,verification_state,scope)
                       SELECT %s,%s,%s::jsonb,%s,%s::jsonb,%s,'candidate','public'
                       WHERE NOT EXISTS (SELECT 1 FROM product_specification
                         WHERE model_id=%s AND parameter_key=%s
                           AND evidence_id IS NOT DISTINCT FROM %s)""",
                    (
                        model_id,
                        canonical_parameter,
                        _json({"value": raw_value, "operator": observation.get("operator")}),
                        observation.get("original_unit"),
                        _json(
                            {
                                "configuration_dependency": observation.get(
                                    "configuration_dependency"
                                ),
                                "conditions": observation.get("conditions"),
                                "quantity_kind": observation.get("quantity_kind"),
                                "subject": observation.get("subject"),
                            }
                        ),
                        evidence_id,
                        model_id,
                        canonical_parameter,
                        evidence_id,
                    ),
                )
                counts["product_specification"] += 1

    # Facility and equipment rows are catalog observations only.
    iit_url = next(
        (
            obs.canonical_url
            for obs in bundle.observations
            if "iitbnf.iitb.ac.in" in obs.canonical_url
        ),
        None,
    )
    if iit_url:
        cur.execute(
            """INSERT INTO institution(institution_key,display_name,country_code,attributes)
               VALUES ('activation:iit-bombay','Indian Institute of Technology Bombay','IN',
                       '{"provenance":"official IITBNF equipment record"}'::jsonb)
               ON CONFLICT (institution_key) DO NOTHING"""
        )
        cur.execute("SELECT id FROM institution WHERE institution_key='activation:iit-bombay'")
        institution_id = cur.fetchone()[0]
        facility_key = "activation:iit-bombay:nanofabrication-facility"
        cur.execute(
            """INSERT INTO facility(facility_key,institution_id,name,attributes)
               VALUES (%s,%s,'IIT Bombay Nanofabrication Facility',
                       '{"evidence_scope":"official public equipment record"}'::jsonb)
               ON CONFLICT (facility_key) DO NOTHING""",
            (facility_key, institution_id),
        )
        cur.execute("SELECT id FROM facility WHERE facility_key=%s", (facility_key,))
        facility_id = cur.fetchone()[0]
        evidence_id = _find_evidence(evidence_by_locator, source_url=iit_url, locator=None)
        cur.execute(
            """INSERT INTO equipment_listing(institution_id,facility_id,manufacturer,model,
                                               equipment_class,observed_at,evidence_id,attributes)
               VALUES (%s,%s,'AJA International, Inc.','ATC 2200','sputter deposition system',
                       %s,%s,%s::jsonb)
               ON CONFLICT DO NOTHING""",
            (
                institution_id,
                facility_id,
                max(
                    (
                        obs.retrieved_at
                        for obs in bundle.observations
                        if obs.canonical_url == iit_url
                    ),
                    default=None,
                ),
                evidence_id,
                _json(
                    {
                        "listing_only": True,
                        "installation_date": None,
                        "current_configuration": "unknown",
                    }
                ),
            ),
        )
        cur.execute(
            """SELECT id FROM equipment_listing WHERE institution_id=%s AND facility_id=%s
               AND manufacturer='AJA International, Inc.' AND model='ATC 2200'
               AND evidence_id IS NOT DISTINCT FROM %s""",
            (institution_id, facility_id, evidence_id),
        )
        equipment_row = cur.fetchone()
        equipment_id = equipment_row[0] if equipment_row else None
        equipment_parameter_specs = (
            {
                "canonical_parameter": "specimen_diameter",
                "quantity_kind": "length",
                "subject_component": "specimen",
                "original_term": "Maximum substrate wafer diameter",
                "original_value": {"value": 4, "unit": "inch"},
                "normalized_value": {"value": 101.6, "unit": "mm"},
                "comparison_operator": "<=",
                "conditions": {"scope": "facility equipment listing; configuration unverified"},
                "evidence_terms": ("substrate dimension", "max", "4 inch wafer"),
            },
            {
                "canonical_parameter": "target_diameter",
                "quantity_kind": "length",
                "subject_component": "sputter_target",
                "original_term": "Loaded target diameter",
                "original_value": {"value": 2, "unit": "inch"},
                "normalized_value": {"value": 50.8, "unit": "mm"},
                "comparison_operator": "=",
                "conditions": {"scope": "facility equipment listing; configuration unverified"},
                "evidence_terms": ("target dimension", "2 inch diameter"),
            },
        )
        for parameter in equipment_parameter_specs:
            parameter_evidence_id = _find_context_evidence(
                evidence_by_locator,
                source_url=iit_url,
                locator="Sputter ATC 2200",
                context_terms=parameter["evidence_terms"],
            )
            if not parameter_evidence_id:
                raise ValueError(
                    f"facility parameter {parameter['canonical_parameter']} lacks source evidence"
                )
            cur.execute(
                """INSERT INTO equipment_parameter(equipment_listing_id,canonical_parameter,
                       quantity_kind,subject_component,original_term,original_value,
                       normalized_value,comparison_operator,conditions,verification_state,evidence_id)
                   VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s::jsonb,'candidate',%s)
                   ON CONFLICT (equipment_listing_id,canonical_parameter,evidence_id) DO NOTHING""",
                (
                    equipment_id,
                    parameter["canonical_parameter"],
                    parameter["quantity_kind"],
                    parameter["subject_component"],
                    parameter["original_term"],
                    _json(parameter["original_value"]),
                    _json(parameter["normalized_value"]),
                    parameter["comparison_operator"],
                    _json(parameter["conditions"]),
                    parameter_evidence_id,
                ),
            )
            counts["equipment_parameter"] += 1
        subject_by_claim.update(
            {
                claim.claim_key: equipment_id
                for claim in bundle.claims
                if claim.subject_type == "facility_equipment"
            }
        )
        counts["institution"] = 1
        counts["facility"] = 1
        counts["equipment_listing"] = 1

    # Persist manual alignment records with explicit origin; never label them autonomous.
    for alignment in parameter_artifact.get("alignments", []):
        key = f"activation-manual:{bundle.run_id}:{alignment.get('alignment_key')}"
        assessment = alignment.get("assessment") or {}
        evidence_ids: list[str] = []
        for side in ("research_observation", "product_observation"):
            source_parameter = alignment.get(side) or {}
            evidence = source_parameter.get("evidence") or {}
            evidence_id = _find_evidence(
                evidence_by_locator,
                source_url=str(evidence.get("canonical_url") or evidence.get("source_url") or ""),
                locator=evidence.get("locator"),
                quote=evidence.get("excerpt"),
            )
            if not evidence_id:
                evidence_id = _find_context_evidence(
                    evidence_by_locator,
                    source_url=str(
                        evidence.get("canonical_url") or evidence.get("source_url") or ""
                    ),
                    locator=evidence.get("locator"),
                    context_terms=(
                        str(source_parameter.get("original_term") or ""),
                        str(source_parameter.get("subject") or ""),
                        str(source_parameter.get("original_value") or ""),
                        str(source_parameter.get("original_unit") or ""),
                        str(evidence.get("excerpt") or ""),
                    ),
                )
            if evidence_id and str(evidence_id) not in evidence_ids:
                evidence_ids.append(str(evidence_id))
        if len(evidence_ids) != 2:
            raise ValueError(
                f"manual alignment {alignment.get('alignment_key')} must resolve "
                "two saved evidence records"
            )
        cur.execute(
            """INSERT INTO match_assessment(assessment_key,product_model_id,publication_id,
                   scientific_relevance,
                   technical_compatibility,temporal_relevance,commercial_qualification,
                   evidence_set,unknowns,replay_only)
               VALUES (%s,%s,%s,'unknown',%s,'unknown','unknown',%s::jsonb,%s::jsonb,true)
               ON CONFLICT (assessment_key) DO NOTHING""",
            (
                key,
                model_ids.get("ATC Flagship Series"),
                next(
                    (
                        pub_id
                        for pub_url, pub_id in pub_ids.items()
                        if _source_identity(pub_url)
                        == _source_identity(
                            str(
                                (
                                    alignment.get("research_observation", {}).get("evidence") or {}
                                ).get("canonical_url", "")
                            )
                        )
                    ),
                    None,
                ),
                assessment.get("status", "insufficient_evidence"),
                _json(evidence_ids),
                _json(
                    [
                        "manual alignment; not autonomous",
                        assessment.get("reason"),
                        "performance guarantee not established",
                    ]
                ),
            ),
        )
        cur.execute("SELECT id FROM match_assessment WHERE assessment_key=%s", (key,))
        match_id = cur.fetchone()[0]
        cur.execute(
            """INSERT INTO parameter_alignment(alignment_key,match_assessment_id,
                   research_parameter_key,product_parameter_key,status,normalized_research_value,
                   normalized_product_value,normalized_unit,conditions_status,performance_guarantee,
                   evidence_ids,rationale,replay_only)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,true)
               ON CONFLICT (alignment_key) DO NOTHING""",
            (
                key,
                match_id,
                assessment.get("research_parameter_id", "unknown"),
                assessment.get("product_parameter_id", "unknown"),
                assessment.get("status", "insufficient_evidence"),
                assessment.get("normalized_research_value"),
                assessment.get("normalized_product_value"),
                assessment.get("normalized_unit"),
                assessment.get("conditions_status", "unknown"),
                assessment.get("performance_guarantee", "not_established"),
                _json(evidence_ids),
                "Manual review from saved artifact; not an autonomous alignment. "
                + str(alignment.get("manual_review") or ""),
            ),
        )
        cur.execute(
            """INSERT INTO compatibility_assessment(assessment_key,match_assessment_id,
                   product_model_id,outcome,dimensions,evidence_ids,unknowns,publishable,replay_only)
               VALUES (%s,%s,NULL,'configuration_dependent',%s::jsonb,%s::jsonb,
                       %s::jsonb,false,true)
               ON CONFLICT (assessment_key) DO NOTHING""",
            (
                key + ":overall-unknown",
                match_id,
                _json(
                    {
                        "origin": "manual_review",
                        "parameter_alignment_key": alignment.get("alignment_key"),
                    }
                ),
                _json(evidence_ids),
                _json(
                    [
                        "installed configuration unknown",
                        "overall equipment compatibility not assessed",
                        "commercial qualification unknown",
                    ]
                ),
            ),
        )
        counts["match_assessment"] += 1
        counts["parameter_alignment"] += 1
        counts["compatibility_assessment"] += 1

    counts["imported_artifact"] = len(bundle.artifacts)
    return {**subject_by_claim, "_counts": dict(counts)}


def _assert_saved_verifications(
    bundle: SavedActivationBundle, results: tuple[dict[str, Any], ...]
) -> None:
    report = bundle.artifacts.get("persistence_report.json", {})
    expected_rows = report.get("verification_results", [])
    expected = {str(row.get("claim_key")): str(row.get("decision")) for row in expected_rows}
    actual = {str(row.get("claim_key")): str(row.get("decision")) for row in results}
    missing = sorted(expected.keys() - actual.keys())
    if missing:
        raise ValueError(f"reconstructed verification results are missing saved keys: {missing}")
    comparable = expected.keys() & actual.keys()
    mismatches = sorted(key for key in comparable if expected[key] != actual[key])
    if mismatches:
        details = {
            key: {"saved": expected[key], "reconstructed": actual[key]} for key in mismatches
        }
        raise ValueError(f"reconstructed verifier decisions differ from saved report: {details}")


def _decode_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _contains_phrase(text: str, phrase: str) -> bool:
    normalized_text = _normalize_text(text)
    normalized_phrase = _normalize_text(phrase)
    if not normalized_phrase:
        return False
    return re.search(rf"(?<!\w){re.escape(normalized_phrase)}(?!\w)", normalized_text) is not None


def _method_decision(text: str, object_value: Any) -> tuple[str, str]:
    if isinstance(object_value, dict):
        technique = str(object_value.get("technique") or object_value.get("method") or "")
        role = str(object_value.get("role") or "performed").casefold()
    else:
        technique = str(object_value)
        role = "performed"
    if role not in {"performed", "performed_method"}:
        return "unresolved", "The claim is not scoped as a performed-method claim."
    normalized = _normalize_text(text)
    target = _normalize_text(technique)
    if not target or not _contains_phrase(normalized, target):
        return "insufficient_evidence", "The source excerpt does not contain the claimed technique."
    occurrences = [match.start() for match in re.finditer(re.escape(target), normalized)]
    negative_markers = ("not used", "was not used", "were not used", "not performed", "did not use")
    background_markers = (
        "introduction",
        "background",
        "previously reported",
        "prior work",
        "literature",
        "reviewed in",
    )
    action_markers = (
        "deposited",
        "grown",
        "prepared",
        "fabricated",
        "sputtered",
        "coated",
        "synthesized",
        "measured",
        "characterized",
        "performed",
        "conducted",
        "using",
    )
    for position in occurrences:
        window = normalized[max(0, position - 100) : position + len(target) + 100]
        if any(marker in window for marker in negative_markers):
            return "incorrect", "The direct source explicitly says the claimed method was not used."
        has_action = any(marker in window for marker in action_markers)
        if has_action:
            return (
                "confirmed",
                "The original-source excerpt links the technique to experimental action.",
            )
    background_only = any(marker in normalized for marker in background_markers)
    explicit_performed_other = any(
        action in normalized and alternative in normalized
        for action in ("prepared", "deposited", "grown", "fabricated", "coated")
        for alternative in ("spin coating", "sol-gel", "thermal evaporation", "electron beam")
        if alternative not in target
    )
    if background_only and explicit_performed_other:
        return (
            "incorrect",
            "The claimed method is background-only while another method is explicitly performed.",
        )
    return (
        "unresolved",
        "The excerpt mentions the technique without establishing that it was performed.",
    )


def _verify_rows(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        (
            claim_id,
            claim_key,
            predicate,
            object_value,
            evidence_id,
            directness,
            evidence_access,
            evidence_use,
            evidence_scope,
            evidence_locator,
            evidence_excerpt,
            snapshot_id,
            source_url,
            canonical_url,
            snapshot_access,
            snapshot_use,
            snapshot_scope,
            snapshot_excerpt,
        ) = row
        entry = grouped.setdefault(
            str(claim_id),
            {
                "claim_id": claim_id,
                "claim_key": claim_key,
                "predicate": predicate,
                "object_value": _decode_json(object_value),
                "evidence": [],
            },
        )
        if evidence_id is not None:
            entry["evidence"].append(
                {
                    "evidence_id": evidence_id,
                    "directness": directness,
                    "evidence_access": evidence_access,
                    "evidence_use": evidence_use,
                    "evidence_scope": evidence_scope,
                    "locator": evidence_locator,
                    "excerpt": evidence_excerpt or snapshot_excerpt,
                    "snapshot_id": snapshot_id,
                    "source_url": source_url,
                    "canonical_url": canonical_url,
                    "snapshot_access": snapshot_access,
                    "snapshot_use": snapshot_use,
                    "snapshot_scope": snapshot_scope,
                }
            )

    results: list[dict[str, Any]] = []
    for entry in grouped.values():
        usable: list[dict[str, Any]] = []
        cited_ids: list[str] = []
        for evidence in entry["evidence"]:
            cited_ids.append(str(evidence["evidence_id"]))
            if (
                evidence["snapshot_id"] is None
                or evidence["directness"] != "direct"
                or evidence["evidence_access"] not in ALLOWED_ACCESS
                or evidence["snapshot_access"] not in ALLOWED_ACCESS
                or evidence["evidence_use"] not in PERMITTED_USE
                or evidence["snapshot_use"] not in PERMITTED_USE
                or evidence["evidence_scope"] != "public"
                or evidence["snapshot_scope"] != "public"
                or not evidence["locator"]
                or not evidence["excerpt"]
            ):
                continue
            usable.append(evidence)

        decisions: list[tuple[str, str, dict[str, Any]]] = []
        for evidence in usable:
            text = str(evidence["excerpt"])
            if entry["predicate"] in {
                "performed_method",
                "research_method_performed",
                "method_performed",
            }:
                decision, rationale = _method_decision(text, entry["object_value"])
            else:
                expected = entry["object_value"]
                expected_text = (
                    str(expected.get("value", "")) if isinstance(expected, dict) else str(expected)
                )
                if expected_text and _contains_phrase(text, expected_text):
                    decision, rationale = (
                        "confirmed",
                        "The exact claim value appears in the directly retrieved "
                        "original-source observation.",
                    )
                else:
                    decision, rationale = (
                        "unresolved",
                        "The direct source excerpt does not exactly support the claimed value.",
                    )
            decisions.append((decision, rationale, evidence))

        labels = {item[0] for item in decisions}
        if "confirmed" in labels and "incorrect" in labels:
            verdict = "conflicted"
            rationale = "Direct source observations conflict on the claim."
        elif "confirmed" in labels:
            verdict = "confirmed"
            rationale = next(item[1] for item in decisions if item[0] == "confirmed")
        elif "incorrect" in labels:
            verdict = "incorrect"
            rationale = next(item[1] for item in decisions if item[0] == "incorrect")
        elif usable:
            verdict = "unresolved"
            rationale = decisions[0][1] if decisions else "No supported source interpretation."
        else:
            verdict = "insufficient_evidence"
            rationale = (
                "No accessible, permitted direct-source snapshot with locator and excerpt "
                "is linked."
            )
        results.append(
            {
                "claim_id": entry["claim_id"],
                "claim_key": entry["claim_key"],
                "decision": verdict,
                "rationale": rationale,
                "evidence_ids": cited_ids,
                "source_urls": sorted(
                    {
                        str(item["canonical_url"])
                        for item in entry["evidence"]
                        if item.get("canonical_url")
                    }
                ),
            }
        )
    return results


def verify_persisted_claims(
    conn: Connection,
    *,
    claim_ids: tuple[UUID | str, ...],
    verified_at: datetime | None = None,
    commit: bool = True,
) -> tuple[dict[str, Any], ...]:
    """Independently review claims using linked DB evidence and source snapshots.

    Provider excerpts without a direct persisted snapshot cannot pass this verifier.
    The verifier only records decisions; it does not infer current affiliation,
    ownership, purchasing intent, or overall product compatibility.
    """
    if not claim_ids:
        raise ValueError("verifier requires an explicit non-empty claim ID scope")
    predicate = "WHERE c.id = ANY(%s::uuid[])"
    params: tuple[Any, ...] = (list(claim_ids),)
    query = f"""SELECT c.id,c.claim_key,c.predicate,c.object_value,
                      e.id,e.directness,e.access_status,e.allowed_use,e.access_scope,
                      e.locator,e.excerpt,ss.id,ss.source_url,ss.canonical_url,
                      ss.access_status,ss.allowed_use,ss.access_scope,ss.excerpt
               FROM claim c
               LEFT JOIN claim_evidence ce ON ce.claim_id=c.id
               LEFT JOIN evidence e ON e.id=ce.evidence_id
               LEFT JOIN source_snapshot ss ON ss.id=e.snapshot_id
               {predicate}
               ORDER BY c.claim_key,e.retrieved_at,e.id"""
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(query, params or None)
            rows = cur.fetchall()
            results = _verify_rows(rows)
            timestamp = (verified_at or datetime.now(UTC)).astimezone(UTC)
            for result in results:
                evidence_fingerprint = _sha(
                    {
                        "evidence_ids": result["evidence_ids"],
                        "source_urls": result["source_urls"],
                    }
                )[:24]
                versioned_verifier = f"{VERIFIER_TYPE}:{evidence_fingerprint}"
                cur.execute(
                    """INSERT INTO verification(claim_id,decision,verifier_type,verified_at,
                                                rationale,evidence_set)
                       VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                       ON CONFLICT (claim_id,verifier_type) DO NOTHING""",
                    (
                        result["claim_id"],
                        result["decision"],
                        versioned_verifier,
                        timestamp,
                        result["rationale"],
                        _json(
                            {
                                "evidence_ids": result["evidence_ids"],
                                "source_urls": result["source_urls"],
                            }
                        ),
                    ),
                )
                claim_state = {
                    "confirmed": "verified",
                    "incorrect": "rejected",
                    "conflicted": "disputed",
                    "unresolved": "disputed",
                    "insufficient_evidence": "insufficient_evidence",
                }[result["decision"]]
                cur.execute(
                    "UPDATE claim SET state=%s WHERE id=%s", (claim_state, result["claim_id"])
                )
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    return tuple(results)

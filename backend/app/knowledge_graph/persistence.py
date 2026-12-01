"""Persist bounded replay assessments without upgrading their verification state."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Protocol


class Cursor(Protocol):
    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> Any: ...

    def fetchone(self) -> tuple[Any, ...] | None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def persist_replay_assessments(conn: Connection, report: dict[str, Any]) -> dict[str, int]:
    """Store the Korvus dimensional replay as non-publishable assessments.

    Natural keys derive from exact input hashes and model/publication identifiers, making
    reruns idempotent. A replay row keeps temporal relevance and commercial qualification
    unknown, and its compatibility outcome is explicitly parameter-level.
    """
    inputs = report.get("inputs", [])
    fingerprint = hashlib.sha256(
        json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assessment_count = 0
    alignment_count = 0
    compatibility_count = 0
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            for row in report.get("parameter_assessments", []):
                model_name = str(row["product_model"])
                publication_key = str(row.get("publication_key") or "")
                cur.execute(
                    """SELECT pm.id FROM product_model pm WHERE lower(pm.name)=lower(%s)
                       ORDER BY pm.model_key LIMIT 1""",
                    (model_name,),
                )
                model = cur.fetchone()
                if not model:
                    raise ValueError(f"No imported product model {model_name!r} for replay result")
                publication_id = None
                if publication_key:
                    cur.execute(
                        "SELECT id FROM publication WHERE publication_key=%s", (publication_key,)
                    )
                    publication = cur.fetchone()
                    publication_id = publication[0] if publication else None
                stable_key = f"korvus-hex:{fingerprint}:{model_name}:{publication_key}"
                cur.execute(
                    """INSERT INTO match_assessment(
                           assessment_key,product_model_id,publication_id,scientific_relevance,
                           technical_compatibility,temporal_relevance,commercial_qualification,
                           evidence_set,unknowns,replay_only)
                       VALUES (%s,%s,%s,'potential_relevance',%s,'unknown','unknown',
                               %s::jsonb,%s::jsonb,true)
                       ON CONFLICT (assessment_key) DO UPDATE SET
                           technical_compatibility=EXCLUDED.technical_compatibility,
                           evidence_set=EXCLUDED.evidence_set,unknowns=EXCLUDED.unknowns
                       RETURNING id""",
                    (
                        stable_key,
                        model[0],
                        publication_id,
                        str(row["status"]),
                        json.dumps(row.get("source_evidence", []), ensure_ascii=False),
                        json.dumps(
                            [
                                row.get("reason"),
                                "overall equipment compatibility is not established",
                                "commercial qualification is unknown",
                            ],
                            ensure_ascii=False,
                        ),
                    ),
                )
                saved = cur.fetchone()
                match_id = saved[0] if saved else None
                assessment_count += 1
                alignment_key = f"{stable_key}:specimen_diameter"
                try:
                    product_value = float(str(row["product_ceiling"]).split()[0])
                except (TypeError, ValueError, IndexError):
                    product_value = None
                cur.execute(
                    """INSERT INTO parameter_alignment(
                           alignment_key,match_assessment_id,research_parameter_key,
                           product_parameter_key,status,normalized_research_value,
                           normalized_product_value,normalized_unit,conditions_status,
                           performance_guarantee,evidence_ids,rationale,replay_only)
                       VALUES (%s,%s,'specimen_diameter','specimen_diameter',%s,130,%s,'mm',%s,
                               %s,%s::jsonb,%s,true)
                       ON CONFLICT (alignment_key) DO UPDATE SET
                           status=EXCLUDED.status,normalized_product_value=EXCLUDED.normalized_product_value,
                           rationale=EXCLUDED.rationale""",
                    (
                        alignment_key,
                        match_id,
                        str(row["status"]),
                        product_value,
                        str(row.get("conditions_status") or "unknown"),
                        str(row.get("performance_guarantee") or "not_established"),
                        json.dumps(row.get("source_evidence", []), ensure_ascii=False),
                        str(row["reason"]),
                    ),
                )
                alignment_count += 1
                cur.execute(
                    """INSERT INTO compatibility_assessment(
                           assessment_key,match_assessment_id,product_model_id,outcome,dimensions,
                           evidence_ids,unknowns,publishable,replay_only)
                       VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,false,true)
                       ON CONFLICT (assessment_key) DO UPDATE SET outcome=EXCLUDED.outcome,
                           dimensions=EXCLUDED.dimensions,evidence_ids=EXCLUDED.evidence_ids,
                           unknowns=EXCLUDED.unknowns""",
                    (
                        f"{stable_key}:parameter_level_only",
                        match_id,
                        model[0],
                        str(row["status"]),
                        json.dumps(
                            {"scope": row.get("scope"), "parameter": "specimen_diameter"},
                            ensure_ascii=False,
                        ),
                        json.dumps(row.get("source_evidence", []), ensure_ascii=False),
                        json.dumps(
                            ["overall compatibility", "installed configuration", "performance"],
                            ensure_ascii=False,
                        ),
                    ),
                )
                compatibility_count += 1
            call_key = f"offline-integrated-replay:{fingerprint}"
            cur.execute(
                """INSERT INTO tool_call(call_key,tool_name,request_fingerprint,status,
                                          resource_usage,replay_only)
                   VALUES (%s,'offline_integrated_replay',%s,'completed',%s::jsonb,true)
                   ON CONFLICT (call_key) DO UPDATE SET status=EXCLUDED.status,
                       resource_usage=EXCLUDED.resource_usage""",
                (
                    call_key,
                    fingerprint,
                    json.dumps(
                        {
                            "provider_calls": report.get("provider_calls", 0),
                            "llm_calls": report.get("llm_calls", 0),
                        }
                    ),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "match_assessments": assessment_count,
        "parameter_alignments": alignment_count,
        "compatibility_assessments": compatibility_count,
        "tool_calls": 1,
    }


def persist_scientific_replay_findings(
    conn: Connection,
    findings: list[dict[str, Any]],
    *,
    run_key: str,
    resource_usage: dict[str, Any],
) -> dict[str, int]:
    """Persist workflow-verified researcher matches through the existing KG contract."""
    if not run_key.strip():
        raise ValueError("run_key must be non-empty")
    fingerprint = hashlib.sha256(
        json.dumps(findings, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    count = 0
    try:
        with conn.cursor() as cur:  # type: ignore[attr-defined]
            for finding in findings:
                cur.execute(
                    "SELECT id FROM product_model WHERE model_key=%s",
                    (finding["product_model_key"],),
                )
                model = cur.fetchone()
                if not model:
                    raise ValueError(f"No imported product model {finding['product_model_key']!r}")
                cur.execute(
                    "SELECT id FROM researcher WHERE canonical_key=%s",
                    (finding["candidate_id"],),
                )
                researcher = cur.fetchone()
                if not researcher:
                    raise ValueError(
                        f"No imported researcher candidate {finding['candidate_id']!r}"
                    )
                publication_id = None
                publication_key = finding.get("publication_key")
                if publication_key:
                    cur.execute(
                        "SELECT id FROM publication WHERE publication_key=%s",
                        (publication_key,),
                    )
                    publication = cur.fetchone()
                    if not publication:
                        raise ValueError(f"No imported publication {publication_key!r}")
                    publication_id = publication[0]
                evidence = finding.get("source_evidence", {})
                evidence_set = [
                    {
                        "evidence_id": finding.get("source_evidence_id"),
                        "source_url": evidence.get("source_url"),
                        "locator": evidence.get("locator"),
                        "excerpt": evidence.get("excerpt"),
                        "retrieved_at": evidence.get("retrieved_at"),
                        "source_date": evidence.get("source_date"),
                        "directness": evidence.get("directness"),
                        "verification_status": finding.get("verification_status"),
                    }
                ]
                product_evidence = finding.get("product_evidence")
                if product_evidence is not None:
                    if not all(
                        product_evidence.get(field)
                        for field in (
                            "evidence_id",
                            "source_url",
                            "locator",
                            "excerpt",
                            "source_hash",
                        )
                    ):
                        raise ValueError("incomplete manufacturer evidence")
                    evidence_set.append(
                        {
                            **product_evidence,
                            "kind": "manufacturer",
                            "verification_status": finding.get("verification_status"),
                        }
                    )
                assessment_key = f"deep-agent-replay:{run_key}:{finding['finding_id']}"
                cur.execute(
                    """INSERT INTO match_assessment(
                           assessment_key,product_model_id,publication_id,researcher_id,
                           scientific_relevance,technical_compatibility,temporal_relevance,
                           commercial_qualification,evidence_set,unknowns,replay_only)
                       VALUES (%s,%s,%s,%s,%s,'unknown','unknown','unknown',
                               %s::jsonb,%s::jsonb,true)
                       ON CONFLICT (assessment_key) DO UPDATE SET
                           scientific_relevance=EXCLUDED.scientific_relevance,
                           technical_compatibility='unknown',temporal_relevance='unknown',
                           commercial_qualification='unknown',evidence_set=EXCLUDED.evidence_set,
                           unknowns=EXCLUDED.unknowns
                       RETURNING id""",
                    (
                        assessment_key,
                        model[0],
                        publication_id,
                        researcher[0],
                        finding["scientific_relevance"],
                        json.dumps(evidence_set, ensure_ascii=False),
                        json.dumps(finding.get("unknowns", []), ensure_ascii=False),
                    ),
                )
                cur.fetchone()
                count += 1
            cur.execute(
                """INSERT INTO tool_call(call_key,tool_name,request_fingerprint,status,
                                          resource_usage,replay_only)
                   VALUES (%s,'deep_agent_scientific_research',%s,'completed',%s::jsonb,true)
                   ON CONFLICT (call_key) DO UPDATE SET status=EXCLUDED.status,
                       resource_usage=EXCLUDED.resource_usage""",
                (
                    f"deep-agent-replay:{run_key}",
                    fingerprint,
                    json.dumps(resource_usage, ensure_ascii=False),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"match_assessments": count, "tool_calls": 1}

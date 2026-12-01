"""Offline fixture transport through the real CP2 provider contracts.

Ranking is lexical fixture replay, NOT a live retrieval-quality benchmark.
Only returned hits can become candidates. Saved metadata-only works are
counted as inaccessible, not promoted into original-method evidence.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.cp5.evidence import Candidate, Evidence, Journal
from app.cp5.workflow import Plan
from app.discovery.budget import SharedCallBudget
from app.discovery.models import OpenAlexWorksRequest, SearchRequest
from app.discovery.providers import HTTPResult, OpenAlexClient, ParallelClient
from app.scientific_tools import search_institutions, search_publications

HISTORICAL_PUBLICATION_PAGE_SIZE = 20
APPLICATION_PUBLICATION_PAGE_SIZE = 30


def read_rows(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _search_text(value: Any) -> str:
    """Flatten JSON-like values for search only; never use this for evidence text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        pieces = []
        for key in sorted(value, key=lambda item: _search_text(item).casefold()):
            key_text = _search_text(key)
            value_text = _search_text(value[key])
            piece = " ".join(part for part in (key_text, value_text) if part)
            if piece:
                pieces.append(piece)
        return " ".join(pieces)
    if isinstance(value, (list, tuple)):
        return " ".join(text for item in value if (text := _search_text(item)))
    if isinstance(value, (set, frozenset)):
        return " ".join(sorted(text for item in value if (text := _search_text(item))))
    # Ignore malformed objects rather than serializing unstable reprs.
    return ""


def _research_claims(person: dict[str, Any]) -> list[dict[str, Any]]:
    claims = person.get("research_claims")
    if isinstance(claims, dict):
        return [claims]
    if not isinstance(claims, (list, tuple)):
        return []
    return [claim for claim in claims if isinstance(claim, dict)]


def _institution_search_blob(person: dict[str, Any]) -> str:
    values = [_search_text(person.get("institution")), _search_text(person.get("name"))]
    values.extend(_search_text(claim.get("value")) for claim in _research_claims(person))
    return " ".join(value for value in values if value)


def _institution_search_excerpts(person: dict[str, Any]) -> list[str]:
    excerpts = []
    for claim in _research_claims(person):
        text = _search_text(claim.get("value"))
        if text:
            excerpts.append(text)
    return excerpts


def tokens(text: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _search_text(text).casefold())) - {
        "india",
        "indian",
        "research",
        "researcher",
        "researchers",
        "university",
        "institute",
        "the",
        "and",
        "or",
        "for",
        "of",
        "in",
        "with",
        "study",
    }


def rank(query: str, rows: list[dict[str, Any]], blob) -> list[dict[str, Any]]:
    q = tokens(query)
    scored = [(len(q & tokens(blob(row))), i, row) for i, row in enumerate(rows)]
    return [row for score, _, row in sorted(scored, key=lambda x: (-x[0], x[1])) if score]


def saved_evidence(raw: Any, kind: str) -> Evidence | None:
    if not isinstance(raw, dict):
        return None
    fields = ("source_url", "locator", "excerpt", "retrieved_at", "route")
    if not all(isinstance(raw.get(field), str) and raw[field].strip() for field in fields):
        return None
    if raw["route"] not in {"direct", "direct_pdf", "official_repository_article"}:
        return None
    return Evidence(
        source_url=raw["source_url"],
        locator=raw["locator"],
        text=raw["excerpt"],
        route=raw["route"],
        retrieved_at=raw["retrieved_at"],
        source_kind=kind,
    )


class ReplayDiscovery:
    mode = "offline_replay"

    def __init__(self, root: Path):
        self.works = read_rows(root / "scholarly_lane/works.jsonl")
        self.people = read_rows(root / "institution_lane/people.jsonl")
        self.cohort = read_rows(root / "frozen_researcher_cohort.jsonl")
        self.budget = SharedCallBudget(4)
        self.calls: list[dict[str, Any]] = []
        self.skipped = Counter()
        self.oa = OpenAlexClient(transport=self.transport, budget=self.budget, max_retries=0)
        self.parallel = ParallelClient(
            api_key="offline-only", transport=self.transport, budget=self.budget, max_retries=0
        )

    def transport(self, method, url, *, headers, body, timeout) -> HTTPResult:
        del headers, timeout
        parsed = urlparse(url)
        if method == "GET" and parsed.hostname == "api.openalex.org" and parsed.path == "/works":
            args = parse_qs(parsed.query)
            query = args["search"][0]
            eligible = [
                w
                for w in self.works
                if any(
                    i.get("country_code") == "IN"
                    for a in w.get("authorships", [])
                    for i in a.get("institutions", [])
                )
            ]
            ordered = rank(
                query,
                eligible,
                lambda work: " ".join(
                    text
                    for text in (
                        _search_text(work.get("title")),
                        _search_text(work.get("abstract")),
                    )
                    if text
                ),
            )
            per_page = int(args.get("per_page", [str(APPLICATION_PUBLICATION_PAGE_SIZE)])[0])
            hits = []
            for w in ordered[:per_page]:
                doi = w.get("doi")
                hits.append(
                    {
                        "id": w["work_id"],
                        "doi": doi
                        if not doi or doi.startswith("https://")
                        else "https://doi.org/" + doi,
                        "title": w.get("title"),
                        "publication_date": w.get("publication_date"),
                        "type": w.get("publication_type"),
                        "abstract": w.get("abstract"),
                        "authorships": [
                            {
                                "author": {"id": a.get("author_id"), "display_name": a.get("name")},
                                "institutions": a.get("institutions", []),
                            }
                            for a in w.get("authorships", [])
                        ],
                    }
                )
            self.calls.append(
                {"provider": "openalex", "query": query, "per_page": per_page, "hits": len(hits)}
            )
            return HTTPResult(200, {"results": hits, "meta": {"replay": True}}, {})
        if (
            method == "POST"
            and parsed.hostname == "api.parallel.ai"
            and parsed.path == "/v1/search"
        ):
            payload = json.loads(body)
            raw_queries = payload.get("search_queries") if isinstance(payload, dict) else None
            queries = raw_queries if isinstance(raw_queries, list) else []
            query_text = " ".join(text for item in queries if (text := _search_text(item)))
            ordered = rank(query_text, self.people, _institution_search_blob)
            hits = []
            for person in ordered[:10]:
                identity = person.get("identity_evidence")
                url = identity.get("source_url") if isinstance(identity, dict) else None
                if not isinstance(url, str) or not url.strip():
                    continue
                title = _search_text(person.get("name"))
                hits.append(
                    {
                        "url": url,
                        "title": title or None,
                        "excerpts": _institution_search_excerpts(person),
                    }
                )
            self.calls.append({"provider": "parallel", "queries": queries, "hits": len(hits)})
            return HTTPResult(200, {"results": hits, "search_id": "frozen-cp2"}, {})
        raise RuntimeError("offline replay transport rejected unexpected destination")

    def discover(self, plan: Plan, journal: Journal) -> tuple[Candidate, ...]:
        works = {}
        urls = set()
        for query in plan.publication_queries:
            request = OpenAlexWorksRequest(
                search=query,
                per_page=APPLICATION_PUBLICATION_PAGE_SIZE,
            )
            result = search_publications(request, self.oa)
            journal.event(
                "publication_search", {"query": query, "result": result.model_dump(mode="json")}
            )
            if result.data is None:
                self.skipped["publication_search_failed"] += 1
                continue
            for hit in result.data.hits:
                work_id = hit.provider_metadata.get("work_id")
                if work_id:
                    works[work_id] = hit
        result = search_institutions(
            SearchRequest(
                objective="Find named India-based researchers with attributable evidence of "
                + plan.family,
                search_queries=plan.institution_queries,
                mode="fast",
            ),
            self.parallel,
        )
        journal.event("institution_search", {"result": result.model_dump(mode="json")})
        if result.data:
            urls = {hit.url for hit in result.data.hits}
        else:
            self.skipped["institution_search_failed"] += 1
        found = []
        for person in self.cohort:
            ids = set(person.get("identity", {}).get("bibliographic_ids", []))
            for rec in person.get("publication_records", []):
                hit = works.get(rec.get("work_id"))
                if hit is None:
                    continue
                if (
                    rec.get("is_review")
                    or not rec.get("full_method_excerpt")
                    or not rec.get("byline_attribution_basis")
                ):
                    self.skipped["missing_original_method_or_byline"] += 1
                    continue
                if rec.get("source_title_match") is False:
                    self.skipped["source_title_mismatch"] += 1
                    continue
                author = next(
                    (
                        a
                        for a in hit.provider_metadata.get("authorships", [])
                        if a.get("author_id") in ids
                        and a.get("author_name")
                        and tokens(a["author_name"]) == tokens(rec.get("byline_name") or "")
                    ),
                    None,
                )
                if not author:
                    self.skipped["unresolved_identity"] += 1
                    continue
                institutions = tuple(
                    i["display_name"]
                    for i in author.get("institutions", [])
                    if i.get("country_code") == "IN" and i.get("display_name")
                )
                if not institutions:
                    self.skipped["no_indian_publication_affiliation"] += 1
                    continue
                evidence = saved_evidence(
                    {
                        "source_url": rec.get("evidence_source"),
                        "locator": rec.get("evidence_locator"),
                        "excerpt": rec.get("full_method_excerpt"),
                        "route": rec.get("evidence_route"),
                        "retrieved_at": rec.get("source_retrieved_at"),
                    },
                    "publication_methods",
                )
                if evidence is None:
                    self.skipped["unusable_original_method_evidence"] += 1
                    continue
                found.append(
                    Candidate(
                        candidate_id=person["candidate_id"],
                        name=author["author_name"],
                        lane="publication",
                        work_id=rec["work_id"],
                        title=hit.title,
                        publication_date=rec.get("date"),
                        institutions=institutions,
                        affiliation_scope="publication_time_only",
                        evidence=(evidence,),
                        identity_basis=rec["byline_attribution_basis"],
                    )
                )
        for p in self.people:
            identity = p.get("identity_evidence")
            if not isinstance(identity, dict) or identity.get("source_url") not in urls:
                continue
            id_evidence = saved_evidence(identity, "identity")
            if id_evidence is None:
                continue
            person_id = p.get("person_id")
            person_name = p.get("name")
            institution_name = p.get("institution")
            identity_status = p.get("identity_status")
            if not all(
                isinstance(value, str) and value.strip()
                for value in (person_id, person_name, institution_name, identity_status)
            ):
                continue
            for claim in _research_claims(p):
                e = saved_evidence(claim.get("evidence", {}), "institution_profile")
                if e is None or e.source_url != id_evidence.source_url:
                    self.skipped["unresolved_profile_source_bridge"] += 1
                    continue
                found.append(
                    Candidate(
                        candidate_id="institution-person:" + person_id,
                        name=person_name,
                        lane="institution",
                        institutions=(institution_name,),
                        affiliation_scope="profile_scope_only",
                        evidence=(id_evidence, e),
                        identity_basis=identity_status,
                    )
                )
        # Bound the model context; keep both lanes, and prefer recent distinct studies.
        pub = sorted(
            (c for c in found if c.lane == "publication"),
            key=lambda c: c.publication_date or "",
            reverse=True,
        )
        inst = [c for c in found if c.lane == "institution"]
        result = []
        seen_works = set()
        for c in pub:
            if c.work_id not in seen_works:
                result.append(c)
                seen_works.add(c.work_id)
        result = (result + [c for c in pub if c not in result])[:8] + inst[:4]
        self.skipped["candidate_context_limit"] += max(0, len(found) - len(result))
        return tuple(result)

    def accounting(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "fixture_provider_attempts": self.budget.snapshot().reserved,
            "external_provider_calls": 0,
            "calls": self.calls,
            "skipped": dict(self.skipped),
            "ranking": "lexical fixture replay, not live retrieval performance",
            "publication_retrieval": {
                "historical_baseline_per_page": HISTORICAL_PUBLICATION_PAGE_SIZE,
                "application_per_page": APPLICATION_PUBLICATION_PAGE_SIZE,
                "selection_basis": ("fixed-query frozen-corpus depth comparison; not live recall"),
            },
        }

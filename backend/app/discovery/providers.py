"""Mockable Parallel and OpenAlex adapters with strict boundary validation."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol, TypedDict
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import ValidationError

from app.discovery.budget import CallBudget
from app.discovery.models import (
    ExtractRequest,
    OpenAlexWorksRequest,
    ProviderResponse,
    SearchHit,
    SearchRequest,
)
from app.discovery.urls import canonicalize_url, validate_public_destination

logger = logging.getLogger(__name__)

_OPENALEX_TEXT_LIMIT = 500
_OPENALEX_ABSTRACT_LIMIT = 20_000
_OPENALEX_URL_LIMIT = 2_000


class OpenAlexBestOALocation(TypedDict):
    """Bounded subset of OpenAlex's best open-access location record."""

    landing_page_url: str | None
    pdf_url: str | None
    license: str | None
    is_oa: bool | None
    version: str | None


def _bounded_text(value: Any, *, limit: int = _OPENALEX_TEXT_LIMIT) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    return normalized[:limit] or None


def _public_openalex_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > _OPENALEX_URL_LIMIT:
        return None
    try:
        return canonicalize_url(value)
    except ValueError:
        return None


def _best_oa_location(value: Any) -> OpenAlexBestOALocation | None:
    if not isinstance(value, dict):
        return None
    is_oa = value.get("is_oa")
    return {
        "landing_page_url": _public_openalex_url(value.get("landing_page_url")),
        "pdf_url": _public_openalex_url(value.get("pdf_url")),
        "license": _bounded_text(value.get("license"), limit=120),
        "is_oa": is_oa if isinstance(is_oa, bool) else None,
        "version": _bounded_text(value.get("version"), limit=80),
    }


class ProviderError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.reason = reason


@dataclass(frozen=True)
class HTTPResult:
    status_code: int
    body: dict[str, Any]
    headers: dict[str, str]


class Transport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> HTTPResult: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def urllib_transport(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> HTTPResult:
    request = Request(url, data=body, headers=headers, method=method)
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = response.read(8_000_001)
            if len(payload) > 8_000_000:
                raise ProviderError("response_too_large", "Provider response exceeded 8 MB.")
            try:
                parsed = json.loads(payload) if payload else {}
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ProviderError(
                    "invalid_response", "Provider returned a non-JSON success response."
                ) from exc
            if not isinstance(parsed, dict):
                raise ProviderError("invalid_response", "Provider response must be an object.")
            return HTTPResult(response.status, parsed, dict(response.headers.items()))
    except HTTPError as exc:
        payload = exc.read(64_001)
        try:
            parsed = json.loads(payload) if payload else {}
        except json.JSONDecodeError:
            parsed = {}
        return HTTPResult(
            exc.code, parsed if isinstance(parsed, dict) else {}, dict(exc.headers.items())
        )
    except URLError as exc:
        raise ProviderError(
            "transport_error", "Provider transport failed.", retryable=True
        ) from exc


def _fingerprint(provider: str, endpoint: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(f"{provider}\n{endpoint}\n{canonical}".encode()).hexdigest()
    return digest


def _check_status(response: HTTPResult) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    if status == 422:
        raise ProviderError("configuration_error", "Provider rejected request schema (HTTP 422).")
    if status in {401, 403}:
        raise ProviderError(
            "authentication_error", f"Provider authentication failed (HTTP {status})."
        )
    if status == 429:
        reason_value = response.body.get("reason")
        reason = reason_value if isinstance(reason_value, str) and len(reason_value) <= 80 else None
        retry_after_seconds = None
        retry_after_body = response.body.get("retryAfter")
        try:
            if not isinstance(retry_after_body, bool) and retry_after_body is not None:
                retry_after_seconds = float(retry_after_body)
        except (TypeError, ValueError, OverflowError):
            retry_after_seconds = None
        if retry_after_seconds is None:
            retry_after_header = next(
                (
                    value
                    for key, value in response.headers.items()
                    if key.casefold() == "retry-after"
                ),
                None,
            )
            try:
                if retry_after_header is not None:
                    retry_after_seconds = float(retry_after_header)
            except (TypeError, ValueError, OverflowError):
                retry_after_seconds = None
        if retry_after_seconds is not None and (
            retry_after_seconds < 0 or retry_after_seconds != retry_after_seconds
        ):
            retry_after_seconds = None
        retryable_reasons = {
            "requests_per_second",
            "broad_boolean_query",
            "wide_or_filter",
            "semantic_search",
            "first_dollar",
        }
        retryable = (
            reason in retryable_reasons or (reason is None and retry_after_seconds is not None)
        ) and retry_after_seconds is not None
        raise ProviderError(
            "rate_limited",
            "Provider rate limit reached.",
            retryable=retryable,
            retry_after_seconds=retry_after_seconds,
            reason=reason,
        )
    raise ProviderError(
        "provider_error",
        f"Provider returned HTTP {status}.",
        retryable=status >= 500 or status in {408, 425},
    )


class _BaseClient:
    def __init__(
        self,
        *,
        transport: Transport = urllib_transport,
        budget: CallBudget,
        timeout: float = 20.0,
        max_retries: int = 2,
        sleep: Any = time.sleep,
    ) -> None:
        if timeout <= 0 or max_retries < 0 or max_retries > 3:
            raise ValueError("invalid timeout or retry bound")
        self._transport = transport
        self._budget = budget
        self._timeout = timeout
        self._max_retries = max_retries
        self._sleep = sleep

    def _request(
        self, provider: str, endpoint: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> HTTPResult:
        # Reserve immediately before dispatch, once per attempt. Failed calls remain charged.
        for attempt in range(self._max_retries + 1):
            self._budget.reserve()
            try:
                response = self._transport(
                    "POST",
                    f"https://api.{provider}.ai{endpoint}",
                    headers=headers,
                    body=json.dumps(payload, separators=(",", ":")).encode(),
                    timeout=self._timeout,
                )
                _check_status(response)
                return response
            except ProviderError as exc:
                # Keep provider body and headers out of logs; auth material is never logged.
                logger.warning("provider request failed provider=%s code=%s", provider, exc.code)
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                self._sleep(min(0.25 * (2**attempt), 1.0))
        raise AssertionError("unreachable")


class ParallelClient(_BaseClient):
    """Parallel Search and Extract client. No call occurs until a valid model exists."""

    def __init__(
        self,
        *,
        api_key: str,
        destination_validator: Callable[[str], str] = validate_public_destination,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        if not api_key.strip():
            raise ValueError("Parallel API key is required")
        self._headers = {"x-api-key": api_key, "content-type": "application/json"}
        self._destination_validator = destination_validator

    def search(self, request: SearchRequest | dict[str, Any]) -> ProviderResponse:
        try:
            parsed = (
                request
                if isinstance(request, SearchRequest)
                else SearchRequest.model_validate(request)
            )
        except ValidationError as exc:
            raise ProviderError("invalid_request", "Malformed Parallel Search request.") from exc
        payload = parsed.model_dump(exclude_none=True)
        endpoint = "/v1/search"
        fingerprint = _fingerprint("parallel", endpoint, payload)
        response = self._request("parallel", endpoint, payload, self._headers)
        rows = response.body.get("results", [])
        if not isinstance(rows, list):
            raise ProviderError("invalid_response", "Parallel Search results must be a list.")
        hits = self._parse_hits(rows, self._hit, "Parallel Search")
        return ProviderResponse(
            provider="parallel",
            request_fingerprint=fingerprint,
            status_code=response.status_code,
            hits=hits,
            raw_metadata={
                key: response.body[key]
                for key in ("search_id", "session_id")
                if key in response.body
            },
        )

    def extract(self, request: ExtractRequest | dict[str, Any]) -> ProviderResponse:
        try:
            parsed = (
                request
                if isinstance(request, ExtractRequest)
                else ExtractRequest.model_validate(request)
            )
        except ValidationError as exc:
            raise ProviderError("invalid_request", "Malformed Parallel Extract request.") from exc
        try:
            safe_urls = tuple(self._destination_validator(url) for url in parsed.urls)
        except ValueError as exc:
            raise ProviderError(
                "invalid_request", "Parallel Extract URL failed destination validation."
            ) from exc
        parsed = parsed.model_copy(update={"urls": safe_urls})
        payload = parsed.model_dump(exclude_none=True)
        endpoint = "/v1/extract"
        fingerprint = _fingerprint("parallel", endpoint, payload)
        response = self._request("parallel", endpoint, payload, self._headers)
        rows = response.body.get("results", [])
        if not isinstance(rows, list):
            raise ProviderError("invalid_response", "Parallel Extract results must be a list.")
        hits = self._parse_hits(rows, self._hit, "Parallel Extract")
        return ProviderResponse(
            provider="parallel",
            request_fingerprint=fingerprint,
            status_code=response.status_code,
            hits=hits,
            raw_metadata={
                key: response.body[key]
                for key in ("extract_id", "session_id")
                if key in response.body
            },
        )

    @staticmethod
    def _parse_hits(rows: list[Any], parser: Any, provider_operation: str) -> tuple[SearchHit, ...]:
        try:
            if any(not isinstance(row, dict) for row in rows):
                raise ValueError("result entries must be objects")
            return tuple(parser(row) for row in rows)
        except (ValidationError, ValueError, TypeError) as exc:
            raise ProviderError(
                "invalid_response", f"{provider_operation} returned malformed results."
            ) from exc

    @staticmethod
    def _hit(row: dict[str, Any]) -> SearchHit:
        excerpts = row.get("excerpts", [])
        if not isinstance(excerpts, list):
            excerpts = []
        published: date | None = None
        value = row.get("publish_date")
        if isinstance(value, str):
            try:
                published = date.fromisoformat(value[:10])
            except ValueError:
                published = None
        return SearchHit(
            url=str(row.get("url", "")),
            title=row.get("title") if isinstance(row.get("title"), str) else None,
            excerpts=tuple(value for value in excerpts if isinstance(value, str)),
            published_at=published,
            provider_metadata={
                "full_content": row.get("full_content")
                if isinstance(row.get("full_content"), str)
                else None,
                "acquired_at": row.get("acquired_at"),
                "links": row.get("links") if isinstance(row.get("links"), list) else [],
            },
        )


class OpenAlexClient(_BaseClient):
    """OpenAlex Works search adapter using a bounded cursor page size."""

    def __init__(
        self, *, mailto: str | None = None, api_key: str | None = None, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self._mailto = mailto
        self._api_key = api_key.strip() if api_key else None

    def _get_json(self, endpoint: str, query: dict[str, str | int]) -> HTTPResult:
        params = urlencode(query)
        headers = {
            "accept": "application/json",
            "user-agent": "Scientra/0.1 (scientific discovery)",
        }
        response: HTTPResult | None = None
        for attempt in range(self._max_retries + 1):
            self._budget.reserve()
            try:
                response = self._transport(
                    "GET",
                    f"https://api.openalex.org{endpoint}?{params}",
                    headers=headers,
                    body=None,
                    timeout=self._timeout,
                )
                _check_status(response)
                break
            except ProviderError as exc:
                logger.warning("provider request failed provider=openalex code=%s", exc.code)
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                if exc.code == "rate_limited":
                    delay = exc.retry_after_seconds
                    if delay is None or delay > 5:
                        raise
                else:
                    delay = min(0.25 * (2**attempt), 1.0)
                self._sleep(max(delay, 0.01))
        if response is None:
            raise AssertionError("unreachable")
        return response

    def search_authors(self, search: str, *, per_page: int = 10) -> tuple[dict[str, Any], ...]:
        """Query OpenAlex /authors for disambiguating researcher identities."""
        cleaned = (search or "").strip()
        if not cleaned:
            raise ProviderError("invalid_request", "OpenAlex author search cannot be empty.")
        query: dict[str, str | int] = {"search": cleaned, "per_page": max(1, min(25, per_page))}
        if self._mailto:
            query["mailto"] = self._mailto
        if self._api_key:
            query["api_key"] = self._api_key
        response = self._get_json("/authors", query)
        results = response.body.get("results", [])
        if not isinstance(results, list):
            raise ProviderError("invalid_response", "OpenAlex author results must be a list.")
        authors: list[dict[str, Any]] = []
        for row in results:
            if not isinstance(row, dict):
                continue
            affs: list[dict[str, Any]] = []
            for aff in row.get("affiliations") or []:
                if not isinstance(aff, dict):
                    continue
                ins = aff.get("institution") or {}
                if isinstance(ins, dict) and ins.get("display_name"):
                    affs.append(
                        {
                            "institution_id": _bounded_text(ins.get("id"), limit=120),
                            "display_name": _bounded_text(ins.get("display_name"), limit=200),
                            "country_code": _bounded_text(ins.get("country_code"), limit=10),
                            "years": list(aff.get("years") or [])[:10],
                        }
                    )
            for ins in row.get("last_known_institutions") or []:
                if isinstance(ins, dict) and ins.get("display_name"):
                    iid = _bounded_text(ins.get("id"), limit=120)
                    if not any(a.get("institution_id") == iid for a in affs):
                        affs.append(
                            {
                                "institution_id": iid,
                                "display_name": _bounded_text(ins.get("display_name"), limit=200),
                                "country_code": _bounded_text(ins.get("country_code"), limit=10),
                                "years": [],
                            }
                        )
            topics = [
                str(t.get("display_name") or "").strip()
                for t in (row.get("topics") or [])[:8]
                if isinstance(t, dict) and t.get("display_name")
            ]
            authors.append(
                {
                    "author_id": _bounded_text(row.get("id"), limit=120),
                    "display_name": _bounded_text(row.get("display_name"), limit=200),
                    "orcid": _bounded_text(row.get("orcid"), limit=120),
                    "works_count": row.get("works_count") if isinstance(row.get("works_count"), int) else 0,
                    "affiliations": affs,
                    "topics": topics,
                }
            )
        return tuple(authors)

    def search_works(self, request: OpenAlexWorksRequest | dict[str, Any]) -> ProviderResponse:
        try:
            parsed = (
                request
                if isinstance(request, OpenAlexWorksRequest)
                else OpenAlexWorksRequest.model_validate(request)
            )
        except ValidationError as exc:
            raise ProviderError("invalid_request", "Malformed OpenAlex Works request.") from exc
        filters: list[str] = []
        if parsed.from_publication_date:
            filters.append(f"from_publication_date:{parsed.from_publication_date.isoformat()}")
        if parsed.to_publication_date:
            filters.append(f"to_publication_date:{parsed.to_publication_date.isoformat()}")
        if parsed.institution_id:
            institution_id = parsed.institution_id.removeprefix("https://openalex.org/")
            if not institution_id.startswith("I") or not institution_id[1:].isdigit():
                raise ProviderError("invalid_request", "OpenAlex institution ID is malformed.")
            filters.append(f"institutions.id:{institution_id}")
        if parsed.author_id:
            author_id = parsed.author_id.removeprefix("https://openalex.org/")
            if not author_id.startswith("A") or not author_id[1:].isdigit():
                raise ProviderError("invalid_request", "OpenAlex author ID is malformed.")
            filters.append(f"authorships.author.id:{author_id}")
        if parsed.institution_country_code:
            filters.append(
                f"authorships.institutions.country_code:{parsed.institution_country_code.lower()}"
            )
        query: dict[str, str | int] = {
            "per_page": parsed.per_page,
            "cursor": parsed.cursor,
        }
        if parsed.search:
            query["search"] = parsed.search
        if filters:
            query["filter"] = ",".join(filters)
        if self._mailto:
            query["mailto"] = self._mailto
        if self._api_key:
            query["api_key"] = self._api_key
        endpoint = "/works"
        fingerprint = _fingerprint(
            "openalex",
            endpoint,
            {key: str(value) for key, value in query.items() if key != "api_key"},
        )
        response = self._get_json(endpoint, query)
        results = response.body.get("results", [])
        if not isinstance(results, list):
            raise ProviderError("invalid_response", "OpenAlex results must be a list.")
        try:
            if any(not isinstance(row, dict) for row in results):
                raise ValueError("result entries must be objects")
            hits = tuple(self._openalex_hit(row) for row in results)
        except (ValidationError, ValueError, TypeError) as exc:
            raise ProviderError("invalid_response", "OpenAlex returned malformed results.") from exc
        return ProviderResponse(
            provider="openalex",
            request_fingerprint=fingerprint,
            status_code=response.status_code,
            hits=hits,
            raw_metadata={
                key: response.body[key]
                for key in ("meta",)
                if key in response.body and isinstance(response.body[key], dict)
            },
        )

    @staticmethod
    def _openalex_hit(row: dict[str, Any]) -> SearchHit:
        date_value = row.get("publication_date")
        published: date | None = None
        if isinstance(date_value, str):
            try:
                published = date.fromisoformat(date_value)
            except ValueError:
                pass
        doi = row.get("doi")
        url = doi if isinstance(doi, str) and doi.startswith("https://") else str(row.get("id", ""))
        title = row.get("title")
        authorships = row.get("authorships")
        author_rows: list[dict[str, Any]] = []
        if isinstance(authorships, list):
            for authorship in authorships[:100]:
                if not isinstance(authorship, dict):
                    continue
                author = authorship.get("author")
                author_name = (
                    _bounded_text(author.get("display_name")) if isinstance(author, dict) else None
                )
                author_id = (
                    _bounded_text(author.get("id"), limit=200) if isinstance(author, dict) else None
                )
                raw_institutions = authorship.get("institutions")
                institutions = []
                if isinstance(raw_institutions, list):
                    for item in raw_institutions[:10]:
                        if not isinstance(item, dict):
                            continue
                        institutions.append(
                            {
                                "id": _bounded_text(item.get("id"), limit=200),
                                "display_name": _bounded_text(item.get("display_name")),
                                "country_code": _bounded_text(item.get("country_code"), limit=8),
                            }
                        )
                author_rows.append(
                    {
                        "author_id": author_id,
                        "author_name": author_name,
                        "institutions": institutions,
                    }
                )
        abstract = row.get("abstract")
        if not isinstance(abstract, str):
            abstract = OpenAlexClient._reconstruct_abstract(row.get("abstract_inverted_index"))
        elif len(abstract) > _OPENALEX_ABSTRACT_LIMIT:
            abstract = abstract[:_OPENALEX_ABSTRACT_LIMIT]
        excerpts = (abstract,) if isinstance(abstract, str) and abstract else ()
        open_access = row.get("open_access")
        open_access_status = open_access.get("is_oa") if isinstance(open_access, dict) else None
        if not isinstance(open_access_status, bool):
            open_access_status = None
        best_oa_location = _best_oa_location(row.get("best_oa_location"))
        metadata = {
            "work_id": _bounded_text(row.get("id"), limit=200),
            "doi": _public_openalex_url(doi),
            "publication_year": row.get("publication_year")
            if type(row.get("publication_year")) is int
            else None,
            "type": _bounded_text(row.get("type"), limit=80),
            "open_access": {"is_oa": open_access_status},
            "authorships": author_rows,
        }
        if best_oa_location is not None:
            metadata["best_oa_location"] = best_oa_location
        return SearchHit(
            url=url,
            title=_bounded_text(title, limit=1_000),
            excerpts=excerpts,
            published_at=published,
            provider_metadata=metadata,
        )

    @staticmethod
    def _reconstruct_abstract(index: Any) -> str | None:
        if not isinstance(index, dict):
            return None
        tokens: dict[int, str] = {}
        for token, positions in index.items():
            if not isinstance(token, str) or not isinstance(positions, list):
                continue
            for position in positions:
                if isinstance(position, int) and not isinstance(position, bool) and position >= 0:
                    tokens.setdefault(position, token)
        if not tokens:
            return None
        pieces: list[str] = []
        length = 0
        for position in sorted(tokens):
            token = tokens[position]
            separator = 1 if pieces else 0
            remaining = _OPENALEX_ABSTRACT_LIMIT - length - separator
            if remaining <= 0:
                break
            piece = token[:remaining]
            pieces.append(piece)
            length += separator + len(piece)
            if len(piece) < len(token):
                break
        return " ".join(pieces)

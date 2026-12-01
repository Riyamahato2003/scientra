"""Bounded direct HTTPS retrieval with canonical URL deduplication and redirect checks."""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPResponse, HTTPSConnection
from threading import Lock
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from app.discovery.budget import SharedCallBudget
from app.discovery.evidence import is_challenge_page
from app.discovery.urls import UnsafeURLError, canonicalize_url, resolve_public_destination


class FetchTransport(Protocol):
    def __call__(
        self, url: str, *, timeout: float, max_bytes: int, pinned_ip: str
    ) -> FetchResponse: ...


@dataclass(frozen=True)
class FetchResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    accepted_as_evidence: bool
    reason: str


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, host: str, pinned_ip: str, *, timeout: float) -> None:
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def urllib_fetch_transport(
    url: str, *, timeout: float, max_bytes: int, pinned_ip: str
) -> FetchResponse:
    parts = urlsplit(url)
    if not parts.hostname:
        raise UnsafeURLError("missing hostname")
    connection = _PinnedHTTPSConnection(parts.hostname, pinned_ip, timeout=timeout)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    try:
        connection.request(
            "GET",
            path,
            headers={
                "Host": parts.hostname,
                "User-Agent": "Scientra/0.1 (public source retrieval)",
                "Connection": "close",
            },
        )
        response: HTTPResponse = connection.getresponse()
        body = response.read(max_bytes + 1)
        return FetchResponse(response.status, dict(response.headers.items()), body)
    finally:
        connection.close()


class DirectFetcher:
    def __init__(
        self,
        *,
        budget: SharedCallBudget,
        transport: FetchTransport = urllib_fetch_transport,
        timeout: float = 15,
        max_bytes: int = 2_000_000,
        max_redirects: int = 5,
        resolver: Callable[..., list[tuple]] | None = None,
    ) -> None:
        if timeout <= 0 or max_bytes < 1 or not 0 <= max_redirects <= 5:
            raise ValueError("invalid fetch limits")
        self._transport = transport
        self._budget = budget
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._resolver = resolver
        self._attempted: set[str] = set()
        self._lock = Lock()

    def fetch(self, url: str) -> FetchResult:
        current = canonicalize_url(url)
        requested = current
        for redirect_count in range(self._max_redirects + 1):
            canonical, pinned_ip = self._validate(current)
            with self._lock:
                if canonical in self._attempted:
                    return FetchResult(requested, canonical, 0, {}, b"", False, "duplicate_url")
                self._attempted.add(canonical)
            self._budget.reserve()
            try:
                response = self._transport(
                    canonical,
                    timeout=self._timeout,
                    max_bytes=self._max_bytes,
                    pinned_ip=pinned_ip,
                )
            except OSError:
                return FetchResult(
                    requested,
                    canonical,
                    0,
                    {},
                    b"",
                    False,
                    "transport_error",
                )
            if len(response.body) > self._max_bytes:
                return FetchResult(
                    requested,
                    canonical,
                    response.status_code,
                    response.headers,
                    b"",
                    False,
                    "body_too_large",
                )
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location") or response.headers.get("location")
                if not location:
                    return FetchResult(
                        requested,
                        canonical,
                        response.status_code,
                        response.headers,
                        response.body,
                        False,
                        "redirect_without_location",
                    )
                if redirect_count >= self._max_redirects:
                    return FetchResult(
                        requested,
                        canonical,
                        response.status_code,
                        response.headers,
                        response.body,
                        False,
                        "redirect_limit",
                    )
                current = urljoin(canonical, location)
                # Validate before dispatching at next iteration; fragments are dropped.
                canonicalize_url(current)
                continue
            challenge = is_challenge_page(
                status_code=response.status_code,
                headers=response.headers,
                body=response.body[:100_000].decode("utf-8", errors="replace"),
            )
            accepted = 200 <= response.status_code < 300 and not challenge
            reason = (
                "accepted_candidate"
                if accepted
                else "restricted_or_challenge"
                if challenge
                else "http_error"
            )
            return FetchResult(
                requested,
                canonical,
                response.status_code,
                response.headers,
                response.body,
                accepted,
                reason,
            )
        raise AssertionError("unreachable")

    def _validate(self, url: str) -> tuple[str, str]:
        if self._resolver is None:
            return resolve_public_destination(url)
        return resolve_public_destination(url, resolver=self._resolver)

    @property
    def attempted_urls(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._attempted)

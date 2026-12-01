"""Canonical URL handling and conservative SSRF checks for source retrieval."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class UnsafeURLError(ValueError):
    pass


def canonicalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise UnsafeURLError("only absolute HTTPS URLs are accepted")
    if parts.username is not None or parts.password is not None:
        raise UnsafeURLError("URLs containing credentials are prohibited")
    hostname = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if not hostname or hostname == "localhost" or hostname.endswith(".localhost"):
        raise UnsafeURLError("local hostnames are prohibited")
    authority_host = hostname
    try:
        address = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        address = None
    else:
        if address.version == 6:
            authority_host = f"[{address.compressed}]"
    if address is not None and not address.is_global:
        raise UnsafeURLError("non-public IP destinations are prohibited")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError("invalid URL port") from exc
    if port not in (None, 443):
        raise UnsafeURLError("non-standard HTTPS ports are prohibited")
    query = urlencode(parse_qsl(parts.query, keep_blank_values=True), doseq=True)
    return urlunsplit(("https", authority_host, parts.path or "/", query, ""))


def validate_public_destination(
    url: str, *, resolver: Callable[..., list[tuple]] = socket.getaddrinfo
) -> str:
    """Resolve and reject destinations that are private or otherwise non-public.

    The resolver is injectable for deterministic tests. Call this again for every
    redirect target; callers must disable automatic redirects.
    """
    return resolve_public_destination(url, resolver=resolver)[0]


def resolve_public_destination(
    url: str, *, resolver: Callable[..., list[tuple]] = socket.getaddrinfo
) -> tuple[str, str]:
    """Return a URL and validated public IP address to pin at connect time."""
    canonical = canonicalize_url(url)
    hostname = urlsplit(canonical).hostname
    if hostname is None:
        raise UnsafeURLError("missing hostname")
    try:
        answers = resolver(hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeURLError("hostname could not be resolved safely") from exc
    addresses = {answer[4][0] for answer in answers}
    if not addresses:
        raise UnsafeURLError("hostname has no resolved addresses")
    public_addresses: list[str] = []
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as exc:
            raise UnsafeURLError("resolver returned an invalid IP address") from exc
        if not address.is_global:
            raise UnsafeURLError("destination resolves to a non-public address")
        public_addresses.append(address.compressed)
    return canonical, sorted(public_addresses)[0]

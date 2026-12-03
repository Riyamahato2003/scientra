"""Explicit provider ports, scoped web access, immutable source captures.

Hermes MIT-licensed provider implementation is reused at runtime (not copied).
No automatic failover on quota, access denials, or errors. Direct fetching uses
existing pinned-IP retrieval; provider text is discovery evidence, not an
authoritative direct copy of the original. No secret-bearing URLs or queries.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, urljoin, urlsplit

from app.cp5.evidence import Journal, key
from app.discovery.budget import BudgetExceeded, SharedCallBudget, SharedSearchBudget
from app.discovery.evidence import is_challenge_page
from app.discovery.fetch import DirectFetcher
from app.discovery.models import ProviderResponse
from app.discovery.urls import canonicalize_url, resolve_public_destination
from app.foundation_activation.documents import extract_document
from app.research_harness.hermes_worker import _safe_failure_class

HERMES_REV = "cb07391753b64cb7132396272cc7b3f255ee16cd"
SECRET = re.compile(
    r"(api[_ -]?key|access[_ -]?token|authorization|password|bearer|signature|credential|secret)",
    re.I,
)
LITERAL_URL = re.compile(r"https?://[^\s<>\"'`]+", re.I)
DOI_IN_PATH = re.compile(r"(?i)(10\.\d{4,9}/[^/?#]+(?:/[^?#]*)?)")

_NAVIGATION_CUES = (
    ("author_byline", re.compile(r"(?im)^\s*authors?\s*$")),
    ("affiliation", re.compile(r"(?im)^\s*affiliations?\s*$")),
    ("abstract", re.compile(r"(?im)^\s*(?:\[#artAbst\]|abstract|summary)\s*$")),
    (
        "method_section",
        re.compile(
            r"(?im)^\s*(?:\d+(?:\.\d+)*\.?\s*)?"
            r"(?:materials\s+and\s+methods|methods\s+and\s+materials|"
            r"experimental(?:\s+(?:methods?|procedure|procedures|details))?|"
            r"methodology|methods?)\s*[:.]?\s*$"
        ),
    ),
)
_ARTICLE_SECTION_LOCATION = re.compile(r"(?im)^\s*\[#([a-z0-9_-]+s\d+(?:-\d+)?)\]\s*$")
_PROCESS_TEXT_CUE = re.compile(
    r"\b(?:was|were|is|are)\s+"
    r"(?:deposited|prepared|fabricated|characterized|measured|synthesized|"
    r"grown|coated|used|utilized|employed|performed)\b",
    re.I,
)


def evidence_navigation_preview(text: str, max_chars: int = 3200) -> str:
    """Return bounded exact text windows around common scholarly section markers.

    Offsets are character offsets into the retained source text. The cue labels
    only identify a matching heading/marker; they make no assertion about the
    evidence in the quoted slice.
    """
    if max_chars < 1:
        return ""
    # Too little room for a useful offset header; preserve the hard output cap.
    if max_chars < 40:
        return text[:max_chars]
    candidates: list[tuple[int, int, str]] = []
    # Text extracted from PDFs can flatten the title, DOI, byline, affiliations,
    # and abstract into a single paragraph-like stream. Keep a bounded exact
    # opening window even when later process cues are available so provenance
    # and identity evidence is not displaced by method excerpts.
    if re.match(r"^\s*\[PDF page 1\]", text, re.I):
        candidates.append((0, min(len(text), 1400), "pdf_source_opening"))
    abstract_offset: int | None = None
    for cue, pattern in _NAVIGATION_CUES:
        match = pattern.search(text)
        if match is None:
            continue
        if cue == "abstract":
            abstract_offset = match.start()
        start = max(0, match.start() - 180)
        end = min(len(text), max(match.end() + 460, start + 220))
        candidates.append((start, end, cue))

    process_start = (abstract_offset + 500) if abstract_offset is not None else 0
    process_count = 0
    for match in _PROCESS_TEXT_CUE.finditer(text, process_start):
        start = max(0, match.start() - 220)
        end = min(len(text), match.end() + 480)
        candidates.append((start, end, "process_text_location"))
        process_count += 1
        if process_count == 2:
            break

    # IOP's retained HTML text uses stable article-section IDs rather than
    # always exposing a textual heading. Surface a couple of exact locations
    # after the abstract so planning can navigate body evidence without
    # labeling those sections as Methods or drawing a claim from their content.
    section_matches = []
    for match in _ARTICLE_SECTION_LOCATION.finditer(text):
        if abstract_offset is not None and match.start() <= abstract_offset:
            continue
        following = text[match.end() : match.end() + 1400]
        if len(following.strip()) < 100:
            continue
        score = sum(
            bool(re.search(term, following, re.I))
            for term in (
                r"method",
                r"experiment",
                r"deposi(?:t|tion)",
                r"sputter",
                r"fabricat",
                r"substrate",
                r"sample",
                r"characteri[sz]",
                r"measurement",
            )
        )
        start = max(0, match.start() - 40)
        end = min(len(text), match.end() + 900)
        section_matches.append((score, start, end))
    for _, start, end in sorted(section_matches, key=lambda item: (-item[0], item[1]))[:2]:
        candidates.append((start, end, "article_section_location"))

    if not candidates:
        end = min(len(text), max(0, max_chars - 40))
        label = f"[chars 0:{end}; cue=source_start]\n"
        end = min(len(text), max(0, max_chars - len(label)))
        return f"[chars 0:{end}; cue=source_start]\n{text[:end]}"

    # Merge overlapping windows so a byline and its affiliations are not
    # repeated as separate snippets.
    merged: list[tuple[int, int, list[str]]] = []
    for start, end, cue in sorted(candidates):
        if merged and start <= merged[-1][1]:
            old_start, old_end, cues = merged[-1]
            merged[-1] = (old_start, max(old_end, end), [*cues, cue])
        else:
            merged.append((start, end, [cue]))

    parts: list[str] = []
    used = 0
    for start, end, cues in merged:
        snippet_end = end
        label = f"[chars {start}:{snippet_end}; cues={','.join(cues)}]\n"
        available = max_chars - used - len(label)
        if available <= 0:
            break
        snippet_end = min(end, start + available)
        if snippet_end <= start:
            continue
        label = f"[chars {start}:{snippet_end}; cues={','.join(cues)}]\n"
        part = label + text[start:snippet_end]
        parts.append(part)
        used += len(part) + 1
    return "\n".join(parts)


def public_url(url: str) -> str:
    canonical = canonicalize_url(url)
    if any(SECRET.search(k) for k, _ in parse_qsl(urlsplit(canonical).query)):
        raise ValueError("secret-bearing URL")
    return canonical


def load_historical_availability_manifest(path: Path | None, journal: Journal) -> dict[tuple[str, str], dict[str, Any]]:
    """Load reviewer-verified primary-source availability proofs, keyed to captured content hashes.

    The manifest is an explicit evaluator/owner input. Research agents cannot grant
    historical availability to their own captures. Each entry binds the exact
    captured bytes or retained text to an independently cited, quote-checked record.
    """
    if path is None or not path.exists():
        return {}
    try:
        raw_bytes = path.read_bytes()
        payload = json.loads(raw_bytes)
    except (OSError, json.JSONDecodeError):
        journal.event("historical_availability_manifest_rejected", {"reason": "unreadable_or_invalid_json"})
        return {}
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        journal.event("historical_availability_manifest_rejected", {"reason": "unsupported_version"})
        return {}
    if not isinstance(entries, list) or len(entries) > 2000:
        journal.event("historical_availability_manifest_rejected", {"reason": "invalid_entry_list"})
        return {}

    accepted: dict[tuple[str, str], dict[str, Any]] = {}
    rejected = 0
    seen_urls: set[str] = set()
    for item in entries:
        try:
            source_url = public_url(str(item["source_url"]))
            source_hash_kind = str(item["source_hash_kind"])
            source_hash = str(item["source_sha256"]).lower()
            availability_date = str(item["public_availability_date"])
            date.fromisoformat(availability_date)
            proof_url = public_url(str(item["proof_url"]))
            proof_type = str(item["proof_type"])
            proof_text = str(item["proof_text"])
            proof_sha256 = str(item["proof_sha256"]).lower()
            proof_quote = str(item["proof_quote"])
            verified_by = str(item["verified_by"]).strip()
            verified_at = str(item["verified_at"])
            verification_time = datetime.fromisoformat(verified_at.replace("Z", "+00:00"))
            if (
                source_hash_kind not in {"original_bytes", "retained_text"}
                or not re.fullmatch(r"[a-f0-9]{64}", source_hash)
                or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", availability_date)
                or proof_type != "independent_public_availability_record"
                or proof_url == source_url
                or len(proof_text) > 30_000
                or not re.fullmatch(r"[a-f0-9]{64}", proof_sha256)
                or hashlib.sha256(proof_text.encode()).hexdigest() != proof_sha256
                or not proof_quote
                or proof_quote not in proof_text
                or not verified_by
                or verification_time.utcoffset() is None
                or item.get("review_status") != "verified"
                or source_url in seen_urls
            ):
                raise ValueError("manifest_entry_failed_validation")
        except (KeyError, TypeError, ValueError):
            rejected += 1
            continue
        seen_urls.add(source_url)
        accepted[(source_url, source_hash)] = {
            "proof_type": proof_type,
            "proof_url": proof_url,
            "proof_text": proof_text,
            "proof_sha256": proof_sha256,
            "proof_quote": proof_quote,
            "verified_by": verified_by,
            "verified_at": verified_at,
            "public_availability_date": availability_date,
            "manifest_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }
    journal.event(
        "historical_availability_manifest_loaded",
        {"entries_accepted": len(accepted), "entries_rejected": rejected, "manifest_sha256": hashlib.sha256(raw_bytes).hexdigest()},
    )
    return accepted


def _doi_work_key(url: str) -> str | None:
    """Return a DOI key when a public locator embeds one in its path.

    Publishers expose the same paper through endpoints such as ``/doi/pdf/<doi>``
    and ``/content/pdf/<doi>.pdf`` as well as ``doi.org/<doi>``. Treat those as
    one work for direct-fetch accounting so a denied or already captured paper
    cannot consume the run's source budget again through an equivalent URL.
    """
    path = urlsplit(url).path
    match = DOI_IN_PATH.search(path)
    if match is None:
        return None
    doi = match.group(1).rstrip(".,;:!?)]}")
    doi = re.sub(r"\.(?:pdf|html?)$", "", doi, flags=re.I)
    return f"doi:{doi.casefold()}"


def source_links(raw: bytes, base: str) -> list[str]:
    """Expose bounded literal links in retrieved HTML, without fetching them."""
    external_links: list[str] = []
    internal_links: list[str] = []
    base_host = (urlsplit(base).hostname or "").casefold()

    class Collector(HTMLParser):
        hidden_depth = 0

        def add(self, value: str) -> None:
            try:
                target = public_url(urljoin(base, value))
            except (ValueError, TypeError):
                return
            target_host = (urlsplit(target).hostname or "").casefold()
            bucket = internal_links if target_host == base_host else external_links
            if target != base and target not in external_links and target not in internal_links:
                if len(bucket) < 40:
                    bucket.append(target)

        def handle_starttag(self, tag, attrs):
            if tag in {"script", "style", "noscript"}:
                self.hidden_depth += 1
            if tag == "a":
                href = dict(attrs).get("href")
                if href and not href.startswith("#"):
                    self.add(href)

        def handle_endtag(self, tag):
            if tag in {"script", "style", "noscript"} and self.hidden_depth:
                self.hidden_depth -= 1

        def handle_data(self, data):
            if self.hidden_depth or len(external_links) >= 40 and len(internal_links) >= 40:
                return
            for candidate in LITERAL_URL.findall(data):
                candidate = candidate.rstrip(".,;:!?)]}")
                if candidate:
                    self.add(candidate)

    Collector().feed(raw.decode("utf-8", errors="replace"))
    return (external_links + internal_links)[:40]


class WebPort(Protocol):
    name: str
    mode: str

    def search(self, query: str, limit: int) -> dict: ...
    def extract(self, url: str) -> list[dict]: ...


class HermesProviderError(RuntimeError):
    """Provider failure with a safe, response-text-free diagnostic category."""

    def __init__(self, failure_class: str, *, retry_after_seconds: float | None = None):
        self.failure_class = failure_class if failure_class in {
            "rate_limited", "http_client_error", "http_server_error", "http_error",
            "payment_required", "authentication_error", "configuration_error", "invalid_request",
            "response_too_large", "transport_error", "protocol_error", "provider_runtime_error",
        } or re.fullmatch(r"http_[1-5]\d{2}", failure_class) else "provider_runtime_error"
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"Hermes provider operation failed ({self.failure_class})")


class HermesProvider:
    """One isolated worker, pinned installed Hermes version, explicit free route."""

    mode = "authorized_keyless_experiment"

    def __init__(self, root: Path, provider: str, *, authorized: bool):
        if not authorized:
            raise ValueError("explicit provider permission is required")
        if provider not in {"exa", "parallel"}:
            raise ValueError("select exa or parallel")
        self.name = provider
        self.root = root.resolve()
        rev = subprocess.check_output(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True
        ).strip()
        if rev != HERMES_REV:
            raise ValueError("Hermes revision changed; review the provider contract before use")
        dirty = subprocess.check_output(
            [
                "git",
                "-C",
                str(self.root),
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                "plugins/web",
                "agent/web_search_provider.py",
                "agent/__init__.py",
                "plugins/__init__.py",
            ],
            text=True,
        )
        if dirty.strip():
            raise ValueError("Hermes provider source is modified")
        interpreter = self.root / "venv/bin/python"
        if not interpreter.is_file():
            raise ValueError("Hermes venv is missing")
        self._home = tempfile.TemporaryDirectory(prefix="scientra-hermes-web-")
        home = self._home.name
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR"}
        }
        env.update(HOME=home, HERMES_HOME=home, XDG_CONFIG_HOME=home, XDG_CACHE_HOME=home)
        self._events: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._process = subprocess.Popen(
            [
                str(interpreter),
                "-I",
                str(Path(__file__).with_name("hermes_worker.py")),
                str(self.root),
                provider,
            ],
            cwd=home,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

        def read() -> None:
            try:
                for line in self._process.stdout:
                    self._events.put(line)
            finally:
                self._events.put(None)

        threading.Thread(target=read, daemon=True).start()
        try:
            if self._receive(20) != {"ready": True, "provider": provider}:
                raise RuntimeError("Hermes worker handshake failed")
        except BaseException:
            self.close()
            raise

    def _receive(self, seconds: float) -> dict:
        try:
            line = self._events.get(timeout=seconds)
        except queue.Empty:
            self._process.kill()
            raise TimeoutError("Hermes worker deadline") from None
        if not line or len(line.encode()) > 3_100_000:
            raise RuntimeError("Hermes worker invalid response")
        return json.loads(line)

    def _call(self, request: dict) -> Any:
        with self._lock:
            if self._process.poll() is not None:
                raise RuntimeError("provider worker stopped; no automatic restart")
            self._process.stdin.write(json.dumps(request) + "\n")
            self._process.stdin.flush()
            response = self._receive(45)
            if not response.get("ok"):
                raise HermesProviderError(str(response.get("failure_class") or "provider_runtime_error"))
            return response["data"]

    def search(self, query: str, limit: int) -> dict:
        return self._call({"operation": "search", "query": query, "limit": limit})

    def extract(self, url: str) -> list[dict]:
        # Provider-side DNS/redirect handling is outside our control; do not send
        # local targets, private documents or previously restricted sources.
        resolve_public_destination(public_url(url))
        return self._call({"operation": "extract", "url": url})

    def close(self) -> None:
        p = self._process
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
        self._home.cleanup()


class KeenableTinyFishProvider:
    """REST search and source extraction with Keenable primary and TinyFish fallback."""

    mode = "authenticated_rest"
    PERMANENT_FAILURES = {
        "authentication_error", "payment_required", "configuration_error", "invalid_request"
    }

    def __init__(
        self, keenable_key: str, tinyfish_key: str, *, timeout: float = 30,
        journal: Any = None, search_budget: SharedSearchBudget | None = None,
        tinyfish_search_budget: SharedCallBudget | None = None,
        fetch_budget: SharedCallBudget | None = None,
    ):
        if not keenable_key.strip():
            raise ValueError("Keenable API key is required")
        self.name = "keenable_tinyfish"
        self._keys = {"keenable": keenable_key, "tinyfish": tinyfish_key}
        self._timeout = timeout
        self._journal = journal
        self._search_budget = search_budget
        self._tinyfish_search_budget = tinyfish_search_budget
        self._fetch_budget = fetch_budget
        self._stopped: dict[tuple[str, str], dict[str, Any]] = {}
        self.stats: dict[str, dict[str, int]] = {
            f"{provider}_{operation}": {
                "calls": 0, "successes": 0, "failures": 0,
                "fallback_requests": 0, "cached_results": 0,
                "credits": 0, "charge_usd_micros": 0, "free_requests": 0, "paid_requests": 0,
            }
            for provider in ("keenable", "tinyfish")
            for operation in ("search", "fetch")
        }

    def _circuit_open(self, operation: str, provider: str) -> bool:
        state = self._stopped.get((operation, provider))
        return bool(state and (state["retry_at"] is None or time.monotonic() < state["retry_at"]))

    def _record_failure(self, operation: str, provider: str, error: HermesProviderError) -> None:
        category = error.failure_class
        delay = error.retry_after_seconds
        if delay is None:
            delay = 60.0 if category == "rate_limited" else 5.0
        self._stopped[(operation, provider)] = {
            "failure_class": category,
            "retry_at": (
                None
                if category in self.PERMANENT_FAILURES
                else time.monotonic() + max(0.1, delay)
            ),
        }

    def _record_usage(self, provider: str, operation: str, payload: dict) -> None:
        rows = payload.get("results", []) if operation == "fetch" else [payload]
        if not isinstance(rows, list):
            rows = [payload]
        stat = self.stats[f"{provider}_{operation}"]
        for row in rows:
            usage = row.get("usage") if isinstance(row, dict) else None
            if not isinstance(usage, dict):
                continue
            try:
                stat["credits"] += int(usage.get("credits") or 0)
            except (TypeError, ValueError):
                pass
            if usage.get("paid") is True:
                stat["paid_requests"] += 1
            elif usage.get("paid") is False:
                stat["free_requests"] += 1
            cost = usage.get("cost")
            amount = cost.get("amount_decimal") if isinstance(cost, dict) else None
            try:
                stat["charge_usd_micros"] += round(float(amount) * 1_000_000)
            except (TypeError, ValueError):
                pass

    def _request(
        self, provider: str, operation: str, url: str, method: str, body: dict | None = None
    ) -> dict:
        if operation == "search" and provider == "tinyfish":
            if self._search_budget is not None:
                self._search_budget.reserve_provider()
            if self._tinyfish_search_budget is not None:
                self._tinyfish_search_budget.reserve()
        if operation == "fetch" and self._fetch_budget is not None:
            self._fetch_budget.reserve()
        stat = self.stats[f"{provider}_{operation}"]
        stat["calls"] += 1
        if provider == "tinyfish":
            stat["fallback_requests"] += 1
        req = urllib.request.Request(
            url,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"X-API-Key": self._keys[provider], "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000:
                    raise HermesProviderError("response_too_large")
                try:
                    payload = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise HermesProviderError("protocol_error") from exc
        except urllib.error.HTTPError as exc:
            retry = exc.headers.get("Retry-After") if exc.headers else None
            try:
                retry_after = float(retry) if retry is not None else None
            except (TypeError, ValueError):
                try:
                    retry_after = (
                        max(
                            0.0,
                            (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds(),
                        )
                        if retry
                        else None
                    )
                except (TypeError, ValueError, OverflowError):
                    retry_after = None
            category = {
                400: "invalid_request", 401: "authentication_error", 402: "payment_required",
                403: "authentication_error", 422: "configuration_error", 429: "rate_limited",
            }.get(exc.code, "http_server_error" if exc.code >= 500 else "http_client_error")
            error = HermesProviderError(category, retry_after_seconds=retry_after)
            stat["failures"] += 1
            self._record_failure(operation, provider, error)
            self._journal_request(provider, operation, "failed", category)
            raise error from None
        except urllib.error.URLError as exc:
            error = HermesProviderError("transport_error")
            stat["failures"] += 1
            self._record_failure(operation, provider, error)
            self._journal_request(provider, operation, "failed", error.failure_class)
            raise error from exc
        except TimeoutError as exc:
            error = HermesProviderError("transport_error")
            stat["failures"] += 1
            self._record_failure(operation, provider, error)
            self._journal_request(provider, operation, "failed", error.failure_class)
            raise error from exc
        except HermesProviderError as error:
            stat["failures"] += 1
            self._record_failure(operation, provider, error)
            self._journal_request(provider, operation, "failed", error.failure_class)
            raise
        if not isinstance(payload, dict):
            error = HermesProviderError("protocol_error")
            stat["failures"] += 1
            self._record_failure(operation, provider, error)
            self._journal_request(provider, operation, "failed", error.failure_class)
            raise error
        stat["successes"] += 1
        self._stopped.pop((operation, provider), None)
        self._record_usage(provider, operation, payload)
        self._journal_request(provider, operation, "success", usage=payload.get("usage"))
        return payload

    def record_cached(self, operation: str, provider: str | None = None) -> None:
        source = provider if provider in {"keenable", "tinyfish"} else "keenable"
        self.stats[f"{source}_{operation}"]["cached_results"] += 1

    def _journal_request(
        self,
        provider: str,
        operation: str,
        status: str,
        failure_class: str | None = None,
        usage: Any = None,
    ) -> None:
        if self._journal is None:
            return
        data = {"provider": provider, "operation": operation, "status": status}
        if failure_class:
            data["failure_class"] = failure_class
        if usage is not None:
            data["usage"] = usage
        self._journal.event("retrieval_provider_request", data)

    def _mark_content_failure(self, provider: str, operation: str, reason: str) -> None:
        self.stats[f"{provider}_{operation}"]["failures"] += 1
        self._journal_request(provider, operation, "failed", reason)

    def search(self, query: str, limit: int) -> dict:
        last_error: HermesProviderError | None = None
        for provider in ("keenable", "tinyfish"):
            if not self._keys.get(provider, "").strip():
                continue
            if self._circuit_open("search", provider):
                last_error = HermesProviderError(
                    self._stopped[("search", provider)]["failure_class"]
                )
                continue
            try:
                if provider == "keenable":
                    payload = self._request(
                        provider,
                        "search",
                        "https://api.keenable.ai/v1/search",
                        "POST",
                        {
                            "query": query,
                            "max_results": min(max(limit, 1), 10),
                            "mode": "pro",
                            "disable_cards": True,
                        },
                    )
                    rows = payload.get("results", [])
                    hits = [
                        {"url": x.get("url"), "title": x.get("title"),
                         "description": x.get("snippet") or x.get("description"),
                         "published_at": x.get("published_at"), "acquired_at": x.get("acquired_at"),
                         "provider": provider}
                        for position, x in enumerate(rows, start=1)
                        if isinstance(x, dict) and x.get("url")
                    ] if isinstance(rows, list) else None
                    if hits is not None:
                        for position, hit in enumerate(hits, start=1):
                            hit["position"] = position
                else:
                    url = "https://api.search.tinyfish.ai?" + urllib.parse.urlencode({
                        "query": query, "country": "IN", "language": "en"
                    })
                    payload = self._request(provider, "search", url, "GET")
                    rows = payload.get("results", [])
                    hits = [
                        {"url": x.get("url"), "title": x.get("title"),
                         "description": x.get("snippet"), "position": x.get("position"),
                         "site_name": x.get("site_name"), "provider": provider}
                        for x in rows if isinstance(x, dict) and x.get("url")
                    ] if isinstance(rows, list) else None
                if hits is None:
                    raise HermesProviderError("protocol_error")
                if hits:
                    return {
                        "success": True,
                        "data": {"web": hits},
                        "usage": payload.get("usage"),
                        "provider": provider,
                    }
                last_error = HermesProviderError("empty_results")
            except HermesProviderError as exc:
                last_error = exc
        if last_error and last_error.failure_class != "empty_results":
            raise last_error
        return {"success": True, "data": {"web": []}}

    def extract(self, url: str) -> list[dict]:
        original = public_url(url)
        resolve_public_destination(original)
        last_error: HermesProviderError | None = None
        provider_error: str | None = None
        for provider in ("keenable", "tinyfish"):
            if not self._keys.get(provider, "").strip():
                continue
            if self._circuit_open("fetch", provider):
                last_error = HermesProviderError(
                    self._stopped[("fetch", provider)]["failure_class"]
                )
                continue
            try:
                if provider == "keenable":
                    payload = self._request(
                        provider,
                        "fetch",
                        "https://api.keenable.ai/v1/fetch",
                        "POST",
                        {
                            "urls": [original],
                            "content": {"max_chars": 50000},
                            "retrieval": {"max_age_hours": 0},
                        },
                    )
                    rows = payload.get("results", [])
                    row = rows[0] if isinstance(rows, list) and rows else {}
                    content = row.get("content") if isinstance(row, dict) else None
                    raw_error = row.get("error") if isinstance(row, dict) else "invalid_response"
                    error = bool(raw_error)
                    provider_error = (
                        str(raw_error.get("code") or "extraction_failed")
                        if isinstance(raw_error, dict) else str(raw_error or "") or None
                    )
                    final_url = row.get("url") or original if isinstance(row, dict) else original
                else:
                    payload = self._request(
                        provider,
                        "fetch",
                        "https://api.fetch.tinyfish.ai",
                        "POST",
                        {"urls": [original], "format": "markdown", "ttl": 0},
                    )
                    rows = payload.get("results", [])
                    row = rows[0] if isinstance(rows, list) and rows else {}
                    content = row.get("text") if isinstance(row, dict) else None
                    errors = payload.get("errors")
                    error = bool(errors) or not isinstance(row, dict)
                    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                        provider_error = str(errors[0].get("error") or "extraction_failed")
                    final_url = row.get("final_url") or original if isinstance(row, dict) else original
                if isinstance(content, str) and content.strip() and not error:
                    safe_final = public_url(str(final_url))
                    resolve_public_destination(safe_final)
                    return [{"url": original, "final_url": safe_final,
                             "title": row.get("title"), "content": content, "provider": provider}]
                self._mark_content_failure(
                    provider, "fetch", provider_error or "partial_or_empty_result"
                )
                last_error = HermesProviderError("partial_result")
            except HermesProviderError as exc:
                last_error = exc
            except ValueError:
                self._mark_content_failure(provider, "fetch", "unsafe_final_url")
                last_error = HermesProviderError("protocol_error")
        return [
            {
                "url": original,
                "error": last_error.failure_class if last_error else "extraction_failed",
                "provider_error": provider_error,
            }
        ]

    def close(self) -> None:
        """Match the existing runner provider lifecycle; REST requests are stateless."""


@dataclass(frozen=True)
class Limits:
    search: int = 8
    extract: int = 6
    direct: int = 8
    preview_chars: int = 3200
    max_source_chars: int = 250_000


class WebResearch:
    """Host-owned dedup, per-run quotas, immutable capture and compact receipts.

    Provider calls are counted before dispatch; OpenAlex HTTP retries reserve
    individually in the shared search budget. Failed attempts remain charged.
    A provider error stops further use of that provider for the run. Direct
    access is not a fallback to evade provider/source restrictions.
    """

    def __init__(
        self,
        provider: WebPort,
        journal: Journal,
        limits: Limits,
        *,
        direct: DirectFetcher | None = None,
        direct_attempts: Callable[[], int] | None = None,
        openalex_search: Callable[[dict], ProviderResponse] | None = None,
        openalex_limit: int = 0,
        search_attempt_budget: SharedSearchBudget | None = None,
        openalex_institution_country_code: str | None = None,
        provider_search_limit: int | None = None,
        historical_availability_manifest_path: Path | None = None,
    ):
        self.provider, self.journal, self.limits = provider, journal, limits
        self.direct = direct
        self._direct_attempts = direct_attempts
        self.openalex_search = openalex_search
        self.openalex_limit = openalex_limit
        self.search_attempt_budget = search_attempt_budget
        if openalex_institution_country_code is not None and not re.fullmatch(
            r"[A-Z]{2}", openalex_institution_country_code
        ):
            raise ValueError("OpenAlex institution country code must be uppercase ISO alpha-2")
        self.openalex_institution_country_code = openalex_institution_country_code
        self.provider_search_limit = provider_search_limit
        if provider_search_limit is not None and not 0 <= provider_search_limit <= limits.search:
            raise ValueError("provider search limit must fit the shared search ceiling")
        self.openalex_count = 0
        self.openalex_stopped = False
        self.search_count = self.extract_count = self.direct_count = 0
        self.provider_stopped = False
        self._provider_failures = 0
        self.search_cache: dict[str, dict] = {}
        self.sources: dict[str, dict] = {}
        self.historical_availability_manifest = load_historical_availability_manifest(
            historical_availability_manifest_path, journal
        )
        self.seen_urls: dict[tuple[str, str], dict] = {}
        self.direct_work_receipts: dict[str, dict] = {}
        self.discovered: set[str] = set()
        self.denied: set[str] = set()
        self._lock = threading.RLock()

    def search(self, query: str) -> dict:
        query = " ".join(query.split())
        if not 3 <= len(query.split()) <= 30 or len(query) > 250 or SECRET.search(query):
            return {"status": "invalid_query"}
        normalized = query.casefold()
        # Serializes provider use and single-flights duplicate queries. Direct
        # fetch can be parallelized separately without sharing provider session.
        with self._lock:
            if normalized in self.search_cache:
                if hasattr(self.provider, "record_cached"):
                    self.provider.record_cached(
                        "search", self.search_cache[normalized].get("provider")
                    )
                return {**self.search_cache[normalized], "cached": True}
            if (
                self.provider_stopped
                or self.search_count >= self._provider_search_ceiling()
                or self._search_attempt_count() >= self.limits.search
            ):
                return {"status": "search_budget_or_provider_stopped"}
            if self.search_attempt_budget is not None:
                try:
                    self.search_attempt_budget.reserve_provider()
                except BudgetExceeded:
                    return {"status": "search_budget_or_provider_stopped"}
            self.search_count += 1
            self.journal.event(
                "web_search_attempt", {"query": query, "provider": self.provider.name}
            )
            try:
                raw = self.provider.search(query, 10)
                if not raw.get("success"):
                    error_message = str(raw.get("error") or raw.get("message") or "")
                    raise HermesProviderError(_safe_failure_class(RuntimeError(error_message)))
                hits = []
                for row in raw.get("data", {}).get("web", [])[:10]:
                    try:
                        url = public_url(row["url"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    self.discovered.add(url)
                    hits.append(
                        {
                            "url": url,
                            "title": str(row.get("title") or "")[:250],
                            "snippet": str(row.get("description") or "")[:500],
                            "position": row.get("position"),
                            "published_at": row.get("published_at"),
                            "acquired_at": row.get("acquired_at"),
                            "site_name": row.get("site_name"),
                            "provider": row.get("provider"),
                        }
                    )
                result = {"status": "ok", "query": query, "hits": hits,
                          "usage": raw.get("usage"), "provider": raw.get("provider")}
                self._provider_failures = 0
                self.search_cache[normalized] = result
            except Exception as exc:
                self._provider_failures += 1
                if self._provider_failures >= 3 or "worker stopped" in str(exc):
                    self.provider_stopped = True
                result = {
                    "status": "provider_stopped" if self.provider_stopped else "provider_transient_error",
                    "error_type": type(exc).__name__,
                    "error_class": getattr(exc, "failure_class", "unclassified_provider_error"),
                }
            self.journal.event("web_search_result", result)
            return result

    def search_openalex(self, query: str) -> dict:
        query = " ".join(query.split())
        if not 3 <= len(query.split()) <= 30 or len(query) > 250 or SECRET.search(query):
            return {"status": "invalid_query"}
        cache_key = "openalex:" + query.casefold()
        with self._lock:
            if cache_key in self.search_cache:
                return {**self.search_cache[cache_key], "cached": True}
            if (
                self.openalex_search is None
                or self.openalex_stopped
                or self._openalex_attempt_count() >= self.openalex_limit
                or self._search_attempt_count() >= self.limits.search
            ):
                return {"status": "openalex_budget_or_provider_stopped"}
            self.openalex_count += 1
            request = {"search": query, "per_page": 5}
            if self.openalex_institution_country_code:
                request["institution_country_code"] = self.openalex_institution_country_code
            self.journal.event(
                "web_search_attempt",
                {
                    "query": query,
                    "provider": "openalex",
                    "institution_country_code": self.openalex_institution_country_code,
                },
            )
            try:
                response = self.openalex_search(request)
                hits = []
                for hit in response.hits[:5]:
                    try:
                        work_url = public_url(hit.url)
                    except (ValueError, TypeError):
                        continue
                    self.discovered.add(work_url)
                    metadata = hit.provider_metadata
                    discovery_context = None
                    fetch_url = work_url
                    if metadata:
                        authors = []
                        raw_authorships = metadata.get("authorships")
                        if isinstance(raw_authorships, list):
                            for authorship in raw_authorships[:3]:
                                if not isinstance(authorship, dict):
                                    continue
                                institutions = authorship.get("institutions")
                                if not isinstance(institutions, list):
                                    institutions = []
                                authors.append(
                                    {
                                        "author_name": str(authorship.get("author_name") or "")[
                                            :160
                                        ],
                                        "author_id": str(authorship.get("author_id") or "")[:200],
                                        "institutions": [
                                            {
                                                "display_name": str(item.get("display_name") or "")[
                                                    :160
                                                ],
                                                "id": str(item.get("id") or "")[:200],
                                                "country_code": str(item.get("country_code") or "")[
                                                    :8
                                                ],
                                            }
                                            for item in institutions[:1]
                                            if isinstance(item, dict)
                                        ],
                                    }
                                )
                        best_oa = metadata.get("best_oa_location")
                        public_locations = []
                        location_is_oa = isinstance(best_oa, dict) and best_oa.get("is_oa") is True
                        if location_is_oa:
                            for location_key in ("landing_page_url", "pdf_url"):
                                candidate_url = best_oa.get(location_key)
                                if not isinstance(candidate_url, str) or not candidate_url:
                                    continue
                                try:
                                    canonical = public_url(candidate_url)
                                except (ValueError, TypeError):
                                    continue
                                self.discovered.add(canonical)
                                public_locations.append({"kind": location_key, "url": canonical})
                        if location_is_oa:
                            # Prefer a direct, explicitly open-access location for inspection.
                            # The DOI/Work URL remains separately available as a bibliographic
                            # locator; neither OpenAlex metadata nor this URL selection is
                            # claim evidence or a promise that the source is accessible. A
                            # work-level OA flag cannot override a closed/unknown location flag.
                            for location_key in ("pdf_url", "landing_page_url"):
                                candidate_url = (
                                    best_oa.get(location_key) if isinstance(best_oa, dict) else None
                                )
                                if not isinstance(candidate_url, str) or not candidate_url:
                                    continue
                                try:
                                    fetch_url = public_url(candidate_url)
                                except (ValueError, TypeError):
                                    continue
                                break
                        excerpts = [
                            str(value)[:400]
                            for value in hit.excerpts[:1]
                            if isinstance(value, str) and value
                        ]
                        discovery_context = {
                            "source": "OpenAlex metadata; discovery only, not claim evidence",
                            "work_id": str(metadata.get("work_id") or "")[:200],
                            "doi": str(metadata.get("doi") or "")[:300],
                            "publication_year": metadata.get("publication_year")
                            if type(metadata.get("publication_year")) is int
                            else None,
                            "open_access": metadata.get("open_access")
                            if isinstance(metadata.get("open_access"), dict)
                            else {},
                            "best_oa_location": {
                                key: best_oa.get(key)
                                for key in ("license", "is_oa", "version")
                                if isinstance(best_oa, dict) and key in best_oa
                            },
                            "public_locations": public_locations[:2],
                            "authors_and_publication_affiliations": authors,
                            "abstract_discovery_excerpt": excerpts[0] if excerpts else "",
                        }
                    if fetch_url != work_url:
                        self.discovered.add(fetch_url)
                    hits.append(
                        {
                            "url": fetch_url,
                            "work_url": work_url,
                            "title": (hit.title or "")[:250],
                            "published_at": hit.published_at.isoformat()
                            if hit.published_at
                            else None,
                            "openalex_metadata_discovery_only": discovery_context,
                        }
                    )
                receipt = {"status": "ok", "query": query, "provider": "openalex", "hits": hits}
                self.search_cache[cache_key] = receipt
            except Exception as exc:
                self.openalex_stopped = True
                receipt = {"status": "openalex_stopped", "error_type": type(exc).__name__}
                error_code = getattr(exc, "code", None)
                if isinstance(error_code, str) and re.fullmatch(r"[a-z_]{1,40}", error_code):
                    receipt["error_code"] = error_code
                error_reason = getattr(exc, "reason", None)
                allowed_reasons = {
                    "requests_per_second",
                    "broad_boolean_query",
                    "wide_or_filter",
                    "semantic_search",
                    "first_dollar",
                    "daily_budget",
                    "not_enough_credits",
                }
                if error_reason in allowed_reasons:
                    receipt["error_reason"] = error_reason
            self.journal.event("web_search_result", receipt)
            return receipt

    def _used_direct_attempts(self) -> int:
        return self._direct_attempts() if self._direct_attempts else self.direct_count

    def _provider_search_ceiling(self) -> int:
        return (
            self.limits.search if self.provider_search_limit is None else self.provider_search_limit
        )

    def _openalex_attempt_count(self) -> int:
        if self.search_attempt_budget is not None:
            return self.search_attempt_budget.openalex_attempts()
        return self.openalex_count

    def _search_attempt_count(self) -> int:
        if self.search_attempt_budget is not None:
            return self.search_attempt_budget.snapshot().reserved
        return self.search_count + self.openalex_count

    def _capture(
        self, url: str, text: str, route: str, *, locator: str, original_sha256: str | None = None
    ) -> dict:
        # Store exact retained text; preserve explicit truncation rather than
        # presenting a prefix as complete original source.
        original_length = len(text)
        retained = text[: self.limits.max_source_chars]
        if not retained.strip():
            return {"status": "empty_source", "url": url}
        archive_match = re.search(
            r"(?:^|//)web\.archive\.org/web/(\d{4})(\d{2})(\d{2})(?:\d{6})?(?:[a-z_]*?/)",
            url,
            flags=re.IGNORECASE,
        )
        archive_date = (
            f"{archive_match.group(1)}-{archive_match.group(2)}-{archive_match.group(3)}"
            if archive_match
            else None
        )
        retained_hash = hashlib.sha256(retained.encode()).hexdigest()
        source_hash_kind = "original_bytes" if original_sha256 else "retained_text"
        captured_hash = original_sha256 or retained_hash
        proof = self.historical_availability_manifest.get((public_url(url), captured_hash))
        entry = {
            "url": url,
            "route": route,
            "locator": locator,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "text": retained,
            "retained_sha256": retained_hash,
            "original_sha256": original_sha256,
            "source_hash_kind": source_hash_kind,
            "truncated": len(retained) < original_length,
            "original_length": original_length,
            "historical_snapshot_date": archive_date,
            "historical_snapshot_verified": archive_date is not None,
            "public_availability_date": archive_date,
            "public_availability_verified": archive_date is not None,
            "availability_proof": None,
        }
        if proof:
            entry["public_availability_date"] = proof["public_availability_date"]
            entry["public_availability_verified"] = True
            entry["availability_proof"] = proof
        elif public_url(url) in {manifest_url for manifest_url, _ in self.historical_availability_manifest}:
            self.journal.event(
                "historical_availability_manifest_content_mismatch",
                {"source_url": public_url(url), "captured_sha256": captured_hash, "source_hash_kind": source_hash_kind},
            )
        sid = key("source", entry)
        self.sources[sid] = entry
        self.journal.event("web_source", {"source_id": sid, **entry})
        return {
            "status": "ok",
            "source_id": sid,
            "url": url,
            "route": route,
            "length": len(retained),
            "truncated": entry["truncated"],
            "preview": evidence_navigation_preview(retained, self.limits.preview_chars),
        }

    def verified_historical_url(self, url: str, cutoff: str) -> bool:
        """Whether a URL has reviewer-verified primary-source availability by cutoff."""
        try:
            normalized = public_url(url)
            cutoff_date = date.fromisoformat(cutoff)
        except (TypeError, ValueError):
            return False
        for (source_url, _), proof in self.historical_availability_manifest.items():
            if source_url == normalized:
                try:
                    return date.fromisoformat(proof["public_availability_date"]) <= cutoff_date
                except (TypeError, ValueError):
                    return False
        return False

    def fetch(self, url: str, route: str = "direct") -> dict:
        try:
            url = public_url(url)
        except (ValueError, TypeError):
            return {"status": "unsafe_url"}
        with self._lock:
            if url not in self.discovered:
                return {"status": "url_not_discovered"}
            work_key = _doi_work_key(url)
            if route == "direct" and work_key in self.direct_work_receipts:
                return {**self.direct_work_receipts[work_key], "cached": True}
            if route == "provider" and work_key in self.direct_work_receipts:
                return {**self.direct_work_receipts[work_key], "cached": True}
            if url in self.denied:
                return {"status": "source_restricted"}
            cache_key = (url, route)
            if cache_key in self.seen_urls:
                if hasattr(self.provider, "record_cached"):
                    self.provider.record_cached("fetch", self.seen_urls[cache_key].get("provider"))
                return {**self.seen_urls[cache_key], "cached": True}
            # A successful provider preview may be upgraded to the direct
            # original. Never use a new route to rescue a denied source.
            if route == "provider" and (url, "direct") in self.seen_urls:
                return {**self.seen_urls[(url, "direct")], "cached": True}
            if route == "direct":
                if self.direct is None:
                    return {"status": "direct_disabled"}
                if self._used_direct_attempts() >= self.limits.direct:
                    return {"status": "direct_budget_exhausted"}
                self.direct_count += 1
                self.journal.event("direct_fetch_attempt", {"url": url})
                try:
                    result = self.direct.fetch(url)
                    if not result.accepted_as_evidence:
                        self.denied.add(url)
                        receipt = {"status": result.reason, "url": url}
                        try:
                            final_url = public_url(result.final_url)
                            self.denied.add(final_url)
                            receipt["final_url"] = final_url
                        except (ValueError, TypeError):
                            pass
                    else:
                        # Never execute HTML or scripts. Keep raw bytes with
                        # content digest and derived page-aware text separately.
                        final_url = public_url(result.final_url)
                        ctype = next(
                            (
                                v.lower()
                                for k, v in result.headers.items()
                                if k.lower() == "content-type"
                            ),
                            "",
                        )
                        is_pdf = result.body.startswith(b"%PDF-")
                        if not is_pdf and not (
                            "html" in ctype or b"<html" in result.body[:2048].lower()
                        ):
                            raise ValueError("unsupported source media type")
                        digest = hashlib.sha256(result.body).hexdigest()
                        path = self.journal.path / "sources" / digest
                        path.parent.mkdir(exist_ok=True)
                        suffix = ".pdf" if result.body.startswith(b"%PDF-") else ".html"
                        path = path.with_suffix(suffix)
                        if not path.exists():
                            path.write_bytes(result.body)
                            path.chmod(0o600)
                        doc = extract_document(path, source_url=final_url)
                        text = "\n\n".join(f"[{p.locator}]\n{p.text}" for p in doc.pages)
                        receipt = self._capture(
                            final_url,
                            text,
                            "direct_public_source",
                            locator="derived document text with page markers",
                            original_sha256=digest,
                        )
                        if not is_pdf and receipt.get("status") == "ok":
                            links = source_links(result.body, final_url)
                            self.discovered.update(links)
                            receipt["links"] = links
                            self.journal.event(
                                "source_links", {"source_id": receipt["source_id"], "links": links}
                            )
                except Exception as exc:
                    receipt = {"status": "direct_fetch_failed", "error_type": type(exc).__name__}
                    self.denied.add(url)
            elif route == "provider":
                if self.provider_stopped or self.extract_count >= self.limits.extract:
                    return {"status": "extract_budget_or_provider_stopped"}
                self.extract_count += 1
                self.journal.event(
                    "provider_extract_attempt", {"url": url, "provider": self.provider.name}
                )
                try:
                    rows = self.provider.extract(url)
                    if len(rows) != 1 or rows[0].get("error"):
                        provider_error = str(rows[0].get("provider_error") or "") if rows else ""
                        if provider_error in {
                            "bot_blocked", "login_required", "restricted_or_challenge"
                        }:
                            self.denied.add(url)
                        receipt = {
                            "status": "provider_extract_failed",
                            "provider_error": provider_error or None,
                        }
                    else:
                        row = rows[0]
                        if public_url(row["url"]) != url:
                            raise ValueError("provider returned unexpected source URL")
                        provider_final_url = row.get("final_url")
                        if provider_final_url and public_url(provider_final_url) != url:
                            raise ValueError("provider content provenance does not match requested source URL")
                        content = str(row.get("content") or "")
                        if is_challenge_page(status_code=200, headers={}, body=content):
                            self.denied.add(url)
                            receipt = {"status": "restricted_or_challenge", "url": url}
                            self.journal.event("source_challenge_rejected", receipt)
                            self.seen_urls[cache_key] = receipt
                            return receipt
                        self._provider_failures = 0
                        receipt = self._capture(
                            url,
                            content,
                            f"{self.provider.name}_{row.get('provider', 'managed')}_provider_text",
                            locator="provider extract; original completeness unverified",
                        )
                        receipt["final_url"] = provider_final_url or url
                        receipt["title"] = row.get("title")
                        receipt["provider"] = row.get("provider")
                        if receipt.get("source_id") in self.sources:
                            self.sources[receipt["source_id"]].update(
                                final_url=receipt["final_url"], title=receipt["title"], provider=receipt["provider"]
                            )
                except Exception as exc:
                    self._provider_failures += 1
                    if self._provider_failures >= 3 or "worker stopped" in str(exc):
                        self.provider_stopped = True
                    receipt = {
                        "status": "provider_extract_stopped"
                        if self.provider_stopped
                        else "provider_extract_failed",
                        "error_type": type(exc).__name__,
                    }
            else:
                return {"status": "unknown_route"}
            self.seen_urls[cache_key] = receipt
            if route == "direct" and work_key is not None:
                self.direct_work_receipts[work_key] = receipt
            self.journal.event("web_fetch_receipt", receipt)
            return receipt

    def read(self, source_id: str, start: int = 0, length: int = 4000) -> dict:
        e = self.sources.get(source_id)
        if e is None or start < 0 or not 1 <= length <= 8000 or start >= len(e["text"]):
            return {"status": "invalid_source_or_range"}
        text = e["text"][start : start + length]
        return {
            "status": "ok",
            "source_id": source_id,
            "start": start,
            "end": start + len(text),
            "text": text,
            "route": e["route"],
        }

    def seed_denial(self, url: str) -> str:
        """Carry an earlier source restriction into a later run without retrying it."""
        normalized = public_url(url)
        with self._lock:
            self.denied.add(normalized)
        return normalized

    def summary(self) -> dict:
        return {
            "provider": self.provider.name,
            "mode": self.provider.mode,
            "search_attempts": self.search_count,
            "openalex_search_attempts": self._openalex_attempt_count(),
            "provider_search_remaining": max(
                0,
                min(
                    self._provider_search_ceiling() - self.search_count,
                    self.limits.search - self._search_attempt_count(),
                ),
            ),
            "extract_url_attempts": self.extract_count,
            "search_remaining": max(0, self.limits.search - self._search_attempt_count()),
            "openalex_remaining": max(
                0,
                min(
                    self.openalex_limit - self._openalex_attempt_count(),
                    self.limits.search - self._search_attempt_count(),
                ),
            ),
            "openalex_stopped": self.openalex_stopped,
            "extract_remaining": max(0, self.limits.extract - self.extract_count),
            "provider_stopped": self.provider_stopped,
            "sources": len(self.sources),
            "direct_enabled": self.direct is not None,
            "direct_source_attempts": self.direct_count,
            "direct_http_attempts": self._used_direct_attempts(),
            "direct_remaining": max(0, self.limits.direct - self._used_direct_attempts()),
            "web_attempts": (
                self.search_count
                + self._openalex_attempt_count()
                + self.extract_count
                + self._used_direct_attempts()
            ),
        }


def verify_provider_route(web: WebResearch, query: str) -> dict:
    """Exercise one counted search and extraction in the active provider session.

    Extracted content remains candidate evidence; this check only establishes
    that the selected route returned content for a URL it discovered.
    """
    search = web.search(query)
    if search.get("status") != "ok":
        return {"status": "failed", "stage": "search", "receipt": search}
    hits = search.get("hits") or []
    if not hits:
        return {"status": "failed", "stage": "search", "reason": "no_public_hits"}
    url = hits[0]["url"]
    extraction = web.fetch(url, route="provider")
    if extraction.get("status") != "ok":
        return {
            "status": "failed",
            "stage": "extract",
            "url": url,
            "receipt": extraction,
        }
    result = {
        "status": "ok",
        "provider": web.provider.name,
        "url": url,
        "source_id": extraction["source_id"],
    }
    web.journal.event("provider_route_confirmed", result)
    return result

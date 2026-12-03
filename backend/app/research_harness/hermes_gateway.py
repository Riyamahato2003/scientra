"""Bounded Scientra retrieval, persistent task state & batch observation gateway for Hermes AIAgent."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from app.cp5.evidence import Journal, exact_quote
from app.research_harness.hermes_worker import _safe_failure_class
from app.research_harness.opportunity_models import DecisionJournalStore, ResearchDecisionRecord
from app.research_harness.web import WebResearch, evidence_navigation_preview, public_url

OBSERVATION_DIMENSIONS = frozenset(
    {
        "scientific_fit",
        "equipment_compatibility",
        "funding",
        "unmet_need",
        "commercial_timing",
        "relocation",
        "disqualifying_evidence",
        "role_activity",
    }
)
OBSERVATION_STATUSES = frozenset({"supported", "partial", "unresolved", "contradicted", "disqualified"})


def _candidate_key(name: str, institution: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", "_", f"{name}_{institution}".casefold()).strip("_")
    return norm[:120] or "unknown"


def _archive_snapshot_date(url: str) -> str | None:
    match = re.search(
        r"(?:^|//)web\.archive\.org/web/(\d{4})(\d{2})(\d{2})(?:\d{6})?(?:[a-z_]*?/)",
        url,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def historical_evidence_status(
    *,
    cutoff: str,
    public_availability_date: str | None,
    snapshot_date: str | None,
    snapshot_verified: bool,
    public_availability_verified: bool = False,
    availability_proof: dict[str, Any] | None = None,
    event_date: str | None = None,
    retrieval_date: str | None = None,
) -> str:
    """Apply a verified snapshot OR a reviewer-attested, content-hash-bound public proof."""
    try:
        cutoff_value = date.fromisoformat(cutoff)
    except (TypeError, ValueError):
        return "quarantine_invalid_cutoff_date"
    if snapshot_verified:
        try:
            archived = date.fromisoformat(str(snapshot_date or ""))
        except (TypeError, ValueError):
            return "quarantine_invalid_snapshot_date"
        if archived > cutoff_value:
            return "quarantine_snapshot_after_cutoff"
        return "admissible"

    if public_availability_verified:
        try:
            available = date.fromisoformat(str(public_availability_date or ""))
        except (TypeError, ValueError):
            return "quarantine_invalid_public_availability_date"
        proof = availability_proof or {}
        if (
            proof.get("proof_type") != "independent_public_availability_record"
            or not proof.get("proof_url")
            or not proof.get("proof_quote")
            or not proof.get("proof_sha256")
            or not proof.get("verified_by")
            or not proof.get("verified_at")
        ):
            return "quarantine_availability_proof_incomplete"
        if available > cutoff_value:
            return "exclude_post_cutoff"
        return "admissible"

    if public_availability_date:
        try:
            available = date.fromisoformat(str(public_availability_date))
        except (TypeError, ValueError):
            return "quarantine_invalid_public_availability_date"
        if available > cutoff_value:
            return "exclude_post_cutoff"
    return "quarantine_availability_or_snapshot_unverified"


class TaskStore:
    """Thread-safe, resumable per-candidate investigation task state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.tasks: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), dict):
                    self.tasks = loaded["tasks"]
            except (OSError, json.JSONDecodeError):
                pass

    def _load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), dict):
                    self.tasks = loaded["tasks"]
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "tasks": self.tasks}, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        with self._lock, open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load()
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def ensure_task(self, candidate_key: str, name: str, institution: str, *, priority: str = "normal") -> dict[str, Any]:
        with self._locked():
            if candidate_key not in self.tasks:
                self.tasks[candidate_key] = {
                    "candidate_key": candidate_key,
                    "name": name,
                    "institution": institution,
                    "priority": priority,
                    "status": "pending",
                    "attempts": 0,
                    "api_calls": 0,
                    "total_tokens": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "elapsed_s": 0.0,
                    "stop_reason": None,
                    "error": None,
                }
                self._save()
            return dict(self.tasks[candidate_key])

    def mark_running(self, candidate_key: str, *, stage: str = "investigate") -> None:
        with self._locked():
            t = self.tasks[candidate_key]
            t["status"] = "running"
            t["attempts"] += 1
            t["started_at"] = datetime.now(timezone.utc).isoformat()
            t.setdefault("stage_status", {})[stage] = "running"
            self._save()

    def mark_finished(
        self,
        candidate_key: str,
        *,
        status: Literal["completed", "incomplete", "failed", "screen_rejected"],
        api_calls: int,
        total_tokens: int,
        prompt_tokens: int,
        completion_tokens: int,
        elapsed_s: float,
        stop_reason: str | None = None,
        error: str | None = None,
        terminated_pid: int | None = None,
        stage: str = "investigate",
        finalization_status: str | None = None,
    ) -> None:
        with self._locked():
            t = self.tasks[candidate_key]
            stages = t.setdefault("stage_status", {})
            stages[stage] = status
            if stage == "investigate" or status == "screen_rejected":
                t["status"] = status
            elif status == "completed":
                t["status"] = "pending"
            t["api_calls"] += api_calls
            t["total_tokens"] += total_tokens
            t["prompt_tokens"] += prompt_tokens
            t["completion_tokens"] += completion_tokens
            t["elapsed_s"] = round(t["elapsed_s"] + elapsed_s, 2)
            t["stop_reason"] = stop_reason
            t["error"] = error
            if stage == "investigate":
                t["finalization_status"] = finalization_status or (
                    "worker_timeout" if terminated_pid is not None
                    else "structured_output_failure" if status == "failed"
                    else "not_run"
                )
            if terminated_pid is not None:
                t["terminated_pid"] = terminated_pid
            t["completed_at"] = datetime.now(timezone.utc).isoformat()
            self._save()


class ObservationStore:
    """Thread-safe, resumable, file-backed incremental candidate observation store."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.candidates: dict[str, dict[str, Any]] = {}
        self.by_opportunity: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("candidates"), dict):
                    self.candidates = loaded["candidates"]
                    self.by_opportunity = loaded.get("by_opportunity", {})
            except (OSError, json.JSONDecodeError):
                pass

    def _load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("candidates"), dict):
                    self.candidates = loaded["candidates"]
                    self.by_opportunity = loaded.get("by_opportunity", {})
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "candidates": self.candidates,
            "by_opportunity": self.by_opportunity,
        }
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        with self._lock, open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load()
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def record(
        self,
        *,
        candidate_name: str,
        institution: str,
        dimension: str,
        status: str,
        summary: str,
        source_id: str,
        source_url: str,
        source_route: str,
        retrieved_at: str,
        quote: str,
        source_date: str | None = None,
        opportunity_id: str = "",
        public_availability_date: str | None = None,
        public_availability_verified: bool = False,
        availability_proof: dict[str, Any] | None = None,
        snapshot_date: str | None = None,
        snapshot_verified: bool = False,
        event_date: str | None = None,
    ) -> dict[str, Any]:
        key = _candidate_key(candidate_name, institution)
        entry = {
            "dimension": dimension,
            "status": status,
            "summary": summary.strip()[:600],
            "source_id": source_id,
            "source_url": source_url,
            "source_route": source_route,
            "retrieved_at": retrieved_at,
            "source_date": source_date,
            "public_availability_date": public_availability_date,
            "public_availability_verified": public_availability_verified,
            "availability_proof": availability_proof,
            "snapshot_date": snapshot_date,
            "snapshot_verified": snapshot_verified,
            "event_date": event_date,
            "opportunity_id": opportunity_id,
            "quote": quote.strip()[:800],
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._locked():
            existing_opp = self.by_opportunity.get(opportunity_id) if opportunity_id else None
            if existing_opp and existing_opp.get("candidate_key") != key:
                return {
                    "status": "opportunity_identity_conflict",
                    "candidate_key": key,
                    "opportunity_id": opportunity_id,
                }
            cand = self.candidates.setdefault(
                key,
                {
                    "candidate_key": key,
                    "name": candidate_name.strip(),
                    "institution": institution.strip(),
                    "observations": [],
                },
            )
            candidate_duplicate = any(
                existing["dimension"] == entry["dimension"]
                and existing["source_id"] == entry["source_id"]
                and existing["quote"] == entry["quote"]
                for existing in cand["observations"]
            )
            opportunity_duplicate = False
            if opportunity_id:
                opp = existing_opp
                if opp is None:
                    opp = {"opportunity_id": opportunity_id, "candidate_key": key, "observations": []}
                    self.by_opportunity[opportunity_id] = opp
                opportunity_duplicate = any(
                    existing.get("dimension") == dimension
                    and existing.get("source_id") == source_id
                    and existing.get("quote") == quote.strip()
                    for existing in opp["observations"]
                )
                if not opportunity_duplicate:
                    opp["observations"].append(entry)
            else:
                opportunity_duplicate = candidate_duplicate
            if not candidate_duplicate:
                cand["observations"].append(entry)
            if candidate_duplicate and opportunity_duplicate:
                return {"status": "already_recorded", "candidate_key": key, "opportunity_id": opportunity_id or None}
            self._save()
            return {
                "status": "recorded",
                "candidate_key": key,
                "opportunity_id": opportunity_id or None,
                "total_observations": len(cand["observations"]),
            }

    def record_publications(
        self, *, opportunity_id: str, publications: list[dict[str, Any]], candidate_key: str = ""
    ) -> int:
        """Persist tool-returned author-verified publication metadata by opportunity."""
        if not opportunity_id:
            return 0
        with self._locked():
            opportunity = self.by_opportunity.setdefault(
                opportunity_id, {"opportunity_id": opportunity_id, "candidate_key": candidate_key, "observations": []}
            )
            if candidate_key and opportunity.get("candidate_key") and opportunity["candidate_key"] != candidate_key:
                return 0
            if not opportunity.get("candidate_key") and candidate_key:
                opportunity["candidate_key"] = candidate_key
            stored = opportunity.setdefault("scientific_publications", [])
            seen = {str(row.get("doi") or row.get("work_id") or "") for row in stored}
            for publication in publications:
                author_id = str(publication.get("verified_author_id") or "")
                if publication.get("author_attribution_verified") is not True or not author_id:
                    continue
                doi = str(publication.get("doi") or publication.get("work_id") or "")
                if not doi or doi in seen:
                    continue
                affiliations = publication.get("author_affiliations_at_publication") or []
                stored.append({
                    "doi": publication.get("doi"),
                    "work_id": publication.get("work_id"),
                    "title": publication.get("title"),
                    "verified_author_id": author_id,
                    "verified_author": publication.get("verified_author") or "",
                    "author_attribution_verified": True,
                    "publication_time_affiliations": affiliations,
                    "publication_date": publication.get("publication_date"),
                    "content_scope": publication.get("content_scope") or ("abstract_only" if publication.get("abstract_excerpt") else "title_only"),
                    "abstract_or_full_text_passages": publication.get("abstract_or_full_text_passages") or ([publication["abstract_excerpt"]] if publication.get("abstract_excerpt") else []),
                    "source_url": publication.get("url") or "",
                    "product_key": publication.get("product_key") or "",
                })
                seen.add(doi)
            if stored:
                self._save()
            return len(stored)


def _to_parallel_search_queries(query: str) -> tuple[str, ...]:
    """Build 1-2 valid 3-6 word Parallel search_queries from a free-text query."""
    words = [w for w in re.sub(r"[^\w.:/-]+", " ", query).split() if w]
    if len(words) < 3:
        return ()
    if len(words) <= 6:
        return (" ".join(words),)
    q1 = " ".join(words[:6])
    rem = words[6:]
    if len(rem) >= 3:
        q2 = " ".join(rem[:6])
        return (q1, q2)
    return (q1,)


class ScientraRetrievalGateway:
    """Exposes Scientra's bounded web, OpenAlex, fetch, read, and batch observation tools."""

    def __init__(
        self,
        *,
        web: WebResearch,
        journal: Journal,
        observations: ObservationStore,
        parallel_client: Any = None,
        before_date: str | None = None,
        openalex_client: Any = None,
        decision_journal: DecisionJournalStore | None = None,
        excluded_log_path: Path | None = None,
        current_opportunity_id: str = "",
        progress_path: Path | None = None,
        archive_budget_path: Path | None = None,
        parallel_circuit_path: Path | None = None,
    ) -> None:
        self.web = web
        self.journal = journal
        self.observations = observations
        self.parallel_client = parallel_client
        self.before_date = before_date
        self.openalex_client = openalex_client
        self.decision_journal = decision_journal
        self.excluded_log_path = excluded_log_path
        self.current_opportunity_id = current_opportunity_id
        self.progress_path = progress_path
        self.archive_budget_path = archive_budget_path
        self.parallel_circuit_path = parallel_circuit_path
        self._parallel_disabled_reason: str | None = None
        self._exa_disabled_reason: str | None = None
        self._lock = threading.RLock()
        self._parallel_cache: dict[str, dict[str, Any]] = {}
        self._archive_cache: dict[str, dict[str, str] | None] = {}
        self.archive_lookup_limit = 100
        self._archive_lookup_reserved = 0
        self.stats: dict[str, int] = {
            "parallel_search_calls": 0,
            "parallel_search_failures": 0,
            "parallel_extract_calls": 0,
            "exa_search_calls": 0,
            "exa_search_failures": 0,
            "retrieval_search_calls": 0,
            "retrieval_search_failures": 0,
            "retrieval_fetch_calls": 0,
            "retrieval_fetch_failures": 0,
            "provider_circuit_suppressions": 0,
            "openalex_search_calls": 0,
            "openalex_failures": 0,
            "direct_fetch_calls": 0,
            "direct_fetch_failures": 0,
            "access_restricted_denials": 0,
            "cache_hits": 0,
            "rate_limit_errors": 0,
            "read_calls": 0,
            "observations_recorded": 0,
            "observations_rejected": 0,
            "decisions_recorded": 0,
            "post_cutoff_excluded": 0,
            "archive_lookup_calls": 0,
            "archive_lookup_failures": 0,
        }

    def _persist_progress(self) -> None:
        """Persist tool usage before/after provider work so timeout recovery can account for it."""
        if self.progress_path is None:
            return
        try:
            saved: dict[str, Any] = {}
            if self.progress_path.exists():
                loaded = json.loads(self.progress_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    saved = loaded
            saved["gateway_stats"] = dict(self.stats)
            if hasattr(self.web.provider, "stats"):
                saved["provider_stats"] = self.web.provider.stats
            saved["updated_at"] = time.time()
            tmp = self.progress_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(saved), encoding="utf-8")
            tmp.replace(self.progress_path)
        except (OSError, json.JSONDecodeError):
            pass

    def _log_excluded(self, *, url_or_id: str, reason: str, title: str = "", date_seen: str = "") -> None:
        with self._lock:
            self.stats["post_cutoff_excluded"] += 1
        if self.excluded_log_path is None:
            return
        try:
            self.excluded_log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.excluded_log_path, "a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "url_or_id": url_or_id,
                            "reason": reason,
                            "title": title[:160],
                            "date_seen": date_seen,
                            "before_date": self.before_date,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            pass

    def _allows_date(self, text: str | None) -> bool:
        if not self.before_date or not text:
            return True
        # This helper accepts structured source-date metadata only. Never infer a
        # publication date from arbitrary prose: project end dates and plans can
        # legitimately mention years after the historical cutoff.
        return self._date_is_on_or_before(text.strip(), self.before_date)

    def _historical_snapshot(self, url: str) -> tuple[str | None, str]:
        """Resolve a search URL to the latest verified Wayback capture on/before cutoff."""
        if not self.before_date:
            return url, ""
        existing_date = _archive_snapshot_date(url)
        if existing_date:
            if self._allows_date(existing_date):
                return url, ""
            return None, "post_cutoff_archived_snapshot"
        if self.web.verified_historical_url(url, self.before_date):
            return url, ""
        if url in self._archive_cache:
            cached = self._archive_cache[url]
            return (cached["url"], "") if cached else (None, "no_cutoff_safe_archived_snapshot")
        if not self._reserve_archive_lookup():
            return None, "archive_lookup_budget_exhausted"
        with self._lock:
            self.stats["archive_lookup_calls"] += 1
        self._persist_progress()

        params = urlencode(
            {
                "url": url,
                "output": "json",
                "fl": "timestamp,original,mimetype,statuscode",
                "filter": "statuscode:200",
                "to": f"{self.before_date.replace('-', '')}235959",
                "fastLatest": "true",
                "limit": "-1",
            }
        )
        request = Request(
            f"https://web.archive.org/cdx/search/cdx?{params}",
            headers={"User-Agent": "Scientra-HistoricalResearch/1.0"},
        )
        try:
            with urlopen(request, timeout=10.0) as response:
                rows = json.loads(response.read(200_000).decode("utf-8"))
        except Exception as exc:
            with self._lock:
                self.stats["archive_lookup_failures"] += 1
            failure_class = _safe_failure_class(exc)
            if isinstance(exc, json.JSONDecodeError):
                failure_class = "protocol_error"
            elif isinstance(exc, HTTPError):
                failure_class = "rate_limited" if exc.code == 429 else f"http_{exc.code}"
            elif isinstance(exc, URLError):
                failure_class = "transport_error"
            self._archive_cache[url] = None
            self.journal.event(
                "archive_snapshot_lookup_failed",
                {"failure_class": failure_class, "failure_type": type(exc).__name__},
            )
            self._persist_progress()
            return None, "archive_snapshot_lookup_failed"

        if not isinstance(rows, list) or len(rows) < 2 or not isinstance(rows[0], list):
            self._archive_cache[url] = None
            self._persist_progress()
            return None, "no_cutoff_safe_archived_snapshot"
        columns = {str(name): index for index, name in enumerate(rows[0])}
        for row in rows[1:]:
            if not isinstance(row, list):
                continue
            try:
                timestamp = str(row[columns["timestamp"]])
                original = str(row[columns["original"]])
                status_code = str(row[columns["statuscode"]])
                mimetype = str(row[columns["mimetype"]]).casefold()
            except (KeyError, IndexError):
                continue
            if (
                not re.fullmatch(r"\d{14}", timestamp)
                or status_code != "200"
                or mimetype not in {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}
                or not self._allows_date(f"{timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]}")
            ):
                continue
            try:
                requested = public_url(url)
                captured = public_url(original)
            except (ValueError, TypeError):
                continue
            if urlsplit(requested).hostname != urlsplit(captured).hostname:
                continue
            snapshot_url = f"https://web.archive.org/web/{timestamp}id_/{captured}"
            self._archive_cache[url] = {"url": snapshot_url, "date": timestamp[:8]}
            self._persist_progress()
            return snapshot_url, ""

        self._archive_cache[url] = None
        self._persist_progress()
        return None, "no_cutoff_safe_archived_snapshot"

    def _reserve_archive_lookup(self) -> bool:
        """Reserve from the shared per-run budget before making a CDX request."""
        if self.archive_budget_path is None:
            with self._lock:
                if self._archive_lookup_reserved >= self.archive_lookup_limit:
                    return False
                self._archive_lookup_reserved += 1
                return True
        path = self.archive_budget_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    state = {"reserved": 0}
                try:
                    reserved = int(state.get("reserved") or 0) if isinstance(state, dict) else 0
                except (TypeError, ValueError):
                    reserved = 0
                if reserved >= self.archive_lookup_limit:
                    return False
                state = {"reserved": reserved + 1, "limit": self.archive_lookup_limit}
                tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(state), encoding="utf-8")
                tmp.replace(path)
                with self._lock:
                    self._archive_lookup_reserved += 1
                return True
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _provider_circuit_reason(self, provider: str) -> str | None:
        cached = self._parallel_disabled_reason if provider == "parallel_keyed" else self._exa_disabled_reason
        if cached:
            return cached
        if self.parallel_circuit_path is None:
            return None
        path = self.parallel_circuit_path
        try:
            with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            providers = state.get("providers", {}) if isinstance(state, dict) else {}
            provider_state = providers.get(provider, {}) if isinstance(providers, dict) else {}
            reason = provider_state.get("disabled_reason") if isinstance(provider_state, dict) else None
            # Read the original single-provider state written by earlier experimental runs.
            if not reason and provider == "parallel_keyed" and isinstance(state, dict):
                reason = state.get("disabled_reason")
            if reason:
                if provider == "parallel_keyed":
                    self._parallel_disabled_reason = reason
                else:
                    self._exa_disabled_reason = reason
        except (OSError, json.JSONDecodeError):
            return None
        return self._parallel_disabled_reason if provider == "parallel_keyed" else self._exa_disabled_reason

    def _parallel_circuit_reason(self) -> str | None:
        return self._provider_circuit_reason("parallel_keyed")

    def _open_provider_circuit(self, provider: str, reason: str) -> None:
        allowed = {"payment_required", "authentication_error", "configuration_error"}
        if provider == "exa":
            allowed.add("rate_limited")
        if reason not in allowed:
            return
        if provider == "parallel_keyed":
            self._parallel_disabled_reason = reason
        else:
            self._exa_disabled_reason = reason
        if self.parallel_circuit_path is None:
            return
        path = self.parallel_circuit_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    state = {}
                if not isinstance(state, dict):
                    state = {}
                providers = state.get("providers")
                if not isinstance(providers, dict):
                    providers = {}
                providers[provider] = {"disabled_reason": reason, "opened_at": time.time()}
                state["providers"] = providers
                if provider == "parallel_keyed":
                    # Keep the legacy fields readable by existing run tooling.
                    state["disabled_reason"] = reason
                    state["opened_at"] = providers[provider]["opened_at"]
                tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(state), encoding="utf-8")
                tmp.replace(path)
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _open_parallel_circuit(self, reason: str) -> None:
        self._open_provider_circuit("parallel_keyed", reason)

    @staticmethod
    def _date_is_on_or_before(value: str, cutoff: str) -> bool:
        try:
            source_date = date.fromisoformat(value)
            cutoff_date = date.fromisoformat(cutoff)
        except (TypeError, ValueError):
            return False
        return source_date <= cutoff_date

    @staticmethod
    def _publication_date_is_cutoff_safe(
        publication_date: str | None, publication_year: int | str | None, cutoff: str
    ) -> bool:
        """Accept exact pre-cutoff dates or a year wholly before the cutoff year.

        A missing year, malformed date, or year-only date in the cutoff year cannot
        establish that a work was public by the historical cutoff.
        """
        if publication_date:
            value = publication_date.strip()
            try:
                published = date.fromisoformat(value[:10])
            except (TypeError, ValueError):
                return False
            return published.isoformat() <= cutoff
        try:
            year = int(publication_year or 0)
            cutoff_year = int(cutoff[:4])
        except (TypeError, ValueError):
            return False
        return 0 < year < cutoff_year

    def web_search(self, query: str) -> dict[str, Any]:
        norm = " ".join(query.split()).casefold()
        parallel_error_class = self._parallel_circuit_reason()
        if self.parallel_client is not None and parallel_error_class is None:
            with self._lock:
                if norm in self._parallel_cache:
                    self.stats["cache_hits"] += 1
                    self._persist_progress()
                    return {**self._parallel_cache[norm], "cached": True}
            sq = _to_parallel_search_queries(query)
            if sq:
                with self._lock:
                    self.stats["parallel_search_calls"] += 1
                self._persist_progress()
                try:
                    resp = self.parallel_client.search(
                        {"objective": query[:300], "search_queries": list(sq)}
                    )
                    hits = []
                    for h in resp.hits[:5]:
                        try:
                            u = public_url(h.url)
                        except (ValueError, TypeError):
                            continue
                        title = (h.title or "")[:160]
                        snippet = " ".join(h.excerpts)[:180]
                        pub_at = str(getattr(h, "published_at", "") or "")
                        snapshot_url, temporal_failure = self._historical_snapshot(u)
                        if self.before_date and not snapshot_url:
                            self._log_excluded(
                                url_or_id=u,
                                reason=temporal_failure,
                                title="",
                                date_seen="",
                            )
                            continue
                        if self.before_date:
                            # Search indexes may expose post-cutoff page text even
                            # when CDX finds an older capture of the same URL.
                            title, snippet, pub_at = "", "", ""
                        u = snapshot_url or u
                        self.web.discovered.add(u)
                        hits.append(
                            {
                                "url": u,
                                "title": title,
                                "snippet": snippet,
                                "published_at": pub_at or None,
                                "result_type": (
                                    "archived_snapshot_url_only"
                                    if self.before_date and _archive_snapshot_date(u)
                                    else "verified_primary_source_url_only"
                                    if self.before_date
                                    else "search_snippet"
                                ),
                            }
                        )
                    out = {"status": "ok", "provider": "parallel_keyed", "query": query, "hits": hits}
                    with self._lock:
                        self._parallel_cache[norm] = out
                    self.journal.event("web_search_result", out)
                    return out
                except Exception as exc:
                    parallel_error_class = _safe_failure_class(exc)
                    self.journal.event(
                        "provider_failure_classified",
                        {"provider": "parallel_keyed", "failure_class": parallel_error_class},
                    )
                    with self._lock:
                        self.stats["parallel_search_failures"] += 1
                        if parallel_error_class == "rate_limited":
                            self.stats["rate_limit_errors"] += 1
                    self._open_parallel_circuit(parallel_error_class)
                    self._persist_progress()

        # Retain legacy explicit ports for offline compatibility tests. The
        # canonical runtime always uses the Keenable/TinyFish REST adapter.
        provider_name = self.web.provider.name
        managed_rest = provider_name == "keenable_tinyfish"
        if not managed_rest:
            exa_error_class = self._provider_circuit_reason("exa")
            if exa_error_class:
                with self._lock:
                    self.stats["provider_circuit_suppressions"] += 1
                self._persist_progress()
                return {
                    "status": "provider_stopped",
                    "provider": "exa",
                    "error_class": exa_error_class,
                }
            with self._lock:
                self.stats["exa_search_calls"] += 1
        else:
            with self._lock:
                self.stats["retrieval_search_calls"] += 1
        self._persist_progress()
        res = self.web.search(query)
        if res.get("cached"):
            with self._lock:
                self.stats["cache_hits"] += 1
        if res.get("status") == "provider_transient_error":
            failure_class = str(res.get("error_class") or "")
            if not managed_rest and failure_class == "rate_limited":
                self._open_provider_circuit("exa", failure_class)
            elif not managed_rest or failure_class not in {
                "rate_limited", "authentication_error", "payment_required", "configuration_error"
            }:
                time.sleep(1.0)
                with self._lock:
                    call_key = "retrieval_search_calls" if managed_rest else "exa_search_calls"
                    self.stats[call_key] += 1
                self._persist_progress()
                res = self.web.search(query)
        if res.get("status") != "ok":
            with self._lock:
                failure_key = (
                    "retrieval_search_failures" if managed_rest else "exa_search_failures"
                )
                self.stats[failure_key] += 1
            self._persist_progress()
            if parallel_error_class:
                res = {**res, "parallel_error_class": parallel_error_class}
            return res
        if self.before_date and isinstance(res.get("hits"), list):
            kept = []
            for h in res["hits"]:
                u = str(h.get("url") or "")
                pa = str(h.get("published_at") or "")
                snapshot_url, temporal_failure = self._historical_snapshot(u)
                if self.before_date and not snapshot_url:
                    self._log_excluded(
                        url_or_id=u,
                        reason=temporal_failure,
                        title="",
                        date_seen=pa,
                    )
                    continue
                kept.append(
                    {
                        "url": snapshot_url or u,
                        "original_url": u,
                        "title": "",
                        "snippet": "",
                        "published_at": None,
                        "result_type": (
                            "archived_snapshot_url_only"
                            if _archive_snapshot_date(snapshot_url or u)
                            else "verified_primary_source_url_only"
                        ),
                    }
                )
            res = {**res, "hits": kept}
        if parallel_error_class:
            res = {**res, "parallel_error_class": parallel_error_class}
        res = {**res, "provider": provider_name}
        self._persist_progress()
        return res

    def openalex_search(self, query: str) -> dict[str, Any]:
        with self._lock:
            self.stats["openalex_search_calls"] += 1
        self._persist_progress()
        if self.before_date and self.openalex_client is not None:
            try:
                resp = self.openalex_client.search_works(
                    {
                        "search": query,
                        "to_publication_date": self.before_date,
                        "institution_country_code": "IN",
                        "per_page": 10,
                    }
                )
                works = []
                for h in resp.hits:
                    meta = h.provider_metadata or {}
                    pub_date = str(h.published_at or "")
                    pub_year = int(meta.get("publication_year") or 0)
                    if not self._publication_date_is_cutoff_safe(
                        pub_date, pub_year, self.before_date
                    ):
                        self._log_excluded(
                            url_or_id=str(meta.get("work_id") or h.url),
                            reason="post_cutoff_or_date_precision_unknown_openalex_work",
                            title=h.title,
                            date_seen=pub_date or str(pub_year),
                        )
                        continue
                    works.append(
                        {
                            "work_id": meta.get("work_id"),
                            "doi": meta.get("doi"),
                            "title": h.title,
                            "publication_date": pub_date or None,
                            "publication_year": meta.get("publication_year"),
                            "url": h.url,
                            "abstract_excerpt": " ".join(h.excerpts)[:500],
                        }
                    )
                return {"status": "ok", "provider": "openalex_cutoff", "query": query, "works": works}
            except Exception:
                pass
        res = self.web.search_openalex(query)
        if self.before_date and isinstance(res, dict) and isinstance(res.get("works"), list):
            kept_works = []
            for w in res["works"]:
                pub_date = str(w.get("publication_date") or "")
                pub_year = int(w.get("publication_year") or 0)
                if not self._publication_date_is_cutoff_safe(
                    pub_date, pub_year, self.before_date
                ):
                    self._log_excluded(
                        url_or_id=str(w.get("work_id") or w.get("doi") or w.get("title") or ""),
                        reason="post_cutoff_openalex_work",
                        title=str(w.get("title") or ""),
                        date_seen=pub_date or str(pub_year),
                    )
                    continue
                kept_works.append(w)
            res = {**res, "works": kept_works}
        if res.get("cached"):
            with self._lock:
                self.stats["cache_hits"] += 1
        if res.get("status") != "ok":
            with self._lock:
                self.stats["openalex_failures"] += 1
        self._persist_progress()
        return res

    def search_author_publications(
        self,
        author_name: str,
        institution: str = "",
        author_id: str = "",
        query: str = "",
        per_page: int = 10,
    ) -> dict[str, Any]:
        """Resolve an OpenAlex author ID (disambiguated by institution) and retrieve their works."""
        from app.research_harness.bidirectional_enrichment import verify_openalex_author

        if self.openalex_client is None:
            return {"status": "unavailable", "reason": "openalex_client_not_configured", "works": []}
        resolved_id = author_id.strip()
        verification: dict[str, Any] = {}
        if not resolved_id:
            with self._lock:
                self.stats["openalex_search_calls"] += 1
            try:
                cands = self.openalex_client.search_authors(author_name, per_page=10)
            except Exception as exc:
                with self._lock:
                    self.stats["openalex_failures"] += 1
                return {"status": "error", "error": f"{type(exc).__name__}: {exc}", "works": []}
            verification = verify_openalex_author(
                cands,
                target_name=author_name,
                target_institution=institution,
            )
            if verification.get("status") != "resolved" or not verification.get("author"):
                return {
                    "status": "author_unresolved",
                    "verification": verification,
                    "works": [],
                    "hint": "Author identity could not be verified at the target institution; do not attribute unrelated works.",
                }
            resolved_id = str(verification["author"].get("author_id") or "")

        req: dict[str, Any] = {
            "author_id": resolved_id,
            "per_page": max(1, min(25, int(per_page))),
        }
        if query.strip():
            req["search"] = query.strip()
        if self.before_date:
            req["to_publication_date"] = self.before_date
        with self._lock:
            self.stats["openalex_search_calls"] += 1
        try:
            resp = self.openalex_client.search_works(req)
        except Exception as exc:
            with self._lock:
                self.stats["openalex_failures"] += 1
            return {"status": "error", "author_id": resolved_id, "error": f"{type(exc).__name__}: {exc}", "works": []}

        works = []
        for h in resp.hits:
            meta = h.provider_metadata or {}
            author_rows = meta.get("authorships") or []
            target_author = resolved_id.removeprefix("https://openalex.org/")
            matching_authorships = [
                row for row in author_rows
                if str(row.get("author_id") or "").removeprefix("https://openalex.org/") == target_author
            ]
            if not matching_authorships:
                continue
            pub_date = str(h.published_at or "")
            pub_year = int(meta.get("publication_year") or 0)
            if self.before_date and not self._publication_date_is_cutoff_safe(
                pub_date, pub_year, self.before_date
            ):
                self._log_excluded(
                    url_or_id=str(meta.get("work_id") or h.url),
                    reason="post_cutoff_author_work",
                    title=h.title,
                    date_seen=pub_date,
                )
                continue
            works.append(
                {
                    "work_id": meta.get("work_id"),
                    "doi": meta.get("doi"),
                    "title": h.title,
                    "publication_date": pub_date or None,
                    "publication_year": meta.get("publication_year"),
                    "url": h.url,
                    "abstract_excerpt": " ".join(h.excerpts)[:600],
                    "result_type": "scholarly_metadata_and_abstract",
                    "verified_author_id": resolved_id,
                    "verified_author": matching_authorships[0].get("author_name") or author_name,
                    "author_attribution_verified": True,
                    "author_affiliations_at_publication": [
                        inst
                        for authorship in matching_authorships
                        for inst in authorship.get("institutions", [])
                    ],
                }
            )
        works = [
            {**work, "content_scope": "abstract_only" if work.get("abstract_excerpt") else "title_only",
             "abstract_or_full_text_passages": [work["abstract_excerpt"]] if work.get("abstract_excerpt") else []}
            for work in works
        ]
        if self.current_opportunity_id:
            self.observations.record_publications(
                opportunity_id=self.current_opportunity_id,
                publications=works,
                candidate_key=_candidate_key(author_name, institution) if institution else "",
            )
        return {
            "status": "ok",
            "author_id": resolved_id,
            "verification_status": verification.get("status", "explicit_id"),
            "works": works,
        }

    def record_decision(
        self,
        *,
        opportunity_id: str,
        step_index: int = 1,
        evidence_obtained: str,
        outstanding_uncertainty: str,
        selected_follow_up_question: str,
        tool_used: str,
        search_objective: str,
        source_references: list[str] | None = None,
        outcome: Literal["supported", "contradicted", "unresolved"] = "unresolved",
        resulting_decision: Literal[
            "continue", "deepen", "switch_strategy", "deprioritize", "terminate", "promote"
        ] = "continue",
        rationale: str = "",
    ) -> dict[str, Any]:
        """Persist an inspectable research decision record for the hypothesis-driven loop."""
        if self.decision_journal is None:
            return {"status": "unavailable", "reason": "decision_journal_not_configured"}
        rec = ResearchDecisionRecord(
            opportunity_id=opportunity_id or self.current_opportunity_id,
            step_index=int(step_index),
            evidence_obtained=evidence_obtained[:600],
            outstanding_uncertainty=outstanding_uncertainty[:400],
            selected_follow_up_question=selected_follow_up_question[:400],
            tool_used=tool_used[:80],
            search_objective=search_objective[:400],
            source_references=[str(s)[:300] for s in (source_references or [])[:10]],
            outcome=outcome,
            resulting_decision=resulting_decision,
            rationale=rationale[:500],
        )
        out = self.decision_journal.append(rec)
        with self._lock:
            self.stats["decisions_recorded"] += 1
        return out

    def fetch_source(self, url: str, route: Literal["direct", "provider"] = "direct") -> dict[str, Any]:
        if route == "direct":
            with self._lock:
                self.stats["direct_fetch_calls"] += 1
        else:
            with self._lock:
                self.stats["retrieval_fetch_calls"] += 1
        self._persist_progress()
        res = self.web.fetch(url, route=route)
        if res.get("cached"):
            with self._lock:
                self.stats["cache_hits"] += 1
        status = res.get("status")
        # Never use provider extract fallback to evade explicit source access restrictions
        if status in ("restricted_or_challenge", "http_error") or res.get("status_code") in (401, 403, 451):
            with self._lock:
                self.stats["access_restricted_denials"] += 1
            return res
        # Only fall back to provider extract for empty/JS-shell pages when URL is NOT denied
        if (
            route == "direct"
            and status == "empty_source"
            and url not in self.web.denied
            and self.web.summary().get("extract_remaining", 0) > 0
            and not self.web.provider_stopped
        ):
            with self._lock:
                self.stats["retrieval_fetch_calls"] += 1
            res = self.web.fetch(url, route="provider")
        if res.get("status") != "ok":
            with self._lock:
                self.stats["direct_fetch_failures"] += 1
            self._persist_progress()
            return res
        sid = res.get("source_id")
        if sid and sid in self.web.sources:
            src = self.web.sources[sid]
            if self.before_date:
                temporal_status = historical_evidence_status(
                    cutoff=self.before_date,
                    public_availability_date=src.get("public_availability_date"),
                    snapshot_date=src.get("historical_snapshot_date"),
                    snapshot_verified=bool(src.get("historical_snapshot_verified")),
                    public_availability_verified=bool(src.get("public_availability_verified")),
                    availability_proof=src.get("availability_proof"),
                    retrieval_date=src.get("retrieved_at"),
                )
                if temporal_status != "admissible":
                    self._log_excluded(
                        url_or_id=str(src.get("url") or url),
                        reason=temporal_status,
                    )
                    return {"status": temporal_status, "before_date": self.before_date}
            return {
                "status": "ok",
                "source_id": sid,
                "url": src["url"],
                "route": src["route"],
                "retrieved_at": src["retrieved_at"],
                "length": len(src["text"]),
                "preview": evidence_navigation_preview(src["text"], max_chars=800),
            }
        return res

    def read_source(self, source_id: str, start: int = 0, length: int = 2000, keywords: str = "") -> dict[str, Any]:
        with self._lock:
            self.stats["read_calls"] += 1
        self._persist_progress()
        src = self.web.sources.get(source_id)
        if src and self.before_date:
            temporal_status = historical_evidence_status(
                cutoff=self.before_date,
                public_availability_date=src.get("public_availability_date"),
                snapshot_date=src.get("historical_snapshot_date"),
                snapshot_verified=bool(src.get("historical_snapshot_verified")),
                public_availability_verified=bool(src.get("public_availability_verified")),
                availability_proof=src.get("availability_proof"),
                retrieval_date=src.get("retrieved_at"),
            )
            if temporal_status != "admissible":
                return {"status": temporal_status, "before_date": self.before_date}
        if keywords and isinstance(src, dict) and isinstance(src.get("text"), str):
            text = src["text"]
            terms = [t.strip() for t in keywords.split(",") if t.strip()]
            excerpts: list[str] = []
            seen_spans: list[tuple[int, int]] = []
            for term in terms:
                for m in re.finditer(re.escape(term), text, flags=re.IGNORECASE):
                    lo = max(0, m.start() - 180)
                    hi = min(len(text), m.end() + 240)
                    if any(not (hi <= s or lo >= e) for s, e in seen_spans):
                        continue
                    seen_spans.append((lo, hi))
                    excerpts.append(text[lo:hi])
                    if len(excerpts) >= 5:
                        break
                if len(excerpts) >= 5:
                    break
            if excerpts:
                return {
                    "status": "ok",
                    "source_id": source_id,
                    "mode": "keyword_excerpts",
                    "text": "\n...\n".join(excerpts)[:2500],
                    "total_length": len(text),
                }
        bounded_len = max(1, min(int(length), 2500))
        return self.web.read(source_id, start=max(0, int(start)), length=bounded_len)

    def record_observation(
        self,
        *,
        candidate_name: str,
        institution: str,
        dimension: str,
        status: str,
        summary: str,
        source_id: str,
        quote: str,
        source_date: str | None = None,
        opportunity_id: str = "",
        event_date: str | None = None,
    ) -> dict[str, Any]:
        if dimension not in OBSERVATION_DIMENSIONS:
            with self._lock:
                self.stats["observations_rejected"] += 1
            return {"status": "invalid_dimension", "allowed": sorted(OBSERVATION_DIMENSIONS)}
        if status not in OBSERVATION_STATUSES:
            with self._lock:
                self.stats["observations_rejected"] += 1
            return {"status": "invalid_status", "allowed": sorted(OBSERVATION_STATUSES)}
        src = self.web.sources.get(source_id)
        if src is None:
            with self._lock:
                self.stats["observations_rejected"] += 1
            return {"status": "unknown_source_id", "source_id": source_id}
        if not exact_quote(quote, src["text"]):
            with self._lock:
                self.stats["observations_rejected"] += 1
            return {
                "status": "quote_not_found_in_source",
                "source_id": source_id,
                "hint": "Call scientra_read_source and copy an exact verbatim substring.",
            }
        availability_date = src.get("public_availability_date")
        availability_verified = bool(src.get("public_availability_verified"))
        availability_proof = src.get("availability_proof")
        snapshot_date = src.get("historical_snapshot_date")
        snapshot_verified = bool(src.get("historical_snapshot_verified"))
        if self.before_date:
            temporal_status = historical_evidence_status(
                cutoff=self.before_date,
                public_availability_date=availability_date,
                snapshot_date=snapshot_date,
                snapshot_verified=snapshot_verified,
                public_availability_verified=availability_verified,
                availability_proof=availability_proof,
                event_date=event_date,
                retrieval_date=src.get("retrieved_at"),
            )
            if temporal_status != "admissible":
                with self._lock:
                    self.stats["observations_rejected"] += 1
                self._log_excluded(
                    url_or_id=src["url"],
                    reason=temporal_status,
                    date_seen=str(availability_date or ""),
                )
                return {"status": temporal_status, "before_date": self.before_date}
        out = self.observations.record(
            candidate_name=candidate_name,
            institution=institution,
            dimension=dimension,
            status=status,
            summary=summary,
            source_id=source_id,
            source_url=src["url"],
            source_route=src["route"],
            retrieved_at=src["retrieved_at"],
            quote=quote,
            source_date=source_date,
            opportunity_id=opportunity_id or self.current_opportunity_id,
            public_availability_date=availability_date,
            public_availability_verified=availability_verified,
            availability_proof=availability_proof,
            snapshot_date=snapshot_date,
            snapshot_verified=snapshot_verified,
            event_date=event_date,
        )
        if out["status"] in ("recorded", "already_recorded"):
            with self._lock:
                self.stats["observations_recorded"] += 1
            self.journal.event(
                "hermes_observation_recorded",
                {
                    "candidate_key": out["candidate_key"],
                    "dimension": dimension,
                    "status": status,
                    "source_id": source_id,
                },
            )
        self._persist_progress()
        return out

    def record_observations_batch(self, observations: list[dict[str, Any]]) -> dict[str, Any]:
        """Validate and record a batch of candidate observations, returning per-item results."""
        if not isinstance(observations, list) or not observations:
            return {"status": "invalid_batch", "results": []}
        results = []
        for idx, item in enumerate(observations[:20]):
            if not isinstance(item, dict):
                results.append({"index": idx, "status": "invalid_item"})
                continue
            try:
                res = self.record_observation(
                    candidate_name=str(item["candidate_name"]),
                    institution=str(item["institution"]),
                    dimension=str(item["dimension"]),
                    status=str(item["status"]),
                    summary=str(item["summary"]),
                    source_id=str(item["source_id"]),
                    quote=str(item["quote"]),
                    source_date=item.get("source_date"),
                    opportunity_id=str(item.get("opportunity_id") or ""),
                    event_date=item.get("event_date"),
                )
            except KeyError as exc:
                res = {"status": "missing_field", "field": str(exc)}
            results.append({"index": idx, "dimension": item.get("dimension"), **res})
        return {"status": "ok", "results": results}


def register_scientra_tools(registry: Any, gateway: ScientraRetrievalGateway) -> None:
    """Register Scientra's bounded tools into Hermes's tool registry under toolset 'scientra'."""

    def _wrap(fn):
        def _handler(args: dict, **kwargs) -> str:
            try:
                return json.dumps(fn(**args), ensure_ascii=False)
            finally:
                gateway._persist_progress()

        return _handler

    registry.register(
        name="scientra_web_search",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_web_search",
            "description": (
                "Search the general public web (official .ac.in/.res.in pages, recruitment ads, grants, "
                "lab facilities, consortiums, relocation notices, and procurement disqualifiers). "
                "Returns search_snippet results (NOT primary full text) with URL, title, snippet, and published_at when known. "
                "Follow up with scientra_fetch_source + scientra_read_source to inspect primary content. "
                "On failure, returns status != 'ok' (never silently succeeds)."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "3-30 word targeted search query."}},
                "required": ["query"],
            },
        },
        handler=_wrap(gateway.web_search),
    )
    registry.register(
        name="scientra_openalex_search",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_openalex_search",
            "description": (
                "Search OpenAlex scholarly publications (India) by keyword to discover experimental papers and authors. "
                "Returns scholarly metadata and abstract excerpts (NOT full text). "
                "Absence of an instrument in an abstract does NOT prove incompatibility. "
                "Use scientra_search_author_publications once a researcher is identified."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Scholarly keyword query."}},
                "required": ["query"],
            },
        },
        handler=_wrap(gateway.openalex_search),
    )
    registry.register(
        name="scientra_search_author_publications",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_search_author_publications",
            "description": (
                "Disambiguate a researcher in OpenAlex by name + institution (or explicit author_id) and retrieve "
                "ONLY that verified author's publications (filtered by historical cutoff if set). "
                "Use this instead of free-text search when investigating a specific researcher to avoid name collisions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "author_name": {"type": "string", "description": "Full researcher name."},
                    "institution": {"type": "string", "description": "Target institution for disambiguation."},
                    "author_id": {"type": "string", "default": "", "description": "Optional OpenAlex Author ID (e.g. A12345)."},
                    "query": {"type": "string", "default": "", "description": "Optional topic filter within author's works."},
                    "per_page": {"type": "integer", "default": 10},
                },
                "required": ["author_name"],
            },
        },
        handler=_wrap(gateway.search_author_publications),
    )
    registry.register(
        name="scientra_fetch_source",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_fetch_source",
            "description": (
                "Safely fetch and archive primary content from a public URL (HTML or PDF) via DirectFetcher "
                "(with optional provider extract fallback only for non-restricted empty JS pages). "
                "Returns source_id, retrieved_at, length, and preview; or status='restricted_or_challenge'/'http_error'/'empty_source' on failure. "
                "Never bypasses access restrictions or paywalls."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "route": {"type": "string", "enum": ["direct", "provider"], "default": "direct"},
                },
                "required": ["url"],
            },
        },
        handler=_wrap(gateway.fetch_source),
    )
    registry.register(
        name="scientra_read_source",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_read_source",
            "description": (
                "Read primary text from an already-captured source_id. Prefer passing comma-separated `keywords` "
                "to extract focused excerpts cleanly; otherwise reads [start:start+length]."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source_id": {"type": "string"},
                    "start": {"type": "integer", "default": 0},
                    "length": {"type": "integer", "default": 2000},
                    "keywords": {"type": "string", "default": "", "description": "Optional comma-separated keywords to extract focused excerpts."},
                },
                "required": ["source_id"],
            },
        },
        handler=_wrap(gateway.read_source),
    )
    registry.register(
        name="scientra_record_decision",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_record_decision",
            "description": (
                "Record a concise hypothesis-driven research decision step into Scientra's persistent decision journal: "
                "what evidence was obtained, what uncertainty remains, what follow-up question you chose, which tool you used, "
                "whether the evidence supported/contradicted/failed to resolve the hypothesis, and your resulting decision."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "opportunity_id": {"type": "string"},
                    "step_index": {"type": "integer", "default": 1},
                    "evidence_obtained": {"type": "string"},
                    "outstanding_uncertainty": {"type": "string"},
                    "selected_follow_up_question": {"type": "string"},
                    "tool_used": {"type": "string"},
                    "search_objective": {"type": "string"},
                    "source_references": {"type": "array", "items": {"type": "string"}},
                    "outcome": {"type": "string", "enum": ["supported", "contradicted", "unresolved"]},
                    "resulting_decision": {"type": "string", "enum": ["continue", "deepen", "switch_strategy", "deprioritize", "terminate", "promote"]},
                    "rationale": {"type": "string", "default": ""},
                },
                "required": [
                    "opportunity_id",
                    "evidence_obtained",
                    "outstanding_uncertainty",
                    "selected_follow_up_question",
                    "tool_used",
                    "search_objective",
                    "outcome",
                    "resulting_decision",
                ],
            },
        },
        handler=_wrap(gateway.record_decision),
    )
    registry.register(
        name="scientra_record_observation",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_record_observation",
            "description": "Record a single verified, verbatim-quote-backed observation into Scientra's persistent store. Use relocation only for an explicit primary-source move statement; prior-institution equipment does not establish current equipment access.",
            "parameters": {
                "type": "object",
                "properties": {
                    "candidate_name": {"type": "string"},
                    "institution": {"type": "string"},
                    "dimension": {"type": "string", "enum": sorted(OBSERVATION_DIMENSIONS)},
                    "status": {"type": "string", "enum": sorted(OBSERVATION_STATUSES)},
                    "summary": {"type": "string"},
                    "source_id": {"type": "string"},
                    "quote": {"type": "string", "description": "Exact verbatim substring from source_id."},
                    "source_date": {"type": "string", "description": "Explicit ISO date YYYY-MM-DD or YYYY if stated."},
                    "opportunity_id": {"type": "string", "description": "Stable project/opportunity ID from the active investigation."},
                    "event_date": {"type": "string", "description": "Research or project event date; not the source publication date."},
                },
                "required": ["candidate_name", "institution", "dimension", "status", "summary", "source_id", "quote"],
            },
        },
        handler=_wrap(gateway.record_observation),
    )
    registry.register(
        name="scientra_record_observations_batch",
        toolset="scientra",
        override=True,
        schema={
            "name": "scientra_record_observations_batch",
            "description": "Validate and record multiple quote-backed observations in a single call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "observations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "candidate_name": {"type": "string"},
                                "institution": {"type": "string"},
                                "dimension": {"type": "string", "enum": sorted(OBSERVATION_DIMENSIONS)},
                                "status": {"type": "string", "enum": sorted(OBSERVATION_STATUSES)},
                                "summary": {"type": "string"},
                                "source_id": {"type": "string"},
                                "quote": {"type": "string"},
                                "source_date": {"type": "string"},
                                "opportunity_id": {"type": "string"},
                                "event_date": {"type": "string"},
                            },
                            "required": ["candidate_name", "institution", "dimension", "status", "summary", "source_id", "quote"],
                        },
                    }
                },
                "required": ["observations"],
            },
        },
        handler=_wrap(gateway.record_observations_batch),
    )

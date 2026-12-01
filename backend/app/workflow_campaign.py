"""Durable campaign-wide reservations for authorized workflow runs.

This ledger does not dispatch calls. Callers reserve a run's complete bounded
slice before external work begins, then settle that slice from a terminal
workflow receipt. Reservations without a terminal receipt remain outstanding.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

RESOURCE_LIMITS = {
    "luna": 60,
    "parallel": 60,
    "public_extract": 20,
    "direct_http": 100,
}
FRESH_CAMPAIGN_LIMITS = {
    "luna": 100,
    "public_search": 150,
    "public_extract": 60,
    "direct_http": 250,
}
Resource = Literal["luna", "parallel", "public_search", "public_extract", "direct_http"]
TerminalStatus = Literal["completed", "failed", "cancelled", "failed_setup"]
_AUTHORIZATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,79}\Z")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,199}\Z")
_RESOURCE_NAMES = tuple(RESOURCE_LIMITS)
_PUBLIC_SEARCH_RESOURCE_NAMES = tuple(FRESH_CAMPAIGN_LIMITS)
_SCHEMA_VERSION = 1
_MAX_LEDGER_BYTES = 1_000_000


class CampaignLedgerError(RuntimeError):
    """The campaign ledger is unavailable or invalid; callers must fail closed."""


class CampaignLimitExceeded(CampaignLedgerError):
    """The requested run slice exceeds the remaining campaign authorization."""


class CampaignLedgerConflict(CampaignLedgerError):
    """A run ID or terminal receipt conflicts with its durable ledger record."""


@dataclass(frozen=True)
class CampaignReservation:
    run_id: str
    bounds: dict[str, int]
    status: Literal["reserved", "settled"]
    newly_reserved: bool
    dispatch_permitted: bool


@dataclass(frozen=True)
class CampaignSnapshot:
    limits: dict[str, int]
    consumed: dict[str, int]
    outstanding: dict[str, int]
    remaining: dict[str, int]
    run_count: int


@dataclass(frozen=True)
class CampaignTerminalReceipt:
    """Trusted app-owned terminal usage, never raw provider output."""

    run_id: str
    status: TerminalStatus
    actuals: Mapping[str, int] | None = None
    no_dispatch_proven: bool = False


class CampaignBudgetLedger:
    """Atomically reserve cumulative campaign capacity in a private local file."""

    def __init__(
        self,
        path: Path,
        *,
        authorization_id: str,
        limits: Mapping[str, int] | None = None,
    ) -> None:
        if not _AUTHORIZATION_ID.fullmatch(authorization_id):
            raise ValueError("invalid campaign authorization ID")
        if not path.is_absolute():
            raise ValueError("campaign ledger path must be absolute")
        self.limits = _normalize_campaign_limits(RESOURCE_LIMITS if limits is None else limits)
        self.resource_names = tuple(self.limits)
        self.path = path
        self.authorization_id = authorization_id
        self.lock_path = path.with_name(path.name + ".lock")

    def reserve_run(self, run_id: str, *, upper_bounds: Mapping[str, int]) -> CampaignReservation:
        """Reserve the full per-run maximum before dispatch; repeated IDs do not add quota."""
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError("invalid campaign run ID")
        bounds = self._normalize_resource_counts(upper_bounds, label="run upper bounds")
        if any(bounds[name] > self.limits[name] for name in self.resource_names):
            raise CampaignLimitExceeded("run slice exceeds campaign resource limits")
        with self._locked():
            state = self._load()
            existing = state["runs"].get(run_id)
            if existing is not None:
                if existing["bounds"] != bounds:
                    raise CampaignLedgerConflict("run ID was reserved with different bounds")
                status = existing["status"]
                return CampaignReservation(
                    run_id=run_id,
                    bounds=bounds,
                    status=status,
                    newly_reserved=False,
                    dispatch_permitted=False,
                )

            snapshot = self._snapshot(state)
            for name in self.resource_names:
                if (
                    snapshot.consumed[name] + snapshot.outstanding[name] + bounds[name]
                    > self.limits[name]
                ):
                    raise CampaignLimitExceeded("campaign resource reservation exhausted")
            state["runs"][run_id] = {
                "bounds": bounds,
                "status": "reserved",
                "settlement_fingerprint": None,
                "actuals": None,
            }
            self._write(state)
            return CampaignReservation(
                run_id=run_id,
                bounds=bounds,
                status="reserved",
                newly_reserved=True,
                dispatch_permitted=True,
            )

    def settle_run(self, receipt: CampaignTerminalReceipt) -> CampaignSnapshot:
        """Settle once from a trusted terminal receipt; absent usage charges the full slice."""
        if receipt.status not in {"completed", "failed", "cancelled", "failed_setup"}:
            raise ValueError("terminal receipt has an unsupported status")
        if not isinstance(receipt.no_dispatch_proven, bool):
            raise ValueError("no-dispatch proof must be boolean")
        if not _RUN_ID.fullmatch(receipt.run_id):
            raise ValueError("invalid campaign run ID")
        if receipt.no_dispatch_proven and receipt.status != "failed_setup":
            raise ValueError("no-dispatch proof is valid only for failed setup")

        with self._locked():
            state = self._load()
            entry = state["runs"].get(receipt.run_id)
            if entry is None:
                raise CampaignLedgerConflict("terminal receipt has no reserved run")
            fingerprint = self._receipt_fingerprint(receipt)
            if entry["status"] == "settled":
                if entry["settlement_fingerprint"] != fingerprint:
                    raise CampaignLedgerConflict("run already settled with a different receipt")
                return self._snapshot(state)

            if receipt.no_dispatch_proven:
                actuals = dict.fromkeys(self.resource_names, 0)
                if receipt.actuals is not None:
                    supplied = self._normalize_resource_counts(
                        receipt.actuals, label="actual usage"
                    )
                    if any(supplied.values()):
                        raise CampaignLedgerConflict("no-dispatch receipt reports resource usage")
            elif receipt.actuals is None:
                actuals = dict(entry["bounds"])
            else:
                actuals = self._normalize_resource_counts(receipt.actuals, label="actual usage")
                if any(actuals[name] > entry["bounds"][name] for name in self.resource_names):
                    raise CampaignLedgerConflict("actual usage exceeds the reserved run slice")

            entry.update(
                status="settled",
                settlement_fingerprint=fingerprint,
                actuals=actuals,
                terminal_status=receipt.status,
            )
            self._write(state)
            return self._snapshot(state)

    def snapshot(self) -> CampaignSnapshot:
        with self._locked():
            return self._snapshot(self._load())

    @contextmanager
    def _locked(self):
        self._ensure_parent()
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.lock_path, flags, 0o600)
        except OSError:
            raise CampaignLedgerError("campaign ledger lock is unavailable") from None
        try:
            metadata = os.fstat(fd)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077
            ):
                raise CampaignLedgerError("campaign ledger lock is not private")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _ensure_parent(self) -> None:
        try:
            metadata = self.path.parent.lstat()
        except OSError:
            raise CampaignLedgerError("campaign ledger directory is unavailable") from None
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid():
            raise CampaignLedgerError("campaign ledger directory is not user-owned")

    def _load(self) -> dict:
        try:
            metadata = self.path.lstat()
        except FileNotFoundError:
            return {
                "schema_version": _SCHEMA_VERSION,
                "authorization_id": self.authorization_id,
                "limits": self.limits,
                "runs": {},
            }
        except OSError:
            raise CampaignLedgerError("campaign ledger cannot be inspected") from None
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
            or metadata.st_size > _MAX_LEDGER_BYTES
        ):
            raise CampaignLedgerError("campaign ledger is not a private regular file")
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            opened = os.fstat(fd)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_uid != os.getuid()
                or opened.st_mode & 0o077
                or opened.st_size > _MAX_LEDGER_BYTES
            ):
                os.close(fd)
                raise ValueError
            with os.fdopen(fd, "rb") as stream:
                encoded = stream.read(_MAX_LEDGER_BYTES + 1)
            if len(encoded) > _MAX_LEDGER_BYTES:
                raise ValueError
            state = json.loads(encoded.decode("utf-8"))
            stored_limits = _normalize_campaign_limits(state["limits"])
            if (
                state["schema_version"] != _SCHEMA_VERSION
                or state["authorization_id"] != self.authorization_id
                or stored_limits != self.limits
                or not isinstance(state["runs"], dict)
            ):
                raise ValueError
            for run_id, entry in state["runs"].items():
                if not _RUN_ID.fullmatch(run_id) or entry["status"] not in {"reserved", "settled"}:
                    raise ValueError
                bounds = self._normalize_resource_counts(entry["bounds"], label="stored run bounds")
                if any(bounds[name] > self.limits[name] for name in self.resource_names):
                    raise ValueError
                if entry["status"] == "settled":
                    actuals = self._normalize_resource_counts(
                        entry["actuals"], label="stored usage"
                    )
                    if any(actuals[name] > bounds[name] for name in self.resource_names):
                        raise ValueError
                    if not isinstance(entry["settlement_fingerprint"], str) or not re.fullmatch(
                        r"[a-f0-9]{64}", entry["settlement_fingerprint"]
                    ):
                        raise ValueError
                    if entry.get("terminal_status") not in {
                        "completed",
                        "failed",
                        "cancelled",
                        "failed_setup",
                    }:
                        raise ValueError
                elif (
                    entry.get("actuals") is not None
                    or entry.get("settlement_fingerprint") is not None
                ):
                    raise ValueError
            return state
        except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            raise CampaignLedgerError("campaign ledger contents are invalid") from None

    def _write(self, state: dict) -> None:
        encoded = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if len(encoded) > _MAX_LEDGER_BYTES:
            raise CampaignLedgerError("campaign ledger size limit exceeded")
        fd, temporary_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        temporary_path = Path(temporary_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, self.path)
            parent_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        except OSError:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise CampaignLedgerError("campaign ledger could not be durably updated") from None

    def _snapshot(self, state: dict) -> CampaignSnapshot:
        consumed = dict.fromkeys(self.resource_names, 0)
        outstanding = dict.fromkeys(self.resource_names, 0)
        for entry in state["runs"].values():
            target = consumed if entry["status"] == "settled" else outstanding
            values = entry["actuals"] if target is consumed else entry["bounds"]
            for name in self.resource_names:
                target[name] += values[name]
        remaining = {
            name: self.limits[name] - consumed[name] - outstanding[name]
            for name in self.resource_names
        }
        return CampaignSnapshot(
            limits=dict(self.limits),
            consumed=consumed,
            outstanding=outstanding,
            remaining=remaining,
            run_count=len(state["runs"]),
        )

    def _normalize_resource_counts(
        self, values: Mapping[str, int], *, label: str
    ) -> dict[str, int]:
        if not isinstance(values, Mapping) or set(values) != set(self.resource_names):
            raise ValueError(f"{label} must name all campaign resources")
        normalized: dict[str, int] = {}
        for name in self.resource_names:
            count = values[name]
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f"{label} must contain non-negative integer counts")
            normalized[name] = count
        return normalized

    @staticmethod
    def _receipt_fingerprint(receipt: CampaignTerminalReceipt) -> str:
        details = {
            "run_id": receipt.run_id,
            "status": receipt.status,
            "actuals": receipt.actuals,
            "no_dispatch_proven": receipt.no_dispatch_proven,
        }
        try:
            encoded = json.dumps(details, sort_keys=True, separators=(",", ":"), default=None)
        except (TypeError, ValueError):
            raise ValueError("terminal receipt is not serializable") from None
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _normalize_campaign_limits(values: Mapping[str, int]) -> dict[str, int]:
    if not isinstance(values, Mapping) or frozenset(values) not in {
        frozenset(_RESOURCE_NAMES),
        frozenset(_PUBLIC_SEARCH_RESOURCE_NAMES),
    }:
        raise ValueError("campaign limits must name all campaign resources")
    resource_names = _PUBLIC_SEARCH_RESOURCE_NAMES if "public_search" in values else _RESOURCE_NAMES
    profile_limits = FRESH_CAMPAIGN_LIMITS if "public_search" in values else RESOURCE_LIMITS
    normalized: dict[str, int] = {}
    for name in resource_names:
        count = values[name]
        if (
            isinstance(count, bool)
            or not isinstance(count, int)
            or count < 0
            or count > profile_limits[name]
        ):
            raise ValueError("campaign limits must be bounded non-negative integers")
        normalized[name] = count
    return normalized


def parse_campaign_limits(raw: str) -> dict[str, int]:
    """Parse the trusted JSON environment value for an authorization's ceilings."""

    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("campaign limits contain duplicate keys")
            result[key] = value
        return result

    try:
        values = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, TypeError, ValueError):
        raise ValueError("campaign limits configuration is invalid") from None
    if not isinstance(values, dict):
        raise ValueError("campaign limits configuration is invalid")
    try:
        return _normalize_campaign_limits(values)
    except ValueError:
        raise ValueError("campaign limits configuration is invalid") from None

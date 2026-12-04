"""Shared aggregate resource budget and accounting for Scientra V2.

Enforces pre-transport model-call and conservative token-envelope reservations
across the primary coordinator, concurrent specialist workers, and verifier.
"""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class BudgetExceeded(RuntimeError):
    """Raised when an aggregate call, token, or tool-call ceiling is reached."""


class V2ExecutionBudget:
    """Durable, thread-safe and process-locked shared model & tool budget."""

    FRAMING_TOKENS = 256

    def __init__(
        self,
        path: Path,
        *,
        max_calls: int = 40,
        max_tokens: int = 300_000,
        max_tool_calls: int = 120,
    ) -> None:
        if not (
            1 <= max_calls <= 200 and 1 <= max_tokens <= 2_000_000 and 1 <= max_tool_calls <= 500
        ):
            raise ValueError("V2 execution budget limits out of authorized bounds")
        self.path = Path(path)
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.max_tool_calls = max_tool_calls
        self._thread_lock = threading.RLock()
        self._started_monotonic = time.monotonic()
        self._ensure()

    @property
    def lock_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".lock")

    def _locked(self):
        class _Lock:
            def __init__(inner, owner: V2ExecutionBudget):
                inner.owner = owner
                inner.file = None

            def __enter__(inner):
                inner.owner.path.parent.mkdir(parents=True, exist_ok=True)
                inner.owner._thread_lock.acquire()
                inner.file = inner.owner.lock_path.open("a+")
                fcntl.flock(inner.file.fileno(), fcntl.LOCK_EX)
                return inner

            def __exit__(inner, *_):
                fcntl.flock(inner.file.fileno(), fcntl.LOCK_UN)
                inner.file.close()
                inner.owner._thread_lock.release()

        return _Lock(self)

    def _empty(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "max_calls": self.max_calls,
            "max_tokens": self.max_tokens,
            "max_tool_calls": self.max_tool_calls,
            "calls_reserved": 0,
            "tokens_reserved": 0,
            "tool_calls_used": 0,
            "actual_tokens_reported": 0,
            "prompt_tokens_reported": 0,
            "completion_tokens_reported": 0,
            "unknown_usage_calls": 0,
            "over_budget_usage": False,
            "tool_breakdown": {},
            "requests": [],
        }

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if (
            data.get("max_calls") != self.max_calls
            or data.get("max_tokens") != self.max_tokens
            or data.get("max_tool_calls") != self.max_tool_calls
        ):
            raise ValueError("budget ledger file belongs to different limits")
        if (
            data.get("calls_reserved", 0) > self.max_calls
            or data.get("tokens_reserved", 0) > self.max_tokens
            or data.get("tool_calls_used", 0) > self.max_tool_calls
        ):
            raise ValueError("budget ledger exceeds its authorized ceiling")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _ensure(self) -> None:
        with self._locked():
            if not self.path.exists():
                self._write(self._empty())
            else:
                self._read()

    def reserve(
        self,
        request_bytes: int,
        output_tokens: int,
        *,
        role: str = "coordinator",
    ) -> int:
        if request_bytes < 0 or output_tokens < 1:
            raise ValueError("invalid request envelope")
        envelope = request_bytes + self.FRAMING_TOKENS + output_tokens
        with self._locked():
            data = self._read()
            if data.get("over_budget_usage"):
                raise BudgetExceeded(
                    "aggregate budget previously violated; blocking further requests"
                )
            if data["calls_reserved"] >= self.max_calls:
                raise BudgetExceeded("model call ceiling reached")
            if data["tokens_reserved"] + envelope > self.max_tokens:
                raise BudgetExceeded("conservative token envelope reaches aggregate ceiling")
            data["calls_reserved"] += 1
            data["tokens_reserved"] += envelope
            data["requests"].append(
                {
                    "reservation_id": data["calls_reserved"],
                    "role": role,
                    "request_bytes": request_bytes,
                    "output_cap": output_tokens,
                    "reserved_tokens": envelope,
                    "status": "reserved",
                }
            )
            self._write(data)
            return data["calls_reserved"]

    def reserve_tool_call(self, operation: str) -> None:
        with self._locked():
            data = self._read()
            if data["tool_calls_used"] >= self.max_tool_calls:
                raise BudgetExceeded("tool call ceiling reached")
            data["tool_calls_used"] += 1
            breakdown = data.setdefault("tool_breakdown", {})
            breakdown[operation] = int(breakdown.get(operation, 0)) + 1
            self._write(data)

    def record_aggregate_usage(
        self,
        reservation_ids: list[int],
        *,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        total_tokens: int | None,
    ) -> None:
        with self._locked():
            data = self._read()
            rows = [data["requests"][index - 1] for index in reservation_ids]
            if not rows or any(row["status"] != "reserved" for row in rows):
                raise ValueError("model usage does not match pending request reservations")
            if any(value is None for value in (prompt_tokens, completion_tokens, total_tokens)):
                for row in rows:
                    row["status"] = "usage_unknown"
                data["unknown_usage_calls"] += len(rows)
            else:
                p_tok = int(prompt_tokens or 0)
                c_tok = int(completion_tokens or 0)
                actual = int(total_tokens or 0)
                envelope = sum(int(row["reserved_tokens"]) for row in rows)
                for row in rows:
                    row["status"] = "completed"
                rows[-1].update(
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=actual,
                )
                data["prompt_tokens_reported"] += p_tok
                data["completion_tokens_reported"] += c_tok
                data["actual_tokens_reported"] += actual
                if actual > envelope or data["actual_tokens_reported"] > self.max_tokens:
                    data["over_budget_usage"] = True
            self._write(data)
            if data["over_budget_usage"]:
                raise BudgetExceeded("provider-reported usage exceeded the reserved envelope")

    def mark_unknown(self, reservation_ids: list[int]) -> None:
        if not reservation_ids:
            return
        with self._locked():
            data = self._read()
            for reservation_id in reservation_ids:
                row = data["requests"][reservation_id - 1]
                if row["status"] == "reserved":
                    row["status"] = "usage_unknown"
                    data["unknown_usage_calls"] += 1
            self._write(data)

    def remaining_calls(self) -> int:
        with self._locked():
            data = self._read()
            if data.get("over_budget_usage"):
                return 0
            return max(0, self.max_calls - int(data["calls_reserved"]))

    def snapshot(self) -> dict[str, Any]:
        with self._locked():
            snap = self._read()
            snap["elapsed_seconds"] = round(time.monotonic() - self._started_monotonic, 3)
            return snap


def usage_value(result: Mapping[str, Any], name: str) -> int | None:
    value = result.get(name)
    return (
        int(value)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )

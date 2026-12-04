#!/usr/bin/env python3
"""External wall-clock and paid-usage guard for the single V2 campaign."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
MAX_SECONDS = 1800
EVENTS = OUT / "run" / "retrieval" / "journal" / "events.jsonl"


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _terminate_group(proc: subprocess.Popen, *, grace_s: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=grace_s)


def _read_new_provider_events(offset: int) -> tuple[int, list[dict]]:
    if not EVENTS.exists():
        return offset, []
    with EVENTS.open("rb") as source:
        source.seek(offset)
        raw = source.read()
        new_offset = source.tell()
    rows = []
    for line in raw.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("kind") == "retrieval_provider_request":
            data = item.get("data", {})
            if data.get("provider") == "keenable":
                rows.append(data)
    return new_offset, rows


def main() -> int:
    child = [
        str(REPO / "backend/.venv/bin/python"),
        str(REPO / "backend/run_scientra_v2.py"),
        "--brochure",
        str(REPO / "inputs/PREVAC-Sputtering-Systems-v1.0.pdf"),
        "--product-key",
        "prevac_sputtering",
        "--geography",
        "India",
        "--objective",
        (
            "Independently identify the strongest evidence-backed commercial opportunities "
            "for PREVAC sputtering in India. Understand the supplied brochure and the product's "
            "specific configurations. Select discovery paths dynamically; investigate current "
            "science, methods, installed equipment/access, external dependence, capability gaps, "
            "account roles, funding and procurement where material. Separate facts, inference, "
            "hypotheses, contradictions and unknowns. Historical evidence is context, not proof "
            "of current activity or inactivity. Do not infer a purchase budget from grants or "
            "a capability gap from equipment age. Do not force a lead count. Keep at least 20 "
            "model calls and 200000 conservative token reservations available for synthesis "
            "and independent verification; when discovery would invade that reserve, stop "
            "expanding and synthesize/verify the strongest distinct opportunities, marking "
            "unfinished work partial. Do not claim completion or qualification unsupported by "
            "evidence."
        ),
        "--out-dir",
        str(OUT / "run"),
        "--max-calls",
        "60",
        "--max-tokens",
        "600000",
        "--max-tool-calls",
        "120",
        "--max-wall-seconds",
        "1620",
        "--execute-model",
    ]
    env = os.environ.copy()
    env["SCIENTRA_DISABLE_TINYFISH"] = "1"
    started_at = _utc()
    started = time.monotonic()
    (OUT / "run").mkdir(parents=True, exist_ok=False)
    with (OUT / "stdout.log").open("wb") as stdout, (OUT / "stderr.log").open("wb") as stderr:
        proc = subprocess.Popen(
            child,
            cwd=REPO,
            env=env,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        reason = "completed"
        events_offset = 0
        keenable_requests_seen = 0
        try:
            while proc.poll() is None:
                if time.monotonic() - started >= MAX_SECONDS:
                    reason = "external_30_minute_deadline"
                    _terminate_group(proc)
                    break
                events_offset, events = _read_new_provider_events(events_offset)
                for event in events:
                    if event.get("status") != "success":
                        continue
                    keenable_requests_seen += 1
                    usage = event.get("usage")
                    if not isinstance(usage, dict) or not isinstance(usage.get("paid"), bool):
                        reason = "keenable_success_usage_status_unknown"
                        _terminate_group(proc)
                        break
                    if usage["paid"]:
                        reason = "keenable_reported_paid_usage"
                        _terminate_group(proc)
                        break
                if reason != "completed":
                    break
                time.sleep(0.25)
            return_code = proc.wait()
            if reason == "completed" and return_code != 0:
                reason = "child_failed"
        except KeyboardInterrupt:
            reason = "supervisor_interrupted"
            _terminate_group(proc)
            return_code = proc.wait()
        except BaseException:
            reason = "supervisor_error"
            _terminate_group(proc)
            return_code = proc.wait()
            raise

    elapsed = round(time.monotonic() - started, 3)
    supervisor = {
        "started_at": started_at,
        "ended_at": _utc(),
        "elapsed_seconds": elapsed,
        "external_wall_limit_seconds": MAX_SECONDS,
        "child_pid": proc.pid,
        "child_process_group": proc.pid,
        "child_exit_code": return_code,
        "stop_reason": reason,
        "tinyfish_disabled": True,
        "successful_keenable_requests_observed": keenable_requests_seen,
        "local_child_process_group_terminated": return_code is not None,
        "command_secret_free": True,
    }
    (OUT / "supervisor.json").write_text(json.dumps(supervisor, indent=2) + "\n")
    print(json.dumps(supervisor, indent=2))
    return 0 if reason == "completed" and return_code == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())

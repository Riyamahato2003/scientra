"""External absolute-deadline supervisor for bounded V2 model diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
BASE = Path(__file__).resolve().parent
MAX_SECONDS = 900


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume-dir", type=Path)
    parser.add_argument("--profile-retry", action="store_true")
    args = parser.parse_args()
    if args.resume_dir:
        out = args.resume_dir.resolve()
        if not out.is_dir() or out.parent != BASE.resolve():
            raise SystemExit(
                "resume directory must be an existing direct child run directory"
            )
    else:
        run_id = datetime.now(UTC).strftime("run_%Y%m%dT%H%M%SZ")
        out = BASE / run_id
        out.mkdir(parents=True, exist_ok=False)
    started_at = datetime.now(UTC).isoformat()
    command = [
        str(REPO / "backend/.venv/bin/python"),
        str(BASE / "model_diagnostics.py"),
        "--out-dir",
        str(out),
    ]
    if args.profile_retry:
        command.append("--profile-only")
    env = os.environ.copy()
    env["SCIENTRA_DISABLE_TINYFISH"] = "1"
    started = time.monotonic()
    existing_attempts = [
        int(path.name.split("_attempt_")[-1].split(".")[0])
        for path in out.glob("stdout_attempt_*.log")
        if path.name.split("_attempt_")[-1].split(".")[0].isdigit()
    ]
    attempt = max(existing_attempts, default=0) + 1
    with (
        (out / f"stdout_attempt_{attempt}.log").open("wb") as stdout,
        (out / f"stderr_attempt_{attempt}.log").open("wb") as stderr,
    ):
        child = subprocess.Popen(
            command,
            cwd=REPO / "backend",
            env=env,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        reason = "completed"
        while child.poll() is None:
            if time.monotonic() - started >= MAX_SECONDS:
                reason = "absolute_15_minute_deadline"
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=3)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=2)
                break
            time.sleep(0.1)
        exit_code = child.wait()
    result = {
        "started_at": started_at,
        "ended_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "absolute_deadline_seconds": MAX_SECONDS,
        "stop_reason": reason,
        "child_exit_code": exit_code,
        "child_pid": child.pid,
        "local_process_group_terminated": child.poll() is not None,
        "command": ["python", "model_diagnostics.py", "--out-dir", str(out)],
        "repository_branch": subprocess.check_output(
            ["git", "-C", str(REPO), "branch", "--show-current"], text=True
        ).strip(),
        "repository_head": subprocess.check_output(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True
        ).strip(),
    }
    result["attempt"] = attempt
    (out / f"supervisor_attempt_{attempt}.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(json.dumps(result, indent=2))
    return 0 if exit_code == 0 and reason == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

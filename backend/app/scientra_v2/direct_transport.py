"""Single-request OpenAI-compatible chat transport for Scientra V2.

Each request runs in a short-lived local process. The parent enforces the
absolute operation deadline and can terminate the local worker; provider-side
cancellation remains unknown once a request has been sent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.scientra_v2.budget import V2ExecutionBudget


class ModelTransportError(RuntimeError):
    def __init__(
        self,
        category: str,
        *,
        status_code: int | None = None,
        provider_message: str = "",
        provider_code: str | None = None,
        provider_param: str | None = None,
    ) -> None:
        self.category = category
        self.status_code = status_code
        self.provider_message = provider_message
        self.provider_code = provider_code
        self.provider_param = provider_param
        suffix = f" (HTTP {status_code})" if status_code is not None else ""
        if provider_message:
            suffix += f": {provider_message}"
        super().__init__(f"model transport failed: {category}{suffix}")


class OutputLimitExceeded(RuntimeError):
    pass


def _worker(payload: dict[str, Any]) -> dict[str, Any]:
    """Perform one direct non-streaming SDK request, with no Hermes turn loop."""
    from app.research_harness.hermes_runner import _init_hermes

    _init_hermes()  # exposes the existing installed OpenAI SDK without running an agent turn
    from openai import OpenAI
    from utils import base_url_host_matches, base_url_hostname, model_forces_max_completion_tokens

    hostname = base_url_hostname(payload["endpoint"])
    use_completion_cap = (
        hostname == "api.openai.com"
        or base_url_host_matches(payload["endpoint"].lower(), "openai.azure.com")
        or hostname == "api.githubcopilot.com"
        or hostname.endswith(".githubcopilot.com")
        or model_forces_max_completion_tokens(payload["model"])
    )
    output_cap = (
        {"max_completion_tokens": payload["max_output_tokens"]}
        if use_completion_cap
        else {"max_tokens": payload["max_output_tokens"]}
    )

    client = OpenAI(
        base_url=payload["endpoint"],
        api_key=payload["api_key"],
        timeout=payload["request_timeout_s"],
        max_retries=0,
    )
    response = client.chat.completions.create(
        model=payload["model"],
        messages=[{"role": "user", "content": payload["prompt"]}],
        timeout=payload["request_timeout_s"],
        stream=False,
        **output_cap,
    )
    choices = getattr(response, "choices", None) or []
    content = getattr(getattr(choices[0], "message", None), "content", None) if choices else None
    usage = getattr(response, "usage", None)
    finish_reason = getattr(choices[0], "finish_reason", None) if choices else None
    if finish_reason == "length":
        raise OutputLimitExceeded("provider terminated response at the requested output limit")

    def value(name: str) -> int | None:
        raw = getattr(usage, name, None) if usage is not None else None
        return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None

    completion_tokens = value("completion_tokens")
    if completion_tokens is not None and completion_tokens > payload["max_output_tokens"]:
        raise OutputLimitExceeded("provider usage exceeded the requested output limit")
    text = content if isinstance(content, str) else ""
    if len(text.encode("utf-8")) > payload["max_output_tokens"] * 32:
        raise OutputLimitExceeded("model response exceeded the bounded text output size")
    return {
        "content": text,
        "prompt_tokens": value("prompt_tokens"),
        "completion_tokens": completion_tokens,
        "total_tokens": value("total_tokens"),
        "finish_reason": finish_reason,
    }


def _worker_main() -> int:
    try:
        payload = json.load(sys.stdin)
        result = _worker(payload)
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
        return 0
    except BaseException as exc:
        status = getattr(exc, "status_code", None)
        category = (
            "http_error"
            if status
            else "timeout"
            if "timeout" in type(exc).__name__.casefold()
            else type(exc).__name__
        )
        body = getattr(exc, "body", None)
        error = body.get("error", body) if isinstance(body, dict) else {}
        detail = str(error.get("message") or getattr(exc, "message", ""))[:400]
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": category,
                    "status_code": status,
                    "provider_code": error.get("code"),
                    "provider_param": error.get("param"),
                    "provider_message": detail,
                }
            )
        )
        return 1


class DirectChatCompletionsTransport:
    """Budgeted direct chat-completions transport with hard local deadlines."""

    def __init__(
        self,
        *,
        budget: V2ExecutionBudget,
        endpoint: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        max_output_tokens: int = 1600,
        role_output_token_caps: dict[str, int] | None = None,
        per_request_timeout_s: float = 45.0,
        python_executable: str | None = None,
        worker_cwd: Path | None = None,
    ) -> None:
        env: dict[str, str] = {}
        if endpoint is None or api_key is None or model is None:
            from app.research_harness.hermes_runner import _load_env

            env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
        self.endpoint = (endpoint or env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"]).rstrip("/")
        self.api_key = api_key or env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
        self.model = model or env["VALIDATION_JUDGE_FOUNDRY_MODEL"]
        if not self.endpoint or not self.api_key or not self.model:
            raise ValueError("model endpoint, credential, and deployment are required")
        if max_output_tokens < 1 or per_request_timeout_s <= 0:
            raise ValueError("invalid model output or timeout limit")
        self.budget = budget
        self.max_output_tokens = max_output_tokens
        self.role_output_token_caps = dict(role_output_token_caps or {})
        self.per_request_timeout_s = per_request_timeout_s
        self.python_executable = python_executable or sys.executable
        self.worker_cwd = worker_cwd or Path(__file__).resolve().parents[2]
        self._local = threading.local()

    @property
    def last_usage(self) -> dict[str, int | None] | None:
        return getattr(self._local, "usage", None)

    @property
    def last_worker_pid(self) -> int | None:
        return getattr(self._local, "worker_pid", None)

    def invoke(
        self,
        prompt: str,
        *,
        role: str,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> str:
        if cancelled and cancelled():
            raise InterruptedError("execution cancelled before model request")
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            raise TimeoutError("execution deadline reached before model request")
        operation_deadline = min(
            deadline if deadline is not None else float("inf"),
            now + self.per_request_timeout_s,
        )
        payload = {
            "endpoint": self.endpoint,
            "api_key": self.api_key,
            "model": self.model,
            "prompt": prompt,
            "max_output_tokens": self.role_output_token_caps.get(role, self.max_output_tokens),
            "request_timeout_s": max(0.1, operation_deadline - now),
        }
        request = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        reservation: list[int] = []
        proc: subprocess.Popen[bytes] | None = None
        try:
            reservation.append(
                self.budget.reserve(len(request), payload["max_output_tokens"], role=role)
            )
            proc = subprocess.Popen(
                [self.python_executable, "-m", "app.scientra_v2.direct_transport", "--worker"],
                cwd=self.worker_cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=os.environ.copy(),
            )
            self._local.worker_pid = proc.pid
            assert proc.stdin is not None
            proc.stdin.write(request)
            proc.stdin.close()
            while proc.poll() is None:
                if cancelled and cancelled():
                    self._stop_worker(proc)
                    raise InterruptedError("execution cancelled during model request")
                remaining = operation_deadline - time.monotonic()
                if remaining <= 0:
                    self._stop_worker(proc)
                    raise TimeoutError("model request exceeded its absolute deadline")
                time.sleep(min(0.05, remaining))
            if time.monotonic() >= operation_deadline:
                raise TimeoutError("model response arrived after its absolute deadline")
            stdout = proc.stdout.read() if proc.stdout is not None else b""
            if proc.returncode != 0:
                try:
                    error = json.loads(stdout.decode("utf-8").splitlines()[-1])
                except (IndexError, UnicodeDecodeError, json.JSONDecodeError):
                    error = {}
                category = str(error.get("error") or "worker_failed")
                if category == "timeout":
                    raise TimeoutError("model HTTP request exceeded its timeout")
                raise ModelTransportError(
                    category,
                    status_code=error.get("status_code"),
                    provider_message=str(error.get("provider_message") or ""),
                    provider_code=error.get("provider_code"),
                    provider_param=error.get("provider_param"),
                )
            try:
                envelope = json.loads(stdout.decode("utf-8").splitlines()[-1])
            except (IndexError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ModelTransportError("malformed_worker_response") from exc
            if envelope.get("ok") is not True or not isinstance(envelope.get("result"), dict):
                raise ModelTransportError("malformed_worker_response")
            result = envelope["result"]
            usage = {
                name: result.get(name)
                for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
            self._local.usage = usage
            self.budget.record_aggregate_usage(
                reservation,
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                total_tokens=usage["total_tokens"],
            )
            return str(result.get("content") or "")
        except BaseException:
            if proc is not None:
                self._stop_worker(proc)
            self.budget.mark_unknown(reservation)
            raise

    @staticmethod
    def _stop_worker(proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.0)


if __name__ == "__main__" and "--worker" in sys.argv:
    raise SystemExit(_worker_main())

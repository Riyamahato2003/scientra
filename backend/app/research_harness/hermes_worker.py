"""Isolated, single-provider bridge to a pinned Hermes checkout.

No Hermes agent, inference client, settings, credentials, auto-provider ring, or
shell tool is loaded. The caller owns authorization and the request budget.
A persistent worker preserves the provider session rather than restarting to
evade limits. Network is enabled only for explicitly authorized operations.
"""

from __future__ import annotations

import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

MAX_LINE = 3_000_000


def _safe_failure_class(exc: Exception) -> str:
    """Classify provider errors without returning provider response text."""
    provider_code = str(getattr(exc, "code", "") or "").casefold()
    known_codes = {
        "rate_limit_error": "rate_limited",
        "rate_limited": "rate_limited",
        "authentication_error": "authentication_error",
        "configuration_error": "configuration_error",
        "invalid_request": "invalid_request",
        "invalid_response": "protocol_error",
        "transport_error": "transport_error",
        "response_too_large": "response_too_large",
    }
    if provider_code in known_codes:
        return known_codes[provider_code]
    message = str(exc).casefold()
    if any(marker in message for marker in ("rate limit", "too many requests", "429", "quota exceeded")):
        return "rate_limited"
    match = re.search(r"\bhttp(?:\s+error)?\s+(\d{3})\b", message)
    if match:
        status = int(match.group(1))
        if status == 402:
            return "payment_required"
        return f"http_{status}"
    if any(marker in message for marker in ("request failed", "timed out", "timeout", "connection error", "name resolution")):
        return "transport_error"
    if any(marker in message for marker in ("mcp", "json-rpc", "response contained", "unrecognized response")):
        return "protocol_error"
    return "provider_runtime_error"


def main() -> None:
    root = Path(sys.argv[1]).resolve()
    provider = sys.argv[2]
    if provider not in {"exa", "parallel"}:
        raise ValueError("unsupported experimental provider")
    sys.path.insert(0, str(root))
    with redirect_stdout(sys.stderr):
        from plugins.web import keyless_mcp

        search = getattr(keyless_mcp, f"{provider}_search_keyless")
        extract = getattr(keyless_mcp, f"{provider}_extract_keyless")
    print(json.dumps({"ready": True, "provider": provider}), flush=True)
    for line in sys.stdin:
        try:
            if len(line) > MAX_LINE:
                raise ValueError("oversized request")
            req = json.loads(line)
            op = req["operation"]
            with redirect_stdout(sys.stderr):
                if op == "search":
                    result = search(req["query"], req["limit"])
                elif op == "extract":
                    # One URL per request so quota accounting is unambiguous.
                    result = extract([req["url"]])
                else:
                    raise ValueError("unknown operation")
            encoded = json.dumps({"ok": True, "data": result}, ensure_ascii=False)
            if len(encoded.encode()) > MAX_LINE:
                encoded = json.dumps({"ok": False, "error": "oversized_response"})
        except Exception as exc:
            encoded = json.dumps(
                {
                    "ok": False,
                    "error": type(exc).__name__,
                    "failure_class": _safe_failure_class(exc),
                }
            )
        print(encoded, flush=True)


if __name__ == "__main__":
    main()

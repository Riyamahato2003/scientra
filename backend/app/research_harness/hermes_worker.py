"""Isolated, single-provider bridge to a pinned Hermes checkout.

No Hermes agent, inference client, settings, credentials, auto-provider ring, or
shell tool is loaded. The caller owns authorization and the request budget.
A persistent worker preserves the provider session rather than restarting to
evade limits. Network is enabled only for explicitly authorized operations.
"""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

MAX_LINE = 3_000_000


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
            encoded = json.dumps({"ok": False, "error": type(exc).__name__})
        print(encoded, flush=True)


if __name__ == "__main__":
    main()

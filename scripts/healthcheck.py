#!/usr/bin/env python3
"""Healthcheck for a running SherlockMaps deployment.

Checks the crawler API (/health) and the dashboard, and reports via exit
code whether everything is reachable. The default endpoints match the
Docker Compose defaults (API on port 6970, UI on port 3008).

Environment variables:
  SHERLOCK_API_URL   default: http://localhost:6970
  SHERLOCK_UI_URL    default: http://localhost:3008
  SHERLOCK_TIMEOUT   seconds per check, default: 5

Exit codes: 0 = healthy, 1 = unhealthy.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

API_URL = os.environ.get("SHERLOCK_API_URL", "http://localhost:6970").rstrip("/")
UI_URL = os.environ.get("SHERLOCK_UI_URL", "http://localhost:3008").rstrip("/")
TIMEOUT = float(os.environ.get("SHERLOCK_TIMEOUT", "5"))


def check(name: str, url: str, expect_json: bool = False) -> bool:
    """Return True if the URL answers with a 2xx status."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
            status = resp.status
            body = resp.read(4096).decode("utf-8", "replace")
        ok = 200 <= status < 300
        detail = f"HTTP {status}"
        if ok and expect_json:
            try:
                data = json.loads(body)
                detail += f" · status={data.get('status', 'unknown')}"
            except (json.JSONDecodeError, AttributeError):
                ok = False
                detail += " · not a valid JSON health response"
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {url} -> {detail}")
        return ok
    except urllib.error.HTTPError as exc:
        print(f"FAIL {name}: {url} -> HTTP {exc.code}")
        return False
    except Exception as exc:  # noqa: BLE001 - healthcheck must catch everything
        print(f"FAIL {name}: {url} -> {exc.__class__.__name__}: {exc}")
        return False


def main() -> int:
    print(f"SherlockMaps healthcheck · API={API_URL} · UI={UI_URL}")
    results = [
        check("Crawler API", f"{API_URL}/health", expect_json=True),
        check("Dashboard", UI_URL),
    ]
    if all(results):
        print("RESULT: healthy")
        return 0
    print("RESULT: unhealthy")
    return 1


if __name__ == "__main__":
    sys.exit(main())
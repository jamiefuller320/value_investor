"""Shared live-network flake detection for nightly / live_network tests."""

from __future__ import annotations

import time
import urllib.error

from value_investor.research.filings import _http_get, fetch_filing_body


def transport_only_client_errors(errors: list[str]) -> bool:
    """True when every client error is a live-network transport flake, not API/data."""
    if not errors:
        return False
    for err in errors:
        if err.startswith("HTTP ") or err.startswith("ValueError "):
            return False
        if err.startswith(("TimeoutError ", "URLError ", "OSError ")):
            continue
        lower = err.lower()
        if "ssl" in lower or "connectionerror" in lower:
            continue
        return False
    return True


def _recording_http_get(errors: list[str]):
    def get(url: str, *, headers: dict[str, str] | None = None, timeout=None) -> bytes:
        try:
            return _http_get(url, headers=headers, timeout=timeout)
        except urllib.error.HTTPError as exc:
            errors.append(f"HTTP {exc.code} {url}")
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"{type(exc).__name__} {url}: {exc}")
            raise

    return get


def live_fetch_filing_body_hunter(
    url: str, *, attempts: int = 3
) -> tuple[str | None, list[str]]:
    """Retry body fetch; distinguish transport flakes from HTTP/empty responses."""
    errors: list[str] = []
    body: str | None = None
    last_errors: list[str] = []
    getter = _recording_http_get(errors)
    for i in range(attempts):
        errors.clear()
        body = fetch_filing_body(url, http_get=getter)
        last_errors = list(errors)
        if body:
            return body, last_errors
        if not last_errors:
            last_errors.append(f"ValueError {url}: empty or non-substantive filing body")
        if i + 1 < attempts:
            time.sleep(1.5 * (i + 1))
    return body, last_errors
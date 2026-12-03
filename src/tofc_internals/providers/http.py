from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger("tofc_internals")


class RateLimiter:
    def __init__(self, per_minute: float):
        self.interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._last = 0.0

    def wait(self) -> None:
        if not self.interval:
            return
        gap = time.monotonic() - self._last
        if gap < self.interval:
            time.sleep(self.interval - gap)
        self._last = time.monotonic()


def get_json(session: requests.Session, url: str, *, params: dict | None = None, limiter: RateLimiter | None = None,
             retries: int = 4, timeout: float = 30.0, label: str = "") -> object:
    """GET with polite retry on 429/5xx. Never logs query params (they may hold keys)."""
    delay = 5.0
    for attempt in range(retries + 1):
        if limiter:
            limiter.wait()
        resp = session.get(url, params=params, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            log.warning("vendor %s returned %s for %s, retrying in %.0fs", label or "http", resp.status_code,
                        url.split("?")[0], delay)
            time.sleep(delay)
            delay = min(delay * 2, 120)
            continue
        if resp.status_code == 404:
            return None
        if resp.status_code == 403:
            # Massive's free plan answers 403 for a session that is not out yet (before midnight ET);
            # treat it as "no data yet" so the run ends as incomplete instead of crashing
            log.warning("vendor %s returned 403 for %s (not available on this plan yet, or the key is wrong)",
                        label or "http", url.split("?")[0])
            return None
        resp.raise_for_status()
    return None

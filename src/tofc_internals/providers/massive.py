"""Massive (formerly Polygon.io) grouped daily bars: one request per session for the whole US tape.

Free tier: 5 requests/minute, and official EOD often lands after midnight ET.
`adjusted=true` gives split-adjusted closes.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import requests

from ..calendar import sessions
from .http import RateLimiter, get_json


def massive_symbol(ticker: str) -> str:
    return ticker.replace("-", ".")


class MassiveProvider:
    name = "massive"
    grouped = True   # one request per session returns every ticker
    BASE = "https://api.massive.com/v2/aggs/grouped/locale/us/market/stocks/{d}"

    def __init__(self, api_key: str, per_minute: float = 5, base: str | None = None):
        self._key = api_key
        self._http = requests.Session()
        self._limit = RateLimiter(per_minute)
        if base:
            self.BASE = base

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        want = {massive_symbol(t): t for t in tickers}
        rows = {}
        for d in sessions(start, end):
            data = get_json(self._http, self.BASE.format(d=d.isoformat()), limiter=self._limit, label="massive",
                            params={"adjusted": "true", "apiKey": self._key})
            results = (data or {}).get("results") or []
            row = {want[r["T"]]: r.get("c") for r in results if r.get("T") in want}
            if row:
                rows[d] = row
        return pd.DataFrame.from_dict(rows, orient="index").reindex(columns=tickers).sort_index()

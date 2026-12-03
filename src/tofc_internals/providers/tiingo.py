"""Tiingo end-of-day prices. Production path (needs a display licence to show members)."""
from __future__ import annotations

from datetime import date

import pandas as pd
import requests

from .http import RateLimiter, get_json


def tiingo_symbol(ticker: str) -> str:
    return ticker.replace(".", "-").lower()


class TiingoProvider:
    name = "tiingo"
    BASE = "https://api.tiingo.com/tiingo/daily/{sym}/prices"

    def __init__(self, api_key: str, per_minute: float = 50):
        self._key = api_key
        self._http = requests.Session()
        self._http.headers.update({"Content-Type": "application/json", "Authorization": f"Token {api_key}"})
        self._limit = RateLimiter(per_minute)

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        cols = {}
        for t in tickers:
            data = get_json(self._http, self.BASE.format(sym=tiingo_symbol(t)), limiter=self._limit, label="tiingo",
                            params={"startDate": start.isoformat(), "endDate": end.isoformat(),
                                    "resampleFreq": "daily", "columns": "date,adjClose"})
            if not data:
                continue
            s = pd.Series({pd.Timestamp(r["date"]).date(): r.get("adjClose") for r in data}, dtype="float64")
            cols[t] = s
        return pd.DataFrame(cols).sort_index()

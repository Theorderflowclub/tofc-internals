"""On-disk bar cache (SQLite), keyed by vendor + ticker + date.

Reruns only fetch what is missing, and a vendor outage never wipes history:
rows are only ever inserted or replaced, never deleted.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import date
from pathlib import Path

import pandas as pd

from ..calendar import sessions

log = logging.getLogger("tofc_internals")


class BarCache:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path))
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS bars (vendor TEXT, ticker TEXT, d TEXT, close REAL,
                                             PRIMARY KEY (vendor, ticker, d));
            CREATE TABLE IF NOT EXISTS fetched (vendor TEXT, ticker TEXT, lo TEXT, hi TEXT,
                                                PRIMARY KEY (vendor, ticker));
            """
        )

    def load(self, vendor: str, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        q = "SELECT ticker, d, close FROM bars WHERE vendor=? AND d BETWEEN ? AND ?"
        rows = self.db.execute(q, (vendor, start.isoformat(), end.isoformat())).fetchall()
        want = set(tickers)
        df = pd.DataFrame([r for r in rows if r[0] in want], columns=["ticker", "d", "close"])
        if df.empty:
            return pd.DataFrame(columns=tickers, dtype="float64")
        df["d"] = pd.to_datetime(df["d"]).dt.date
        return df.pivot(index="d", columns="ticker", values="close").reindex(columns=tickers).sort_index()

    def fetched_range(self, vendor: str) -> dict[str, tuple[date, date]]:
        rows = self.db.execute("SELECT ticker, lo, hi FROM fetched WHERE vendor=?", (vendor,)).fetchall()
        return {t: (date.fromisoformat(lo), date.fromisoformat(hi)) for t, lo, hi in rows}

    def store(self, vendor: str, frame: pd.DataFrame, tickers: list[str], start: date, end: date) -> int:
        n = 0
        with self.db:
            for t in frame.columns:
                s = frame[t].dropna()
                self.db.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?)",
                                    [(vendor, t, d.isoformat(), float(v)) for d, v in s.items()])
                n += len(s)
            known = self.fetched_range(vendor)
            for t in tickers:
                lo, hi = known.get(t, (start, end))
                self.db.execute("INSERT OR REPLACE INTO fetched VALUES (?,?,?,?)",
                                (vendor, t, min(lo, start).isoformat(), max(hi, end).isoformat()))
        return n


class CachedProvider:
    """Wraps a PriceProvider with the SQLite cache. Always re-fetches the last
    `refresh_tail` sessions so late vendor corrections are picked up."""

    def __init__(self, inner, cache: BarCache, refresh_tail: int = 2):
        self.inner = inner
        self.name = inner.name
        self.cache = cache
        self.refresh_tail = refresh_tail

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        sess = sessions(start, end)
        tail_start = sess[-self.refresh_tail] if len(sess) >= self.refresh_tail else start
        known = self.cache.fetched_range(self.name)
        grouped = getattr(self.inner, "grouped", False) and bool(known)
        # only tickers still in the universe count: a removed index member keeps an old date
        tail_from = min([known[t][1] for t in tickers if t in known] + [tail_start]) if grouped else None
        groups: dict[date, list[str]] = {}
        for t in tickers:
            lo, hi = known.get(t, (None, None))
            if grouped:
                # per-session vendors (Massive): every request already covers the whole tape, so a new
                # index member starts from the next sessions instead of forcing a full re-download
                from_day = tail_from
            else:
                from_day = start if lo is None or lo > start else min(hi, tail_start)
            groups.setdefault(from_day, []).append(t)
        for from_day, need in sorted(groups.items()):
            log.info("fetching %d tickers from %s for %s..%s", len(need), self.name, from_day, end)
            fresh = self.inner.daily_closes(need, from_day, end)
            self.cache.store(self.name, fresh, need, from_day, end)
        return self.cache.load(self.name, tickers, start, end)

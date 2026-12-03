"""Deterministic synthetic prices for tests, CI dry-runs and UI work. No network.

The panel is built so the demo tells the breadth-divergence story: in Oct 2026
most names slide below their averages while QQQ, carried by a handful of
mega caps, keeps making highs. These are sample numbers, not market data.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from ..calendar import sessions
from ..constituents import SECTORS, fixture_universes

PANEL_START = date(2024, 6, 3)
PANEL_END = date(2026, 12, 31)
DIVERGENCE = (date(2026, 10, 5), date(2026, 11, 6))
GAP_DAY = date(2026, 3, 11)          # a day with a vendor gap in Utilities (low coverage -> null)
LATE_LISTINGS = {"NQX01": date(2026, 9, 1), "NQX02": date(2026, 10, 15), "NQX03": date(2026, 11, 20)}


class FixtureProvider:
    name = "fixture"

    def __init__(self, seed: int = 7, as_of: date = date(2026, 12, 2)):
        self.seed = seed
        self.as_of = as_of
        self._panel: pd.DataFrame | None = None

    def panel(self) -> pd.DataFrame:
        if self._panel is not None:
            return self._panel
        rng = np.random.default_rng(self.seed)
        days = sessions(PANEL_START, PANEL_END)
        n = len(days)
        t = np.arange(n)
        idx = pd.Index(days)
        uni = fixture_universes(self.as_of)

        in_div = np.array([DIVERGENCE[0] <= d <= DIVERGENCE[1] for d in days])
        market = rng.normal(0.0005, 0.008, n)
        market[in_div] -= 0.0026
        rets: dict[str, np.ndarray] = {}
        sector_of: dict[str, str] = {}
        for k, (label, etf, _) in enumerate(SECTORS):
            phase = k * 2 * np.pi / len(SECTORS)
            drift = 0.0011 * np.sin(2 * np.pi * t / 140 + phase) + 0.0005 * np.sin(2 * np.pi * t / 47 + 2 * phase)
            sector = drift + rng.normal(0, 0.005, n)
            for tk in uni.members[label]:
                beta = rng.uniform(0.75, 1.3)
                rets[tk] = beta * market + sector + rng.normal(0, 0.013, n)
                sector_of[tk] = label
        for tk in LATE_LISTINGS:
            rets[tk] = market + rng.normal(0.0004, 0.015, n)

        frame = pd.DataFrame(rets, index=idx)
        closes = 40 * np.exp(frame.cumsum()) * rng.uniform(0.5, 6, frame.shape[1])

        for label, etf, _ in SECTORS:
            cols = uni.members[label]
            closes[etf] = 50 * np.exp(frame[cols].mean(axis=1).cumsum())
        sp_cols = [tk for tk in sector_of]
        closes["SPY"] = 450 * np.exp(frame[sp_cols].mean(axis=1).cumsum())
        ndx_ret = frame[uni.members["Nasdaq-100"]].mean(axis=1).to_numpy().copy()
        ndx_ret[in_div] += 0.0062                        # mega-cap leadership
        closes["QQQ"] = 380 * np.exp(np.cumsum(ndx_ret + 0.0007))

        names = [c for c in closes.columns if c not in ("SPY", "QQQ") and not c.startswith("XL")]
        holes = rng.random((n, len(names))) < 0.003     # sporadic halts / missing prints
        vals = closes[names].to_numpy(copy=True)
        vals[holes] = np.nan
        closes[names] = vals
        if GAP_DAY in closes.index:
            utes = uni.members["Utilities"]
            closes.loc[GAP_DAY, utes[: int(len(utes) * 0.3)]] = np.nan
        for tk, listed in LATE_LISTINGS.items():
            closes.loc[closes.index < listed, tk] = np.nan
        self._panel = closes.round(4)
        return self._panel

    def daily_closes(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        p = self.panel()
        end = min(end, self.as_of)
        sub = p.loc[(p.index >= start) & (p.index <= end)]
        return sub.reindex(columns=tickers)

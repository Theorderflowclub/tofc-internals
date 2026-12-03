"""Open relative-strength rotation approximation (method "open_zscore_approx_v1").

    RS_t       = 100 * ln(P_t / P_benchmark_t)
    Strength_t = SMA_3( 100 + z(RS, 10) )
    Momentum_t = SMA_3( 100 + z(Strength_t - Strength_{t-5}, 10) )
    z(x, n)    = (x - rolling_mean_n(x)) / rolling_stdev_n(x)

A zero rolling stdev leaves that session undefined (the trail breaks).
Open relative-strength approximation, not an official Relative Rotation Graph.
It will not match any commercial charting package and does not claim to.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

Z_WINDOW = 10
SMOOTH = 3
MOMENTUM_LAG = 5
TRAIL = 10
WARMUP_SESSIONS = Z_WINDOW + SMOOTH + MOMENTUM_LAG + Z_WINDOW + SMOOTH  # ~41 sessions before first point

QUADRANTS = ("Leading", "Weakening", "Lagging", "Improving")


def zscore(x: pd.Series, n: int = Z_WINDOW) -> pd.Series:
    mean = x.rolling(n, min_periods=n).mean()
    sd = x.rolling(n, min_periods=n).std(ddof=0)
    sd = sd.where(sd > 1e-12)
    return (x - mean) / sd


def rotation_for(price: pd.Series, benchmark: pd.Series) -> pd.DataFrame:
    rs = 100.0 * np.log(price / benchmark)
    z_rs = zscore(rs)
    strength = (100.0 + z_rs).rolling(SMOOTH, min_periods=SMOOTH).mean()
    dstr = strength - strength.shift(MOMENTUM_LAG)
    momentum = (100.0 + zscore(dstr)).rolling(SMOOTH, min_periods=SMOOTH).mean()
    out = pd.DataFrame({"strength": strength, "momentum": momentum})
    out[out.isna().any(axis=1)] = np.nan
    return out


def quadrant(strength: float, momentum: float) -> str:
    if strength >= 100 and momentum >= 100:
        return "Leading"
    if strength >= 100:
        return "Weakening"
    if momentum < 100:
        return "Lagging"
    return "Improving"


def trail(points: pd.DataFrame, end_pos: int, length: int = TRAIL) -> pd.DataFrame:
    """The last <= `length` consecutive defined points ending at row `end_pos`."""
    rows = []
    for i in range(end_pos, max(-1, end_pos - length), -1):
        r = points.iloc[i]
        if r.isna().any():
            break
        rows.append(r)
    return pd.DataFrame(rows[::-1])


def rotation_table(closes: pd.DataFrame, etfs: list[str], benchmark: str) -> dict[str, pd.DataFrame]:
    b = closes[benchmark]
    return {etf: rotation_for(closes[etf], b) for etf in etfs if etf in closes}

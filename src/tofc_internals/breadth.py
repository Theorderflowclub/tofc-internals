"""Breadth: share of a universe trading strictly above its n-session SMA.

    SMA_n(i, t)   = mean of the last n NYSE sessions of adj close for i, ending at t
    valid(i, t)   = i has an adj close at t AND a defined SMA_n(i, t)
    breadth(U, t) = 100 * count(valid and close > SMA_n) / count(valid)

Equal weight. Missing names drop out of numerator and denominator. Cells with
coverage (valid / membership size) below MIN_COVERAGE are null.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

MIN_COVERAGE = 0.80


@dataclass
class BreadthSeries:
    pct: pd.Series        # float or NaN (null)
    coverage: pd.Series   # valid / membership size
    valid: pd.Series      # count of valid names
    size: int


SMA_MIN_FILL = 0.90   # an isolated missing print inside the window does not void the SMA


def sma(closes: pd.DataFrame, n: int, min_fill: float = SMA_MIN_FILL) -> pd.DataFrame:
    """Mean of the closes in the last n NYSE sessions ending at t.

    Defined only when the name has at least n sessions of history (counted from
    its first print) and at least `min_fill` of the window is present.
    """
    need = max(1, int(np.ceil(n * min_fill)))
    avg = closes.rolling(n, min_periods=need).mean()
    history = closes.notna().cumsum().gt(0).cumsum()
    return avg.where(history >= n)


def breadth_for(closes: pd.DataFrame, members: list[str], n: int, min_coverage: float = MIN_COVERAGE) -> BreadthSeries:
    px = closes.reindex(columns=members)
    avg = sma(px, n)
    valid = px.notna() & avg.notna()
    above = valid & (px > avg)
    n_valid = valid.sum(axis=1)
    size = len(members)
    coverage = n_valid / size if size else pd.Series(0.0, index=px.index)
    pct = 100.0 * above.sum(axis=1) / n_valid.replace(0, np.nan)
    pct = pct.where(coverage >= min_coverage)
    return BreadthSeries(pct=pct.round(1), coverage=coverage.round(3), valid=n_valid.astype(int), size=size)


def breadth_table(closes: pd.DataFrame, universes: dict[str, list[str]], n: int,
                  min_coverage: float = MIN_COVERAGE) -> dict[str, BreadthSeries]:
    return {label: breadth_for(closes, members, n, min_coverage) for label, members in universes.items()}


def to_json_list(s: pd.Series) -> list:
    return [None if pd.isna(v) else float(v) for v in s.tolist()]

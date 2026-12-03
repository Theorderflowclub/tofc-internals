"""Acceptance 3: rotation quadrants, zero-stdev breaks, trail length."""
import numpy as np
import pandas as pd

from tofc_internals.rotation import TRAIL, quadrant, rotation_for, trail


def _series(rs_path, seed=1):
    rng = np.random.default_rng(seed)
    n = len(rs_path)
    bench = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.008, n))))
    price = bench * np.exp(np.asarray(rs_path) / 100.0)
    return price, bench


def test_rising_rs_lands_in_leading_or_improving():
    t = np.arange(120)
    rs = 0.002 * t ** 2 + np.random.default_rng(3).normal(0, 0.05, 120)   # accelerating relative strength
    p, b = _series(rs)
    out = rotation_for(p, b).dropna()
    last = out.iloc[-1]
    assert quadrant(last.strength, last.momentum) in ("Leading", "Improving")
    assert last.strength > 100 and last.momentum > 100


def test_falling_rs_lands_in_lagging_or_weakening():
    t = np.arange(120)
    rs = -0.002 * t ** 2 + np.random.default_rng(4).normal(0, 0.05, 120)
    p, b = _series(rs)
    last = rotation_for(p, b).dropna().iloc[-1]
    assert quadrant(last.strength, last.momentum) in ("Lagging", "Weakening")


def test_zero_stdev_sessions_are_skipped():
    rs = np.r_[np.zeros(40), np.linspace(0, 3, 40)]      # flat ratio, then rising
    bench = pd.Series(np.full(80, 100.0))
    price = bench * np.exp(rs / 100.0)
    out = rotation_for(price, bench)
    assert out.iloc[:40].isna().all().all()                 # rolling stdev 0 -> undefined
    assert out.iloc[-1].notna().all()


def test_trails_never_exceed_ten_and_break_on_gaps():
    t = np.arange(90)
    p, b = _series(0.5 * np.sin(t / 6) + 0.01 * t)
    out = rotation_for(p, b)
    for pos in range(len(out)):
        tr = trail(out, pos)
        assert len(tr) <= TRAIL
        assert not tr.isna().any().any()
    first = out["strength"].first_valid_index()
    assert len(trail(out, first + 2)) == 3                 # short history -> shorter trail
    out.iloc[60] = np.nan
    assert len(trail(out, 63)) == 3                         # trail breaks at the gap


def test_quadrant_names():
    assert quadrant(101, 101) == "Leading"
    assert quadrant(101, 99) == "Weakening"
    assert quadrant(99, 99) == "Lagging"
    assert quadrant(99, 101) == "Improving"

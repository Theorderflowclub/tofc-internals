"""Acceptance 1: SMA and breadth on 25 synthetic sessions."""
import numpy as np
import pandas as pd
import pytest

from tofc_internals.breadth import breadth_for, sma

N = 20


@pytest.fixture
def closes():
    t = np.arange(1, 26, dtype=float)            # 25 sessions
    df = pd.DataFrame({
        "UP": t,                                 # always above its SMA once defined
        "DOWN": 100 - t,                         # always below
        "FLAT": np.full(25, 50.0),               # equal to SMA -> not counted (strict >)
        "GAP": t.copy(),                         # missing on session 24 only
        "LATE": t.copy(),                        # missing on session 22 only
    }, index=pd.RangeIndex(25))
    df.loc[24, "GAP"] = np.nan
    df.loc[22, ["GAP", "LATE"]] = np.nan
    return df


def test_sma_needs_full_history(closes):
    s = sma(closes[["UP"]], N)["UP"]
    assert s.iloc[:19].isna().all()
    assert s.iloc[19] == pytest.approx(np.mean(np.arange(1, 21)))
    assert s.iloc[24] == pytest.approx(np.mean(np.arange(6, 26)))


def test_known_closes_give_expected_pct(closes):
    b = breadth_for(closes, list(closes.columns), N)
    # session 19: UP, GAP, LATE above; DOWN below; FLAT equal -> 3 / 5
    assert b.pct.iloc[19] == 60.0
    assert b.valid.iloc[19] == 5 and b.coverage.iloc[19] == 1.0


def test_missing_name_excluded_from_both_sides(closes):
    b = breadth_for(closes, list(closes.columns), N)
    # session 24: GAP missing -> UP and LATE above, DOWN below, FLAT equal: 2 of 4 valid
    assert b.valid.iloc[24] == 4
    assert b.pct.iloc[24] == 50.0
    above = sum(closes.loc[24, c] > sma(closes[[c]], N)[c].iloc[24] for c in ["UP", "DOWN", "FLAT", "LATE"])
    assert b.pct.iloc[24] == round(100 * above / 4, 1)


def test_low_coverage_becomes_null(closes):
    b = breadth_for(closes, list(closes.columns), N)
    # session 22: two of five missing -> coverage 0.6 < 0.8
    assert b.coverage.iloc[22] == 0.6
    assert np.isnan(b.pct.iloc[22])


def test_no_history_is_null_not_zero(closes):
    b = breadth_for(closes, list(closes.columns), N)
    assert b.pct.iloc[:19].isna().all()
    assert (b.coverage.iloc[:19] == 0).all()


def test_name_with_short_history_dropped():
    idx = pd.RangeIndex(30)
    df = pd.DataFrame({"OLD": np.arange(30.0) + 1, "NEW": np.r_[np.full(15, np.nan), np.arange(15.0) + 1]}, index=idx)
    b = breadth_for(df, ["OLD", "NEW"], N, min_coverage=0.5)
    assert b.valid.iloc[29] == 1                 # NEW has 15 sessions < 20 -> excluded

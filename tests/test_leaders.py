from datetime import date, timedelta

import numpy as np
import pandas as pd

from tofc_internals.leaders import build, fix_splits, jumps, pack


def frame():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(10)]
    return pd.DataFrame({"AAA": [100, 101, 102, 103, 104, 52, 53, 52, 54, 55.],      # 2-for-1 on day 5
                         "BBB": [100, 100, 100, 100, 100, 55, 55, 55, 55, 55.],      # a real crash
                         "CCC": [10, 11, 10, 11, 12, 12, 13, 12, 13, 14.],
                         "NEW": [np.nan] * 4 + [20, 21, 22, 23, 24, 25.]}, index=days)


def test_split_is_adjusted_and_crash_is_kept():
    f = frame()
    ask = lambda t: [(f.index[5], 0.5)] if t == "AAA" else []
    out, adj, drop = fix_splits(f, ask)
    assert adj == ["AAA"] and drop == []
    assert not jumps(out["AAA"]) and out["AAA"].iloc[0] == 50
    assert out["BBB"].equals(f["BBB"])


def test_unknown_jump_is_left_out():
    _, adj, drop = fix_splits(frame(), lambda t: None)
    assert adj == [] and drop == ["AAA", "BBB"]


def test_pack_round_trip_and_late_listing():
    f = frame()
    v = np.cumsum(pack(f["CCC"]))
    assert v[0] == 10000 and abs(v[-1] - 14000) <= 1
    d = build(f.assign(QQQ=f["CCC"], SPY=f["CCC"]), ["CCC", "NEW"], {"Technology": ["CCC", "BBB"]}, {"CCC": "C Corp"}, f.index[-1])
    assert d["stocks"]["NEW"]["k"] == 4 and len(d["stocks"]["NEW"]["v"]) == 6
    assert d["groups"] == {"ndx": ["CCC", "NEW"], "spx": ["BBB", "CCC"]} and d["stocks"]["NEW"]["s"] == -1


def test_reused_ticker_is_cut_and_real_jump_is_kept():
    f = frame()
    f["OLD"] = [10, 10, 10, 10, 10, 136, 137, 138, 139, 140.]      # another security before day 5
    f["IPO"] = [22, 22, 22, 22, 22, 50, 51, 52, 53, 54.]           # listed on day 5
    f["MRN"] = [63, 63, 63, 63, 63, 174, 170, 171, 172, 173.]      # a real +177%
    out, _, _ = fix_splits(f[["OLD", "IPO", "MRN"]], lambda t: [], lambda t: [f.index[5]] if t == "IPO" else [])
    assert out["OLD"].first_valid_index() == f.index[5] and out["IPO"].first_valid_index() == f.index[5]
    assert out["MRN"].equals(f["MRN"])

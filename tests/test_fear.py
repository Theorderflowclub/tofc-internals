import json
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tofc_internals import calendar as cal
from tofc_internals import fear

ASOF = date(2026, 12, 4)
NOW = datetime(2026, 12, 7, 7, 0, tzinfo=cal.NY)
REF = json.loads((Path(__file__).parent / "fixtures" / "fear_reference.json").read_text())


def sessions(n=520, end=ASOF):
    return cal.sessions(end - timedelta(days=int(n * 1.6)), end)[-n:]


def bars(seed, n=520, drift=0.0003, vol=0.012, end=ASOF):
    rng = np.random.default_rng(seed)
    idx = sessions(n, end)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, vol, len(idx))))
    return pd.DataFrame({"open": c, "high": c * 1.006, "low": c * 0.994, "close": c}, index=idx)


def volser(seed, level, n=2600, end=ASOF):
    rng = np.random.default_rng(seed)
    idx = sessions(n, end)
    return pd.Series(np.abs(level + np.cumsum(rng.normal(0, 0.3, len(idx)))) + 5, index=idx)


def chain(seed, day=ASOF):
    rng = np.random.default_rng(seed)
    rows = []
    exp = (ASOF + timedelta(days=30)).strftime("%y%m%d")
    for k, dl in [("P", -0.25), ("C", 0.25), ("P", -0.5), ("C", 0.5)]:
        rows.append({"option": f"XLK{exp}{k}{15000000:08d}", "delta": dl, "iv": 0.2 + (0.05 if k == "P" else 0) + rng.normal(0, 0.01),
                     "volume": float(rng.integers(300, 3000))})
    return {"timestamp": f"{day.isoformat()} 16:15:00", "data": {"options": rows}}


def inputs(stale_chain=False, no_vol=False, no_stocks=False):
    etf = {s: bars(i) for i, s in enumerate(["SPY", "QQQ"] + [x[2] for x in fear.SECTORS])}
    vol = {k: volser(i + 50, lvl) for i, (k, lvl) in enumerate([("VIX", 18), ("VXN", 22), ("VVIX", 95), ("VIX9D", 17), ("VIX3M", 20), ("SKEW", 145)])}
    if no_vol:
        vol = {k: None for k in vol}
    quotes = {x[2]: {"iv30": 21.5, "last_trade_time": f"{ASOF.isoformat()}T16:00:00"} for x in fear.SECTORS}
    day = ASOF - timedelta(days=10) if stale_chain else ASOF
    chains = {s: chain(i, day) for i, s in enumerate(["QQQ"] + [x[2] for x in fear.SECTORS])}
    tick = [f"S{i:03d}" for i in range(120)]
    stocks = None if no_stocks else pd.DataFrame({t: bars(200 + i, n=140)["close"] for i, t in enumerate(tick)})
    members = {"sp500": tick, "ndx": tick[:100], "semis": tick[:25]}
    for _, _, _, _, uni in fear.SECTORS:
        members.setdefault(uni, tick[:40])
    return etf, vol, quotes, chains, stocks, members, bars(9, n=2600)


def test_pct_rank():
    assert fear.pct_rank(list(range(100)), 50) == pytest.approx(50.5)
    assert fear.pct_rank([1, 2], 3) is None  # too short


def test_shape_matches_reference():
    doc = fear.build(ASOF, NOW, *inputs())
    for k in REF:
        if k not in ("runtime_s",):
            assert k in doc, k
    assert doc["order"] == REF["order"]
    assert set(doc["gauges"]) == set(REF["gauges"])
    for gid, g in REF["gauges"].items():
        mine = doc["gauges"][gid]
        assert set(g) <= set(mine) | {"nq_focus"}, gid
        assert [c["key"] for c in sorted(mine["components"], key=lambda c: c["key"])] == \
               [c["key"] for c in sorted(g["components"], key=lambda c: c["key"])], gid
        assert sum(c["weight"] for c in mine["components"]) == sum(c["weight"] for c in g["components"])
        assert set(g["components"][0]) == set(mine["components"][0])
    assert [b["id"] for b in doc["nq"]["blend"]] == [b["id"] for b in REF["nq"]["blend"]]
    assert set(REF["evidence"]) <= set(doc["evidence"])
    json.dumps(doc, allow_nan=False)


def test_scores_in_range_and_labels():
    doc = fear.build(ASOF, NOW, *inputs())
    assert doc["data_status"] == "ok" and doc["nq"]["score"] is not None
    for g in doc["gauges"].values():
        assert g["score"] is not None and 0 <= g["score"] <= 100
        assert g["label"] == fear.label_for(g["score"])
        for c in g["components"]:
            if c["score"] is not None:
                assert 0 <= c["score"] <= 100, (g["id"], c)
    assert len(doc["what_it_means"]) >= 3


def test_validity_next_session_1930():
    doc = fear.build(ASOF, NOW, *inputs())
    assert doc["as_of_session"] == "2026-12-04"
    assert doc["valid_until_et"] == "Mon Dec 7 19:30 ET"
    assert datetime.fromtimestamp(doc["valid_until_epoch"], cal.NY) == datetime(2026, 12, 7, 19, 30, tzinfo=cal.NY)


def test_stale_chain_dropped_reweights():
    doc = fear.build(ASOF, NOW, *inputs(stale_chain=True))
    g = doc["gauges"]["tech"]
    opt = [c for c in g["components"] if c["key"] == "opt"][0]
    assert opt["score"] is None and g["coverage"] == 95 and g["confidence"] == "reduced"
    assert any("option chain stale" in n for n in doc["data_notes"])


def test_fail_closed_under_70():
    doc = fear.build(ASOF, NOW, *inputs(no_vol=True, no_stocks=True))
    m = doc["gauges"]["market"]   # loses vix, term, vvix, skew, breadth -> 25% left
    assert m["score"] is None and m["label"] is None and m["coverage"] < 70


def test_stale_etf_bar_dropped():
    etf, vol, quotes, chains, stocks, members, q10 = inputs()
    etf["XLE"] = etf["XLE"].iloc[:-1]
    doc = fear.build(ASOF, NOW, etf, vol, quotes, chains, stocks, members, q10)
    assert any(n.startswith("XLE: last bar") for n in doc["data_notes"])


def test_chain_stats_skew_and_pc():
    st = fear.chain_stats(chain(1), ASOF)
    assert st["day"] == ASOF and st["pc"] > 0 and st["skew"] is not None


def test_reference_rules_identical():
    assert fear.RULES["weights"] == REF["rules"]["weights"]
    assert fear.RULES["labels"] == REF["rules"]["labels"]


def test_late_yahoo_bar_is_taken_from_the_cboe_quote_of_that_session():
    prev = sessions(3)[-2]
    df = bars(1, n=50, end=prev)
    q = {"last_trade_time": f"{ASOF}T16:00:00", "open": 10, "high": 12, "low": 9, "close": 11, "current_price": 11}
    got = fear.fill_last_bar(df, q, ASOF)
    assert got.index[-1] == ASOF and list(got.iloc[-1]) == [10, 12, 9, 11] and len(got) == 51
    assert len(fear.fill_last_bar(df, {**q, "last_trade_time": f"{prev}T16:00:00"}, ASOF)) == 50   # quote of another day
    assert len(fear.fill_last_bar(df, {**q, "high": None}, ASOF)) == 50                            # incomplete quote
    assert len(fear.fill_last_bar(bars(1, n=50, end=sessions(5)[-4]), q, ASOF)) == 50              # a gap is missing data
    assert len(fear.fill_last_bar(df, None, ASOF)) == 50

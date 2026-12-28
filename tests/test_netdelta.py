"""Dealer net delta through the day: the parts add up, the direction is right, a restart keeps going."""
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from tofc_internals import calendar as cal, netdelta as nd

DAY = date(2026, 12, 21)


def chain(S, iv=0.2, calls=100, puts=100, root="NDXP", step=50, around=22000):
    opts = []
    for d in (0, 4, 7, 11, 30, 32):
        e = DAY + timedelta(days=d)
        for i in range(-40, 41):
            k = around + i * step
            for cp, oi in (("C", calls), ("P", puts)):
                opts.append({"option": f"{root}{e:%y%m%d}{cp}{int(k * 1000):08d}", "iv": iv, "bid": 1.0, "ask": 1.1, "open_interest": oi})
    return {"data": {"current_price": S, "options": opts}}


def at(h, m):
    return datetime(2026, 12, 21, h, m, tzinfo=cal.NY)


def run(seq, forget=False):
    nd.PREV.clear()
    day = {"date": DAY.isoformat(), "snaps": []}
    for t, doc in seq:
        if forget:
            nd.PREV.clear()
        day["snaps"].append(nd.snapshot("NQ", (doc, None), t, 1.002, day))
    return day


def total(b, q=0.007):
    return float(nd._contracts(b, 1 / 20.0, q).sum())


def test_parts_add_up_to_the_change():
    docs = [(at(10, 0), chain(22000, .2, 150, 60)), (at(10, 5), chain(22060, .195, 150, 60)), (at(12, 0), chain(21900, .22, 150, 60))]
    day = run(docs)
    b0, b2 = nd.book(docs[0][1], "NDX", docs[0][0]), nd.book(docs[2][1], "NDX", docs[2][0])
    assert sum(day["snaps"][-1]["a"]["c"]) == pytest.approx(total(b2) - total(b0), abs=.5)
    assert day["snaps"][0]["a"]["c"] == [0, 0, 0]


def test_owned_calls_get_too_long_when_price_rises_and_sold_puts_too_short_when_it_falls():
    up = run([(at(10, 0), chain(22000, calls=100, puts=0)), (at(10, 5), chain(22100, calls=100, puts=0))])["snaps"][-1]["a"]
    dn = run([(at(10, 0), chain(22000, calls=0, puts=100)), (at(10, 5), chain(21900, calls=0, puts=100))])["snaps"][-1]["a"]
    assert up["c"][0] > 0 and up["g"] > 0 and up["m"][-1] > 0 > up["m"][0]      # own calls: rise -> sell
    assert dn["c"][0] > 0 and dn["g"] < 0                                         # sold puts: fall -> sell too


def test_unit_one_deep_call_is_five_nq():
    e = DAY + timedelta(days=7)
    doc = chain(22000, calls=0, puts=0)
    doc["data"]["options"].append({"option": f"NDXP{e:%y%m%d}C{15000 * 1000:08d}", "iv": .2, "bid": 1, "ask": 1.1, "open_interest": 1})
    assert total(nd.book(doc, "NDX", at(10, 0))) == pytest.approx(5, abs=.01)     # $100 a point against $20 a point


def test_gamma_agrees_with_the_curve():
    s = run([(at(10, 0), chain(22000, calls=200, puts=50))])["snaps"][0]
    assert s["a"]["m"][12] == 0
    assert s["a"]["m"][13] == pytest.approx(s["a"]["g"] * s["f"] * .0025, rel=.05)


def test_a_new_run_continues_close_to_the_exact_answer():
    docs = [(at(10, 0), chain(22000, .2, 150, 60)), (at(10, 5), chain(22030, .2, 150, 60)), (at(10, 10), chain(22010, .202, 150, 60))]
    a, b = run(docs)["snaps"][-1]["a"]["c"], run(docs, forget=True)["snaps"][-1]["a"]["c"]
    assert sum(a) == pytest.approx(sum(b), abs=max(3, abs(sum(a)) * .25))


def test_volatility_same_strike_and_at_the_money():
    a, b = chain(22000), chain(22100)
    for o in b["data"]["options"]:
        k = int(o["option"][-8:]) / 1000
        o["iv"] = .2 - (k - 22000) * 1e-5
    s = run([(at(10, 0), a), (at(10, 5), b)])["snaps"][-1]
    assert s["iv"] == [19.9, 20.0, 19.9, 20.0]


def test_file_without_quotes_is_not_used():
    d = chain(22000)
    for o in d["data"]["options"]:
        o["bid"] = 0
    assert nd.book(d, "NDX", at(10, 0)) is None


def test_record_skips_the_same_file(tmp_path):
    nd.PREV.clear()
    got = {}
    load = lambda f: got.get(f)
    for asof, t in (("a", at(10, 0)), ("a", at(10, 5)), ("b", at(10, 10))):
        got[f"hedge/NQ_{DAY}.json"] = nd.record("NQ", (chain(22000), None), DAY, t, 1.0, asof, tmp_path, False, load, None)
    assert len(got[f"hedge/NQ_{DAY}.json"]["snaps"]) == 2


def test_a_gap_between_puts_and_calls_is_not_volatility_drift():
    def doc(S):
        d = chain(S)
        for o in d["data"]["options"]:
            o["iv"] = .2 + (.01 if "P" in o["option"][-9:] else -.01)
        return d
    s = run([(at(10, 0), doc(22010)), (at(10, 5), doc(21980)), (at(10, 10), doc(22070))])["snaps"]
    assert all(v == pytest.approx(20, abs=.12) for x in s for v in x["iv"])       # the price goes through 22,000 both ways

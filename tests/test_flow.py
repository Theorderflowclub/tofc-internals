"""Options heatmap: volume between readings, premium, side, a restart; and the dark flow file."""
from datetime import date, timedelta

from test_netdelta import DAY, at, chain
from tofc_internals import dark, flow, netdelta as nd

E1 = DAY + timedelta(days=7)
CALL, PUT, TODAY = f"NDXP{E1:%y%m%d}C22100000", f"NDXP{E1:%y%m%d}P21900000", f"NDXP{DAY:%y%m%d}C22050000"


def doc(vols, when, S=22000):
    d = chain(S)
    for o in d["data"]["options"]:
        o.update(bid=9.0, ask=11.0)
        name = o["option"].replace("22100000", "22100000")
        if name in vols:
            v, last = vols[name]
            o.update(volume=v, last_trade_price=last, last_trade_time=when)
    return d


def sym(root, d, cp, k):
    return f"{root}{d:%y%m%d}{cp}{k * 1000:08d}"


def go(tmp_path, seq, forget=False):
    nd.PREV.clear(), flow.PREV.clear()
    got = {}
    for i, (t, d) in enumerate(seq):
        if forget:
            nd.PREV.clear(), flow.PREV.clear()
        for m, f in ((nd, "hedge"), (flow, "flow")):
            got[f"{f}/NQ_{DAY}.json"] = m.record("NQ", (d, None), DAY, t, 1.0, str(i), tmp_path, False, got.get, None)
    return got[f"flow/NQ_{DAY}.json"]


C, P, Z = sym("NDXP", E1, "C", 22100), sym("NDXP", E1, "P", 21900), sym("NDXP", DAY, "C", 22050)


def test_premium_and_side(tmp_path):
    day = go(tmp_path, [(at(10, 0), doc({C: (50, 10)}, "2026-12-21T09:50:00")),
                        (at(10, 5), doc({C: (80, 11), P: (10, 9), Z: (5, 10)}, "2026-12-21T10:03:00"))])
    a, b = day["snaps"]
    assert a["p"]["a"] == [0] * 7                                    # the first reading is the starting point
    assert b["p"]["a"][:2] == [35, 10]                               # 30 x $10 + 5 x $10 and 10 x $10, x 100 shares, in thousands
    assert b["p"]["a"][2:4] == [30, -10] and b["p"]["a"][4:6] == [35, 10] and b["p"]["a"][6] == 45
    assert b["p"]["z"][:2] == [5, 0]
    r = round((22100 - b["lo"]) / 25)
    assert b["w"]["a"][r] == 30 and sum(b["w"]["a"]) == 45


def test_an_old_last_trade_gets_no_side(tmp_path):
    day = go(tmp_path, [(at(10, 0), doc({}, "")), (at(10, 5), doc({C: (10, 11)}, "2026-12-21T09:40:00"))])
    assert day["snaps"][1]["p"]["a"][0] == 10 and day["snaps"][1]["p"]["a"][2] == 0 and day["snaps"][1]["p"]["a"][6] == 0


def test_a_new_run_keeps_the_volume_without_a_side(tmp_path):
    day = go(tmp_path, [(at(10, 0), doc({C: (50, 10)}, "x")), (at(10, 5), doc({C: (80, 11)}, "2026-12-21T10:03:00"))], forget=True)
    s = day["snaps"][1]
    assert s["gap"] == 1 and s["p"]["a"][:4] == [30, 0, 0, 0]


def test_plus_and_minus_stay_apart(tmp_path):
    nd.PREV.clear()
    day = nd.record("NQ", (doc({}, ""), None), DAY, at(10, 0), 1.0, "x", tmp_path, False, lambda f: None, None)
    s = flow.record_sides("NQ", DAY, at(10, 0), 1.0, tmp_path, False, lambda f: None, None)["snaps"][0]
    net = day["snaps"][0]["a"]
    r = round((22000 - s["lo"]) / 25)
    for key in "gd":                                                 # equal calls and puts at the price: both sides visible, together about 0
        plus, minus = s[key]["a"][0][r], s[key]["a"][1][r]
        assert plus > 0 > minus and abs(plus + minus) < .15 * plus
    assert all(x >= 0 for k in "gvdc" for x in s[k]["a"][0]) and all(x <= 0 for k in "gvdc" for x in s[k]["a"][1])
    assert abs(sum(s["c"]["a"][0]) + sum(s["c"]["a"][1]) - net["h"]) < 60


def test_dark_flow_builds_and_reuses_days():
    asked = []

    def fetch(d):
        asked.append(d)
        return {s: (100e3, 250e3) for s in dark.SYMS} if d != date(2026, 12, 18) else None
    prices = lambda s: {(date(2026, 6, 1) + timedelta(days=i)).isoformat(): (100.0 + i, 600e3) for i in range(300)}
    a = dark.build(None, date(2026, 12, 21), fetch, prices)
    assert a["days"][-1] == "2026-12-21" and "2026-12-18" not in a["days"] and a["raw"]["QQQ"][-1] == [100, 250] and a["vol"]["SPY"][0] == 600
    asked.clear()
    b = dark.build(a, date(2026, 12, 22), fetch, prices)
    assert date(2026, 12, 22) in asked and date(2026, 12, 17) not in asked and b["days"][-1] == "2026-12-22"


def test_finra_columns():
    assert dark.parse("Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n20261224|QQQ|10.5|1|30|B,Q,N\n20261224|ZZZ|1|1|2|Q\n") == {"QQQ": (10.5, 30.0)}

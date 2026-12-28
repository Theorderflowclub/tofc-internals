from datetime import date, datetime
import json
import math
from tofc_internals import calendar as cal, chains


def doc(spot, expiries, step=25, n=120, iv=0.2):
    o = []
    for e in expiries:
        for i in range(-n, n + 1):
            k = round(spot / step) * step + i * step
            for cp in "CP":
                skew = iv - (k / spot - 1) * 0.8
                itm = (cp == "C") == (k < spot)
                o.append({"option": f"NDXP{e:%y%m%d}{cp}{int(k * 1000):08d}", "iv": skew + (0.3 if itm else 0), "bid": 9.5, "ask": 10,
                          "open_interest": 100 + abs(i)})
    return {"timestamp": "2026-12-28 16:00:00", "data": {"current_price": spot, "options": o}}


def test_snapshot_uses_the_out_of_the_money_side():
    at = datetime(2026, 12, 28, 11, 0, tzinfo=cal.NY)
    ex = [date(2026, 12, 28), date(2026, 12, 29), date(2027, 1, 29)]
    s = chains.compact(doc(27800, ex), "NDX", at, 1.01)
    assert [e["x"][:10] for e in s["e"]] == [d.isoformat() for d in ex]
    assert s["e"][0]["x"].endswith("16:00:00-05:00") and s["f"] == 28078.0
    for e in s["e"]:
        assert 7 <= len(e["k"]) <= chains.STRIKES + 2 and e["k"] == sorted(e["k"]) and len(set(e["k"])) == len(e["k"])
        assert len(e["k"]) == len(e["v"]) == len(e["c"]) == len(e["p"])
        assert all(0.05 < v / 1e4 < 0.45 for v in e["v"])                      # never the in-the-money side
        assert e["v"][0] > e["v"][-1]                                           # puts dearer than calls
    assert len(json.dumps(s)) < 25000


def test_no_bid_wide_spread_and_expired_are_left_out():
    ex = [date(2026, 12, 28), date(2026, 12, 29)]
    d = doc(27800, ex)
    for o in d["data"]["options"][::2]:
        o["bid"] = 0
    late = chains.compact(d, "NDX", datetime(2026, 12, 28, 16, 0, tzinfo=cal.NY), 1.01)
    assert late is None or all(e["x"][:10] != "2026-12-28" for e in late["e"])
    for o in d["data"]["options"]:
        o.update(bid=1, ask=9)
    assert chains.compact(d, "NDX", datetime(2026, 12, 28, 11, 0, tzinfo=cal.NY), 1.01) is None


def test_day_file(tmp_path):
    load = lambda f: json.loads((tmp_path / f).read_text()) if (tmp_path / f).exists() else None
    for m in (0, 5, 5, 10):
        s = chains.compact(doc(27800 + m, [date(2026, 12, 28)]), "NDX", datetime(2026, 12, 28, 11, m, tzinfo=cal.NY), 1.01)
        day = chains.record("NDX", s, date(2026, 12, 28), tmp_path, False, load, None)
    assert [x["t"][14:16] for x in day["snaps"]] == ["00", "05", "10"]
    assert len(json.loads((tmp_path / "chain/NDX_latest.json").read_text())["snaps"]) == 1
    assert chains.close_time(date(2026, 12, 24)).hour == 13 and math.isclose(day["rate"], 0.04)

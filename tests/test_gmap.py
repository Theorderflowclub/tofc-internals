from datetime import date, datetime, time
import numpy as np
from tofc_internals import gmap, calendar as cal


def chain(spot, strikes, call_oi, put_oi, exp="2026-12-10", root="NDX"):
    opts = []
    ymd = exp[2:4] + exp[5:7] + exp[8:10]
    for k, c, p in zip(strikes, call_oi, put_oi):
        kk = f"{int(k*1000):08d}"
        opts.append({"option": f"{root}{ymd}C{kk}", "open_interest": c, "iv": 0.2})
        opts.append({"option": f"{root}{ymd}P{kk}", "open_interest": p, "iv": 0.2})
    return {"timestamp": "2026-12-10 11:00:00", "data": {"current_price": spot, "options": opts}}


def test_signs_king_walls():
    now = datetime(2026, 12, 10, 11, 0, tzinfo=cal.NY)
    ks = np.arange(24000, 26001, 50)
    c = np.where(ks == 25500, 5000, 100)      # big call strike above
    p = np.where(ks == 24500, 8000, 100)      # bigger put strike below
    ix = gmap.parse(chain(25000, ks, c, p, exp="2027-01-08", root="NDXP"), "NDX")
    lo, n, ex, calls, puts, terms = gmap.exposures([(ix, 1.0)], date(2026, 12, 10), now, 1.0, 25000, 25.0, 0.035)
    a = ex["all"]["gex"]
    row = lambda x: int(round((x - lo) / 25))
    assert a[row(25500)] > 0 and a[row(24500)] < 0          # calls +, puts -
    assert ex["d0"]["gex"][row(25500)] == 0 and ex["wk"]["gex"][row(25500)] == 0   # 29 days out: only in "all"
    assert abs(a).argmax() in (row(24500), row(25500))
    assert lo + int(np.argmax(calls)) * 25 == 25500 and lo + int(np.argmax(puts)) * 25 == 24500
    assert np.isfinite(ex["all"]["vex"]).all()


def test_ratio_and_etf_scale():
    now = datetime(2026, 12, 10, 11, 0, tzinfo=cal.NY)
    ks = np.arange(600, 701, 1.0)
    q = gmap.parse(chain(650, ks, np.full(ks.size, 300), np.full(ks.size, 100), root="QQQ"), "")
    # QQQ 650 x 40 = NDX 26000, x ratio 1.01 = NQ 26260
    lo, n, ex, *_ = gmap.exposures([(q, 40.0)], date(2026, 12, 10), now, 1.01, 26260, 25.0, 0.035)
    assert lo <= 26260 <= lo + (n - 1) * 25
    assert np.abs(ex["all"]["gex"]).sum() > 0


def test_walls_side_of_price():
    import numpy as np
    v = np.array([9, 1, 1, 5, 1, 7, 1], float)       # rows 0..6, price at row 3
    assert gmap.wall(v, 100, 5, 115, above=True) == 125   # biggest at/above 115 is row 5
    assert gmap.wall(v, 100, 5, 115, above=False) == 100  # biggest at/below is row 0


def test_board_columns_and_rows():
    import numpy as np
    from datetime import date, datetime
    now = datetime(2026, 12, 10, 11, 0, tzinfo=cal.NY)
    ks = np.arange(700, 751, 1.0)
    a = gmap.parse(chain(724, ks, np.full(ks.size, 300), np.full(ks.size, 100), exp="2026-12-10", root="SPY"), "")
    b2 = gmap.parse(chain(724, ks, np.full(ks.size, 100), np.full(ks.size, 500), exp="2026-12-11", root="SPY"), "")
    both = gmap.Chain(724, "", np.concatenate([a.expiry, b2.expiry]), np.concatenate([a.pm, b2.pm]), np.concatenate([a.is_call, b2.is_call]),
                      np.concatenate([a.strike, b2.strike]), np.concatenate([a.oi, b2.oi]), np.concatenate([a.iv, b2.iv]))
    b = gmap.board([(both, 1.0)], date(2026, 12, 10), now, 1.0, 724, 1.0)
    assert b["exp"] == ["2026-12-10", "2026-12-11"]
    r = b["k"].index(724.0)
    assert b["g"][r][0] > 0 and b["g"][r][1] < 0     # calls heavier on the 10th, puts on the 11th
    assert len(b["g"][0]) == 2 and len(b["k"]) == len(b["g"])


def test_ratio_uses_the_futures_price_of_the_same_moment():
    from datetime import date, datetime
    from tofc_internals import gmap, today
    now = datetime(2026, 12, 23, 14, 36)
    bars = [[14 * 60 + 15, 0, 0, 0, 28110.0, 0], [14 * 60 + 20, 0, 0, 0, 28200.0, 0]]
    assert abs(gmap.live_ratio(bars, now, 27825.4) - 28110.0 / 27825.4) < 1e-9
    assert gmap.live_ratio([], now, 27825.4) is None
    assert gmap.live_ratio([[14 * 60 + 15, 0, 0, 0, 20000.0, 0]], now, 27825.4) is None
    # closes that do not belong together (0.997 on 22 Dec 2026) fall back to the cost of carry
    r, src = today.close_ratio(27814.5, 27898.0, date(2026, 12, 23))
    assert 1.005 < r < 1.012 and "carry" in src
    r, src = today.close_ratio(28142.5, 27865.0, date(2026, 12, 24))
    assert abs(r - 28142.5 / 27865.0) < 1e-9

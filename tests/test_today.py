from datetime import date, datetime
import numpy as np
from tofc_internals import today as T
from tofc_internals import calendar as cal


def chain_doc(root, spot, exps, strikes, oi_fn, iv=0.2):
    opts = []
    for e in exps:
        ymd = e.strftime("%y%m%d")
        for k in strikes:
            for cp in "CP":
                opts.append({"option": f"{root}{ymd}{cp}{int(k*1000):08d}", "open_interest": oi_fn(e, k, cp), "iv": iv})
    return {"timestamp": "2026-12-07 06:20:00", "data": {"current_price": spot, "prev_day_close": spot, "options": opts}}


def test_model_finds_magnet_walls_and_flip():
    tgt = date(2026, 12, 7)
    now = datetime(2026, 12, 7, 6, 35, tzinfo=cal.NY)
    strikes = np.arange(24000, 29001, 50)
    def oi(e, k, cp):
        base = 50
        if e == tgt and k == 27200 and cp == "P": base += 9000      # the 0DTE magnet, mostly puts
        if cp == "C" and k == 28000: base += 6000                     # call wall
        if cp == "P" and k == 26750: base += 6000                     # put wall
        if cp == "P" and 26500 <= k <= 27000: base += 1500            # puts under price -> negative gamma at spot
        if e == tgt and k == 24000 and cp == "P": base += 50000      # far OTM: must not win the magnet
        return base
    exps = [tgt, date(2026, 12, 8), date(2026, 12, 18)]
    ndx = T.parse_chain(chain_doc("NDXP", 26900.0, exps, strikes, oi), "NDX")
    m = T.model(ndx, None, tgt, now, None)
    assert m["magnet"] == 27200 and m["magnet_side"] == "puts"
    assert m["call_wall"] == 28000 and m["put_wall"] == 26750
    assert m["regime"] in ("positive", "negative")
    doc = T.build(tgt, now, m, 1.0016, 26938.0, "NQZ26", "test", date(2026, 12, 4), "x")
    L = doc["positioning"]["levels"]
    assert L["magnet_nq"] % 50 == 0 and L["magnet_dist_pts"] == L["magnet_nq"] - 26938
    assert doc["example"] is False and doc["date"] == "2026-12-07"
    assert any(l.startswith("Biggest 0DTE strike") for l in doc["positioning"]["lines"])
    assert doc["positioning"]["footer"][0] == "CBOE OPEN INTEREST AS OF FRI DEC 4 CLOSE"


def test_flip_found_between_put_and_call_gamma():
    tgt = date(2026, 12, 7)
    now = datetime(2026, 12, 7, 6, 35, tzinfo=cal.NY)
    strikes = np.arange(25000, 29001, 50)
    oi = lambda e, k, cp: (3000 if (cp == "P" and k < 26900) or (cp == "C" and k > 27300) else 10)
    ndx = T.parse_chain(chain_doc("NDXP", 27000.0, [date(2026, 12, 11)], strikes, oi), "NDX")
    m = T.model(ndx, None, tgt, now, None)
    assert m["flip"] is not None and 26500 < m["flip"] < 27800


def test_qqq_is_mapped_to_ndx():
    tgt = date(2026, 12, 7)
    now = datetime(2026, 12, 7, 6, 35, tzinfo=cal.NY)
    ndx = T.parse_chain(chain_doc("NDXP", 27000.0, [tgt], np.arange(26000, 28001, 50), lambda e, k, cp: 10), "NDX")
    q = T.parse_chain(chain_doc("QQQ", 650.0, [tgt], np.arange(630, 671, 1), lambda e, k, cp: 90000 if k == 660 else 10), "QQQ")
    m = T.model(ndx, q, tgt, now, 27000 / 650)
    assert abs(m["magnet"] - 660 * 27000 / 650) <= 50


def test_nq_contract_rolls_eight_days_before_expiry():
    assert T.nq_contract(date(2026, 12, 7)) == ("NQZ26", date(2026, 12, 18))
    assert T.nq_contract(date(2026, 12, 10))[0] == "NQZ26"
    assert T.nq_contract(date(2026, 12, 11))[0] == "NQH27"


def test_history_keeps_previous_day():
    prev = {"date": "2026-12-04", "example": False, "positioning": {"levels": {"magnet_nq": 26900, "flip_nq": 27100}}, "history": []}
    h = T.merge_history(prev, {"date": "2026-12-07"})
    assert h[-1]["date"] == "2026-12-04" and h[-1]["levels"]["magnet_nq"] == 26900


def test_skips_weekends(tmp_path):
    assert T.run(now=datetime(2026, 12, 6, 7, 0, tzinfo=cal.NY), out_dir=tmp_path) is None


def test_quote_day_from_cboe_timestamp():
    assert T.quote_day("2026-12-05 01:05:15", date(2026, 12, 7)) == date(2026, 12, 4)   # Saturday night file = Friday's
    assert T.quote_day("2026-12-07 06:20:00", date(2026, 12, 7)) == date(2026, 12, 7)   # Monday morning refresh
    assert T.quote_day("2026-12-07 02:00:00", date(2026, 12, 7)) == date(2026, 12, 4)   # before the refresh


def test_no_republish_of_the_same_cboe_file(tmp_path, monkeypatch):
    import json as J
    tgt_now = datetime(2026, 12, 7, 7, 0, tzinfo=cal.NY)
    strikes = np.arange(26000, 28001, 50)
    doc = chain_doc("NDXP", 27000.0, [date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 11)], strikes, lambda e, k, cp: 100)
    doc["timestamp"] = "2026-12-07 06:20:00"
    monkeypatch.setattr(T, "_get", lambda url, *a, **k: doc if "_NDX" in url else (_ for _ in ()).throw(RuntimeError("no qqq")))
    monkeypatch.setattr(T, "yahoo_prev_close", lambda s, b: (None, None))
    pub = tmp_path / "pub.json"
    first = T.run(now=tgt_now, out_dir=tmp_path, published=pub)
    assert first and first["date"] == "2026-12-07"
    pub.write_text(J.dumps(first))
    assert T.run(now=tgt_now, out_dir=tmp_path, published=pub) is None


def test_early_scheduled_run_waits_for_run_from():
    from datetime import datetime
    from tofc_internals import calendar as cal
    from tofc_internals.today import seconds_to_start
    at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=cal.NY)
    assert seconds_to_start(at(22, 4, 25)) == 2 * 3600
    assert seconds_to_start(at(22, 6, 25)) == 0
    assert seconds_to_start(at(22, 12, 0)) == 0
    assert seconds_to_start(at(25, 4, 0)) == 0      # Christmas: no session, exit straight away
    assert seconds_to_start(at(22, 0, 5)) == 5.5 * 3600

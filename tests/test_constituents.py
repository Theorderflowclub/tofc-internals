"""Constituent parsing and mapping (offline)."""
from datetime import date

import pandas as pd

from tofc_internals import constituents as c


def test_ticker_normalisation():
    assert c.normalize_ticker("brk-b") == "BRK.B"
    assert c.normalize_ticker(" BF.B ") == "BF.B"


def test_gics_mapping_and_share_classes():
    sp = pd.DataFrame({"ticker": ["AAPL", "GOOGL", "GOOG", "XOM", "BRK.B"],
                       "name": list("abcde"),
                       "gics_sector": ["Information Technology", "Communication Services", "Communication Services",
                                       "Energy", "Financials"]})
    ndx = pd.DataFrame({"ticker": ["AAPL", "GOOGL", "GOOG"], "name": list("abc")})
    u = c.build_universes(sp, ndx, {"sp500": "2026-12-02", "ndx": "2026-12-02"}, {"sp500": "t", "ndx": "t"})
    assert u.members["Technology"] == ["AAPL"]
    assert u.members["Comm. Services"] == ["GOOG", "GOOGL"]      # both share classes count
    assert u.members["Nasdaq-100"] == ["AAPL", "GOOG", "GOOGL"]
    assert c.LABEL_TO_ETF["Health Care"] == "XLV"


def test_parse_ndx_table():
    rows = "".join(f"<tr><td>Co {i}</td><td>T{i:03d}</td></tr>" for i in range(101))
    html = f'<table id="constituents"><tr><th>Company</th><th>Ticker</th></tr>{rows}</table>'
    df = c.parse_ndx_html(html)
    assert len(df) == 101 and df.ticker.iloc[0] == "T000"


def test_snapshot_fallback_without_network(tmp_path):
    fx = c.fixture_universes(date(2026, 12, 2))
    sp = pd.DataFrame([{"ticker": t, "name": t, "gics_sector": g} for lab, _, g in c.SECTORS for t in fx.members[lab]])
    sp.to_csv(tmp_path / "sp500_2026-11-01.csv", index=False)
    pd.DataFrame({"ticker": fx.members["Nasdaq-100"], "name": fx.members["Nasdaq-100"]}).to_csv(
        tmp_path / "ndx_2026-11-01.csv", index=False)
    u = c.load_universes(tmp_path, date(2026, 12, 2), allow_network=False)
    assert u.counts["ndx"] == 101 and u.retrieved["sp500"] == "2026-11-01"

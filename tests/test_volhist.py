from datetime import date, datetime

from tofc_internals import calendar as cal, volhist as vh


def test_adds_days_and_leaves_an_unfinished_day_out():
    full = {k: (100.0, 100.0 + k) for k in range(78)}
    data = {"NQ=F": {date(2026, 12, 21): full, date(2026, 12, 22): full, date(2026, 12, 24): {k: full[k] for k in range(42)}, date(2026, 12, 25): full},
            "^VXN": {date(2026, 12, 21): {0: (20, 20.5)}}}
    old = {"schema": 1, "days": [{"d": "2026-10-01", "f": [1], "v": [2], "o": 1}]}
    doc = vh.build("NQ", old, data.get, datetime(2026, 12, 22, 12, 0, tzinfo=cal.NY))
    assert [d["d"] for d in doc["days"]] == ["2026-10-01", "2026-12-21"]
    assert doc["days"][1]["v"][:2] == [20.5, None] and doc["days"][1]["f"][77] == 177
    doc = vh.build("NQ", None, data.get, datetime(2026, 12, 28, 9, 0, tzinfo=cal.NY))
    assert [d["d"] for d in doc["days"]] == ["2026-12-21", "2026-12-22", "2026-12-24"] and len(doc["days"][-1]["f"]) == 42

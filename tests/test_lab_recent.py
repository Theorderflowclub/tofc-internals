from datetime import date

import pandas as pd

from tofc_internals.lab_recent import rows


def test_only_finished_sessions_and_valid_bars():
    days = [date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 28)]
    nq = pd.DataFrame({"open": [100.1, 101, 102, 103], "high": [101, 100.5, 103, 104], "low": [99, 100, 101, 102], "close": [100.5, 101.25, 102, 103]}, index=days)
    d = rows(nq, pd.Series([20.0, 21.0, 22.0, 23.0], index=days), date(2026, 12, 24))
    assert [r[0] for r in d["daily"]] == ["2026-12-23", "2026-12-24"] and [r[0] for r in d["vxn"]] == ["2026-12-23", "2026-12-24"]
    assert d["daily"][1] == ["2026-12-24", 101, 101.25, 100, 101.25] and d["daily"][0][1] == 100.0

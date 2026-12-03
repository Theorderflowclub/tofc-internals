"""Acceptance 2: no squares for weekends or full holidays; half days present."""
from datetime import date

import pytest

from tofc_internals import calendar as cal


def test_thanksgiving_week_2026():
    got = cal.sessions(date(2026, 11, 21), date(2026, 11, 29))
    assert got == [date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27)]
    assert date(2026, 11, 26) not in got                 # Thanksgiving (full holiday)
    assert date(2026, 11, 28) not in got and date(2026, 11, 29) not in got   # Sat, Sun
    assert date(2026, 11, 27) in cal.nyse_half_days(2026)  # half day stays in


@pytest.mark.parametrize("d,expected", [
    (date(2026, 7, 3), False),     # Independence Day observed (Jul 4 is a Saturday)
    (date(2026, 12, 24), True),    # Christmas Eve half day
    (date(2025, 1, 9), False),     # national day of mourning
    (date(2027, 6, 18), False),    # Juneteenth observed
    (date(2028, 12, 29), True),
])
def test_known_days(d, expected):
    assert cal.is_session(d) is expected


def test_builtin_matches_pandas_market_calendars_when_installed():
    pytest.importorskip("pandas_market_calendars")
    a = cal.sessions(date(2024, 1, 1), date(2027, 12, 31), engine="builtin")
    b = cal.sessions(date(2024, 1, 1), date(2027, 12, 31), engine="pmc")
    assert a == b


def test_latest_closed_session():
    from datetime import datetime
    ny = cal.NY
    assert cal.latest_closed_session(datetime(2026, 12, 2, 15, 59, tzinfo=ny)) == date(2026, 12, 1)
    assert cal.latest_closed_session(datetime(2026, 12, 2, 16, 0, tzinfo=ny)) == date(2026, 12, 2)
    assert cal.latest_closed_session(datetime(2026, 11, 27, 13, 5, tzinfo=ny)) == date(2026, 11, 27)  # half day
    assert cal.latest_closed_session(datetime(2026, 11, 29, 12, 0, tzinfo=ny)) == date(2026, 11, 27)

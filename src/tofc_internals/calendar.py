"""NYSE trading sessions.

Uses pandas_market_calendars (NYSE) when installed. Otherwise falls back to a
built-in rule set that reproduces the NYSE full-day holiday schedule, including
weekend observance and known special closures. Half days (early closes) are
regular sessions and are always included.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

SPECIAL_CLOSURES = {
    date(2012, 10, 29), date(2012, 10, 30),  # Hurricane Sandy
    date(2018, 12, 5),                       # President G.H.W. Bush mourning
    date(2025, 1, 9),                        # President Carter mourning
}


def _easter(year: int) -> date:
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: date) -> date | None:
    """NYSE rule: Saturday holidays move to Friday, Sunday holidays to Monday.
    Exception: a Saturday New Year's Day is not observed on the prior Friday."""
    if d.weekday() == 5:
        if d.month == 1 and d.day == 1:
            return None
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=None)
def nyse_holidays(year: int) -> frozenset[date]:
    days: set[date | None] = {
        _observed(date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),        # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),        # Washington's Birthday
        _easter(year) - timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),          # Memorial Day
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),        # Labor Day
        _nth_weekday(year, 11, 3, 4),       # Thanksgiving
        _observed(date(year, 12, 25)),
    }
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))
    days |= {d for d in SPECIAL_CLOSURES if d.year == year}
    return frozenset(d for d in days if d is not None)


@lru_cache(maxsize=None)
def nyse_half_days(year: int) -> frozenset[date]:
    """Early closes (13:00 ET). These remain full sessions for breadth."""
    out = set()
    hol = nyse_holidays(year)
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and jul3 not in hol and date(year, 7, 4).weekday() < 5:
        out.add(jul3)
    out.add(_nth_weekday(year, 11, 3, 4) + timedelta(days=1))
    dec24 = date(year, 12, 24)
    if dec24.weekday() < 5 and dec24 not in hol:
        out.add(dec24)
    return frozenset(out)


def _builtin_sessions(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in nyse_holidays(d.year):
            out.append(d)
        d += timedelta(days=1)
    return out


def _pmc_sessions(start: date, end: date) -> list[date] | None:
    try:
        import pandas_market_calendars as mcal  # type: ignore
    except Exception:
        return None
    cal = mcal.get_calendar("NYSE")
    return [ts.date() for ts in cal.valid_days(start_date=start, end_date=end)]


def sessions(start: date, end: date, engine: str = "auto") -> list[date]:
    """All NYSE regular sessions in [start, end], half days included."""
    if engine in ("auto", "pmc"):
        got = _pmc_sessions(start, end)
        if got is not None:
            return got
        if engine == "pmc":
            raise RuntimeError("pandas_market_calendars is not installed")
    return _builtin_sessions(start, end)


def calendar_engine() -> str:
    return "pandas_market_calendars" if _pmc_sessions(date(2026, 1, 2), date(2026, 1, 2)) is not None else "builtin"


def is_session(d: date) -> bool:
    return bool(sessions(d, d))


def previous_session(d: date) -> date:
    got = sessions(d - timedelta(days=14), d - timedelta(days=1))
    return got[-1]


def latest_closed_session(now: datetime | None = None, close_buffer_min: int = 0) -> date:
    """Most recent session whose regular close has passed in New York."""
    now = (now or datetime.now(NY)).astimezone(NY)
    today = now.date()
    if is_session(today):
        close = time(13, 0) if today in nyse_half_days(today.year) else time(16, 0)
        close_dt = datetime.combine(today, close, NY) + timedelta(minutes=close_buffer_min)
        if now >= close_dt:
            return today
    return previous_session(today)


def now_et() -> datetime:
    return datetime.now(NY)

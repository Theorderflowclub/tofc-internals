"""Exit code 0 when today's NYSE session still has to be recorded (from midnight New York until 16:10), otherwise 1.
Only the standard library and the calendar, so the small starter jobs need no install."""
from __future__ import annotations

import sys
from datetime import datetime, time

from . import calendar as cal


def needed(now: datetime) -> bool:
    end = time(13, 25) if now.date() in cal.nyse_half_days(now.year) else time(16, 10)
    return cal.is_session(now.date()) and now.time() < end


if __name__ == "__main__":
    sys.exit(0 if needed(cal.now_et()) else 1)

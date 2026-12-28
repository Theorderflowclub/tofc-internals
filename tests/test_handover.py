from datetime import datetime

from tofc_internals import calendar as cal
from tofc_internals.handover import needed


def test_only_while_there_is_something_to_record():
    at = lambda *a: datetime(*a, tzinfo=cal.NY)
    assert needed(at(2026, 12, 28, 0, 5)) and needed(at(2026, 12, 28, 15, 0))
    assert not needed(at(2026, 12, 28, 16, 20)) and not needed(at(2026, 12, 27, 12, 0)) and not needed(at(2026, 12, 25, 12, 0))
    assert needed(at(2026, 12, 24, 12, 0)) and not needed(at(2026, 12, 24, 13, 30))

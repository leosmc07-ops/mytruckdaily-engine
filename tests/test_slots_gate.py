from datetime import date, datetime

import pytest

from engine import gate, slots
from engine.slots import NY


def ny(y, m, d, h, mi):
    return datetime(y, m, d, h, mi, tzinfo=NY)


@pytest.mark.parametrize("when,expected", [
    (ny(2026, 12, 10, 7, 14), None),                 # before the 07:15 dispatch window
    (ny(2026, 12, 10, 7, 15), "2026-12-10T0730"),    # dispatched 15 min early
    (ny(2026, 12, 10, 10, 29), "2026-12-10T0730"),   # still inside the 3 h late limit
    (ny(2026, 12, 10, 10, 30), None),                # too late for the morning slot
    (ny(2026, 12, 10, 17, 29), None),
    (ny(2026, 12, 10, 17, 30), "2026-12-10T1800"),   # reel dispatched 30 min early
    (ny(2026, 12, 10, 20, 59), "2026-12-10T1800"),
    (ny(2026, 12, 10, 21, 0), None),
    (ny(2026, 7, 14, 7, 20), "2026-07-14T0730"),     # summer (EDT) works the same in New York time
])
def test_due_slot(when, expected):
    assert slots.due_slot(when) == expected


def test_due_slot_from_utc_clock_handles_daylight_saving():
    from zoneinfo import ZoneInfo
    utc = ZoneInfo("UTC")
    # 07:30 New York = 12:30 UTC in winter (EST) and 11:30 UTC in summer (EDT)
    assert slots.due_slot(datetime(2026, 12, 10, 12, 35, tzinfo=utc)) == "2026-12-10T0730"
    assert slots.due_slot(datetime(2026, 7, 14, 11, 35, tzinfo=utc)) == "2026-07-14T0730"
    # the GitHub backup cron's "other" UTC hour lands outside any slot
    assert slots.due_slot(datetime(2026, 12, 10, 11, 40, tzinfo=utc)) is None
    # evening: 18:00 New York = 23:00 UTC winter, 22:00 UTC summer
    assert slots.due_slot(datetime(2026, 12, 10, 23, 10, tzinfo=utc)) == "2026-12-10T1800"
    assert slots.due_slot(datetime(2026, 7, 14, 22, 10, tzinfo=utc)) == "2026-07-14T1800"


def test_catch_up_takes_latest_started_slot():
    assert slots.due_slot(ny(2026, 12, 10, 23, 50), catch_up=True) == "2026-12-10T1800"
    assert slots.due_slot(ny(2026, 12, 10, 12, 0), catch_up=True) == "2026-12-10T0730"
    assert slots.due_slot(ny(2026, 12, 10, 6, 0), catch_up=True) is None


def test_old_slots_do_not_exist():
    assert set(slots.SLOTS) == {"0730", "1800"}
    for bad in ("2026-12-10T1200", "2026-12-10T1700", "2026-12-10T2000", "2026-12-10T08"):
        with pytest.raises(ValueError):
            slots.parse_slot(bad)


def test_morning_rotation():
    tue = date(2026, 12, 8)
    assert tue.weekday() == 1
    assert slots.morning_plan(tue, "news") == "diesel"
    assert slots.morning_plan(tue, "tip") == "diesel"
    wed = date(2026, 12, 9)
    assert slots.morning_plan(wed, "news") == "tip"
    assert slots.morning_plan(wed, "tip") == "news"
    # a run of days alternates news/tip and Tuesday doesn't break the pattern
    last, seq = "tip", []
    for d in range(7, 14):                      # Mon 7 Dec .. Sun 13 Dec
        p = slots.morning_plan(date(2026, 12, d), last)
        seq.append(p)
        if p != "diesel":
            last = p
    assert seq == ["news", "diesel", "tip", "news", "tip", "news", "tip"]


def test_gate_decisions():
    now = ny(2026, 12, 10, 7, 20)
    never = lambda s: False  # noqa: E731
    assert gate.decide("test", "", now, None, None)["run"] == "true"
    assert gate.decide("scheduled", "", now, False, never)["run"] == "false"          # posting OFF
    d = gate.decide("scheduled", "", now, True, never)
    assert d == {"run": "true", "mode": "scheduled", "slot": "2026-12-10T0730", "kind": "morning"}
    assert gate.decide("scheduled", "", now, True, lambda s: True)["run"] == "false"   # already claimed
    assert gate.decide("scheduled", "2026-12-10T1800", now, True, never)["run"] == "false"  # not open yet
    with pytest.raises(ValueError):
        gate.decide("scheduled", "2026-12-10T1200", now, True, never)
    late = ny(2026, 12, 10, 13, 0)
    assert gate.decide("scheduled", "", late, True, never)["run"] == "false"
    assert gate.decide("catch-up", "", late, True, never)["slot"] == "2026-12-10T0730"

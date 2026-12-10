"""The posting schedule (America/New_York). Standard library only: the workflow's gate job imports it before any
dependency is installed. supabase/migrations/*_mtd_engine.sql mirrors this logic in SQL for pg_cron.

  07:30  morning  carousel  Tuesday = diesel; other days alternate news (+ "what this means for drivers") and tip
  18:00  evening  reel      news reel (falls back to a news carousel)
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SLOTS = {"0730": "morning", "1800": "evening"}
LEAD = {"morning": timedelta(minutes=15), "evening": timedelta(minutes=30)}   # dispatch this early, publish on time
LATE_LIMIT = timedelta(hours=3)                                                 # later than this: skip + alert
TUESDAY = 1


def slot_id(d: date, hhmm: str) -> str:
    return f"{d:%Y-%m-%d}T{hhmm}"


def parse_slot(slot: str):
    """'YYYY-MM-DDTHHMM' -> (start datetime in New York, kind). Raises ValueError for anything else."""
    d, _, hhmm = slot.partition("T")
    if hhmm not in SLOTS:
        raise ValueError(f"bad slot {slot!r}: use YYYY-MM-DDTHHMM with HHMM in {sorted(SLOTS)}")
    day = date.fromisoformat(d)
    start = datetime.combine(day, time(int(hhmm[:2]), int(hhmm[2:])), NY)
    return start, SLOTS[hhmm]


def now_ny() -> datetime:
    return datetime.now(NY)


def due_slot(now: datetime, catch_up: bool = False):
    """The slot a trigger at `now` should run: the latest slot whose dispatch time (start - lead) has passed and that
    started less than LATE_LIMIT ago. catch_up: today's latest slot that has started, however late."""
    now = now.astimezone(NY)
    best = None
    for hhmm, kind in SLOTS.items():
        sid = slot_id(now.date(), hhmm)
        start, _ = parse_slot(sid)
        if catch_up:
            ok = start <= now
        else:
            ok = start - LEAD[kind] <= now < start + LATE_LIMIT
        if ok and (best is None or start > best[0]):
            best = (start, sid)
    return best[1] if best else None


def morning_plan(day: date, last_morning: str) -> str:
    """'diesel' on Tuesdays; otherwise the opposite of the last non-diesel morning post ('news' <-> 'tip')."""
    if day.weekday() == TUESDAY:
        return "diesel"
    return "tip" if last_morning == "news" else "news"

"""
Pure date/time logic for reminders. No database here, so it's easy to test.

Example: Priya (Asia/Kolkata) pays her cook on the 1st, reminders [3, 0] at 9 AM.
Today is 20 Nov 2026.
  -> next due date        = 1 Dec 2026  (period "2026-12")
  -> reminder 3 days before = 28 Nov 2026 09:00 IST = 28 Nov 03:30 UTC
  -> reminder on the day    =  1 Dec 2026 09:00 IST =  1 Dec 03:30 UTC
"""
import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass
class PlannedReminder:
    period: str        # "2026-12"
    due_date: date     # 2026-12-01
    days_before: int   # 3
    fire_at: datetime  # UTC, no tzinfo (same format as the DB column)


def period_key(d: date) -> str:
    """date(2026, 12, 1) -> "2026-12"."""
    return f"{d.year:04d}-{d.month:02d}"


def due_date_for_month(year: int, month: int, due_day: int) -> date:
    """
    The due date in a given month.
    If the month is too short, use its last day.
    due_day=31 in Feb 2027 -> 28 Feb 2027 (not an error, not skipped).
    """
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(due_day, last_day))


def add_months(year: int, month: int, n: int) -> tuple[int, int]:
    """(2026, 12) + 1 month -> (2027, 1)."""
    total = year * 12 + (month - 1) + n
    return total // 12, total % 12 + 1


def next_due_date(today_local: date, due_day: int, after_period: str | None = None) -> date:
    """
    The next due date that is today or later.
    If `after_period` is given (e.g. this month is already paid), start from the month after it.
    """
    if after_period:
        y, m = map(int, after_period.split("-"))
        y, m = add_months(y, m, 1)
        candidate = due_date_for_month(y, m, due_day)
        # Guard: never return a date in the past.
        while candidate < today_local:
            y, m = add_months(y, m, 1)
            candidate = due_date_for_month(y, m, due_day)
        return candidate

    candidate = due_date_for_month(today_local.year, today_local.month, due_day)
    if candidate >= today_local:
        return candidate
    y, m = add_months(today_local.year, today_local.month, 1)
    return due_date_for_month(y, m, due_day)


def local_to_utc(d: date, hour: int, tz_name: str) -> datetime:
    """
    "28 Nov 2026, 9 AM in Asia/Kolkata" -> 28 Nov 2026 03:30 UTC (naive).
    zoneinfo handles daylight saving time for countries that have it.
    """
    local_dt = datetime.combine(d, time(hour=hour), tzinfo=ZoneInfo(tz_name))
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def plan_reminders(
    *,
    due_day: int,
    remind_days_before: list[int],
    remind_hour: int,
    tz_name: str,
    now_utc: datetime,
    after_period: str | None = None,
) -> list[PlannedReminder]:
    """
    Work out the reminders for the NEXT due date of one obligation.

    Reminders whose time has already passed are skipped.
    Example: on 30 Nov you add a bill due on 1 Dec with [3, 0].
    "3 days before" (28 Nov) is already gone, so only "on the day" is created.

    If ALL reminders for that due date are already in the past, we plan
    for the following month instead, so the user is never left with nothing.
    """
    tz = ZoneInfo(tz_name)
    today_local = now_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()

    due = next_due_date(today_local, due_day, after_period)
    for _ in range(2):  # at most: this due date, then the next one
        planned = []
        for days in sorted(set(remind_days_before), reverse=True):
            fire_at = local_to_utc(due - timedelta(days=days), remind_hour, tz_name)
            if fire_at > now_utc:
                planned.append(PlannedReminder(period_key(due), due, days, fire_at))
        if planned:
            return planned
        # Everything for this month is in the past -> try next month.
        due = next_due_date(today_local, due_day, after_period=period_key(due))
    return []

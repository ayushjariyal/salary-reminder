"""Tests for the pure date logic (the easiest place for bugs to hide)."""
from datetime import date, datetime

from app.scheduling import due_date_for_month, local_to_utc, next_due_date, plan_reminders


def test_short_month_uses_last_day():
    # due_day 31 in February -> 28 Feb (2027 is not a leap year)
    assert due_date_for_month(2027, 2, 31) == date(2027, 2, 28)
    assert due_date_for_month(2028, 2, 31) == date(2028, 2, 29)  # leap year
    assert due_date_for_month(2026, 4, 31) == date(2026, 4, 30)


def test_next_due_date_rolls_to_next_month():
    assert next_due_date(date(2026, 11, 20), 1) == date(2026, 12, 1)
    assert next_due_date(date(2026, 11, 20), 25) == date(2026, 11, 25)
    assert next_due_date(date(2026, 12, 20), 5) == date(2027, 1, 5)  # year change


def test_ist_9am_is_0330_utc():
    assert local_to_utc(date(2026, 11, 28), 9, "Asia/Kolkata") == datetime(2026, 11, 28, 3, 30)


def test_plan_for_priyas_cook():
    # Today: 20 Nov 2026 noon IST. Cook due on 1st, remind 3 days before + on the day.
    plan = plan_reminders(
        due_day=1, remind_days_before=[3, 0], remind_hour=9,
        tz_name="Asia/Kolkata", now_utc=datetime(2026, 11, 20, 6, 30),
    )
    assert [(p.period, p.days_before, p.fire_at) for p in plan] == [
        ("2026-12", 3, datetime(2026, 11, 28, 3, 30)),
        ("2026-12", 0, datetime(2026, 12, 1, 3, 30)),
    ]


def test_past_reminders_are_skipped():
    # Added on 30 Nov: "3 days before 1 Dec" is gone, only "on the day" remains.
    plan = plan_reminders(
        due_day=1, remind_days_before=[3, 0], remind_hour=9,
        tz_name="Asia/Kolkata", now_utc=datetime(2026, 11, 30, 6, 30),
    )
    assert [p.days_before for p in plan] == [0]


def test_all_past_moves_to_next_month():
    # 1 Dec at 11 AM IST: today's 9 AM reminder already passed -> plan for January.
    plan = plan_reminders(
        due_day=1, remind_days_before=[0], remind_hour=9,
        tz_name="Asia/Kolkata", now_utc=datetime(2026, 12, 1, 5, 30),
    )
    assert plan[0].period == "2027-01"

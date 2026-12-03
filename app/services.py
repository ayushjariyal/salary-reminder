"""
Business logic (the "brain"). The API layer only parses requests and calls these.

Key rule: whenever an obligation changes, its FUTURE reminders change in the
SAME database transaction. So data and schedule can never disagree.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import Conflict, NotFound
from app.models import (
    Obligation, Payment, Reminder, ReminderStatus, User, utcnow,
)
from app.scheduling import period_key, plan_reminders, next_due_date
from app.schemas import ObligationCreate, ObligationUpdate, UserCreate, UserUpdate


def to_paise(amount: Decimal) -> int:
    """Rs 8000.50 -> 800050 paise."""
    return int(amount * 100)


# ---------------------------------------------------------------- users

def create_user(db: Session, data: UserCreate) -> User:
    user = User(name=data.name, phone=data.phone, timezone=data.timezone)
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # The UNIQUE constraint on phone caught a duplicate.
        db.rollback()
        raise Conflict("A user with this phone already exists")
    return user


def get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if not user:
        raise NotFound(f"User {user_id} not found")
    return user


def update_user(db: Session, user: User, data: UserUpdate) -> User:
    tz_changed = data.timezone is not None and data.timezone != user.timezone
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    if tz_changed:
        # "9 AM" means something different in a new timezone -> rebuild every schedule.
        for ob in active_obligations(db, user.id):
            reschedule(db, ob, user)
    db.commit()
    return user


# ---------------------------------------------------------------- reminders

def cancel_future_reminders(db: Session, obligation_id: int, period: str | None = None) -> int:
    """Cancel reminders that have NOT been sent yet (optionally only for one month)."""
    q = (
        update(Reminder)
        .where(Reminder.obligation_id == obligation_id)
        .where(Reminder.status == ReminderStatus.scheduled)
    )
    if period:
        q = q.where(Reminder.period == period)
    return db.execute(q.values(status=ReminderStatus.cancelled)).rowcount


def schedule_next_cycle(
    db: Session, ob: Obligation, user: User, *, after_period: str | None = None,
    now: datetime | None = None,
) -> list[Reminder]:
    """Create reminder rows for the next due date of this obligation."""
    now = now or utcnow()
    planned = plan_reminders(
        due_day=ob.due_day,
        remind_days_before=ob.remind_days_before,
        remind_hour=ob.remind_hour,
        tz_name=user.timezone,
        now_utc=now,
        after_period=after_period,
    )
    created = []
    for p in planned:
        # Skip if this exact reminder already exists (unique key) -> safe to call twice.
        exists = db.scalar(
            select(Reminder.id).where(
                Reminder.obligation_id == ob.id,
                Reminder.period == p.period,
                Reminder.days_before == p.days_before,
            )
        )
        if exists:
            continue
        r = Reminder(
            obligation_id=ob.id, user_id=user.id, period=p.period,
            due_date=p.due_date, days_before=p.days_before, fire_at=p.fire_at,
        )
        db.add(r)
        created.append(r)
    return created


def reschedule(db: Session, ob: Obligation, user: User, now: datetime | None = None) -> None:
    """Throw away unsent reminders and plan again from the new settings."""
    cancel_future_reminders(db, ob.id)
    # Delete the cancelled rows of upcoming periods so the unique key is free
    # to re-create e.g. (ob, "2026-12", 3) with a new time.
    db.execute(
        Reminder.__table__.delete()
        .where(Reminder.obligation_id == ob.id)
        .where(Reminder.status == ReminderStatus.cancelled)
    )
    if ob.is_active and ob.deleted_at is None:
        # If this month is already paid, start from next month.
        last_paid = db.scalar(
            select(func.max(Payment.period)).where(Payment.obligation_id == ob.id)
        )
        schedule_next_cycle(db, ob, user, after_period=last_paid, now=now)


def upcoming_reminders(db: Session, user_id: int, limit: int = 50) -> list[Reminder]:
    return list(db.scalars(
        select(Reminder)
        .where(Reminder.user_id == user_id, Reminder.status == ReminderStatus.scheduled)
        .order_by(Reminder.fire_at)
        .limit(limit)
    ))


# ---------------------------------------------------------------- obligations (CRUD)

def active_obligations(db: Session, user_id: int) -> list[Obligation]:
    return list(db.scalars(
        select(Obligation).where(Obligation.user_id == user_id, Obligation.deleted_at.is_(None))
    ))


def create_obligation(db: Session, user: User, data: ObligationCreate) -> Obligation:
    # Validation that needs the database (Pydantic can't do these):
    count = db.scalar(
        select(func.count()).select_from(Obligation)
        .where(Obligation.user_id == user.id, Obligation.deleted_at.is_(None))
    )
    if count >= settings.MAX_OBLIGATIONS_PER_USER:
        raise Conflict(f"You can have at most {settings.MAX_OBLIGATIONS_PER_USER} active items")

    # Duplicate check: same category + same payee (e.g. two "Cook - Sunita").
    duplicate = db.scalar(
        select(Obligation.id).where(
            Obligation.user_id == user.id,
            Obligation.deleted_at.is_(None),
            Obligation.category == data.category,
            func.lower(func.coalesce(Obligation.payee_name, "")) == (data.payee_name or "").lower(),
        )
    )
    if duplicate:
        raise Conflict("This item already exists", {"existing_id": duplicate})

    ob = Obligation(
        user_id=user.id,
        kind=data.kind,
        category=data.category,
        payee_name=data.payee_name,
        amount_paise=to_paise(data.amount),
        due_day=data.due_day,
        remind_days_before=data.remind_days_before,
        remind_hour=data.remind_hour,
    )
    db.add(ob)
    db.flush()  # get ob.id without committing yet
    schedule_next_cycle(db, ob, user)
    db.commit()  # obligation + its reminders saved together (all or nothing)
    return ob


def get_obligation(db: Session, user: User, ob_id: int) -> Obligation:
    ob = db.get(Obligation, ob_id)
    # Same 404 for "doesn't exist" and "belongs to someone else":
    # we don't reveal that another user's item exists.
    if not ob or ob.user_id != user.id or ob.deleted_at is not None:
        raise NotFound(f"Obligation {ob_id} not found")
    return ob


def list_obligations(
    db: Session, user: User, *, kind=None, category=None, cursor: int | None = None, limit: int = 20,
) -> tuple[list[Obligation], int | None]:
    """Cursor pagination: 'give me 20 items with id > cursor'.
    Faster than OFFSET for big tables, and stable when rows are added."""
    q = select(Obligation).where(Obligation.user_id == user.id, Obligation.deleted_at.is_(None))
    if kind:
        q = q.where(Obligation.kind == kind)
    if category:
        q = q.where(Obligation.category == category)
    if cursor:
        q = q.where(Obligation.id > cursor)
    rows = list(db.scalars(q.order_by(Obligation.id).limit(limit + 1)))
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor


SCHEDULE_FIELDS = {"due_day", "remind_days_before", "remind_hour", "is_active"}


def update_obligation(db: Session, user: User, ob_id: int, data: ObligationUpdate) -> Obligation:
    ob = get_obligation(db, user, ob_id)
    changes = data.model_dump(exclude_unset=True)
    if "amount" in changes:
        ob.amount_paise = to_paise(changes.pop("amount"))
    for field, value in changes.items():
        setattr(ob, field, value)
    # Amount/name changes don't need new reminders: the message is built at send
    # time from the latest data. Changing the due day or reminder rule does.
    if SCHEDULE_FIELDS & changes.keys():
        reschedule(db, ob, user)
    db.commit()
    return ob


def delete_obligation(db: Session, user: User, ob_id: int) -> None:
    """Soft delete: hide it and stop reminders, but keep payment history."""
    ob = get_obligation(db, user, ob_id)
    ob.deleted_at = utcnow()
    ob.is_active = False
    cancel_future_reminders(db, ob.id)
    db.commit()


# ---------------------------------------------------------------- payments

def mark_paid(
    db: Session, user: User, ob_id: int, period: str | None = None, now: datetime | None = None,
) -> Payment:
    """
    Record payment for the current cycle, stop its remaining reminders,
    and schedule next month's.
    """
    ob = get_obligation(db, user, ob_id)
    now = now or utcnow()

    # Which month is being paid? The earliest month that still has reminders
    # pending; otherwise the next due date from today.
    pending_period = db.scalar(
        select(func.min(Reminder.period)).where(
            Reminder.obligation_id == ob.id, Reminder.status == ReminderStatus.scheduled
        )
    )
    if period:
        pass  # the app told us exactly which month (normal case)
    elif pending_period:
        period = pending_period
    else:
        today = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(user.timezone)).date()
        period = period_key(next_due_date(today, ob.due_day))

    existing = db.scalar(
        select(Payment).where(Payment.obligation_id == ob.id, Payment.period == period)
    )
    if existing:
        return existing  # idempotent: tapping "paid" twice doesn't create two payments

    payment = Payment(obligation_id=ob.id, user_id=user.id, period=period, amount_paise=ob.amount_paise)
    db.add(payment)
    cancel_future_reminders(db, ob.id, period=period)
    schedule_next_cycle(db, ob, user, after_period=period, now=now)
    db.commit()
    return payment


def list_payments(db: Session, user: User, limit: int = 50) -> list[Payment]:
    return list(db.scalars(
        select(Payment).where(Payment.user_id == user.id).order_by(Payment.paid_at.desc()).limit(limit)
    ))

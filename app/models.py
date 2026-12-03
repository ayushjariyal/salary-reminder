"""
Database tables.

    users ──< obligations ──< reminders
                         └──< payments

- An OBLIGATION is one monthly payment: "Cook Sunita, Rs 8,000, due on the 1st".
  Salaries and bills share one table because they behave the same way.
- A REMINDER is one notification that will fire at a fixed time:
  "28 Nov 9:00 AM - cook salary due in 3 days".
- A PAYMENT records that the user paid an obligation for one month.

Money is stored as an integer in PAISE (Rs 8,000 -> 800000).
Floats can't store money exactly (0.1 + 0.2 != 0.3), integers can.
"""
import enum
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer, String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    # We store every time in UTC, without tz info, so all rows compare the same way.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Kind(str, enum.Enum):
    salary = "salary"
    bill = "bill"


class Category(str, enum.Enum):
    cook = "cook"
    cleaner = "cleaner"
    driver = "driver"
    dog_walker = "dog_walker"
    rent = "rent"
    electricity = "electricity"


# Which categories are allowed for which kind. Used for validation.
CATEGORIES_BY_KIND = {
    Kind.salary: {Category.cook, Category.cleaner, Category.driver, Category.dog_walker},
    Kind.bill: {Category.rent, Category.electricity},
}


class ReminderStatus(str, enum.Enum):
    scheduled = "scheduled"   # waiting for its time
    queued = "queued"         # picked by the dispatcher, a worker will send it
    sent = "sent"             # done
    failed = "failed"         # all retries + fallback failed
    cancelled = "cancelled"   # obligation edited/deleted or already paid


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str] = mapped_column(String(16), unique=True)  # E.164, e.g. +919876543210
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    obligations: Mapped[list["Obligation"]] = relationship(back_populates="user")


class Obligation(Base):
    __tablename__ = "obligations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[Kind] = mapped_column(Enum(Kind))
    category: Mapped[Category] = mapped_column(Enum(Category))
    payee_name: Mapped[str | None] = mapped_column(String(100))  # "Sunita" (optional for bills)
    amount_paise: Mapped[int] = mapped_column(Integer)
    due_day: Mapped[int] = mapped_column(Integer)                  # 1..31
    remind_days_before: Mapped[list[int]] = mapped_column(JSON)    # e.g. [3, 0]
    remind_hour: Mapped[int] = mapped_column(Integer, default=9)   # 9 = 9 AM user's local time
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)  # soft delete: keep history
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="obligations")

    @property
    def amount(self) -> Decimal:
        """Paise -> rupees for the API response (800000 -> 8000.00)."""
        return Decimal(self.amount_paise) / 100


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        # IDEMPOTENCY KEY: the same reminder can never exist twice.
        # e.g. (obligation 42, "2026-12", 3 days before) is unique.
        UniqueConstraint("obligation_id", "period", "days_before", name="uq_reminder_once"),
        # The dispatcher's query is "status = scheduled AND fire_at <= now".
        # This index makes that query fast even with millions of rows.
        Index("ix_reminders_due", "status", "fire_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    obligation_id: Mapped[int] = mapped_column(ForeignKey("obligations.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    period: Mapped[str] = mapped_column(String(7))       # "2026-12" = the month this is for
    due_date: Mapped[date] = mapped_column(Date)         # the actual due date (local)
    days_before: Mapped[int] = mapped_column(Integer)    # 3 = "3 days before due date"
    fire_at: Mapped[datetime] = mapped_column(DateTime)  # WHEN to send, in UTC
    status: Mapped[ReminderStatus] = mapped_column(
        Enum(ReminderStatus), default=ReminderStatus.scheduled
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))
    queued_at: Mapped[datetime | None] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    channel: Mapped[str | None] = mapped_column(String(10))  # "push" or "sms"

    obligation: Mapped[Obligation] = relationship()


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        # One payment per obligation per month. Tapping "mark paid" twice is safe.
        UniqueConstraint("obligation_id", "period", name="uq_payment_once"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    obligation_id: Mapped[int] = mapped_column(ForeignKey("obligations.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    period: Mapped[str] = mapped_column(String(7))
    amount_paise: Mapped[int] = mapped_column(Integer)
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def amount(self) -> Decimal:
        return Decimal(self.amount_paise) / 100

"""
Request/response shapes + input validation (Pydantic).

If a request breaks any rule here, FastAPI rejects it with 422 BEFORE our
code runs, so the database never sees bad data.
"""
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings
from app.models import CATEGORIES_BY_KIND, Category, Kind, ReminderStatus

MAX_RUPEES = Decimal(settings.MAX_AMOUNT_PAISE) / 100


def _check_timezone(tz: str) -> str:
    """Only real IANA names like "Asia/Kolkata" are allowed."""
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"'{tz}' is not a valid timezone, e.g. 'Asia/Kolkata'")
    return tz


def _check_days_before(days: list[int]) -> list[int]:
    """[3, 0] is fine. [3, 3] (duplicate) or [10] (too far) is not."""
    if len(set(days)) != len(days):
        raise ValueError("remind_days_before has duplicates")
    if any(d < 0 or d > 7 for d in days):
        raise ValueError("each value must be between 0 (on the day) and 7")
    return sorted(days, reverse=True)


# ---------- Users ----------

class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # E.164 phone format: + then country code then number. "+919876543210"
    phone: str = Field(pattern=r"^\+[1-9]\d{7,14}$")
    timezone: str = "Asia/Kolkata"

    @field_validator("timezone")
    @classmethod
    def tz_ok(cls, v):
        return _check_timezone(v)


class UserUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def tz_ok(cls, v):
        return _check_timezone(v) if v is not None else v


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    phone: str
    timezone: str


# ---------- Obligations ----------

class ObligationCreate(BaseModel):
    kind: Kind
    category: Category
    payee_name: str | None = Field(default=None, max_length=100)
    # The app sends rupees ("8000.50"); we convert to paise internally.
    amount: Decimal = Field(gt=0, le=MAX_RUPEES, decimal_places=2)
    due_day: int = Field(ge=1, le=31)
    remind_days_before: list[int] = Field(default=[3, 0], min_length=1, max_length=3)
    remind_hour: int = Field(default=9, ge=6, le=22)  # no reminders at 3 AM

    @field_validator("payee_name")
    @classmethod
    def clean_name(cls, v):
        # "  Sunita " -> "Sunita"; an empty string becomes None.
        return v.strip() or None if v is not None else None

    @field_validator("remind_days_before")
    @classmethod
    def days_ok(cls, v):
        return _check_days_before(v)

    @model_validator(mode="after")
    def check_rules_across_fields(self):
        # Rule 1: category must match kind. "rent" can't be a "salary".
        if self.category not in CATEGORIES_BY_KIND[self.kind]:
            allowed = sorted(c.value for c in CATEGORIES_BY_KIND[self.kind])
            raise ValueError(f"category '{self.category.value}' is not a {self.kind.value}; use one of {allowed}")
        # Rule 2: a salary is paid to a person, so we need their name.
        if self.kind == Kind.salary and not self.payee_name:
            raise ValueError("payee_name is required for a salary")
        return self


class ObligationUpdate(BaseModel):
    """PATCH: send only the fields you want to change. kind/category can't change
    (delete and re-create instead), so history stays clean."""

    payee_name: str | None = Field(default=None, min_length=1, max_length=100)
    amount: Decimal | None = Field(default=None, gt=0, le=MAX_RUPEES, decimal_places=2)
    due_day: int | None = Field(default=None, ge=1, le=31)
    remind_days_before: list[int] | None = Field(default=None, min_length=1, max_length=3)
    remind_hour: int | None = Field(default=None, ge=6, le=22)
    is_active: bool | None = None  # pause/resume reminders without deleting

    @field_validator("remind_days_before")
    @classmethod
    def days_ok(cls, v):
        return _check_days_before(v) if v is not None else v

    @model_validator(mode="after")
    def not_empty(self):
        if not self.model_fields_set:
            raise ValueError("send at least one field to update")
        return self


class ObligationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: Kind
    category: Category
    payee_name: str | None
    amount: Decimal
    due_day: int
    remind_days_before: list[int]
    remind_hour: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ObligationPage(BaseModel):
    items: list[ObligationOut]
    next_cursor: int | None  # pass this as ?cursor= to get the next page


# ---------- Reminders & payments ----------

class MarkPaidIn(BaseModel):
    """Which month is being paid. The app sends the period shown on the reminder
    card, so a double tap sends the SAME period and creates only one payment.
    If omitted, we use the current (earliest unpaid) cycle."""
    period: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$", examples=["2026-12"])


class ReminderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    obligation_id: int
    period: str
    due_date: date
    days_before: int
    fire_at: datetime  # UTC
    status: ReminderStatus


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    obligation_id: int
    period: str
    amount: Decimal
    paid_at: datetime

"""
REST API endpoints (version 1).

All routes start with /v1 so we can ship /v2 later without breaking old app versions.

AUTH NOTE: to keep this demo simple, the caller sends their user id in the
`X-User-Id` header. In production this would be a JWT access token
(Authorization: Bearer <token>) checked by the same `current_user` dependency,
so no endpoint code would change.
"""
from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import services
from app.database import get_db
from app.errors import Unauthorized
from app.models import Category, Kind, User
from app.schemas import (
    ObligationCreate, ObligationOut, ObligationPage, ObligationUpdate,
    MarkPaidIn, PaymentOut, ReminderOut, UserCreate, UserOut, UserUpdate,
)

router = APIRouter(prefix="/v1")


def current_user(
    x_user_id: int | None = Header(default=None), db: Session = Depends(get_db)
) -> User:
    """Who is calling? (JWT in production, header in this demo.)"""
    if x_user_id is None:
        raise Unauthorized("Missing X-User-Id header")
    return services.get_user(db, x_user_id)


# ------------------------------------------------------------ health

@router.get("/health", tags=["ops"])
def health(db: Session = Depends(get_db)):
    """Used by the load balancer / Kubernetes to check the app is alive."""
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


# ------------------------------------------------------------ users

@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED, tags=["users"])
def sign_up(data: UserCreate, db: Session = Depends(get_db)):
    """Create a user (stands in for a real sign-up/OTP flow)."""
    return services.create_user(db, data)


@router.get("/users/me", response_model=UserOut, tags=["users"])
def me(user: User = Depends(current_user)):
    return user


@router.patch("/users/me", response_model=UserOut, tags=["users"])
def update_me(data: UserUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Changing timezone re-plans every reminder (9 AM Delhi != 9 AM Dubai)."""
    return services.update_user(db, user, data)


# ------------------------------------------------------------ obligations (CRUD)

@router.post("/obligations", response_model=ObligationOut, status_code=status.HTTP_201_CREATED, tags=["obligations"])
def create_obligation(data: ObligationCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Add a salary or bill. Its upcoming reminders are created in the same transaction."""
    return services.create_obligation(db, user, data)


@router.get("/obligations", response_model=ObligationPage, tags=["obligations"])
def list_obligations(
    kind: Kind | None = None,
    category: Category | None = None,
    cursor: int | None = Query(default=None, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """List items, e.g. /v1/obligations?kind=salary&limit=20"""
    items, next_cursor = services.list_obligations(
        db, user, kind=kind, category=category, cursor=cursor, limit=limit
    )
    return {"items": items, "next_cursor": next_cursor}


@router.get("/obligations/{ob_id}", response_model=ObligationOut, tags=["obligations"])
def get_obligation(ob_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.get_obligation(db, user, ob_id)


@router.patch("/obligations/{ob_id}", response_model=ObligationOut, tags=["obligations"])
def update_obligation(
    ob_id: int, data: ObligationUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Partial update. Changing due_day / reminder rule re-plans future reminders."""
    return services.update_obligation(db, user, ob_id, data)


@router.delete("/obligations/{ob_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["obligations"])
def delete_obligation(ob_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Soft delete + cancel unsent reminders. Payment history is kept."""
    services.delete_obligation(db, user, ob_id)


@router.post("/obligations/{ob_id}/mark-paid", response_model=PaymentOut, tags=["obligations"])
def mark_paid(
    ob_id: int, data: MarkPaidIn | None = None,
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    """Stops that month's remaining reminders and plans next month.
    Safe to call twice with the same period (returns the same payment)."""
    return services.mark_paid(db, user, ob_id, period=data.period if data else None)


# ------------------------------------------------------------ reminders & payments

@router.get("/reminders/upcoming", response_model=list[ReminderOut], tags=["reminders"])
def upcoming(limit: int = Query(default=50, ge=1, le=200), user: User = Depends(current_user), db: Session = Depends(get_db)):
    """What will I be reminded about next? (Home screen of the app.)"""
    return services.upcoming_reminders(db, user.id, limit)


@router.get("/payments", response_model=list[PaymentOut], tags=["payments"])
def payments(limit: int = Query(default=50, ge=1, le=200), user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Payment history, newest first."""
    return services.list_payments(db, user, limit)

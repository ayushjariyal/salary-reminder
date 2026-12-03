"""
The scheduling engine.

1) dispatch_due_reminders  (runs every minute via Celery Beat)
   "Which reminders are due now?" -> mark them queued -> put one task per reminder on the queue.

2) send_reminder  (runs on many workers in parallel)
   Sends one reminder. Retries on temporary errors, falls back to SMS,
   then schedules next month's reminders.

3) requeue_stuck_reminders  (safety net, every 5 minutes)
   If something crashed between "queued" and "sent", put the reminder back.
"""
import logging
import random
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.celery_app import celery
from app.config import settings
from app.database import SessionLocal
from app.models import Payment, Reminder, ReminderStatus, utcnow
from app.notifier import PermanentError, TemporaryError, build_message, send_push, send_sms
from app.services import schedule_next_cycle

log = logging.getLogger("tasks")


# ------------------------------------------------------------------ 1. dispatcher

def claim_due_reminders(db: Session, now: datetime, batch_size: int) -> list[int]:
    """
    Pick up to `batch_size` due reminders and mark them 'queued', in ONE transaction.

    FOR UPDATE SKIP LOCKED is the key trick (Postgres):
      - FOR UPDATE   -> lock the rows we picked, so nobody else picks them.
      - SKIP LOCKED  -> if another dispatcher already locked some rows, skip them
                        instead of waiting.
    So we can run 2, 5 or 10 dispatchers at once and no reminder is picked twice.
    """
    rows = db.scalars(
        select(Reminder)
        .where(Reminder.status == ReminderStatus.scheduled, Reminder.fire_at <= now)
        .order_by(Reminder.fire_at)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()
    for r in rows:
        r.status = ReminderStatus.queued
        r.queued_at = now
    db.commit()  # locks are released here; these rows are now "owned" by the queue
    return [r.id for r in rows]


@celery.task(name="app.tasks.dispatch_due_reminders")
def dispatch_due_reminders(now: str | None = None) -> int:
    """Runs every minute. Returns how many reminders it queued."""
    now_dt = datetime.fromisoformat(now) if now else utcnow()
    total = 0
    with SessionLocal() as db:
        while True:  # keep going in batches until nothing is due
            ids = claim_due_reminders(db, now_dt, settings.DISPATCH_BATCH_SIZE)
            for rid in ids:
                # Small random delay spreads the 9:00 AM spike over a few minutes.
                delay = random.randint(0, settings.SEND_JITTER_SECONDS)
                send_reminder.apply_async(args=[rid], countdown=delay)
            total += len(ids)
            if len(ids) < settings.DISPATCH_BATCH_SIZE:
                break
    if total:
        log.info("Dispatcher queued %s reminders", total)
    return total


# ------------------------------------------------------------------ 2. sender

@celery.task(
    name="app.tasks.send_reminder",
    bind=True,
    max_retries=5,
)
def send_reminder(self, reminder_id: int) -> str:
    with SessionLocal() as db:
        r = db.get(Reminder, reminder_id)

        # Idempotency guard: if it was already sent/cancelled (e.g. this task
        # got delivered twice after a crash), do nothing.
        if r is None or r.status != ReminderStatus.queued:
            return "skipped"

        ob = r.obligation
        user = ob.user

        # Things may have changed since the reminder was planned.
        already_paid = db.scalar(
            select(Payment.id).where(Payment.obligation_id == ob.id, Payment.period == r.period)
        )
        if ob.deleted_at is not None or not ob.is_active or already_paid:
            r.status = ReminderStatus.cancelled
            db.commit()
            return "cancelled"

        # Build the text from the LATEST data (if the amount was edited, we show the new one).
        title, body = build_message(ob.category.value, ob.payee_name, ob.amount, r.due_date, r.days_before)
        r.attempts += 1

        try:
            send_push(user.id, title, body)
            r.channel = "push"
        except TemporaryError as exc:
            if self.request.retries < self.max_retries:
                # Retry with exponential backoff: 30s, 60s, 120s, 240s, 480s.
                r.last_error = str(exc)[:500]
                db.commit()
                raise self.retry(exc=exc, countdown=30 * 2 ** self.request.retries)
            # Out of retries -> fall back to SMS.
            return _fallback_to_sms(db, r, user.phone, f"{title}. {body}", str(exc))
        except PermanentError as exc:
            # e.g. the device token is invalid. Retrying won't help -> SMS now.
            return _fallback_to_sms(db, r, user.phone, f"{title}. {body}", str(exc))

        _mark_sent_and_roll_forward(db, r)
        return "sent"


def _fallback_to_sms(db: Session, r: Reminder, phone: str, text: str, push_error: str) -> str:
    try:
        send_sms(phone, text)
        r.channel = "sms"
        r.last_error = f"push failed: {push_error}"[:500]
        _mark_sent_and_roll_forward(db, r)
        return "sent_sms"
    except Exception as exc:  # both channels failed
        r.status = ReminderStatus.failed
        r.last_error = f"push: {push_error} | sms: {exc}"[:500]
        db.commit()
        log.error("Reminder %s failed on all channels", r.id)  # alert via Sentry in production
        return "failed"


def _mark_sent_and_roll_forward(db: Session, r: Reminder) -> None:
    r.status = ReminderStatus.sent
    r.sent_at = utcnow()
    # If that was the LAST reminder for this month, plan next month now.
    # This "rolling" approach means we only ever store 1 month of future reminders.
    left = db.scalar(
        select(Reminder.id).where(
            Reminder.obligation_id == r.obligation_id,
            Reminder.status.in_([ReminderStatus.scheduled, ReminderStatus.queued]),
            Reminder.id != r.id,
        )
    )
    if not left:
        schedule_next_cycle(db, r.obligation, r.obligation.user, after_period=r.period)
    db.commit()


# ------------------------------------------------------------------ 3. safety net

@celery.task(name="app.tasks.requeue_stuck_reminders")
def requeue_stuck_reminders() -> int:
    """
    If the dispatcher marked a reminder 'queued' but the task was lost
    (e.g. Redis restarted), it would never be sent. Put such rows back to
    'scheduled' so the next dispatcher run picks them up again.
    """
    cutoff = utcnow() - timedelta(minutes=settings.STUCK_AFTER_MINUTES + settings.SEND_JITTER_SECONDS // 60)
    with SessionLocal() as db:
        n = db.execute(
            update(Reminder)
            .where(Reminder.status == ReminderStatus.queued, Reminder.queued_at < cutoff)
            .values(status=ReminderStatus.scheduled)
        ).rowcount
        db.commit()
    if n:
        log.warning("Re-queued %s stuck reminders", n)
    return n

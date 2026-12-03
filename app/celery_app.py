"""
Celery setup: background workers + the every-minute clock (Celery Beat).

Run:
  celery -A app.celery_app worker --loglevel=info   # sends notifications
  celery -A app.celery_app beat   --loglevel=info   # runs the dispatcher every minute
"""
import os

from celery import Celery

from app.config import settings

celery = Celery("reminders", broker=settings.REDIS_URL, include=["app.tasks"])

celery.conf.update(
    timezone="UTC",
    # acks_late: a task is removed from the queue only AFTER it finishes.
    # If a worker crashes mid-task, another worker picks it up again.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Each worker takes 1 task at a time, so a slow task doesn't hold others hostage.
    worker_prefetch_multiplier=1,
    # The clock: run the dispatcher every 60 seconds, and the stuck-task fixer every 5 min.
    beat_schedule={
        "dispatch-due-reminders": {"task": "app.tasks.dispatch_due_reminders", "schedule": 60.0},
        "requeue-stuck-reminders": {"task": "app.tasks.requeue_stuck_reminders", "schedule": 300.0},
    },
    # Tests set CELERY_EAGER=1 so tasks run immediately in-process (no Redis needed).
    task_always_eager=os.getenv("CELERY_EAGER") == "1",
)

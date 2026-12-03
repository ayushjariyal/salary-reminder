"""
All settings in one place.

Values are read from environment variables, so the same code runs on a laptop,
in Docker, or in production. Only the env vars change.
"""
import os


class Settings:
    # Postgres in Docker/production. Tests override this with SQLite.
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL", "postgresql+psycopg2://app:app@localhost:5432/reminders"
    )

    # Redis is the Celery queue (the "to-do list" for workers).
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    # How many due reminders the dispatcher picks in one go.
    # Small batches = short DB locks. The dispatcher loops until nothing is due.
    DISPATCH_BATCH_SIZE: int = int(os.getenv("DISPATCH_BATCH_SIZE", "1000"))

    # Max random delay (seconds) added to each send, to flatten the 9 AM spike.
    SEND_JITTER_SECONDS: int = int(os.getenv("SEND_JITTER_SECONDS", "900"))

    # A user can't create more than this many obligations (stops abuse/bugs).
    MAX_OBLIGATIONS_PER_USER: int = 20

    # If a reminder is stuck in "queued" longer than this, put it back to "scheduled".
    STUCK_AFTER_MINUTES: int = 15

    # Max amount for one payment: Rs 10,00,000 (stored in paise, see models.py).
    MAX_AMOUNT_PAISE: int = 10_00_000 * 100


settings = Settings()

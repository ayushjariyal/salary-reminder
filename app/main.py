"""
App entry point.  Run:  uvicorn app.main:app --reload
Interactive API docs:   http://localhost:8000/docs
"""
import logging

from fastapi import FastAPI

from app.api import router
from app.database import Base, engine
from app.errors import register_error_handlers

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="Monthly Payment Reminders",
    description="Reminds users to pay staff salaries (cook, cleaner, driver, dog walker) and bills (rent, electricity).",
    version="1.0.0",
)
register_error_handlers(app)
app.include_router(router)

# Demo shortcut: create tables on start. In production we use Alembic migrations
# (versioned, reviewable schema changes) instead.
Base.metadata.create_all(bind=engine)

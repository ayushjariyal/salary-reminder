"""
Database connection setup (SQLAlchemy).

`get_db` gives each API request its own session and always closes it,
even if the request fails.
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

# pool_pre_ping: check a connection is alive before using it
# (avoids errors after the DB restarts).
engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """All tables (models) inherit from this."""


def get_db():
    """FastAPI dependency: open a session for one request, close it after."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

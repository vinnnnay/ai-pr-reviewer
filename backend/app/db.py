"""Database engine and session helpers using SQLModel."""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

_engine: Engine | None = None


def get_engine(database_url: str | None = None) -> Engine:
    """Create or return the singleton SQLAlchemy engine."""
    global _engine
    if database_url is not None:
        is_sqlite = database_url.startswith("sqlite")
        connect_args = {"check_same_thread": False} if is_sqlite else {}
        return create_engine(
            database_url,
            echo=False,
            connect_args=connect_args,
            pool_pre_ping=not is_sqlite,
            pool_recycle=300,
        )

    if _engine is None:
        url = get_settings().database_url
        is_sqlite = url.startswith("sqlite")
        connect_args = {"check_same_thread": False} if is_sqlite else {}
        _engine = create_engine(
            url,
            echo=False,
            connect_args=connect_args,
            pool_pre_ping=not is_sqlite,
            pool_recycle=300,
        )
    return _engine


def reset_engine() -> None:
    """Dispose and clear the cached engine (used in tests)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


def create_db_and_tables(engine: Engine | None = None) -> None:
    """Initialize all SQLModel tables if they do not exist."""
    target = engine or get_engine()
    SQLModel.metadata.create_all(target)


def get_session() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a SQLModel Session."""
    with Session(get_engine()) as session:
        yield session


@contextmanager
def session_scope(engine: Engine | None = None) -> Generator[Session, None, None]:
    """Context manager for background jobs and scripts."""
    target = engine or get_engine()
    with Session(target) as session:
        yield session

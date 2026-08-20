"""Database engine, session factory and declarative base."""
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "vocab.db"

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency yielding a scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401  (register mappers before create_all)
    from .services import config  # noqa: F401  (registers the settings table)

    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Additive migration so an existing vocab.db keeps its rows.

    SQLAlchemy's create_all only creates missing tables, never missing columns.
    """
    from sqlalchemy import inspect, text

    wanted = {
        "words": {"vn_word": "TEXT DEFAULT \'\'"},
        "writing_sessions": {"dismissed": "TEXT DEFAULT \'[]\'"},
    }
    inspector = inspect(engine)

    with engine.begin() as connection:
        for table, columns in wanted.items():
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))

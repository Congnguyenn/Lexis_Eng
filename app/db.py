"""Database engine, session factory and declarative base."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "vocab.db"
REPLICA_PATH = BASE_DIR / "vocab-replica.db"

# A local SQLite file cannot be shared between machines: it is binary, so Git
# cannot merge it, and file-sync tools risk corrupting it mid-write. Pointing
# VOCAB_DATABASE_URL at a server removes the problem instead of managing it -
# there is then one collection, not several copies. Unset, the app stays the
# self-contained local file it has always been.
DATABASE_URL = os.environ.get("VOCAB_DATABASE_URL") or f"sqlite:///{DB_PATH}"
AUTH_TOKEN = os.environ.get("VOCAB_AUTH_TOKEN", "")

# Turso hands out libsql:// URLs; http(s):// is the same protocol unencrypted,
# which is what a libsql-server on the local network speaks.
REMOTE_SCHEMES = ("libsql://", "http://", "https://")

# Set when the app had to open the replica read-only because the primary
# could not be reached at startup. Read by the sync panel.
OFFLINE_READONLY = False


def make_engine(url: str, auth_token: str = "", replica_path: Path | None = None):
    """Build an engine for `url`, applying the arguments its driver accepts.

    Three shapes, because the three backends want different things:

    * Turso / libSQL - an *embedded replica*. The app talks to a real SQLite
      file on this machine, so reads never wait on the network and studying
      works offline; libSQL streams writes to the primary and pulls the other
      machines' writes down on connect and on demand. This is the only mode
      where "sync" is a real operation rather than a no-op.
    * Postgres - pool_pre_ping, so a hosted database dropping idle connections
      surfaces as a fresh connection rather than an error mid-request.
    * SQLite - check_same_thread, which is SQLite-only and raises elsewhere.
    """
    global OFFLINE_READONLY

    if url.startswith(REMOTE_SCHEMES):
        replica = replica_path or REPLICA_PATH
        try:
            built = create_engine(
                f"sqlite+libsql:///{replica}",
                connect_args={
                    "sync_url": url,
                    "auth_token": auth_token or AUTH_TOKEN,
                    "check_same_thread": False,
                },
            )
            # libSQL handshakes with the primary when a connection opens, so
            # force that here: an unreachable server must be handled at startup
            # rather than surfacing halfway through the learner's first quiz.
            built.connect().close()
            OFFLINE_READONLY = False
            return built
        except Exception:
            if not replica.exists():
                raise  # no local copy yet - there is nothing to fall back to
            # Offline, but a replica is on disk. Serve it READ-ONLY: writes made
            # here would never reach the primary (libSQL forwards writes over the
            # network; the Python SDK has no offline-write queue), so they would
            # sit on this machine forever while every other machine diverged.
            # Refusing them is worse than useless, but silent divergence is worse
            # than refusing.
            OFFLINE_READONLY = True
            return create_engine(
                f"sqlite:///file:{replica}?mode=ro&uri=true",
                connect_args={"check_same_thread": False},
            )
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


def is_replica(url: str = DATABASE_URL) -> bool:
    """Whether `url` runs in embedded-replica mode, the only syncable one."""
    return url.startswith(REMOTE_SCHEMES)


def sync_replica(target=None) -> bool:
    """Pull the primary's newer writes into the local replica.

    Returns False when the engine has nothing to sync (plain SQLite, Postgres),
    so callers can report "nothing to do" rather than treating it as failure.
    Network errors propagate: being offline is worth telling the learner about.
    """
    target = target or engine
    raw = target.raw_connection()
    try:
        inner = getattr(raw, "driver_connection", None)
        if inner is None or not hasattr(inner, "sync"):
            return False
        inner.sync()
        return True
    finally:
        raw.close()


engine = make_engine(DATABASE_URL)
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
        "words": {"vn_word": "TEXT DEFAULT \'\'", "starred": "BOOLEAN DEFAULT FALSE"},
        "writing_sessions": {"dismissed": "TEXT DEFAULT \'[]\'"},
    }
    inspector = inspect(engine)

    with engine.begin() as connection:
        for table, columns in wanted.items():
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))

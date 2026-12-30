"""Database engine, session factory and declarative base."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "vocab.db"
REPLICA_PATH = BASE_DIR / "vocab-replica.db"


def _load_env_file(path: Path = BASE_DIR / ".env") -> None:
    """Read KEY=value lines into the environment, without overriding a real one.

    An exported shell variable lives only in the terminal that exported it, so
    starting the app from a fresh tab silently fell back to the local file and
    every write went somewhere the other machines would never see. Config that
    belongs to the project should sit in the project.

    Deliberately not python-dotenv: this needs eight lines and no dependency.
    Anything already exported wins, which keeps `VOCAB_DATABASE_URL=... python
    main.py` working as a one-off override.
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().removeprefix("export ").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_env_file()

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

# A .env copied from the template but never filled in still parses, so the
# angle brackets travel all the way into libSQL's Rust URI parser, which panics
# with "InvalidUriChar" and a forty-line traceback. Catch it here, where the
# cause is still obvious and can be named.
if any(c in DATABASE_URL for c in "<>") or any(c in AUTH_TOKEN for c in "<>"):
    raise SystemExit(
        "File .env vẫn còn giá trị mẫu (<...>). Hãy điền URL và token Turso thật:\n"
        "  turso db show <database> --url\n"
        "  turso db tokens create <database>"
    )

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


def is_replica(url: str | None = None) -> bool:
    """Whether `url` runs in embedded-replica mode, the only syncable one.

    Read from the module global when not given, rather than defaulting to it in
    the signature: a default is bound once at import and would keep answering
    for the URL the app started with.
    """
    return (url if url is not None else DATABASE_URL).startswith(REMOTE_SCHEMES)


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


def reconnect() -> bool:
    """Try to rejoin the primary, replacing the read-only engine on success.

    A laptop opened on a train starts offline and, until now, stayed read-only
    until the app was restarted - the learner had to notice the connection had
    returned and act on it. Rebinding the sessionmaker instead means every
    session opened afterwards writes through to the server. Sessions already in
    flight keep the old engine, which is correct: they are read-only requests.

    Returns False when there is nothing to do or the primary is still away.
    """
    global engine, OFFLINE_READONLY

    if not is_replica() or not OFFLINE_READONLY:
        return False

    previous = engine
    rebuilt = make_engine(DATABASE_URL)
    if OFFLINE_READONLY:  # make_engine set it again: the primary is still gone
        rebuilt.dispose()
        return False

    engine = rebuilt
    SessionLocal.configure(bind=engine)
    previous.dispose()
    return True


def get_db():
    """FastAPI dependency yielding a scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Columns added after the first release; add_missing_columns creates them.
ADDED_COLUMNS = {
    "words": {"vn_word": "TEXT DEFAULT \'\'", "starred": "BOOLEAN DEFAULT FALSE",
              "profile": "TEXT NOT NULL DEFAULT \'\'",
              # TIMESTAMP, not DATETIME: Postgres has no DATETIME; SQLite accepts both.
              "due_at": "TIMESTAMP", "interval_days": "INTEGER DEFAULT 0"},
    "writing_sessions": {"dismissed": "TEXT DEFAULT \'[]\'",
                         "profile": "TEXT NOT NULL DEFAULT \'\'"},
}


def init_db() -> None:
    from . import models  # noqa: F401  (register mappers before create_all)
    from .services import config  # noqa: F401  (registers the settings table)

    Base.metadata.create_all(engine)
    if not OFFLINE_READONLY:
        add_missing_columns()
        return
    # A read-only replica cannot migrate. One synced after the primary was
    # migrated is fine; an older one would fail every query.
    from sqlalchemy import inspect

    inspector = inspect(engine)
    for table, columns in ADDED_COLUMNS.items():
        if set(columns) - {column["name"] for column in inspector.get_columns(table)}:
            raise SystemExit(
                "Đang offline và bản dữ liệu trên máy này cũ hơn phiên bản app. "
                "Hãy kết nối mạng, mở app một lần để cập nhật, sau đó dùng offline bình thường."
            )


def add_missing_columns(target=None) -> None:
    """Additive migration so an existing collection keeps its rows.

    SQLAlchemy's create_all only creates missing tables, never missing columns.

    `target` is the engine to migrate, defaulting to the app's own. migrate.py
    passes the destination explicitly: copying into a database whose `words`
    table predates a column would otherwise fail on the first insert, which is
    exactly the case when the copy is what adds that column.
    """
    from sqlalchemy import inspect, text

    target = target or engine

    inspector = inspect(target)

    with target.begin() as connection:
        for table, columns in ADDED_COLUMNS.items():
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        # Uniqueness used to be global; with profiles it is per profile. Existing
        # rows all carry profile "" at this point, so the new index cannot clash.
        indexes = {index["name"] for index in inspector.get_indexes("words")}
        if "ix_words_word" in indexes:
            connection.execute(text("DROP INDEX ix_words_word"))
        if "ix_words_profile_word" not in indexes:
            connection.execute(text(
                "CREATE UNIQUE INDEX ix_words_profile_word ON words (profile, word)"
            ))

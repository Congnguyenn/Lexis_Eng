"""Whole-collection export and import as one JSON document.

The database is the only irreplaceable thing this app owns, and it deliberately
stays out of Git. A plain JSON dump is what makes it portable: a backup that
outlives any hosting provider, a text file that can be diffed and committed,
and the migration path when VOCAB_DATABASE_URL moves the collection from the
local SQLite file to a shared server.
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, inspect, select, text
from sqlalchemy.orm import Session

from ..models import Word, WritingSession, utcnow
from .config import Setting

FORMAT_VERSION = 1

# writing_sessions.target_words embeds the id of every word it refers to, so a
# restore has to preserve primary keys rather than let them be reassigned.
TABLES = (Word, WritingSession, Setting)


def _dump(db: Session, model) -> list[dict]:
    """Every row, every column the database actually has, JSON-safe.

    Not Word.to_dict(): that one is shaped for the UI and drops example_pool.
    Only existing columns, so an older database (migrate.py's source is never
    migrated) still exports; _load fills the missing ones with defaults.
    """
    present = {c["name"] for c in inspect(db.get_bind()).get_columns(model.__tablename__)}
    columns = [c for c in model.__table__.columns if c.name in present]
    return [
        {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}
        for row in db.execute(select(*columns)).mappings()
    ]


def _load(model, data: dict):
    """Rebuild one row, turning the dump's ISO strings back into datetimes."""
    fields = {}
    for column in model.__table__.columns:
        if column.name not in data:
            continue
        value = data[column.name]
        if isinstance(column.type, DateTime) and isinstance(value, str):
            value = datetime.fromisoformat(value)
        fields[column.name] = value
    return model(**fields)


def export_all(db: Session) -> dict:
    payload = {"version": FORMAT_VERSION, "exported_at": utcnow().isoformat()}
    for model in TABLES:
        payload[model.__tablename__] = _dump(db, model)
    return payload


def import_all(db: Session, payload: dict) -> dict[str, int]:
    """Replace every table the payload carries. Returns the row counts written.

    Replacement, not merge: a backup describes one consistent collection, and
    merging two of them would need a per-word conflict rule the app does not
    have. Tables absent from the payload are left untouched.
    """
    version = payload.get("version")
    if version != FORMAT_VERSION:
        raise ValueError(
            f"Bản sao lưu ở phiên bản {version!r}, ứng dụng đọc phiên bản {FORMAT_VERSION}."
        )

    counts: dict[str, int] = {}
    for model in TABLES:
        rows = payload.get(model.__tablename__)
        if rows is None:
            continue
        db.query(model).delete()
        db.add_all([_load(model, row) for row in rows])
        counts[model.__tablename__] = len(rows)
    db.commit()
    _resync_sequences(db)
    return counts


def _resync_sequences(db: Session) -> None:
    """Realign Postgres id counters with the ids just restored.

    Postgres keeps the next id in a sequence that an explicit id does not
    advance, so without this the first word added after a restore collides with
    a restored one. SQLite derives the next rowid from the table itself and
    needs nothing.
    """
    if db.get_bind().dialect.name != "postgresql":
        return

    for model in TABLES:
        primary = list(model.__table__.primary_key.columns)[0]
        if not isinstance(primary.type, Integer):  # settings.key is a string
            continue
        # Names come from our own mappers, never from the payload.
        db.execute(
            text(
                f"SELECT setval(pg_get_serial_sequence('{model.__tablename__}', "
                f"'{primary.name}'), COALESCE((SELECT MAX({primary.name}) "
                f"FROM {model.__tablename__}), 1))"
            )
        )
    db.commit()

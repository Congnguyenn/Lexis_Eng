"""Keeping this machine's copy current, and showing the learner that it is.

Only the embedded-replica backend has a real sync: it holds a local SQLite file
that has to be told to pull the other machines' writes. Postgres and a plain
local file have nothing to pull - there is either one shared database or one
machine - so for them this module reports the truth instead of inventing a
reassuring animation.

The snapshot is separate and always useful: a JSON copy on this disk means a
lost account, a mistaken restore or an expired free tier costs nothing.
"""
import asyncio
import json
import logging
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import text

from .. import db as db_module
from ..db import BASE_DIR, DATABASE_URL, SessionLocal, is_replica, sync_replica
from ..models import Word, WritingSession, utcnow
from . import backup as backup_service

log = logging.getLogger("vocab")

BACKUP_DIR = BASE_DIR / "backups"
KEEP_SNAPSHOTS = 10

# How often the background loop asks the primary for the other machines' work.
# Only this direction needs a timer: libSQL sends writes to the primary as they
# are made, so "app -> server" is already continuous. Sixty seconds is well
# under the time it takes to walk to another machine and notice a word missing.
SYNC_EVERY_SECONDS = max(10, int(os.environ.get("VOCAB_SYNC_SECONDS", "60")))

_last_sync: datetime | None = None
_last_error: str | None = None


def _redact(url: str) -> str:
    """A URL fit to display: host and database only, never the credentials."""
    parts = urlsplit(url)
    if not parts.netloc:
        return Path(url.replace("sqlite:///", "")).name or url
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def backend() -> str:
    if is_replica():
        return "turso"
    if DATABASE_URL.startswith("sqlite"):
        return "local"
    return "server"


def _counts() -> dict[str, int]:
    session = SessionLocal()
    try:
        return {
            "words": session.query(Word).count(),
            "writing_sessions": session.query(WritingSession).count(),
        }
    finally:
        session.close()


def _probe() -> tuple[bool, int | None, str | None]:
    """Can the app read its own data, and how fast? Never raises.

    For an embedded replica this deliberately asks the *local* file, because
    that is what studying depends on. Whether the primary is reachable is a
    different question, answered by _remote_ok() - conflating the two once made
    this panel claim "connected" while the network was down.
    """
    started = time.perf_counter()
    try:
        with db_module.engine.connect() as connection:
            connection.execute(text("select 1"))
        return True, round((time.perf_counter() - started) * 1000), None
    except Exception as error:  # noqa: BLE001 - any driver error means unreachable
        return False, None, str(error)[:200]


def _remote_ok() -> bool | None:
    """Was the server reachable last time we tried? None if we never have.

    Read from the last sync attempt rather than probed fresh: reaching a
    sleeping or absent primary costs a multi-second handshake timeout, far too
    slow for a panel the learner refreshes. The explicit sync button is what
    updates this.
    """
    if not is_replica():
        return None
    if _last_error:
        return False
    return True if _last_sync else None


def snapshots() -> list[Path]:
    """Newest first."""
    if not BACKUP_DIR.exists():
        return []
    return sorted(BACKUP_DIR.glob("lexis-*.json"), key=lambda p: p.name, reverse=True)


def snapshot() -> dict:
    """Write the collection to backups/ and drop all but the newest few."""
    BACKUP_DIR.mkdir(exist_ok=True)
    session = SessionLocal()
    try:
        payload = backup_service.export_all(session)
    finally:
        session.close()

    path = BACKUP_DIR / f"lexis-{utcnow():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    for stale in snapshots()[KEEP_SNAPSHOTS:]:
        stale.unlink(missing_ok=True)

    return {"file": path.name, "bytes": path.stat().st_size,
            "words": len(payload.get("words", []))}


def pull() -> dict:
    """Bring the local replica up to date. A no-op on the other backends."""
    global _last_sync, _last_error
    if db_module.OFFLINE_READONLY:
        # Started offline. Try to rejoin before giving up: recovering here means
        # both the timer and the Sync button heal the app, with no restart.
        if db_module.reconnect():
            log.info("reconnected to the primary - writes reach it again")
        else:
            return {"synced": False,
                    "reason": "Chưa kết nối được máy chủ nên đang ở chế độ chỉ đọc. "
                              f"App tự thử lại mỗi {SYNC_EVERY_SECONDS} giây."}
    if not is_replica():
        return {"synced": False, "reason": "Nguồn dữ liệu này không cần đồng bộ."}
    try:
        sync_replica()
    except Exception as error:  # noqa: BLE001 - offline is an expected outcome
        _last_error = str(error)[:200]
        log.warning("sync failed: %s", _last_error)
        return {"synced": False, "reason": f"Không kết nối được: {_last_error}"}
    _last_sync, _last_error = utcnow(), None
    return {"synced": True, "at": _last_sync.isoformat() + "Z"}


def _running_version() -> str:
    """"branch @ commit" of the code running now: Render's variables, else the local checkout."""
    branch = os.environ.get("RENDER_GIT_BRANCH", "")
    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not commit:
        try:
            def git(*args: str) -> str:
                return subprocess.run(["git", *args], cwd=BASE_DIR, capture_output=True,
                                      text=True, timeout=5).stdout.strip()
            branch, commit = git("rev-parse", "--abbrev-ref", "HEAD"), git("rev-parse", "HEAD")
        except (OSError, subprocess.SubprocessError):
            return ""
    return f"{branch} @ {commit[:7]}" if commit else ""


VERSION = _running_version()  # read once: the code does not change until a restart


def describe() -> dict:
    """Everything the sync panel shows, in one round trip."""
    local_ok, latency_ms, error = _probe()
    newest = snapshots()
    return {
        "version": VERSION,
        "backend": backend(),
        "target": _redact(DATABASE_URL),
        "syncable": is_replica(),
        "auto_sync_seconds": SYNC_EVERY_SECONDS if is_replica() else None,
        # Two separate truths: can I study right now, and is the server there.
        # An embedded replica can answer yes to the first and no to the second.
        "local_ok": local_ok,
        "read_only": db_module.OFFLINE_READONLY,
        "remote_ok": local_ok if not is_replica() else _remote_ok(),
        "latency_ms": latency_ms,
        "error": error or _last_error,
        "counts": _counts() if local_ok else None,
        "last_sync": _last_sync.isoformat() + "Z" if _last_sync else None,
        "last_snapshot": (
            {"file": newest[0].name,
             "at": datetime.fromtimestamp(newest[0].stat().st_mtime, timezone.utc).isoformat(),
             "bytes": newest[0].stat().st_size}
            if newest else None
        ),
        "snapshot_count": len(newest),
    }


async def keep_current() -> None:
    """Pull on a timer for as long as the app runs.

    Without this, a word added on another machine only appeared after a restart
    or a trip to the Settings screen to press Sync. The learner should not have
    to know which of their machines wrote a word last.
    """
    log.info("background sync every %ds", SYNC_EVERY_SECONDS)
    while True:
        await asyncio.sleep(SYNC_EVERY_SECONDS)
        try:
            await asyncio.to_thread(pull)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a bad tick must not end the loop
            log.warning("background sync tick failed: %s", error)


def on_startup() -> None:
    """Pull once and take a snapshot, so a freshly opened machine is current.

    Neither step may stop the app: a laptop opened on a train still has to
    serve the local replica.
    """
    if is_replica() and not db_module.OFFLINE_READONLY:
        result = pull()
        log.info("startup sync: %s", "ok" if result["synced"] else result.get("reason"))
    elif db_module.OFFLINE_READONLY:
        log.warning("started offline: replica is read-only until the server is reachable")
    try:
        written = snapshot()
        log.info("startup snapshot: %s (%d words)", written["file"], written["words"])
    except Exception as error:  # noqa: BLE001
        log.warning("startup snapshot failed: %s", error)

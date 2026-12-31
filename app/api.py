"""FastAPI application: REST endpoints + static single-page UI."""
import asyncio
import json
import logging
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from . import access
from . import db as db_module
from .access import current_profile
from .db import SessionLocal, get_db, init_db
from .models import Word, WritingSession, utcnow
from .services import backup as backup_service
from .services import enrich as enrich_service
from .services import config as config_service
from .services import grammar, llm
from .services import quiz as quiz_service
from .services import sentence as sentence_service
from .services import sync as sync_service
from .services import writing as writing_service
from .services import translate, tts

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    # Pull the other machines' work down before the first screen renders, and
    # keep a JSON copy of what landed. Neither may stop the app from starting.
    await asyncio.to_thread(sync_service.on_startup)

    # Then keep pulling for as long as the app runs. Writes already travel to
    # the primary as they happen, so this timer is what makes the pair of them
    # a continuous two-way sync rather than a once-per-startup one.
    keeper = (
        asyncio.create_task(sync_service.keep_current())
        if sync_service.is_replica() else None
    )
    try:
        yield
    finally:
        if keeper:
            keeper.cancel()


app = FastAPI(title="Vocabulary Trainer", version="1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# Wrong passwords in the last minute, all clients together. Checked before a
# password is compared, so concurrent guesses cannot outrun it.
_wrong_guesses: deque[float] = deque()


def _refusal(request: Request, hostname: str | None) -> JSONResponse | None:
    """Why this request must not be served, or None.

    * DNS rebinding: a foreign Host header.
    * Strangers: no login cookie and no password, or too many wrong ones (20 a
      minute). The cookie is what keeps a flood of wrong guesses from locking
      out a learner who is already logged in.
    * Cross-site requests: a hostile page's <img> or form would carry the
      browser's saved password. Following a link to the page itself is fine.
    """
    if hostname not in access.ALLOWED_HOSTS:
        return JSONResponse({"detail": "Unknown host."}, status_code=403)

    # App icons hold no data, and installers may fetch them without credentials.
    path = request.url.path
    public_asset = path.startswith("/static/icons/") and ".." not in path and request.method == "GET"
    if (access.PASSWORD and not public_asset
            and not access.login_ok(request.cookies.get(access.LOGIN_COOKIE, ""))):
        now = time.monotonic()
        while _wrong_guesses and now - _wrong_guesses[0] > 60:
            _wrong_guesses.popleft()
        given = request.headers.get("authorization", "")
        if given and len(_wrong_guesses) >= 20:
            return JSONResponse({"detail": "Too many wrong passwords; wait a minute."},
                                status_code=429)
        if not access.password_ok(given):
            if given:  # a wrong guess, not the browser's first visit
                _wrong_guesses.append(now)
            return JSONResponse({"detail": "Password required."}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Lexis", charset="UTF-8"'})

    origin = request.headers.get("origin")
    # Only the page itself: iframes navigate too, and must not reach the API.
    navigation = request.url.path == "/" and request.method == "GET"
    if (origin and urlparse(origin).hostname not in access.ALLOWED_HOSTS) or (
        request.headers.get("sec-fetch-site") in {"cross-site", "same-site"} and not navigation
    ):
        return JSONResponse({"detail": "Yêu cầu từ trang khác đã bị chặn."}, status_code=403)
    return None


@app.middleware("http")
async def guard(request: Request, call_next):
    hostname = urlparse(f"//{request.headers.get('host', '')}").hostname
    refusal = _refusal(request, hostname)
    response = refusal or await call_next(request)
    if (access.PASSWORD and refusal is None
            and access.password_ok(request.headers.get("authorization", ""))
            and not access.login_ok(request.cookies.get(access.LOGIN_COOKIE, ""))):
        # The password itself was just accepted (not a public icon, not the
        # cookie): log this browser in for 30 days.
        response.set_cookie(access.LOGIN_COOKIE, access.LOGIN_TOKEN, max_age=30 * 86400,
                            httponly=True, samesite="lax",
                            secure=bool(access.PUBLIC_HOST) and hostname == access.PUBLIC_HOST)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if access.PUBLIC_HOST and hostname == access.PUBLIC_HOST:
        # Keep the password off plain HTTP, from the very first 401 on.
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    # Without it browsers guess freshness and serve a stale app after an edit;
    # "no-cache" still allows a cheap 304.
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(OperationalError)
async def readonly_guard(_: Request, error: OperationalError) -> JSONResponse:
    """Offline means read-only, and the learner deserves to be told why.

    make_engine falls back to a read-only replica when the primary is
    unreachable, so every write raises here instead of being silently lost.
    """
    if "readonly database" in str(error.orig):
        return JSONResponse(
            {"detail": "Đang offline: chỉ xem được, chưa ghi được. "
                       "App tự kết nối lại khi có mạng — không cần khởi động lại."},
            status_code=503,
        )
    raise error


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# --------------------------------------------------------------------------
# Profiles: every query below goes through these, so one learner never sees
# or scores the other's words.
# --------------------------------------------------------------------------
Profile = Depends(current_profile)


def _words(db: Session, profile: str):
    return db.query(Word).filter(Word.profile == profile)


def _sessions(db: Session, profile: str):
    return db.query(WritingSession).filter(WritingSession.profile == profile)


def _find(db: Session, profile: str, term: str) -> Word | None:
    return _words(db, profile).filter(func.lower(Word.word) == term).first()


# Scores are written after the reply: with Turso every write is a network round
# trip, and the learner should see "correct" the moment the answer is checked.
# One worker keeps the writes in order.
SCORED_FIELDS = ("score", "times_seen", "times_correct", "due_at", "interval_days", "last_reviewed")
_writer = ThreadPoolExecutor(max_workers=1)


def _save_after_reply(db: Session, row: Word) -> None:
    if db_module.OFFLINE_READONLY:
        db.commit()  # raises: offline must still be reported, not silently dropped
        return
    word_id, profile = row.id, row.profile
    values = {field: getattr(row, field) for field in SCORED_FIELDS}
    db.rollback()
    _writer.submit(_write_scores, word_id, profile, values)


def _write_scores(word_id: int, profile: str, values: dict) -> None:
    db = SessionLocal()
    try:
        _words(db, profile).filter(Word.id == word_id).update(values, synchronize_session=False)
        db.commit()
    except Exception:  # noqa: BLE001 - no request to fail any more; keep the reason
        logging.getLogger("vocab").exception("saving the score of word %s failed", word_id)
    finally:
        db.close()


@app.get("/api/profiles")
def profiles(profile: str = Profile) -> dict:
    return {"profiles": access.PROFILES, "current": profile or access.PROFILES[0]}


# --------------------------------------------------------------------------
# Word list / stats
# --------------------------------------------------------------------------
SORTABLE = {
    "word": Word.word,
    "part_of_speech": Word.part_of_speech,
    "score": Word.score,
    "times_seen": Word.times_seen,
    "last_reviewed": Word.last_reviewed,
    "date_added": Word.date_added,
    "due_at": Word.due_at,
}


@app.get("/api/words")
def list_words(
    q: str = "",
    sort: str = "date_added",
    order: str = "desc",
    db: Session = Depends(get_db),
    profile: str = Profile,
) -> list[dict]:
    query = _words(db, profile)
    if q.strip():
        pattern = f"%{q.strip().lower()}%"
        query = query.filter(
            func.lower(Word.word).like(pattern) | func.lower(Word.part_of_speech).like(pattern)
        )
    column = SORTABLE.get(sort, Word.date_added)
    query = query.order_by(column.desc() if order == "desc" else column.asc())
    return [w.to_dict() for w in query.all()]


@app.get("/api/stats")
def stats(db: Session = Depends(get_db), profile: str = Profile) -> dict:
    def count(*conditions) -> int:
        return db.query(func.count(Word.id)).filter(Word.profile == profile, *conditions).scalar() or 0

    average = db.query(func.avg(Word.score)).filter(Word.profile == profile).scalar() or 0
    now = utcnow()
    week_ago = now - timedelta(days=7)
    return {
        "total": count(),
        "average_score": round(float(average), 1),
        "added_this_week": count(Word.date_added >= week_ago),
        "due_for_review": count(Word.due_at.is_(None) | (Word.due_at <= now)),
        "starred": count(Word.starred.is_(True)),
    }


# --------------------------------------------------------------------------
# Adding words (streamed, one server-sent event per word)
# --------------------------------------------------------------------------
def _split_words(raw: str) -> list[str]:
    parts = [p.strip().lower() for p in raw.replace("\n", ",").split(",")]
    return list(dict.fromkeys([p for p in parts if p]))


# Columns a client is allowed to persist; anything else in a preview payload
# (source, typed_as, missing, ...) is presentation metadata and is dropped.
SAVEABLE = {
    "word", "part_of_speech", "vn_definition", "en_definition", "phonetic",
    "vn_word", "examples_en", "examples_vn", "synonyms_en", "synonyms_vn",
    "antonyms_en", "antonyms_vn", "other_forms", "example_pool",
}


def _preview(term: str, profile: str) -> dict:
    """Blocking: enrich one term without touching the database."""
    db = SessionLocal()
    try:
        data = enrich_service.enrich(term)
        existing = _find(db, profile, data["word"])
        if existing:
            return {"status": "duplicate", "typed": term, "data": existing.to_dict()}
        return {"status": "preview", "typed": term, "data": data}
    except enrich_service.UnknownTerm as exc:  # a typo, not a fault: no traceback in the log
        return {"status": "error", "typed": term, "data": {"word": term}, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - one bad term must not kill the batch
        logging.getLogger("vocab").exception("lookup failed for %s", term)
        return {"status": "error", "typed": term, "data": {"word": term}, "error": str(exc)}
    finally:
        db.close()


@app.get("/api/words/stream")
async def add_words_stream(
    words: str = Query(..., description="Comma/newline separated"), profile: str = Profile,
):
    """Look terms up and stream previews back; nothing is saved here.

    Saving is a separate, explicit POST /api/words so a lookup can be discarded.
    """
    targets = _split_words(words)

    async def events():
        yield f"data: {json.dumps({'status': 'begin', 'words': targets})}\n\n"
        for word in targets:
            result = await asyncio.to_thread(_preview, word, profile)
            yield f"data: {json.dumps(result)}\n\n"
        yield f"data: {json.dumps({'status': 'done'})}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------
# Per-word actions
# --------------------------------------------------------------------------
@app.post("/api/words", status_code=201)
def save_word(
    payload: dict = Body(...), db: Session = Depends(get_db), profile: str = Profile,
) -> dict:
    """Persist a previewed lookup the user chose to keep."""
    word = (payload.get("word") or "").strip().lower()
    if not word:
        raise HTTPException(status_code=400, detail="Thiếu từ cần lưu.")

    existing = _find(db, profile, word)
    if existing:
        return existing.to_dict()

    fields = {k: v for k, v in payload.items() if k in SAVEABLE and k != "word"}
    row = Word(word=word, profile=profile, score=config_service.get("new_word_score"), **fields)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row.to_dict()


@app.post("/api/translate")
async def translate_texts(payload: dict = Body(...)) -> dict:
    """Ad-hoc EN->VI, used by preview cards that have no database row yet."""
    texts = [str(t) for t in (payload.get("texts") or [])][:12]
    return {"translations": await asyncio.to_thread(translate.many_to_vi, texts)}


def _as_int(value, default: int = 0) -> int:
    """Tolerant int cast - a malformed field is a bad request, not a crash."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _require(db: Session, word_id: int, profile: str) -> Word:
    """The word, if it exists and belongs to this profile. Another profile's id is a 404."""
    row = db.get(Word, word_id)
    if not row or row.profile != profile:
        raise HTTPException(status_code=404, detail="Word not found")
    return row


@app.delete("/api/words/{word_id}")
def delete_word(word_id: int, db: Session = Depends(get_db), profile: str = Profile) -> dict:
    # One statement: with Turso every write is a network round trip, so no
    # SELECT first; the profile filter keeps another learner's ids out.
    deleted = _words(db, profile).filter(Word.id == word_id).delete(synchronize_session=False)
    db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="Không tìm thấy từ này.")
    return {"status": "deleted", "id": word_id}


@app.patch("/api/words/{word_id}")
def edit_word(
    word_id: int, payload: dict = Body(...), db: Session = Depends(get_db),
    profile: str = Profile,
) -> dict:
    """Manual fill-in for whatever the automatic lookup could not find."""
    row = _require(db, word_id, profile)
    editable = {
        "part_of_speech",
        "vn_word",
        "vn_definition",
        "en_definition",
        "examples_en",
        "examples_vn",
        "synonyms_en",
        "antonyms_en",
    }
    for key, value in payload.items():
        if key in editable:
            setattr(row, key, value)
    db.commit()
    return row.to_dict()


@app.post("/api/words/{word_id}/reset")
def reset_word_score(word_id: int, db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """Send one word back to zero, keeping its history counters intact."""
    row = _require(db, word_id, profile)
    row.score = 0
    row.due_at, row.interval_days = None, 0  # due again now, gaps start over
    db.commit()
    db.refresh(row)
    return row.to_dict()


@app.post("/api/words/star/clear")
def clear_starred(db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """Empty the picked list in one call.

    A picked list is meant to be worked through and then thrown away, so the
    alternative - unstarring a dozen words one row at a time - would be enough
    friction to stop the learner using the feature a second time.
    """
    cleared = _words(db, profile).filter(Word.starred.is_(True)).update({Word.starred: False})
    db.commit()
    return {"cleared": cleared}


@app.post("/api/words/{word_id}/star")
def star_word(
    word_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db),
    profile: str = Profile,
) -> dict:
    """Put one word on the hand-picked study list, or take it off.

    Sending no body toggles, which is what the star button in the word list
    wants; sending {"starred": true|false} sets it outright in one UPDATE (the
    word list does this, painting the star before the server answers).
    """
    if isinstance(payload.get("starred"), bool):
        changed = _words(db, profile).filter(Word.id == word_id).update(
            {Word.starred: payload["starred"]}, synchronize_session=False)
        db.commit()
        if not changed:
            raise HTTPException(status_code=404, detail="Không tìm thấy từ này.")
        return {"id": word_id, "starred": payload["starred"]}
    row = _require(db, word_id, profile)
    row.starred = bool(payload.get("starred", not row.starred))
    db.commit()
    db.refresh(row)
    return row.to_dict()


@app.post("/api/words/{word_id}/send")
def send_word(
    word_id: int, payload: dict = Body(...), db: Session = Depends(get_db),
    profile: str = Profile,
) -> dict:
    """Copy a word's content (not its scores) into another profile's collection."""
    row = _require(db, word_id, profile)
    name = payload.get("to")
    if name not in access.PROFILES:
        raise HTTPException(status_code=400, detail="Unknown profile.")
    target = "" if name == access.PROFILES[0] else name
    if target == profile:
        raise HTTPException(status_code=400, detail="That is your own profile.")
    if _find(db, target, row.word):
        return {"status": "duplicate", "to": name}
    db.add(Word(word=row.word, profile=target, score=config_service.get("new_word_score"),
                **{field: getattr(row, field) for field in SAVEABLE if field != "word"}))
    db.commit()
    return {"status": "sent", "to": name}


@app.post("/api/words/{word_id}/examples")
async def another_example(word_id: int, profile: str = Profile) -> dict:
    """Replace both examples with sentences the user has not seen yet."""

    def work() -> dict:
        db = SessionLocal()
        try:
            row = _require(db, word_id, profile)
            used = list(row.examples_en or [])
            chosen, pool = enrich_service.fresh_examples(row.word, used, list(row.example_pool or []))
            if not chosen:
                return {"status": "empty", "word": row.to_dict()}
            row.examples_en = chosen
            row.examples_vn = []  # stale translations must not survive new text
            row.example_pool = pool
            db.commit()
            db.refresh(row)
            return {"status": "ok", "word": row.to_dict()}
        finally:
            db.close()

    return await asyncio.to_thread(work)


@app.post("/api/words/{word_id}/translate")
async def translate_field(word_id: int, field: str = Query(...), profile: str = Profile) -> dict:
    """On-demand translation, cached into the row so it is paid for once."""
    mapping = {
        "examples": ("examples_en", "examples_vn"),
        "synonyms": ("synonyms_en", "synonyms_vn"),
        "antonyms": ("antonyms_en", "antonyms_vn"),
    }
    if field not in mapping:
        raise HTTPException(status_code=400, detail="Unknown field")

    def work() -> dict:
        db = SessionLocal()
        try:
            row = _require(db, word_id, profile)
            source, target = mapping[field]
            if not getattr(row, target):
                setattr(row, target, translate.many_to_vi(getattr(row, source) or []))
                db.commit()
                db.refresh(row)
            return row.to_dict()
        finally:
            db.close()

    return await asyncio.to_thread(work)


@app.get("/api/tts")
async def speak(text: str = Query(...), accent: str = Query("us")):
    path = await asyncio.to_thread(tts.synthesize, text, accent)
    if not path:
        raise HTTPException(status_code=503, detail="Không tạo được audio (kiểm tra kết nối mạng)")
    return FileResponse(path, media_type="audio/mpeg")


@app.post("/api/words/quick-add")
async def quick_add(payload: dict = Body(...), profile: str = Profile) -> dict:
    """Look a single word up and save it in one step.

    Used by the writing screen, where a suggested word should join the
    collection without leaving the exercise.
    """
    term = (payload.get("word") or "").strip().lower()
    if not term:
        raise HTTPException(status_code=400, detail="No word given.")

    def work() -> dict:
        db = SessionLocal()
        try:
            existing = _find(db, profile, term)
            if existing:
                return {"status": "duplicate", "word": existing.to_dict()}

            try:
                data = enrich_service.enrich(term)
            except enrich_service.UnknownTerm as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            # The lookup may correct the term ("disproved" -> "disprove").
            existing = _find(db, profile, data["word"])
            if existing:
                return {"status": "duplicate", "word": existing.to_dict()}
            data.pop("missing", None)
            data.pop("typed_as", None)
            data.pop("source", None)
            row = Word(**data, profile=profile, score=config_service.get("new_word_score"))
            db.add(row)
            db.commit()
            db.refresh(row)
            return {"status": "added", "word": row.to_dict()}
        finally:
            db.close()

    return await asyncio.to_thread(work)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
@app.get("/api/settings")
def read_settings() -> dict:
    return {"groups": config_service.describe(), "values": config_service.all_settings()}


@app.put("/api/settings")
def write_settings(payload: dict = Body(...)) -> dict:
    values = config_service.update(payload.get("values") or payload)
    return {"groups": config_service.describe(), "values": values}


@app.post("/api/settings/reset")
def reset_settings() -> dict:
    config_service.update(config_service.DEFAULTS)
    return {"groups": config_service.describe(), "values": config_service.all_settings()}


# --------------------------------------------------------------------------
# Backup / restore
# --------------------------------------------------------------------------
@app.get("/api/backup")
def download_backup(db: Session = Depends(get_db)) -> JSONResponse:
    """The whole collection as one JSON file, safe to commit or copy anywhere."""
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    return JSONResponse(
        backup_service.export_all(db),
        headers={"Content-Disposition": f'attachment; filename="lexis-backup-{stamp}.json"'},
    )


@app.get("/api/sync/status")
def sync_status() -> dict:
    """Which database this machine talks to, whether it answers, how fresh."""
    return sync_service.describe()


@app.post("/api/sync")
def sync_now(payload: dict = Body(default={})) -> dict:
    """Pull newer writes, then snapshot. Either half may be asked for alone."""
    result = {"pull": None, "snapshot": None}
    if payload.get("snapshot_only") is not True:
        result["pull"] = sync_service.pull()
    if payload.get("pull_only") is not True:
        try:
            result["snapshot"] = sync_service.snapshot()
        except Exception as error:  # noqa: BLE001
            raise HTTPException(500, f"Không ghi được bản sao lưu: {error}") from error
    result["status"] = sync_service.describe()
    return result


@app.post("/api/restore")
def upload_backup(payload: dict = Body(...), db: Session = Depends(get_db)) -> dict:
    """Overwrite the collection with a backup. Destructive, hence the confirm."""
    if payload.get("confirm") != "replace":
        raise HTTPException(
            400, "Thao tác này xoá toàn bộ dữ liệu hiện có; gửi kèm confirm=\"replace\"."
        )
    try:
        counts = backup_service.import_all(db, payload)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"restored": counts}


# --------------------------------------------------------------------------
# Progress dashboard
# --------------------------------------------------------------------------
@app.get("/api/dashboard")
def dashboard(db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """Everything the progress screen needs, in one round trip."""
    words = _words(db, profile).all()
    total = len(words)
    scores = [w.score or 0 for w in words]
    now = utcnow()
    week_ago = now - timedelta(days=7)

    def share(count: int) -> float:
        return round(count * 100 / total, 1) if total else 0.0

    bands = [
        {"label": "Needs work", "range": "0–49",
         "count": sum(1 for s in scores if s < 50), "tone": "low"},
        {"label": "Getting there", "range": "50–79",
         "count": sum(1 for s in scores if 50 <= s < 80), "tone": "mid"},
        {"label": "Strong", "range": "80–100",
         "count": sum(1 for s in scores if s >= 80), "tone": "high"},
    ]
    for band in bands:
        band["percent"] = share(band["count"])

    reviewed_days = {w.last_reviewed.date() for w in words if w.last_reviewed}
    sessions = _sessions(db, profile).filter(WritingSession.status == "saved").all()
    reviewed_days |= {s.corrected_at.date() for s in sessions if s.corrected_at}

    streak = 0
    day = now.date()
    while day in reviewed_days:
        streak += 1
        day -= timedelta(days=1)

    writing_scores = [s.score for s in sessions if s.score is not None]
    timeline = sorted(
        ({"date": (s.corrected_at or s.created_at).isoformat() + "Z", "score": s.score}
         for s in sessions if s.score is not None),
        key=lambda item: item["date"],
    )

    return {
        "words": {
            "total": total,
            "average": round(sum(scores) / total, 1) if total else 0,
            "bands": bands,
            "at_least_50": {"count": sum(1 for s in scores if s >= 50),
                            "percent": share(sum(1 for s in scores if s >= 50))},
            "at_least_80": {"count": sum(1 for s in scores if s >= 80),
                            "percent": share(sum(1 for s in scores if s >= 80))},
            "perfect": {"count": sum(1 for s in scores if s >= 100),
                        "percent": share(sum(1 for s in scores if s >= 100))},
            "never_practised": sum(1 for w in words if not (w.times_seen or 0)),
        },
        "effort": {
            "streak_days": streak,
            "added_this_week": sum(1 for w in words if w.date_added and w.date_added >= week_ago),
            "reviewed_this_week": sum(
                1 for w in words if w.last_reviewed and w.last_reviewed >= week_ago
            ),
            "active_days_this_week": sum(1 for d in reviewed_days if d >= week_ago.date()),
            "total_answers": sum(w.times_seen or 0 for w in words),
            "accuracy": round(
                sum(w.times_correct or 0 for w in words) * 100
                / max(1, sum(w.times_seen or 0 for w in words)), 1
            ),
        },
        "writing": {
            "count": len(writing_scores),
            "average": round(sum(writing_scores) / len(writing_scores), 1) if writing_scores else 0,
            "best": max(writing_scores) if writing_scores else 0,
            "latest": writing_scores[-1] if writing_scores else None,
            "timeline": timeline,
        },
    }


# --------------------------------------------------------------------------
# Writing practice
# --------------------------------------------------------------------------
def _require_session(db: Session, session_id: int, profile: str) -> WritingSession:
    row = db.get(WritingSession, session_id)
    if not row or row.profile != profile:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết.")
    return row


@app.post("/api/writing/start")
async def writing_start(payload: dict = Body(...), profile: str = Profile) -> dict:
    """Generate a new translation exercise. Slow: it calls a language model."""

    def work() -> dict:
        db = SessionLocal()
        try:
            corpus = _words(db, profile).all()
            exercise = writing_service.build_exercise(
                corpus,
                _as_int(payload.get("length"), writing_service.DEFAULT_PARAGRAPH_WORDS),
            )
            notice = exercise.pop("notice", None)
            row = WritingSession(**exercise, profile=profile)
            db.add(row)
            db.commit()
            db.refresh(row)
            return {**row.to_dict(), "notice": notice}
        finally:
            db.close()

    try:
        return await asyncio.to_thread(work)
    except llm.LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/writing/{session_id}/grade")
async def writing_grade(session_id: int, payload: dict = Body(...), profile: str = Profile) -> dict:
    """Mark a submission. The first attempt is the one that counts.

    Re-grading after edits shows updated feedback but never rewrites the score
    already earned, otherwise the exercise would just be a retry loop.
    """
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Bài viết đang trống.")

    def work() -> dict:
        db = SessionLocal()
        try:
            row = _require_session(db, session_id, profile)

            # Keep the essay before anything can fail, so a grading outage never
            # costs the learner their draft.
            row.submitted_text = text
            db.commit()

            result = writing_service.grade(text, row.target_words or [], row.word_limit or 120,
                                           row.dismissed or [], row.vn_paragraph or "")
            first_attempt = row.score is None

            if first_attempt:
                row.score = result["score"]
                row.status = "graded"
                # Snapshot what was actually graded, so the history keeps the
                # first attempt's mistakes rather than those of a later re-check.
                row.error_count = len(result["errors"])
                row.misspelled_targets = result["misspelled_targets"]
                row.unused_targets = result["unused_targets"]
                # "Typed wrong" means the word was not really known: drop its
                # rate to zero straight away, as the learner asked.
                for target in result["misspelled_targets"]:
                    word = db.get(Word, target.get("id"))
                    if word and word.profile == profile:
                        word.score = 0
                        quiz_service.schedule(word, correct=False, hint_used=False)
                        word.times_seen = (word.times_seen or 0) + 1
                        word.last_reviewed = utcnow()
            db.commit()
            return {**result, "recorded_score": row.score, "status": row.status,
                    "first_attempt": first_attempt}
        finally:
            db.close()

    try:
        return await asyncio.to_thread(work)
    except (grammar.CheckFailed, llm.LLMUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/writing/{session_id}/confirm")
async def writing_confirm(session_id: int, payload: dict = Body(...), profile: str = Profile) -> dict:
    """Store the score - but only once every reported mistake is really fixed."""
    text = (payload.get("text") or "").strip()

    def work() -> dict:
        db = SessionLocal()
        try:
            row = _require_session(db, session_id, profile)
            if row.status == "saved":
                return {"saved": True, "session": row.to_dict(), "remaining": []}
            if row.score is None:
                raise HTTPException(status_code=400, detail="Hãy nộp bài để chấm trước.")

            result = writing_service.grade(text, row.target_words or [], row.word_limit or 120,
                                           row.dismissed or [], row.vn_paragraph or "")
            row.submitted_text = text

            if not result["clean"]:
                db.commit()
                return {"saved": False, "remaining": result["errors"],
                        "misspelled_targets": result["misspelled_targets"],
                        "message": "Vẫn còn lỗi chưa sửa — điểm chưa được lưu."}

            row.status = "saved"
            row.corrected_at = utcnow()
            db.commit()
            db.refresh(row)
            return {"saved": True, "session": row.to_dict(), "remaining": []}
        finally:
            db.close()

    try:
        return await asyncio.to_thread(work)
    except (grammar.CheckFailed, llm.LLMUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/writing/{session_id}/dismiss")
async def writing_dismiss(session_id: int, payload: dict = Body(...), profile: str = Profile) -> dict:
    """Reject one finding as wrong and re-mark without it.

    An automated checker gets things wrong; without this a bogus finding would
    both cost points and block the score from ever being saved.
    """
    finding = (payload.get("id") or "").strip()
    if not finding:
        raise HTTPException(status_code=400, detail="No finding given.")

    def work() -> dict:
        db = SessionLocal()
        try:
            row = _require_session(db, session_id, profile)
            if row.status == "saved":
                raise HTTPException(status_code=400, detail="This attempt is already saved.")

            dismissed = list(row.dismissed or [])
            if finding not in dismissed:
                dismissed.append(finding)
            row.dismissed = dismissed

            result = writing_service.grade(
                row.submitted_text or "", row.target_words or [], row.word_limit or 120,
                dismissed, row.vn_paragraph or "",
            )
            # The recorded mark is re-derived, so removing a wrong finding gives
            # back exactly the points it took.
            row.score = result["score"]
            row.error_count = len(result["errors"])
            row.misspelled_targets = result["misspelled_targets"]
            row.unused_targets = result["unused_targets"]
            db.commit()
            return {**result, "recorded_score": row.score, "dismissed": dismissed,
                    "status": row.status, "first_attempt": False}
        finally:
            db.close()

    try:
        return await asyncio.to_thread(work)
    except (grammar.CheckFailed, llm.LLMUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/writing/history")
def writing_history(db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """Saved attempts, newest first, each with its change from the previous one."""
    rows = (
        _sessions(db, profile)
        .filter(WritingSession.status == "saved")
        .order_by(WritingSession.corrected_at.asc())
        .all()
    )
    history, previous = [], None
    for row in rows:
        item = row.to_dict(include_prompt=False)
        item["delta"] = None if previous is None else row.score - previous
        previous = row.score
        history.append(item)

    scores = [r.score for r in rows if r.score is not None]
    return {
        "history": list(reversed(history)),
        "count": len(scores),
        "average": round(sum(scores) / len(scores), 1) if scores else 0,
        "best": max(scores) if scores else 0,
    }


# --------------------------------------------------------------------------
# Quiz
# --------------------------------------------------------------------------
@app.post("/api/study/start")
def study_start(payload: dict = Body(...), db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """A study set uses the same sizing and the same 90/10 mastery split as a
    quiz, but hands back whole word cards ordered weakest-first.

    With `starred`, the pool is narrowed to the words the learner picked by
    hand. Everything downstream is unchanged: the sizing still applies, so a
    picked list shorter than the requested size simply becomes the whole
    session, and the weakest of the picked words still come first.
    """
    picked = bool(payload.get("starred"))
    query = _words(db, profile)
    if picked:
        query = query.filter(Word.starred.is_(True))
    corpus = query.all()
    if not corpus:
        raise HTTPException(
            status_code=400,
            detail="Chưa có từ nào được ghim — mở tab Words và bấm ☆ ở những từ bạn muốn học."
            if picked else "Kho từ đang trống — hãy thêm từ trước.",
        )

    size, notice = quiz_service.resolve_study_size(
        len(corpus),
        payload.get("mode", "count"),
        float(_as_int(payload.get("value"), quiz_service.MIN_COUNT)),
        pool="picked list" if picked else "collection",
    )
    selected = quiz_service.pick_words(corpus, size)
    selected.sort(key=lambda w: ((w.score if w.score is not None else 50), w.times_seen or 0))
    return {"notice": notice, "total": len(selected), "words": [w.to_dict() for w in selected]}


@app.post("/api/study/learned")
def study_learned(payload: dict = Body(...), db: Session = Depends(get_db), profile: str = Profile) -> dict:
    """Confirm a word as studied - only if the retyped spelling matches."""
    row = _require(db, _as_int(payload.get("word_id"), -1), profile)
    matched, _ = quiz_service.check(row, "spelling", payload.get("typed", ""))
    if not matched:
        return {"matched": False, "word": row.word}

    result = quiz_service.mark_studied(row)
    row.last_reviewed = utcnow()
    word = row.word
    _save_after_reply(db, row)
    return {"matched": True, "word": word, **result}


@app.post("/api/quiz/start")
def quiz_start(payload: dict = Body(...), db: Session = Depends(get_db), profile: str = Profile) -> dict:
    mode = payload.get("mode", "count")
    value = float(_as_int(payload.get("value"), quiz_service.MIN_COUNT))

    corpus = _words(db, profile).all()
    if not corpus:
        raise HTTPException(status_code=400, detail="Kho từ đang trống — hãy thêm từ trước.")

    # "Picked" and "due only" narrow what is asked; distractors still come from everything.
    picked, due_only = bool(payload.get("starred")), bool(payload.get("due"))
    pool = [w for w in corpus if (not picked or w.starred) and (not due_only or quiz_service.is_due(w))]
    if not pool:
        detail = ("Chưa có từ nào trong danh sách đã chọn (★)." if picked and not due_only
                  else "Không có từ đã chọn nào đến hạn ôn — bỏ dấu “due” để ôn tất cả." if picked
                  else "Hôm nay không còn từ nào đến hạn ôn — giỏi lắm!")
        raise HTTPException(status_code=400, detail=detail)

    size, notice = quiz_service.resolve_size(len(pool), mode, value,
                                             "picked list" if picked else "due list" if due_only else "collection")
    selected = quiz_service.pick_words(pool, size)
    questions = [quiz_service.build_question(w, corpus, i, bool(llm.GEMINI_KEY))
                 for i, w in enumerate(selected)]
    # One Gemini call writes every "translate" sentence of the session; a word it
    # skipped gets another question type instead.
    sentences = sentence_service.make([w for w, q in zip(selected, questions) if q["type"] == "translate"])
    for i, (word, question) in enumerate(zip(selected, questions)):
        if question["type"] == "translate":
            if word.id in sentences:
                question["hint_text"] = sentences[word.id]
            else:
                questions[i] = quiz_service.build_question(word, corpus, i)
    return {"notice": notice, "total": len(questions), "questions": questions}


@app.post("/api/quiz/answer")
def quiz_answer(payload: dict = Body(...), db: Session = Depends(get_db), profile: str = Profile) -> dict:
    row = _require(db, _as_int(payload.get("word_id"), -1), profile)
    marking = {}
    if payload.get("type") == "translate":
        # Gemini marks the sentence. Only the first submission scores the word;
        # later ones ("retry") just re-mark the learner's corrections.
        answer = str(payload.get("answer") or "")
        marking = (sentence_service.grade(row, str(payload.get("sentence") or ""), answer) if answer.strip()
                   else {"word_ok": False, "checked_by_ai": False, "mistakes": [], "word_hint": ""})
        correct, expected = marking["word_ok"], row.word
        if payload.get("retry"):
            return {"correct": correct, "expected": expected, "word": row.word, "retry": True, **marking}
    else:
        correct, expected = quiz_service.check(
            row,
            payload.get("type", "spelling"),
            payload.get("answer", ""),
            _as_int(payload.get("example_index"), -1),
        )
    result = quiz_service.apply_result(
        row,
        correct,
        bool(payload.get("hint_used")),
        _as_int(payload.get("elapsed_ms")),
    )
    row.last_reviewed = utcnow()
    reply = {
        "correct": correct,
        "expected": expected,
        "word": row.word,
        "vn_definition": row.vn_definition,
        **result,
        **marking,
    }
    _save_after_reply(db, row)
    return reply

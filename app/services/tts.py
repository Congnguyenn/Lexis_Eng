"""gTTS synthesis with an on-disk cache keyed by word+accent+text hash."""
import hashlib
import logging
import re
from pathlib import Path

log = logging.getLogger("vocab")

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "audio_cache"
CACHE_DIR.mkdir(exist_ok=True)

TLD = {"us": "com", "uk": "co.uk"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower())[:24].strip("-") or "audio"


def synthesize(text: str, accent: str = "us") -> Path | None:
    """Return a cached mp3 path for `text`, generating it on first request."""
    text = (text or "").strip()
    if not text:
        return None
    accent = accent if accent in TLD else "us"

    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    path = CACHE_DIR / f"{_slug(text)}_{accent}_{digest}.mp3"
    if path.exists() and path.stat().st_size > 0:
        return path

    from gtts import gTTS

    for attempt in range(2):  # try once, retry once
        try:
            gTTS(text=text, lang="en", tld=TLD[accent]).save(str(path))
            return path
        except Exception as exc:  # noqa: BLE001 - network dependent
            if attempt:
                log.warning("gTTS failed for %r (%s): %s", text[:40], accent, exc)
                path.unlink(missing_ok=True)
                return None
    return None

"""English -> Vietnamese translation with fallback providers and a memo cache.

The two free endpoints refuse requests from cloud servers such as Render's,
so Gemini (keyed, works anywhere) is the last provider.
"""
import json
import logging

from . import llm

log = logging.getLogger("vocab")

_cache: dict[str, str] = {}


def _google(text: str) -> str:
    from deep_translator import GoogleTranslator

    return GoogleTranslator(source="en", target="vi").translate(text) or ""


def _mymemory(text: str) -> str:
    from deep_translator import MyMemoryTranslator

    return MyMemoryTranslator(source="en-GB", target="vi-VN").translate(text) or ""


def _gemini(text: str) -> str:
    if not llm.GEMINI_KEY:
        return ""
    reply = llm.gemini_json(
        'Translate the English text into natural Vietnamese. Reply with {"vi": "..."} only.\n'
        "Text: " + json.dumps(text, ensure_ascii=False)
    )
    return reply.get("vi") if isinstance(reply.get("vi"), str) else ""


def to_vi(text: str) -> str:
    """Translate one string. Returns '' if every provider fails - never raises."""
    text = (text or "").strip()
    if not text:
        return ""
    if text in _cache:
        return _cache[text]

    for provider in (_google, _mymemory, _gemini):
        try:
            result = (provider(text) or "").strip()
            if result:
                _cache[text] = result
                return result
        except Exception as exc:  # noqa: BLE001 - unofficial endpoints, expect flakiness
            log.warning("translate via %s failed: %s", provider.__name__, exc)
    return ""


def many_to_vi(items: list[str]) -> list[str]:
    return [to_vi(item) for item in items]

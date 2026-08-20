"""English -> Vietnamese translation with a fallback provider and a memo cache."""
import logging

log = logging.getLogger("vocab")

_cache: dict[str, str] = {}


def _google(text: str) -> str:
    from deep_translator import GoogleTranslator

    return GoogleTranslator(source="en", target="vi").translate(text) or ""


def _mymemory(text: str) -> str:
    from deep_translator import MyMemoryTranslator

    return MyMemoryTranslator(source="en-GB", target="vi-VN").translate(text) or ""


def to_vi(text: str) -> str:
    """Translate one string. Returns '' if every provider fails - never raises."""
    text = (text or "").strip()
    if not text:
        return ""
    if text in _cache:
        return _cache[text]

    for provider in (_google, _mymemory):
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

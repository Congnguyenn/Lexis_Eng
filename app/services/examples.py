"""Example sentences: dictionaryapi.dev first, Tatoeba corpus as the deep well."""
import re

from .http import get_json

TATOEBA_URL = "https://tatoeba.org/en/api_v0/search"
MIN_LEN, MAX_LEN = 16, 160
IDEAL_WORDS = 10  # sentences near this length carry the most usable context


def _usable(sentence: str, word: str) -> bool:
    if not (MIN_LEN <= len(sentence) <= MAX_LEN):
        return False
    # Match the word or a simple inflection (surge / surges / surged / surging).
    return re.search(rf"\b{re.escape(word)}(s|es|d|ed|ing)?\b", sentence, re.I) is not None


def _richness(sentence: str) -> int:
    """Rank key: closer to IDEAL_WORDS is better, so "Tom is very meticulous."
    beats "I'm meticulous." while a 30-word monster still loses."""
    return abs(len(sentence.split()) - IDEAL_WORDS)


def from_tatoeba(word: str, limit: int = 10, pages: int = 2) -> list[str]:
    """Human-written sentences containing the word. Empty list on any failure."""
    found: list[str] = []
    for page in range(1, pages + 1):
        payload = get_json(
            TATOEBA_URL,
            params={"query": word, "from": "eng", "sort": "relevance", "page": page},
        )
        if not isinstance(payload, dict):
            break
        rows = payload.get("results") or []
        if not rows:
            break
        for row in rows:
            # Tatoeba occasionally embeds non-breaking spaces; normalise them away
            # or word-boundary matching (blanks, fill-in-the-gap) silently fails.
            text = re.sub(r"\s+", " ", row.get("text") or "").strip()
            if _usable(text, word) and text not in found:
                found.append(text)

    return sorted(found, key=_richness)[:limit]


def collect(word: str, dict_examples: list[str], exclude: list[str] | None = None) -> list[str]:
    """Merged, de-duplicated example pool for a word, best sources first."""
    seen = {s.strip().lower() for s in (exclude or [])}
    pool: list[str] = []
    for text in list(dict_examples) + from_tatoeba(word):
        text = (text or "").strip()
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        pool.append(text)
    return pool

"""Wiktionary REST as the fallback lexicon.

dictionaryapi.dev only covers single headwords, so idioms and collocations
("in lieu of", "take a stab") return 404 there. Wiktionary carries them, plus
rarer single words, and needs no API key.
"""
import html
import re

from .http import get_json

REST_URL = "https://en.wiktionary.org/api/rest_v1/page/definition/{title}"


def _plain(markup: str) -> str:
    """Wiktionary definitions arrive as HTML fragments, some with inline <style> blocks."""
    text = re.sub(r"<style\b.*?</style>", "", markup or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def entry(term: str) -> tuple[dict, str]:
    """Return ({pos: {definition, examples, synonyms, antonyms}}, phonetic)."""
    payload = get_json(REST_URL.format(title=term.strip().replace(" ", "_")))
    if not isinstance(payload, dict):
        return {}, ""

    by_pos: dict[str, dict] = {}
    for group in payload.get("en", []):
        pos = (group.get("partOfSpeech") or "unknown").lower()
        if pos == "symbol":  # ISO codes and the like ("boy" -> Bodo language)
            continue
        bucket = by_pos.setdefault(
            pos, {"pos": pos, "definition": "", "examples": [], "synonyms": [], "antonyms": []}
        )
        for item in group.get("definitions", []):
            definition = _plain(item.get("definition"))
            if not definition:
                continue  # form-of stubs render empty once the markup is stripped
            if not bucket["definition"]:
                bucket["definition"] = definition
            for example in item.get("parsedExamples") or []:
                sentence = _plain(example.get("example"))
                if sentence:
                    bucket["examples"].append(sentence)

    return {pos: b for pos, b in by_pos.items() if b["definition"]}, ""

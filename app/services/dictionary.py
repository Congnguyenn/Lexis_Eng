"""Word and phrase lookup.

Source chain: dictionaryapi.dev (rich single-word entries) -> Wiktionary
(idioms, collocations, rare words) -> shortened variants of the phrase. The
first source that yields a definition wins.
"""
import re

from . import wiktionary
from .http import get_json

# Wiktionary's inflection stubs: "plural of mitigation", "simple past and past
# participle of mitigate", "present participle and gerund of run".
FORM_OF = re.compile(
    r"^[\w\s-]*\b(?:plural|past|participle|gerund|singular|comparative|superlative)\b"
    r"[\w\s-]*\bof ([a-z][a-z' -]*?)\.?$",
    re.I,
)

DICT_URL = "https://api.dictionaryapi.dev/api/v2/entries/en/{word}"
DATAMUSE_URL = "https://api.datamuse.com/words"

# Datamuse part-of-speech tags -> dictionaryapi.dev vocabulary
POS_TAGS = {"n": "noun", "v": "verb", "adj": "adjective", "adv": "adverb"}
MAX_VARIANTS = 4


def _datamuse(params: dict) -> list[dict]:
    data = get_json(DATAMUSE_URL, params=params)
    return data if isinstance(data, list) else []


def popularity_pos(word: str) -> list[str]:
    """POS tags for a word, in Datamuse's own prominence order.

    Heuristic: no free API exposes real per-POS frequency, so we treat
    Datamuse's tag order as a proxy for which usage dominates.
    """
    rows = _datamuse({"sp": word, "md": "p", "max": 1})
    if not rows or rows[0].get("word", "").lower() != word.lower():
        return []
    tags = rows[0].get("tags", [])
    return [POS_TAGS[t] for t in tags if t in POS_TAGS]


def related(term: str, rel: str, limit: int = 3) -> list[str]:
    """Synonyms (rel='rel_syn') or antonyms (rel='rel_ant').

    Datamuse's thesaurus relations only accept single words, so a phrase falls
    back to "means like" (`ml`), which does understand multi-word queries.
    There is no phrase equivalent for antonyms, hence the empty result.
    """
    if " " in term.strip():
        if rel == "rel_ant":
            return []
        rows = _datamuse({"ml": term, "max": limit * 4})
    else:
        rows = _datamuse({rel: term, "max": limit * 3})

    out: list[str] = []
    for row in rows:
        candidate = (row.get("word") or "").strip()
        if candidate and candidate.lower() != term.lower() and candidate not in out:
            out.append(candidate)
        if len(out) >= limit:
            break
    return out


def _from_dictionaryapi(term: str) -> tuple[dict, str]:
    """Collapse a dictionaryapi.dev entry into {pos: bucket} plus phonetic."""
    payload = get_json(DICT_URL.format(word=term))
    if not isinstance(payload, list) or not payload:
        return {}, ""

    first = payload[0]
    phonetic = first.get("phonetic") or next(
        (p.get("text", "") for p in first.get("phonetics", []) if p.get("text")), ""
    )

    by_pos: dict[str, dict] = {}
    for meaning in first.get("meanings", []):
        pos = meaning.get("partOfSpeech") or "unknown"
        bucket = by_pos.setdefault(
            pos, {"pos": pos, "definition": "", "examples": [], "synonyms": [], "antonyms": []}
        )
        bucket["synonyms"] += meaning.get("synonyms", [])
        bucket["antonyms"] += meaning.get("antonyms", [])
        for defn in meaning.get("definitions", []):
            if not bucket["definition"] and defn.get("definition"):
                bucket["definition"] = defn["definition"]
            if defn.get("example"):
                bucket["examples"].append(defn["example"])
            bucket["synonyms"] += defn.get("synonyms", [])
            bucket["antonyms"] += defn.get("antonyms", [])

    return {pos: b for pos, b in by_pos.items() if b["definition"]}, phonetic


def _entry(term: str) -> tuple[dict, str, str]:
    """First source that knows this term -> (by_pos, phonetic, source name)."""
    by_pos, phonetic = _from_dictionaryapi(term)
    if by_pos:
        return by_pos, phonetic, "dictionaryapi.dev"

    by_pos, phonetic = wiktionary.entry(term)
    if by_pos:
        return by_pos, phonetic, "wiktionary"

    return {}, "", ""


def shorter_forms(phrase: str) -> list[str]:
    """Plausible dictionary headwords hiding inside a free-form phrase.

    "take a real stab" is not an entry anywhere; "take a stab" is. Dropping one
    word at a time - interior words first, since the first and last words carry
    the idiom - finds the canonical form in a couple of tries.
    """
    words = phrase.split()
    if len(words) < 2:
        return []

    variants = [" ".join(words[:i] + words[i + 1 :]) for i in range(1, len(words) - 1)]
    variants += [" ".join(words[1:]), " ".join(words[:-1])]
    return list(dict.fromkeys(v for v in variants if v and v != phrase))[:MAX_VARIANTS]


def lookup(term: str, follow_forms: bool = True) -> dict:
    """Fetch and flatten an entry for a word or a phrase.

    Always returns a well-formed dict; empty fields simply mean nothing was
    found and the UI should let the user fill them in. An inflected form
    ("mitigations") is looked up as its base form ("mitigation") instead.
    """
    result = _lookup(term)
    base = FORM_OF.match(result["en_definition"]) if follow_forms and result["found"] else None
    if base and base.group(1).lower() != result["resolved_as"].lower():
        inner = lookup(base.group(1), follow_forms=False)
        if inner["found"]:
            return inner
    return result


def _lookup(term: str) -> dict:
    term = term.strip()
    result = {
        "word": term,
        "found": False,
        "resolved_as": term,
        "source": "",
        "part_of_speech": "",
        "en_definition": "",
        "phonetic": "",
        "examples": [],
        "dict_synonyms": [],
        "dict_antonyms": [],
        "other_forms": [],
    }

    by_pos, phonetic, source = _entry(term)
    resolved = term

    if not by_pos and " " in term:
        for variant in shorter_forms(term):
            by_pos, phonetic, source = _entry(variant)
            if by_pos:
                resolved = variant
                break

    if not by_pos:
        return result

    result.update(found=True, resolved_as=resolved, source=source, phonetic=phonetic)

    # Order POS by Datamuse prominence first, source order as fallback.
    order = [p for p in popularity_pos(resolved) if p in by_pos]
    order += [p for p in by_pos if p not in order]

    primary = by_pos[order[0]]
    result["part_of_speech"] = primary["pos"]
    result["en_definition"] = primary["definition"]
    result["examples"] = primary["examples"]
    result["dict_synonyms"] = _dedupe(primary["synonyms"], resolved)
    result["dict_antonyms"] = _dedupe(primary["antonyms"], resolved)

    for pos in order[1:3]:  # at most two alternative forms
        alt = by_pos[pos]
        result["other_forms"].append(
            {
                "pos": alt["pos"],
                "word": resolved,
                "en_meaning": alt["definition"],
                "vn_meaning": "",
                "example_en": alt["examples"][0] if alt["examples"] else "",
                "example_vn": "",
            }
        )

    return result


def _dedupe(items: list[str], word: str) -> list[str]:
    out: list[str] = []
    for item in items:
        item = (item or "").strip()
        if item and item.lower() != word.lower() and item not in out:
            out.append(item)
    return out

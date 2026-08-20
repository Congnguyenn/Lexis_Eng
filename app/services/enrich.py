"""Enrichment pipeline: dictionary -> examples -> relations -> translation."""
from . import dictionary, examples, translate

EXAMPLES_PER_WORD = 2


def enrich(word: str) -> dict:
    """Run the full pipeline for one word.

    Upfront translation is limited to the definition (and alternative-form
    meanings); examples/synonyms/antonyms are translated on demand to save
    API calls, exactly as the spec asks.
    """
    typed = word.strip().lower()
    info = dictionary.lookup(typed)

    # A phrase may resolve to its canonical form ("take a real stab" ->
    # "take a stab"); that headword is what gets learned and stored.
    word = info["resolved_as"].lower() if info["found"] else typed

    pool = examples.collect(word, info["examples"])
    chosen = pool[:EXAMPLES_PER_WORD]

    synonyms = dictionary.related(word, "rel_syn") or info["dict_synonyms"][:3]
    antonyms = dictionary.related(word, "rel_ant") or info["dict_antonyms"][:3]
    # Cross-check: dictionary-supplied synonyms top up a short Datamuse result.
    synonyms = _top_up(synonyms, info["dict_synonyms"], 3)
    antonyms = _top_up(antonyms, info["dict_antonyms"], 3)

    other_forms = []
    for form in info["other_forms"]:
        form["vn_meaning"] = translate.to_vi(form["en_meaning"])
        other_forms.append(form)

    missing = []
    if not info["found"]:
        missing.append("definition")
    if len(chosen) < EXAMPLES_PER_WORD:
        missing.append("examples")

    # A single word has a reliable Vietnamese equivalent ("disprove" -> "bác bỏ").
    # A phrase does not: translating it literally teaches the wrong thing
    # ("take a stab" -> "đâm một phát"), so phrases show their definition only.
    vn_word = "" if " " in word else translate.to_vi(word)

    return {
        "word": word,
        "vn_word": vn_word,
        "typed_as": typed if typed != word else "",
        "source": info["source"],
        "part_of_speech": info["part_of_speech"],
        "en_definition": info["en_definition"],
        "vn_definition": translate.to_vi(info["en_definition"]),
        "phonetic": info["phonetic"],
        "examples_en": chosen,
        "examples_vn": [],
        "synonyms_en": synonyms,
        "synonyms_vn": [],
        "antonyms_en": antonyms,
        "antonyms_vn": [],
        "other_forms": other_forms,
        "example_pool": pool[EXAMPLES_PER_WORD:],
        "missing": missing,
    }


def fresh_examples(word: str, used: list[str], pool: list[str]) -> tuple[list[str], list[str]]:
    """Next pair of unseen example sentences -> (chosen, remaining pool).

    Serves from the stored pool first; refetches from the corpus only when the
    pool runs dry, so repeated clicks stay fast and always return new text.
    """
    pool = [s for s in pool if s.strip().lower() not in {u.strip().lower() for u in used}]
    if len(pool) < EXAMPLES_PER_WORD:
        info = dictionary.lookup(word)
        pool += examples.collect(word, info["examples"], exclude=used + pool)

    chosen = pool[:EXAMPLES_PER_WORD]
    return chosen, pool[EXAMPLES_PER_WORD:]


def _top_up(primary: list[str], extra: list[str], limit: int) -> list[str]:
    out = list(primary)
    for item in extra:
        if len(out) >= limit:
            break
        if item and item not in out:
            out.append(item)
    return out[:limit]

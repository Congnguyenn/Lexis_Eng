"""Enrichment pipeline: Gemini first, then dictionary -> examples -> relations -> translation.

One Gemini call gives the Vietnamese from context, examples already
translated, and canonical forms of loosely typed idioms; it is Google's keyed
API, so it also works from a cloud server where the free translation
endpoints refuse. The free sources remain for when there is no key, the quota
is spent, or the reply is unusable.
"""
import json
import logging

from . import dictionary, examples, llm, translate

log = logging.getLogger("vocab")

EXAMPLES_PER_WORD = 2

LOOKUP_PROMPT = """You are an English-Vietnamese learner's dictionary.
Describe the term at the end. Reply with one JSON object only, with exactly these keys:
- "word": the English dictionary headword in lowercase, worked out like this:
  - Vietnamese input: the English word or phrase that best matches it ("con trai" -> "boy", "giảm thiểu" -> "mitigate").
  - A misspelling: the word that was meant ("recieve" -> "receive", "mitgation" -> "mitigation").
  - An inflected form: its base form. Plural -> singular, -ing / -ed / -s / irregular past -> the verb, comparative or superlative -> the adjective ("mitigations" -> "mitigation", "running" -> "run", "went" -> "go", "better" -> "good"). Keep a form that has its own entry and meaning ("glasses", "interesting", "news").
  - A loosely typed idiom: its canonical form ("take a real stab" -> "take a stab").
- "part_of_speech": its most common use: noun, verb, adjective, adverb, phrasal verb, idiom, ...
- "phonetic": US IPA between slashes; "" for a phrase.
- "vn_word": the natural Vietnamese equivalent in 1-4 words; "" when an idiom has none.
- "en_definition": one clear, simple definition of the most common sense.
- "vn_definition": that definition in natural Vietnamese.
- "examples": two everyday sentences using the term in that sense, each {"en": ..., "vn": ...}.
- "synonyms", "antonyms": up to 3 each, {"en": ..., "vn": ...}; [] when none fit.
- "other_uses": up to 2 other common parts of speech, each {"pos", "en_meaning", "vn_meaning", "example_en", "example_vn"}. Leave out rare, technical, slang and symbol senses.
If you cannot tell which English word is meant (gibberish, or a misspelling with no clear intended word), reply {"word": ""}.

Example for "disprove":
{"word": "disprove", "part_of_speech": "verb", "phonetic": "/dɪsˈpruːv/", "vn_word": "bác bỏ",
 "en_definition": "to show that something is not true",
 "vn_definition": "chứng minh rằng điều gì đó là sai",
 "examples": [{"en": "The new evidence disproved his theory.", "vn": "Bằng chứng mới đã bác bỏ giả thuyết của anh ấy."},
              {"en": "Nobody has been able to disprove her claim.", "vn": "Chưa ai có thể bác bỏ lời khẳng định của cô ấy."}],
 "synonyms": [{"en": "refute", "vn": "bác bỏ"}, {"en": "debunk", "vn": "vạch trần"}, {"en": "rebut", "vn": "phản bác"}],
 "antonyms": [{"en": "prove", "vn": "chứng minh"}, {"en": "confirm", "vn": "xác nhận"}],
 "other_uses": []}

Example for "book":
{"word": "book", "part_of_speech": "noun", "phonetic": "/bʊk/", "vn_word": "quyển sách",
 "en_definition": "a set of printed pages fastened together inside a cover, for reading",
 "vn_definition": "tập giấy in được đóng lại trong một bìa, dùng để đọc",
 "examples": [{"en": "She reads a book every week.", "vn": "Cô ấy đọc một quyển sách mỗi tuần."},
              {"en": "I left my book on the bus.", "vn": "Tôi để quên quyển sách trên xe buýt."}],
 "synonyms": [{"en": "volume", "vn": "tập sách"}, {"en": "novel", "vn": "tiểu thuyết"}],
 "antonyms": [],
 "other_uses": [{"pos": "verb", "en_meaning": "to arrange to have a seat, room or ticket at a later time",
                 "vn_meaning": "đặt trước (chỗ, phòng, vé)",
                 "example_en": "We booked a table for two.", "example_vn": "Chúng tôi đã đặt một bàn cho hai người."}]}

Term: """


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _pairs(items, limit: int) -> tuple[list[str], list[str]]:
    """[{"en", "vn"}, ...] -> (english list, aligned vietnamese list).

    One blank translation empties the Vietnamese list, so the card's Translate
    button (shown only for an empty list) can still fill it in.
    """
    rows = [i for i in items if isinstance(i, dict) and _text(i.get("en"))] if isinstance(items, list) else []
    rows = rows[:limit]
    vn = [_text(r.get("vn")) for r in rows]
    return [_text(r["en"]) for r in rows], vn if all(vn) else []


class UnknownTerm(ValueError):
    """Gemini answered, and no English word could be made of the term."""


def _from_model(typed: str) -> dict | None:
    """The whole card from one Gemini call, or None to fall back to the free sources."""
    try:
        reply = llm.gemini_json(LOOKUP_PROMPT + json.dumps(typed, ensure_ascii=False), timeout=30)
    except llm.LLMUnavailable as exc:
        if llm.GEMINI_KEY:
            log.warning("Gemini lookup for %r failed: %s", typed, exc)
        return None

    word = _text(reply.get("word")).lower()
    if not word:
        raise UnknownTerm(f"Không nhận ra “{typed}”. Kiểm tra lại chính tả.")
    definition = _text(reply.get("en_definition"))
    if not definition:
        return None

    examples_en, examples_vn = _pairs(reply.get("examples"), EXAMPLES_PER_WORD)
    synonyms_en, synonyms_vn = _pairs(reply.get("synonyms"), 3)
    antonyms_en, antonyms_vn = _pairs(reply.get("antonyms"), 3)
    uses = reply.get("other_uses") if isinstance(reply.get("other_uses"), list) else []
    other_forms = [
        {"pos": _text(u.get("pos")), "word": word, "en_meaning": _text(u.get("en_meaning")),
         "vn_meaning": _text(u.get("vn_meaning")), "example_en": _text(u.get("example_en")),
         "example_vn": _text(u.get("example_vn"))}
        for u in uses if isinstance(u, dict) and _text(u.get("pos")) and _text(u.get("en_meaning"))
    ][:2]

    return {
        "word": word,
        "vn_word": _text(reply.get("vn_word")),
        "typed_as": typed if typed != word else "",
        "source": "gemini",
        "part_of_speech": _text(reply.get("part_of_speech")),
        "en_definition": definition,
        "vn_definition": _text(reply.get("vn_definition")),
        "phonetic": _text(reply.get("phonetic")),
        "examples_en": examples_en,
        "examples_vn": examples_vn,
        "synonyms_en": synonyms_en,
        "synonyms_vn": synonyms_vn,
        "antonyms_en": antonyms_en,
        "antonyms_vn": antonyms_vn,
        "other_forms": other_forms,
        "example_pool": [],
        "missing": [] if len(examples_en) == EXAMPLES_PER_WORD else ["examples"],
    }


def enrich(word: str) -> dict:
    """Look one word up: Gemini when it answers, otherwise the free sources."""
    typed = word.strip().lower()
    return _from_model(typed) or _from_sources(typed)


def _from_sources(typed: str) -> dict:
    """The free-source pipeline.

    Upfront translation is limited to the definition (and alternative-form
    meanings); examples/synonyms/antonyms are translated on demand to save
    API calls.
    """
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

"""Quiz translation questions: Gemini writes a Vietnamese sentence around a word,
the learner translates it with that word, and Gemini marks the translation.

Marking never hands back the corrected sentence: each mistake comes with a hint
naming what is wrong ("the verb is not conjugated"), so the learner fixes it.
"""
import json
import logging
import re

from . import llm

log = logging.getLogger("vocab")

MAKE_PROMPT = """Write one Vietnamese sentence for each English word below, for a translation exercise.
- 10 to 20 Vietnamese words, natural everyday Vietnamese, no English in it.
- Its natural English translation must use that English word in the given sense,
  in a situation where a native speaker would really choose that word (e.g. "quadratic" belongs in maths, not in a garden).
Reply with one JSON object only: {"sentences": [{"id": <id>, "vi": "..."}]}

Example input: [{"id": 7, "word": "verdict", "meaning": "a decision made by a jury or judge"}]
Example reply: {"sentences": [{"id": 7, "vi": "Sau ba ngày nghị án, bồi thẩm đoàn đã đưa ra phán quyết khiến cả phòng xử im lặng."}]}

Words: """

GRADE_PROMPT = """You mark a Vietnamese learner's English translation.
Reply with one JSON object only: {"word_ok": true|false, "word_hint": "...", "mistakes": [{"quote": "...", "hint": "..."}]}
- The Vietnamese sentence was written for the target word, so the target word is right for the part of it that it translates:
  never reject the target word because its meaning seems to fit the Vietnamese poorly or another word would sound better.
- "word_ok": true when the learner's English contains the target word, or an inflected form of it, in a grammatical position.
- "word_hint": when word_ok is false, one short Vietnamese sentence on what is wrong with the target word (missing, wrong form or part of speech); otherwise "".
- "mistakes": every other grammar or spelling error, and any part whose meaning differs from the Vietnamese.
  "quote" is the exact words copied from the learner's English; "hint" is a short Vietnamese nudge naming the kind of error,
  e.g. "Động từ chưa chia ở thì quá khứ.", "Sai chính tả.", "Thiếu mạo từ.", "Thiếu ý “ba ngày”.".
- Never write the corrected word or sentence in any hint.
- Do not report British vs American spelling, capitals, a missing final full stop, or a different but correct wording.

Example:
Vietnamese: "Phán quyết của toà án làm mọi người bất ngờ."
Target word: "verdict"
Learner: "The court verdict surprise everyone."
Reply: {"word_ok": true, "word_hint": "", "mistakes": [{"quote": "surprise", "hint": "Động từ chưa chia ở thì quá khứ."}]}

"""


def make(words: list) -> dict[int, str]:
    """{word id: Vietnamese sentence} for the words Gemini wrote a usable sentence for."""
    if not words:
        return {}
    items = [{"id": w.id, "word": w.word, "meaning": w.en_definition or w.vn_definition or ""} for w in words]
    try:
        reply = llm.gemini_json(MAKE_PROMPT + json.dumps(items, ensure_ascii=False), timeout=30)
    except llm.LLMUnavailable as exc:
        log.warning("Gemini quiz sentences failed: %s", exc)
        return {}
    wanted = {w.id for w in words}
    out = {}
    for row in reply.get("sentences") or []:
        if not isinstance(row, dict) or row.get("id") not in wanted or not isinstance(row.get("vi"), str):
            continue
        vi = row["vi"].strip()
        if 6 <= len(vi.split()) <= 30:
            out[row["id"]] = vi
    return out


def _uses(word: str, answer: str) -> bool:
    return re.search(rf"\b{re.escape(word)}(s|es|d|ed|ing)?\b", answer, re.I) is not None


def grade(word, vietnamese: str, answer: str) -> dict:
    """{"word_ok", "word_hint", "mistakes": [{quote, hint}], "checked_by_ai"} for one attempt."""
    prompt = (GRADE_PROMPT + f"Vietnamese: {json.dumps(vietnamese, ensure_ascii=False)}\n"
              f"Target word: {json.dumps(word.word)} (meaning: {json.dumps(word.en_definition or word.vn_definition or '', ensure_ascii=False)})\n"
              f"Learner: {json.dumps(answer, ensure_ascii=False)}\nReply:")
    try:
        reply = llm.gemini_json(prompt)
    except llm.LLMUnavailable as exc:
        log.warning("Gemini marking failed: %s", exc)
        ok = _uses(word.word, answer)
        return {"word_ok": ok, "checked_by_ai": False, "mistakes": [],
                "word_hint": "" if ok else f"Câu chưa dùng từ “{word.word}”."}

    mistakes = [
        {"quote": m["quote"].strip(), "hint": m["hint"].strip()}
        for m in (reply.get("mistakes") if isinstance(reply.get("mistakes"), list) else [])
        if isinstance(m, dict) and isinstance(m.get("quote"), str) and isinstance(m.get("hint"), str)
        and m["quote"].strip() and m["hint"].strip()
    ]
    word_ok = reply.get("word_ok") is True
    hint = reply.get("word_hint") if isinstance(reply.get("word_hint"), str) else ""
    return {"word_ok": word_ok, "checked_by_ai": True, "mistakes": mistakes,
            "word_hint": "" if word_ok else (hint.strip() or f"Xem lại cách dùng từ “{word.word}”.")}

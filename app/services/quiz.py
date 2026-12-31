"""Quiz selection, question generation, answer checking and scoring."""
import random
import re
import unicodedata
from datetime import timedelta

from ..models import utcnow
from . import config

# Defaults only; the live values come from the settings table so the learner
# can retune every reward and penalty from the Settings screen.
MIN_PERCENT = 10
MIN_COUNT = 20
HIGH_SCORE = 70
HIGH_SHARE = 0.10

QUESTION_TYPES = (
    "mc_definition",
    "fill_blank",  # only when Gemini cannot write "translate" sentences
    "translate",
    "mc_synonym",
    "reverse_lookup",
    "listening",
    "spelling",
)


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------
def weight(word) -> float:
    """Spaced-repetition weight: low score -> picked more often."""
    score = word.score if word.score is not None else 0
    value = (100 - score) + 5
    if not (word.times_seen or 0):
        value += 40  # brand-new words should surface early
    if score < 30:
        value *= 1.6  # struggling words come back within the next session or two
    return float(value)


def is_due(word, now=None) -> bool:
    return word.due_at is None or word.due_at <= (now or utcnow())


def schedule(word, correct: bool, hint_used: bool) -> int:
    """Set the next review date; returns the gap in days.

    Reviewing just before forgetting is what makes words stick (the spacing
    effect), so each unaided success on a due word pushes the next review
    further out: 1, 3, 7, 16, 37 ... days. A success with a hint, or before the
    word was due, keeps the gap (recalling it minutes later proves nothing
    about a week); a miss brings the word back tomorrow.
    """
    gap = word.interval_days or 0
    if not correct:
        gap = 1
    elif hint_used or not is_due(word):
        gap = max(gap, 1)
    else:
        gap = {0: 1, 1: 3}.get(gap, round(gap * 2.3))
    word.interval_days = gap
    word.due_at = utcnow() + timedelta(days=gap)
    return gap


def resolve_size(total: int, mode: str, value: float, pool: str = "collection") -> tuple[int, str | None]:
    """Clamp the requested quiz size to the enforced minimums.

    The spec sets two floors (10% of the corpus, or 20 words). They disagree on
    a small corpus - 10% of 8 words is a one-question session - so both are
    applied: percentage first, then the 20-word floor, capped by the corpus.
    """
    notices: list[str] = []
    min_count = config.get("quiz_min_words")

    if mode == "percent":
        requested = value
        floor_percent = config.get("quiz_min_percent")
        if requested < floor_percent:
            requested = floor_percent
            notices.append(f"Raised to the {floor_percent}% minimum.")
        size = max(1, round(total * requested / 100))
    else:
        size = int(value)
        if size < min_count:
            size = min_count
            notices.append(f"Raised to the {min_count}-word minimum.")

    floor = min(min_count, total)
    if size < floor:
        size = floor
        notices.append(
            f"Only {total} words in the {pool} — using all of them."
            if floor == total
            else f"A session needs at least {min_count} words — raised to {floor}."
        )

    if size > total:
        size = total
        notices.append(f"Only {total} words in the {pool} — using all of them.")

    return size, " ".join(dict.fromkeys(notices)) or None


def _weighted_sample(words: list, size: int) -> list:
    """Weighted random sampling without replacement."""
    pool, weights, chosen = list(words), [weight(w) for w in words], []
    for _ in range(min(size, len(pool))):
        index = random.choices(range(len(pool)), weights=weights, k=1)[0]
        chosen.append(pool.pop(index))
        weights.pop(index)
    return chosen


def split_by_mastery(words: list) -> tuple[list, list]:
    """(needs work, already known) split around the mastery threshold."""
    threshold = config.get("mastery_threshold")
    low = [w for w in words if (w.score or 0) <= threshold]
    high = [w for w in words if (w.score or 0) > threshold]
    return low, high


def resolve_study_size(
    total: int, mode: str, value: float, pool: str = "collection"
) -> tuple[int, str | None]:
    """Study sizing without the quiz floor.

    A study session is reading, not testing, so a short focused set is a valid
    choice: the 20-word figure is the default in the UI, not a hard minimum.

    `pool` names what was too small, because a session run on the learner's
    hand-picked list must not report the whole collection as short of words.
    """
    size = max(1, round(total * value / 100)) if mode == "percent" else max(1, int(value))
    if size > total:
        return total, f"Only {total} word{'' if total == 1 else 's'} in the {pool} — using all of them."
    return size, None


def pick_words(words: list, size: int) -> list:
    """Build a session that is ~90% words needing work, ~10% known words.

    Inside each bucket the choice is still weighted by `weight()`, so the
    weakest and never-seen words dominate the large slice. Either bucket backs
    the other up when it cannot fill its quota.
    """
    low, high = split_by_mastery(words)

    high_quota = min(len(high), round(size * config.get("known_share_percent") / 100))
    low_quota = min(len(low), size - high_quota)
    high_quota = min(len(high), size - low_quota)  # backfill if low ran short

    chosen = _weighted_sample(low, low_quota) + _weighted_sample(high, high_quota)
    random.shuffle(chosen)
    return chosen


# --------------------------------------------------------------------------
# Question building
# --------------------------------------------------------------------------
def _blank(sentence: str, word: str) -> tuple[str, str]:
    """Replace the word (or a simple inflection) with a blank."""
    match = re.search(rf"\b{re.escape(word)}(s|es|d|ed|ing)?\b", sentence, re.I)
    if not match:
        return sentence, word
    return sentence[: match.start()] + "______" + sentence[match.end() :], match.group(0)


def available_types(word, corpus_size: int, has_definitions: int, translate: bool = False) -> list[str]:
    types = ["listening"]
    if word.vn_definition:
        types += ["reverse_lookup", "spelling"]
        if has_definitions >= 4:
            types.append("mc_definition")
    elif word.en_definition:
        types.append("spelling")
    if translate:
        types.append("translate")  # replaces fill_blank: a new sentence beats a seen example
    elif word.examples_en:
        types.append("fill_blank")
    if word.synonyms_en and corpus_size >= 4:
        types.append("mc_synonym")
    return types


def build_question(word, corpus: list, index: int, translate: bool = False) -> dict:
    """One question payload. Never contains the answer.

    A "translate" question comes back without its sentence: the caller asks
    Gemini for all of a session's sentences in one call, then fills them in.
    """
    with_defs = sum(1 for w in corpus if w.vn_definition)
    qtype = random.choice(available_types(word, len(corpus), with_defs, translate))

    question = {
        "index": index,
        "word_id": word.id,
        "type": qtype,
        "prompt": "",
        "hint_text": "",
        "options": [],
        "example_index": -1,
        "audio_text": word.word,
        "input": "text",
    }

    if qtype == "mc_definition":
        distractors = [
            w.vn_definition
            for w in random.sample(
                [w for w in corpus if w.id != word.id and w.vn_definition],
                k=min(3, max(0, with_defs - 1)),
            )
        ]
        question.update(
            prompt=f"“{word.word}” nghĩa là gì?",
            options=_shuffled([word.vn_definition] + distractors),
            input="choice",
        )

    elif qtype == "fill_blank":
        idx = random.randrange(len(word.examples_en))
        blanked, _ = _blank(word.examples_en[idx], word.word)
        question.update(
            prompt="Điền từ còn thiếu vào chỗ trống:",
            hint_text=blanked,
            example_index=idx,
        )

    elif qtype == "translate":
        question.update(prompt=f"Dịch sang tiếng Anh, dùng từ “{word.word}”:", input="long")

    elif qtype == "mc_synonym":
        correct = random.choice(word.synonyms_en)
        others = [
            w.word
            for w in random.sample([w for w in corpus if w.id != word.id], k=min(3, len(corpus) - 1))
        ]
        question.update(
            prompt=f"Từ nào đồng nghĩa với “{word.word}”?",
            options=_shuffled([correct] + others),
            input="choice",
        )

    elif qtype == "reverse_lookup":
        question.update(
            prompt="Từ tiếng Anh nào mang nghĩa này?",
            hint_text=word.vn_definition,
        )

    elif qtype == "listening":
        question.update(prompt="Nghe và gõ lại từ bạn nghe được.")

    else:  # spelling
        question.update(
            prompt="Nghe audio và viết đúng chính tả từ này:",
            hint_text=word.vn_definition or word.en_definition,
        )

    return question


def _shuffled(options: list[str]) -> list[str]:
    unique = list(dict.fromkeys([o for o in options if o]))
    random.shuffle(unique)
    return unique


# --------------------------------------------------------------------------
# Answer checking + scoring
# --------------------------------------------------------------------------
def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", (text or "").strip().lower())
    text = re.sub(r"[^\w\sÀ-ỹ]", "", text)
    return re.sub(r"\s+", " ", text)


def check(word, qtype: str, answer: str, example_index: int = -1) -> tuple[bool, str]:
    """Verify an answer against the stored row. Returns (correct, expected)."""
    given = _normalize(answer)

    if qtype == "mc_definition":
        return given == _normalize(word.vn_definition), word.vn_definition

    if qtype == "mc_synonym":
        accepted = [s for s in (word.synonyms_en or [])]
        return given in {_normalize(s) for s in accepted}, ", ".join(accepted)

    if qtype == "fill_blank":
        examples = word.examples_en or []
        surface = word.word
        if 0 <= example_index < len(examples):
            _, surface = _blank(examples[example_index], word.word)
        return given in {_normalize(surface), _normalize(word.word)}, surface

    return given == _normalize(word.word), word.word


def mark_studied(word) -> dict:
    """Credit one study pass.

    The word is on screen while the learner retypes it, so this is exposure
    rather than recall. It deliberately does not touch `times_correct`, which
    stands for tested knowledge only.
    """
    old = word.score if word.score is not None else 0
    word.score = max(0, min(100, old + config.get("study_pass")))
    word.times_seen = (word.times_seen or 0) + 1
    return {"old_score": old, "new_score": word.score, "delta": word.score - old}


def apply_result(word, correct: bool, hint_used: bool, elapsed_ms: int = 0) -> dict:
    """Move a word's score after one quiz answer.

    All four amounts are settings. A wrong answer costs more when a hint was
    used than when it was not: help was available and the recall still failed.
    """
    settings = config.all_settings()
    old = word.score if word.score is not None else 0

    if correct:
        delta = settings["quiz_correct_with_hint" if hint_used else "quiz_correct_no_hint"]
        message = "Correct — with a hint." if hint_used else "Correct, unaided."
        word.score = max(0, min(100, old + delta))
    else:
        reset_above = settings["quiz_reset_above"]
        if old > reset_above:
            # Forgetting a word you had mastered means the mastery was not real:
            # send it back to zero rather than shaving off a fixed penalty.
            message = f"You had mastered this one — score reset to 0."
            word.score = 0
        else:
            penalty = settings["quiz_wrong_with_hint" if hint_used else "quiz_wrong_no_hint"]
            message = ("Wrong, even with a hint — this comes back soon."
                       if hint_used else "Wrong — this comes back soon.")
            word.score = max(0, min(100, old + penalty))
            if old == 0:
                message += " The score is already 0, the lowest it goes."
            elif old + penalty < 0:
                message += f" The score stops at 0, so it lost {old} instead of {-penalty}."

    word.times_seen = (word.times_seen or 0) + 1
    if correct:
        word.times_correct = (word.times_correct or 0) + 1

    return {"old_score": old, "new_score": word.score, "delta": word.score - old, "message": message,
            "next_review_days": schedule(word, correct, hint_used)}

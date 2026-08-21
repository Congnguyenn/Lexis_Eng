"""Writing practice: build a translation exercise, then grade the attempt.

Two checkers run over every submission, because one is not enough. LanguageTool
catches what is malformed; it cannot catch English that parses perfectly and
still says the wrong thing ("invest the blood pressure", "sufficient patient"),
which is most of what a translation exercise is trying to teach. services/review
supplies that second reading against the Vietnamese source.

The arithmetic stays fixed and visible: every finding, from either checker, is
priced by its kind in the settings table, and the learner can see and reject
each one. Only the *detection* of a mistake involves a model — never the sum.
"""
import difflib
import os
import random
import re
import textwrap

from . import config, grammar, llm, review

TARGET_WORDS = 5           # learned words the paragraph must build on
NEW_WORDS = 5
LENGTH_TOLERANCE = 0.10    # +/- 10% around the required English word count
MIN_PARAGRAPH_WORDS = 100  # floor the UI enforces on the requested length
DEFAULT_PARAGRAPH_WORDS = 150
MAX_PARAGRAPH_WORDS = 400

FUZZY_THRESHOLD = 0.75     # above this a token counts as "the target, typed wrong"


# --------------------------------------------------------------------------
# Building an exercise
# --------------------------------------------------------------------------
def choose_targets(words: list, wanted: int = TARGET_WORDS) -> tuple[list, str | None]:
    """Pick the words the paragraph will be built around, studied ones first.

    Studied words (times_seen > 0) are the point of the exercise - writing with
    a word you have never met is a vocabulary test, not writing practice. When
    the collection is still too small to fill a set, unstudied words top it up
    and the caller is told, rather than silently shipping a three-word exercise.
    """
    wanted = max(1, wanted)
    usable = [w for w in words if w.vn_definition]
    studied = [w for w in usable if (w.times_seen or 0) > 0]
    fresh = [w for w in usable if (w.times_seen or 0) == 0]

    by_score = lambda pool: sorted(pool, key=lambda w: -(w.score if w.score is not None else 50))
    chosen = by_score(studied)[: wanted * 2]
    random.shuffle(chosen)
    chosen = chosen[:wanted]

    notice = None
    if len(chosen) < wanted:
        topup = by_score(fresh)[: wanted - len(chosen)]
        random.shuffle(topup)
        chosen += topup
        if topup:
            notice = (
                f"Only {len(studied)} studied words have a Vietnamese meaning, "
                f"so this exercise adds {len(topup)} you have not practised yet."
            )
        elif len(chosen) < wanted:
            notice = (
                f"Only {len(chosen)} usable words — add more to your collection "
                f"so each exercise can use {wanted}."
            )

    return chosen, notice


def word_limit_for(paragraph: str) -> int:
    """English is more compact than Vietnamese; ~70% of the source, rounded."""
    count = len(paragraph.split())
    return max(80, min(200, round(count * 0.7 / 10) * 10))


def _prompt(targets: list, length: int) -> str:
    listing = "\n".join(f'- {w.word} ({w.vn_definition})' for w in targets)
    return textwrap.dedent(f"""\
        You are writing a translation exercise for a Vietnamese learner of English.

        Write ONE Vietnamese paragraph of {length}-{length + 60} Vietnamese words
        that the learner will translate into English. Count the words: anything
        shorter than {length} is rejected. It must read as natural, connected
        prose - a small story or reflection, not a list of unrelated sentences.

        The paragraph MUST express the meaning of every one of these English words,
        using natural Vietnamese wording. Never write the English word itself:
        {listing}

        The paragraph MUST contain all four sentence kinds: an affirmative sentence,
        a negative sentence, a question, and a passive sentence.

        Also choose exactly {NEW_WORDS} English words that are NOT in the list above
        and are useful for an intermediate learner. Weave their meanings into the
        same paragraph and report them, so the learner can use them while writing.

        Reply with ONLY a JSON object, no markdown fence, no commentary:
        {{"paragraph": "<Vietnamese text>",
          "sentence_kinds": {{"affirmative": "<the VN sentence>", "negative": "<...>",
                             "question": "<...>", "passive": "<...>"}},
          "new_words": [{{"word": "<english>", "part_of_speech": "<pos>",
                         "vn_meaning": "<nghĩa tiếng Việt>",
                         "en_definition": "<short english definition>"}}]}}
        """)


def build_exercise(words: list, length: int = DEFAULT_PARAGRAPH_WORDS) -> dict:
    """Generate one exercise. Raises LLMUnavailable if no model can be reached."""
    length = max(MIN_PARAGRAPH_WORDS, min(MAX_PARAGRAPH_WORDS, length))
    targets, notice = choose_targets(words, TARGET_WORDS)
    if len(targets) < 3:
        raise ValueError(
            "Cần ít nhất 3 từ có nghĩa tiếng Việt trong kho để tạo đề luyện viết."
        )

    data = llm.ask_json(_prompt(targets, length))
    paragraph = (data.get("paragraph") or "").strip()

    # Models undershoot length more often than they overshoot; ask once more
    # rather than handing over a thin exercise.
    if len(paragraph.split()) < length:
        retry = llm.ask_json(
            _prompt(targets, length)
            + f"\n\nThe previous attempt was only {len(paragraph.split())} words. "
              f"This one must exceed {length} Vietnamese words."
        )
        if len((retry.get("paragraph") or "").split()) > len(paragraph.split()):
            data, paragraph = retry, retry["paragraph"].strip()

    if not paragraph:
        raise llm.LLMUnavailable("The model did not return a paragraph.")

    return {
        "vn_paragraph": paragraph,
        "sentence_kinds": data.get("sentence_kinds") or {},
        "new_words": (data.get("new_words") or [])[:NEW_WORDS],
        "target_words": [
            {"id": w.id, "word": w.word, "vn_definition": w.vn_definition, "score": w.score}
            for w in targets
        ],
        "word_limit": word_limit_for(paragraph),
        "notice": notice,
    }


# --------------------------------------------------------------------------
# Grading an attempt
# --------------------------------------------------------------------------
def _tokens(text: str) -> list[str]:
    return re.findall(r"[A-Za-z']+", text.lower())


def _same_family(token: str, word: str) -> bool:
    """True for a legitimate derived form: meticulous -> meticulousness.

    Derivation changes the tail, sometimes the last letter of the stem
    (persistent -> persistence), so a shared prefix is the reliable signal.
    """
    shared = len(os.path.commonprefix([token, word]))
    return shared >= max(4, len(word) - 3) and abs(len(token) - len(word)) <= 8


def check_targets(text: str, targets: list[dict],
                  misspelled_tokens: set[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Split the required words into (typed wrong, not used at all).

    Using a derived form counts as using the word - "meticulousness" is correct
    English and must not be punished. A word is only called *misspelled* when a
    near-miss token exists AND the spellchecker independently rejected that
    token; otherwise a real typo is already being charged for once, and this
    check would be double-charging it with a score reset on top.
    """
    lowered = text.lower()
    tokens = _tokens(text)
    flagged = {t.lower() for t in (misspelled_tokens or set())}
    misspelled, unused = [], []

    for target in targets:
        word = (target.get("word") or "").lower()
        if not word:
            continue

        pattern = rf"\b{re.escape(word)}(s|es|d|ed|ing)?\b"
        if re.search(pattern, lowered):
            continue

        head = word.split()[0]

        # A token the spellchecker rejected outranks the family test, or a real
        # typo would be waved through as a derived form.
        near = difflib.get_close_matches(head, tokens, n=1, cutoff=FUZZY_THRESHOLD)
        if near and len(head) >= 4 and near[0] in flagged:
            misspelled.append({**target, "typed": near[0]})
        elif any(_same_family(token, head) for token in tokens):
            continue
        else:
            unused.append(target)

    return misspelled, unused


def signature(kind: str, label: str) -> str:
    """Stable id for one finding, so a dismissal survives later edits."""
    return f"{kind}:{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')[:80]}"


def _overlaps(finding: dict, taken: list[tuple[int, int]]) -> bool:
    start, end = finding["offset"], finding["offset"] + finding["length"]
    return any(start < other_end and other_start < end for other_start, other_end in taken)


def grade(text: str, session_targets: list[dict], word_limit: int,
          dismissed: list[str] | None = None, vn_paragraph: str = "") -> dict:
    """Score one submission out of 100. A clean, complete text scores 100.

    Findings the learner has rejected are dropped before anything is counted:
    an automated checker is sometimes wrong, and a wrong finding must not be
    able to lock the score out of the history forever.

    Without `vn_paragraph` only the grammar checker runs, and the mark is worth
    little: a text can be free of grammar mistakes and still be a bad
    translation. Every caller that holds the source should pass it.
    """
    settings = config.all_settings()
    rejected = set(dismissed or [])

    raw_errors = grammar.check(text)
    spelling_tokens = {e["fragment"] for e in raw_errors if e["kind"] == "spelling"}

    # A span LanguageTool already charged for is not charged twice, whatever
    # the second reading calls it.
    taken = [(e["offset"], e["offset"] + e["length"]) for e in raw_errors]
    for finding in review.review(grammar.normalise(text), vn_paragraph, session_targets):
        if not _overlaps(finding, taken):
            taken.append((finding["offset"], finding["offset"] + finding["length"]))
            raw_errors.append(finding)
    raw_errors.sort(key=lambda e: e["offset"])

    errors = [e for e in raw_errors
              if signature(e["kind"], f"{e['fragment']} {e['message']}") not in rejected]
    misspelled, unused = check_targets(text, session_targets, spelling_tokens)
    misspelled = [m for m in misspelled if signature("target", m["word"]) not in rejected]

    written = len(text.split())
    low, high = word_limit * (1 - LENGTH_TOLERANCE), word_limit * (1 + LENGTH_TOLERANCE)
    length_ok = low <= written <= high

    # Each group is capped: past a point, more findings say "this needs rewriting",
    # not "this is worse than the last text that also needed rewriting", and an
    # uncapped sum puts every weak attempt on 0 where none can be told apart.
    by_kind = lambda *kinds: [e for e in errors if e["kind"] in kinds]
    capped = lambda found, cap: min(grammar.penalty(found, settings), settings[cap])
    deductions = [
        ("Grammar and spelling",
         capped(by_kind("grammar", "spelling", "other"), "writing_grammar_cap")),
        ("Word choice, usage and meaning",
         capped(by_kind(*review.KINDS), "writing_meaning_cap")),
        ("Required words misspelled", len(misspelled) * settings["writing_misspelled_target"]),
        ("Required words unused", len(unused) * settings["writing_unused_target"]),
        ("Length out of range", 0 if length_ok else settings["writing_length"]),
    ]
    score = max(0, 100 - sum(amount for _, amount in deductions))

    for error in errors:
        error["id"] = signature(error["kind"], f"{error['fragment']} {error['message']}")
    for item in misspelled:
        item["id"] = signature("target", item["word"])

    return {
        "score": score,
        "errors": errors,
        "misspelled_targets": misspelled,
        "unused_targets": unused,
        "word_count": written,
        "word_limit": word_limit,
        "length_ok": length_ok,
        "allowed_range": [int(low), int(high)],
        "deductions": [{"reason": r, "points": a} for r, a in deductions if a],
        "clean": not errors and not misspelled,
    }

"""Meaning-level review of a translation attempt, using the language model.

LanguageTool only sees the English sentence in isolation, so it passes anything
that parses: "invest the blood pressure" and "sufficient patient" are both
well-formed English and both wrong. Two whole classes of mistake are invisible
to it — the wrong word chosen for the intended sense, and English that drifts
from the Vietnamese it was supposed to render — and those are exactly the
mistakes a translation exercise exists to teach.

This module supplies that second opinion. It reports findings in the same shape
as `grammar.check`, so scoring, dismissal and the UI treat both sources alike.
"""
import hashlib
import json
import logging
import re
import textwrap

from . import llm

log = logging.getLogger("vocab")

# Kinds this reviewer may report. Each maps to its own deduction in config.
KINDS = {"wordchoice", "usage", "meaning"}

CONTEXT_PAD = 30      # characters shown either side of a fragment
MAX_FINDINGS = 25     # a cap, so one bad reply cannot zero a score by volume
_CACHE: dict[str, list[dict]] = {}
_CACHE_LIMIT = 32


def _prompt(text: str, vn_paragraph: str, targets: list[dict]) -> str:
    listing = ", ".join(t.get("word", "") for t in targets if t.get("word")) or "(none)"
    return textwrap.dedent(f"""\
        You are marking a Vietnamese learner's English translation. A separate
        grammar checker already handles spelling, agreement and punctuation.
        Your job is the part it cannot see, and you must be thorough: assume
        there are mistakes and look for them sentence by sentence.

        Report every instance of:
        - wordchoice — a real English word used with the wrong meaning, or a
          confusion pair (patient/patience, affect/effect), or a word that does
          not carry the sense the Vietnamese requires.
        - usage — English that is grammatical on paper but not English anyone
          writes: invented collocations, wrong preposition or particle, a
          malformed question or clause, a passive that reverses who acts,
          a possessive or relative clause that does not hold together.
        - meaning — the English says something the Vietnamese did not say,
          drops something it did say, or reverses it.

        Do not report a choice that is already correct, natural English merely
        because you would have phrased it differently. Report each span once.

        VIETNAMESE SOURCE:
        {vn_paragraph}

        THE LEARNER'S ENGLISH:
        {text}

        Words the learner was required to use: {listing}

        For each finding, "fragment" MUST be copied character for character from
        the learner's English above, and be the shortest span that contains the
        mistake. Write "message" in Vietnamese, one sentence saying what is wrong
        and why. Write "suggestion" as the corrected wording for that span only.

        Reply with ONLY a JSON object, no markdown fence, no commentary:
        {{"findings": [{{"kind": "wordchoice|usage|meaning",
                        "fragment": "<exact span from the learner's English>",
                        "message": "<lời giải thích tiếng Việt>",
                        "suggestion": "<corrected wording>"}}]}}
        If the translation is genuinely faultless, reply {{"findings": []}}.
        """)


def _locate(text: str, fragment: str) -> int:
    """Offset of the fragment in the learner's text, or -1 if it is not there.

    A fragment the model paraphrased instead of copying cannot be highlighted,
    and cannot be trusted either, so the caller drops it rather than charging
    points for a span that may not exist.
    """
    at = text.find(fragment)
    if at >= 0:
        return at
    loose = re.sub(r"\s+", " ", fragment).strip()
    return text.find(loose) if loose else -1


def _findings(text: str, payload: dict) -> list[dict]:
    out, seen = [], set()

    for item in (payload.get("findings") or [])[:MAX_FINDINGS]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        fragment = str(item.get("fragment") or "").strip()
        if kind not in KINDS or not fragment:
            continue

        offset = _locate(text, fragment)
        if offset < 0:
            log.info("review: dropping finding, fragment not in text: %r", fragment[:60])
            continue
        if (offset, len(fragment)) in seen:
            continue
        seen.add((offset, len(fragment)))

        suggestion = str(item.get("suggestion") or "").strip()
        out.append(
            {
                "kind": kind,
                "offset": offset,
                "length": len(fragment),
                "fragment": text[offset : offset + len(fragment)],
                "message": str(item.get("message") or "").strip(),
                "suggestions": [suggestion] if suggestion else [],
                "context": text[max(0, offset - CONTEXT_PAD) : offset + len(fragment) + CONTEXT_PAD],
            }
        )
    return out


def review(text: str, vn_paragraph: str, targets: list[dict] | None = None) -> list[dict]:
    """Findings the grammar checker cannot see. Raises LLMUnavailable if it fails.

    An outage must not be rewarded with a high mark, so this propagates rather
    than returning an empty list — the same stance `grammar.check` takes.

    The answer is cached on the text, so re-marking after a dismissal costs
    nothing and returns exactly the same findings the score was built from.
    """
    text = (text or "").strip()
    if not text or not (vn_paragraph or "").strip():
        return []

    key = hashlib.sha1(f"{vn_paragraph}\x00{text}".encode()).hexdigest()
    if key in _CACHE:
        return [dict(f) for f in _CACHE[key]]

    payload = llm.ask_json(_prompt(text, vn_paragraph, targets or []))
    findings = _findings(text, payload)

    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = [dict(f) for f in findings]
    return findings

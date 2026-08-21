"""English grammar and spelling checking via the public LanguageTool API.

Free, no API key, and it returns the exact span and a suggested fix for every
mistake - which is what the learner has to correct by hand before a score is
recorded. Keeping this deterministic (rather than asking a model) means the
same text always earns the same score.
"""
import logging
import re
import time

import requests

log = logging.getLogger("vocab")

API_URL = "https://api.languagetool.org/v2/check"
MAX_CHARS = 18_000        # the public endpoint refuses anything over 20,000
RETRY_PAUSE = 1.5         # a transient fault needs a gap, not an instant repeat

# Fallback weights; live values come from the settings table. The last three
# kinds are raised by services/review.py, and are priced through the same map
# so every finding, whatever found it, is scored in one place.
PENALTY_KEYS = {"grammar": "writing_grammar", "spelling": "writing_spelling",
                "other": "writing_style", "wordchoice": "writing_wordchoice",
                "usage": "writing_usage", "meaning": "writing_meaning"}

# The check runs against en-US, so British usage gets flagged. This app teaches
# both accents, so a British spelling is a valid choice, not a mistake.
# LanguageTool signals these two different ways:
#   - dialect *word choice* ("afterwards") carries proper metadata;
#   - dialect *spelling* ("colour") comes through the ordinary en-US spellchecker,
#     where only the message distinguishes it from a genuine typo.
DIALECT_ISSUE_TYPES = {"locale-violation"}
DIALECT_CATEGORIES = {"BRITISH_ENGLISH", "AMERICAN_ENGLISH"}
DIALECT_MARKERS = ("is British English", "is American English")

# Typing two spaces is not an English mistake, and telling a learner about it
# is noise. The text is normalised before checking so the rule cannot fire at
# all; the id stays listed in case a variant slips through.
COSMETIC_RULES = {"WHITESPACE_RULE", "ELLIPSIS", "EN_QUOTES", "DOUBLE_PUNCTUATION_SPACE"}


class CheckFailed(RuntimeError):
    """Grammar checking could not be completed. Carries the service's own words."""


def normalise(text: str) -> str:
    """Collapse runs of spaces and blank lines, keeping paragraph breaks."""
    text = re.sub(r"[ \t]+", " ", text or "")
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _is_noise(match: dict) -> bool:
    return ((match.get("rule") or {}).get("id") or "") in COSMETIC_RULES


def _is_dialect(match: dict) -> bool:
    rule = match.get("rule") or {}
    if rule.get("issueType") in DIALECT_ISSUE_TYPES:
        return True
    if (rule.get("category") or {}).get("id") in DIALECT_CATEGORIES:
        return True
    return any(marker in match.get("message", "") for marker in DIALECT_MARKERS)


def _request(text: str) -> dict:
    """One round trip, retried once on a transient fault.

    A 4xx other than 429 means the request itself was rejected; repeating it
    would only fail again, so it is reported immediately, in the service's own
    words. Anything else - a timeout, a 5xx, a rate limit - gets one more try
    after a pause.
    """
    last = "unknown error"

    for attempt in range(2):
        try:
            response = requests.post(
                API_URL,
                data={"text": text, "language": "en-US"},
                timeout=25,
                headers={"User-Agent": "VocabTrainer/1.0"},
            )
        except requests.RequestException as exc:
            last = f"could not reach the service ({type(exc).__name__})"
            log.warning("LanguageTool request failed: %s", exc)
        else:
            if response.ok:
                try:
                    return response.json()
                except ValueError:
                    last = "the service returned a malformed reply"
                    log.warning("LanguageTool sent non-JSON: %r", response.text[:300])
            else:
                # Report what the service actually said instead of guessing.
                detail = (response.text or "").strip().replace("\n", " ")[:200] or "no detail given"
                last = f"HTTP {response.status_code}: {detail}"
                log.warning("LanguageTool rejected the request — %s", last)
                if 400 <= response.status_code < 500 and response.status_code != 429:
                    raise CheckFailed(f"Grammar check refused the text — {last}")

        if not attempt:
            time.sleep(RETRY_PAUSE)

    raise CheckFailed(f"Grammar check unavailable — {last}. Try again in a moment.")


def check(text: str) -> list[dict]:
    """Return one entry per mistake. An empty list means the text is clean.

    Raises CheckFailed if the service cannot answer - a submission must never
    score 100 just because the checker was down.
    """
    text = normalise(text)
    if not text:
        return []
    if len(text) > MAX_CHARS:
        raise CheckFailed(
            f"That is {len(text)} characters; the grammar service accepts {MAX_CHARS}."
        )

    payload = _request(text)

    errors = []
    for match in payload.get("matches", []):
        if _is_dialect(match) or _is_noise(match):
            continue
        offset, length = match.get("offset", 0), match.get("length", 0)
        errors.append(
            {
                "kind": _kind(match),
                "offset": offset,
                "length": length,
                "fragment": text[offset : offset + length],
                "message": match.get("shortMessage") or match.get("message", ""),
                "suggestions": [r["value"] for r in (match.get("replacements") or [])[:3]],
                "context": (match.get("context") or {}).get("text", ""),
            }
        )
    return errors


def _kind(match: dict) -> str:
    issue = (match.get("rule") or {}).get("issueType", "")
    if issue in {"grammar", "inconsistency", "duplication", "non-conformance"}:
        return "grammar"
    if issue in {"misspelling", "typographical"}:
        return "spelling"
    return "other"


def penalty(errors: list[dict], settings: dict | None = None) -> int:
    from . import config

    settings = settings or config.all_settings()
    return sum(settings[PENALTY_KEYS.get(e["kind"], "writing_style")] for e in errors)

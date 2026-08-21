"""Tunable scoring settings, stored in the database and editable from the UI.

Every number that moves a score lives here, so the learner can retune the
system without touching code, and so the rules are documented in one place.
"""
from sqlalchemy import Column, String

from ..db import Base, SessionLocal

DEFAULTS: dict[str, int] = {
    # Quiz answers
    "quiz_correct_no_hint": 5,
    "quiz_correct_with_hint": 2,
    "quiz_wrong_no_hint": -30,
    "quiz_wrong_with_hint": -50,
    # A wrong answer on a word scoring above this resets it to 0. Set to 100 to disable.
    "quiz_reset_above": 70,
    # Study cards
    "study_pass": 5,
    # New words enter the collection at this score
    "new_word_score": 0,
    # Session composition
    "mastery_threshold": 70,
    "known_share_percent": 10,
    "quiz_min_words": 20,
    "quiz_min_percent": 10,
    # Writing deductions (stored positive, subtracted when applied)
    "writing_grammar": 5,
    "writing_spelling": 3,
    "writing_style": 1,
    # Meaning-level findings from the model review (see services/review.py)
    "writing_wordchoice": 8,
    "writing_usage": 4,
    "writing_meaning": 6,
    # Ceilings per group. A weak translation can carry twenty findings; without a
    # ceiling every such text lands on 0 and the score stops telling them apart.
    "writing_grammar_cap": 30,
    "writing_meaning_cap": 40,
    "writing_misspelled_target": 8,
    "writing_unused_target": 4,
    "writing_length": 10,
}

LABELS: dict[str, str] = {
    "quiz_correct_no_hint": "Correct, no hint",
    "quiz_correct_with_hint": "Correct, hint used",
    "quiz_wrong_no_hint": "Wrong, no hint",
    "quiz_wrong_with_hint": "Wrong, hint used",
    "quiz_reset_above": "Reset to 0 when a word above this score is missed",
    "study_pass": "Study card completed",
    "new_word_score": "Starting score for a new word",
    "mastery_threshold": "A word counts as known above this score",
    "known_share_percent": "Share of known words per session (%)",
    "quiz_min_words": "Quiz minimum words",
    "quiz_min_percent": "Quiz minimum share (%)",
    "writing_grammar": "Writing: grammar mistake",
    "writing_spelling": "Writing: spelling mistake",
    "writing_style": "Writing: wording mistake",
    "writing_wordchoice": "Writing: wrong word for the meaning",
    "writing_usage": "Writing: unnatural or malformed English",
    "writing_meaning": "Writing: meaning differs from the Vietnamese",
    "writing_grammar_cap": "Writing: most points grammar and spelling can cost",
    "writing_meaning_cap": "Writing: most points word choice and meaning can cost",
    "writing_misspelled_target": "Writing: required word misspelled",
    "writing_unused_target": "Writing: required word unused",
    "writing_length": "Writing: length out of range",
}

GROUPS: list[dict] = [
    {"title": "Quiz scoring", "keys": ["quiz_correct_no_hint", "quiz_correct_with_hint",
                                       "quiz_wrong_no_hint", "quiz_wrong_with_hint",
                                       "quiz_reset_above"]},
    {"title": "Words and sessions", "keys": ["new_word_score", "study_pass", "mastery_threshold",
                                             "known_share_percent", "quiz_min_words",
                                             "quiz_min_percent"]},
    {"title": "Writing deductions", "keys": ["writing_grammar", "writing_spelling", "writing_style",
                                             "writing_wordchoice", "writing_usage",
                                             "writing_meaning", "writing_grammar_cap",
                                             "writing_meaning_cap", "writing_misspelled_target",
                                             "writing_unused_target", "writing_length"]},
]


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True)
    value = Column(String, nullable=False)


def all_settings() -> dict[str, int]:
    """Current values, with defaults filling any gap."""
    db = SessionLocal()
    try:
        stored = {row.key: row.value for row in db.query(Setting).all()}
    finally:
        db.close()

    merged = dict(DEFAULTS)
    for key, raw in stored.items():
        if key in DEFAULTS:
            try:
                merged[key] = int(raw)
            except (TypeError, ValueError):
                pass
    return merged


def get(key: str) -> int:
    return all_settings().get(key, DEFAULTS.get(key, 0))


def update(values: dict) -> dict[str, int]:
    """Persist any recognised keys; unknown keys are ignored."""
    db = SessionLocal()
    try:
        for key, raw in values.items():
            if key not in DEFAULTS:
                continue
            try:
                number = int(raw)
            except (TypeError, ValueError):
                continue
            row = db.get(Setting, key)
            if row:
                row.value = str(number)
            else:
                db.add(Setting(key=key, value=str(number)))
        db.commit()
    finally:
        db.close()
    return all_settings()


def describe() -> list[dict]:
    """Grouped settings for the UI, each with its label and current value."""
    current = all_settings()
    return [
        {
            "title": group["title"],
            "items": [
                {"key": key, "label": LABELS.get(key, key), "value": current[key],
                 "default": DEFAULTS[key]}
                for key in group["keys"]
            ],
        }
        for group in GROUPS
    ]

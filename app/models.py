"""SQLAlchemy models."""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String, Text

from .db import Base

# `profile` columns: see access.current_profile. The first profile is "".


def utcnow() -> datetime:
    """Naive UTC — SQLite has no timezone type, so keep one consistent scale."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Word(Base):
    __tablename__ = "words"
    # Unique per profile, so both learners may collect "disprove".
    __table_args__ = (Index("ix_words_profile_word", "profile", "word", unique=True),)

    id = Column(Integer, primary_key=True)
    profile = Column(String, default="", nullable=False)
    word = Column(String, nullable=False)
    part_of_speech = Column(String, default="")
    vn_word = Column(String, default="")        # the Vietnamese equivalent term
    vn_definition = Column(Text, default="")
    en_definition = Column(Text, default="")
    phonetic = Column(String, default="")

    examples_en = Column(JSON, default=list)
    examples_vn = Column(JSON, default=list)
    synonyms_en = Column(JSON, default=list)
    synonyms_vn = Column(JSON, default=list)
    antonyms_en = Column(JSON, default=list)
    antonyms_vn = Column(JSON, default=list)
    other_forms = Column(JSON, default=list)

    # Spare sentences already fetched from Tatoeba/dictionary, so that
    # "request another example" can serve a genuinely new sentence
    # without hitting the network again.
    example_pool = Column(JSON, default=list)

    # Hand-picked for study. The selection algorithm serves the collection as a
    # whole; this is the learner overruling it for words they know they need
    # next - an exam list, a word met at work this morning. It is a flag on the
    # word rather than a browser-side list so it survives a restart and reaches
    # the other machines through the same sync as everything else.
    starred = Column(Boolean, default=False)

    score = Column(Integer, default=0)   # overridden by the new_word_score setting
    times_seen = Column(Integer, default=0)
    times_correct = Column(Integer, default=0)
    last_reviewed = Column(DateTime, nullable=True)
    date_added = Column(DateTime, default=utcnow)
    # Spaced repetition (quiz.schedule): when to quiz this word next, and the
    # gap that got it there. Never quizzed = due now.
    due_at = Column(DateTime, nullable=True)
    interval_days = Column(Integer, default=0)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "word": self.word,
            "part_of_speech": self.part_of_speech or "",
            "vn_word": self.vn_word or "",
            "vn_definition": self.vn_definition or "",
            "en_definition": self.en_definition or "",
            "phonetic": self.phonetic or "",
            "examples_en": self.examples_en or [],
            "examples_vn": self.examples_vn or [],
            "synonyms_en": self.synonyms_en or [],
            "synonyms_vn": self.synonyms_vn or [],
            "antonyms_en": self.antonyms_en or [],
            "antonyms_vn": self.antonyms_vn or [],
            "other_forms": self.other_forms or [],
            "starred": bool(self.starred),
            "score": self.score if self.score is not None else 0,
            "times_seen": self.times_seen or 0,
            "times_correct": self.times_correct or 0,
            "last_reviewed": self.last_reviewed.isoformat() + "Z" if self.last_reviewed else None,
            "date_added": self.date_added.isoformat() + "Z" if self.date_added else None,
            "due_at": self.due_at.isoformat() + "Z" if self.due_at else None,
            "spare_examples": len(self.example_pool or []),
        }


class WritingSession(Base):
    """One translation exercise: the prompt, the attempt, and the graded result.

    A row is created when the exercise is generated and only counts towards the
    history once `status` reaches "saved", which requires the learner to have
    fixed every reported mistake by hand.
    """

    __tablename__ = "writing_sessions"

    id = Column(Integer, primary_key=True)
    profile = Column(String, default="", nullable=False)
    created_at = Column(DateTime, default=utcnow)

    vn_paragraph = Column(Text, default="")
    target_words = Column(JSON, default=list)   # learned words whose meaning is in the text
    new_words = Column(JSON, default=list)      # 5 unseen words offered as vocabulary
    sentence_kinds = Column(JSON, default=dict) # which VN sentence covers which kind
    word_limit = Column(Integer, default=120)

    submitted_text = Column(Text, default="")
    score = Column(Integer, nullable=True)      # first-attempt score, 0-100
    error_count = Column(Integer, default=0)
    misspelled_targets = Column(JSON, default=list)
    unused_targets = Column(JSON, default=list)
    dismissed = Column(JSON, default=list)      # findings the learner rejected as wrong
    status = Column(String, default="draft")    # draft -> graded -> saved
    corrected_at = Column(DateTime, nullable=True)

    def to_dict(self, include_prompt: bool = True) -> dict:
        data = {
            "id": self.id,
            "created_at": self.created_at.isoformat() + "Z" if self.created_at else None,
            "word_limit": self.word_limit or 0,
            "submitted_text": self.submitted_text or "",
            "score": self.score,
            "error_count": self.error_count or 0,
            "misspelled_targets": self.misspelled_targets or [],
            "unused_targets": self.unused_targets or [],
            "dismissed": self.dismissed or [],
            "status": self.status or "draft",
            "corrected_at": self.corrected_at.isoformat() + "Z" if self.corrected_at else None,
        }
        if include_prompt:
            data.update(
                vn_paragraph=self.vn_paragraph or "",
                target_words=self.target_words or [],
                new_words=self.new_words or [],
                sentence_kinds=self.sentence_kinds or {},
            )
        return data

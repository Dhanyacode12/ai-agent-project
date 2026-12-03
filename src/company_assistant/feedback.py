"""Minimal feedback storage in a separate local SQLite database.

Stored per rating (Phase 7 decision): answer ID, rating, reason category,
retrieval mode, answer status, timestamp. No question text, no answer text,
no conversation, no free-text comment (users might type private data).
The teaching database stays read-only; feedback lives in data/feedback/.
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from company_assistant.models import AnswerStatus, RetrievalMode

FEEDBACK_DB = Path("data/feedback/feedback.db")
Rating = Literal["useful", "not_useful"]
Reason = Literal[
    "wrong_answer",
    "missing_source",
    "outdated_info",
    "poor_citation",
    "not_useful",
    "other",
]
REASON_LABELS: dict[str, str] = {
    "wrong_answer": "Wrong answer",
    "missing_source": "Missing source",
    "outdated_info": "Outdated information",
    "poor_citation": "Poor citation",
    "not_useful": "Not useful for my task",
    "other": "Other",
}


class FeedbackRecord(BaseModel):
    answer_id: str
    rating: Rating
    reason: Reason | None = None
    retrieval_mode: RetrievalMode
    answer_status: AnswerStatus
    created_at: datetime | None = None


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            answer_id TEXT NOT NULL,
            rating TEXT NOT NULL CHECK (rating IN ('useful', 'not_useful')),
            reason TEXT,
            retrieval_mode TEXT NOT NULL,
            answer_status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    return connection


def record_feedback(record: FeedbackRecord, path: Path | None = None) -> FeedbackRecord:
    """Insert one rating with a parameterized query (reasons only for 👎)."""

    path = path or FEEDBACK_DB
    record = record.model_copy(
        update={
            "created_at": datetime.now(UTC),
            "reason": record.reason if record.rating == "not_useful" else None,
        }
    )
    with closing(_connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO feedback (answer_id, rating, reason, retrieval_mode, "
            "answer_status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                record.answer_id,
                record.rating,
                record.reason,
                record.retrieval_mode,
                record.answer_status,
                record.created_at.isoformat(),
            ),
        )
    return record


def list_feedback(path: Path | None = None) -> list[FeedbackRecord]:
    path = path or FEEDBACK_DB
    if not path.exists():
        return []
    with closing(_connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT answer_id, rating, reason, retrieval_mode, answer_status, created_at "
            "FROM feedback ORDER BY id"
        ).fetchall()
    return [FeedbackRecord.model_validate(dict(row)) for row in rows]

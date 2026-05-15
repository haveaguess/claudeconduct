from pathlib import Path

import pytest

from claudeconduct.db import (
    Message,
    init_db,
    insert_message,
    list_messages,
    mark_played,
    search_messages,
    unread_count,
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "queue.db"
    init_db(path)
    return path


def _make(skill: str | None = "release", text: str = "CI green, ready to merge") -> Message:
    return Message(
        session_id="sess-1",
        skill=skill,
        branch="feat-foo",
        cwd_label="example-repo",
        spoken_text=text,
        transcript=f"full transcript: {text}",
    )


def test_init_db_creates_tables(db_path: Path) -> None:
    import sqlite3

    conn = sqlite3.connect(db_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "messages" in tables
    assert "messages_fts" in tables


def test_insert_and_list_round_trip(db_path: Path) -> None:
    msg_id = insert_message(db_path, _make())
    rows = list_messages(db_path)

    assert len(rows) == 1
    assert rows[0].id == msg_id
    assert rows[0].skill == "release"
    assert rows[0].spoken_text == "CI green, ready to merge"
    assert rows[0].played_at is None


def test_list_orders_unplayed_first_then_recency(db_path: Path) -> None:
    a = insert_message(db_path, _make(text="A"))
    b = insert_message(db_path, _make(text="B"))
    c = insert_message(db_path, _make(text="C"))
    mark_played(db_path, a)

    rows = list_messages(db_path)
    ids = [r.id for r in rows]
    # unplayed first (C, B newest-first), then played (A)
    assert ids == [c, b, a]
    assert rows[2].played_at is not None


def test_mark_played_sets_timestamp(db_path: Path) -> None:
    msg_id = insert_message(db_path, _make())
    mark_played(db_path, msg_id)

    rows = list_messages(db_path)
    assert rows[0].played_at is not None
    assert rows[0].played_at > 0


def test_unread_count(db_path: Path) -> None:
    a = insert_message(db_path, _make(text="A"))
    insert_message(db_path, _make(text="B"))
    insert_message(db_path, _make(text="C"))
    mark_played(db_path, a)

    assert unread_count(db_path) == 2


def test_search_finds_spoken_text(db_path: Path) -> None:
    insert_message(db_path, _make(text="release pipeline failed"))
    insert_message(db_path, _make(text="onboarding decision pending"))

    hits = search_messages(db_path, "release")
    assert len(hits) == 1
    assert "release" in hits[0].spoken_text


def test_search_finds_transcript_terms(db_path: Path) -> None:
    insert_message(
        db_path,
        Message(
            session_id="sess-1",
            skill="investigate",
            branch="main",
            cwd_label="example-repo",
            spoken_text="found the root cause",
            transcript="The root cause was a missing migration in supabase",
        ),
    )

    hits = search_messages(db_path, "supabase")
    assert len(hits) == 1


def test_search_no_results_returns_empty(db_path: Path) -> None:
    insert_message(db_path, _make(text="something else"))
    assert search_messages(db_path, "nonexistent") == []

"""SQLite + FTS5 storage for queued voice messages."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


_clock_lock = threading.Lock()
_last_ts = 0


def _now_ms() -> int:
    """Monotonic millisecond clock — never returns a value <= the previous one."""
    global _last_ts
    with _clock_lock:
        ts = int(time.time() * 1000)
        if ts <= _last_ts:
            ts = _last_ts + 1
        _last_ts = ts
        return ts


@dataclass
class Message:
    session_id: str
    skill: str | None
    branch: str | None
    cwd_label: str | None
    spoken_text: str
    transcript: str
    feature_tag: str | None = None  # short Haiku-derived label, e.g. "spark survey"
    category: str | None = None     # NEEDS_YOU / MILESTONE / NOTABLE / BLOCKED
    # iTerm's `unique id` for the session running this Claude Code instance —
    # set from $ITERM_SESSION_ID at hook time, used by the menu bar to jump
    # back to the originating tab when the user clicks the entry.
    iterm_session_id: str | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: int = field(default_factory=_now_ms)
    played_at: int | None = None
    audio_path: str | None = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id          TEXT PRIMARY KEY,
  created_at  INTEGER NOT NULL,
  played_at   INTEGER,
  session_id  TEXT NOT NULL,
  skill       TEXT,
  branch      TEXT,
  cwd_label   TEXT,
  spoken_text TEXT NOT NULL,
  transcript  TEXT NOT NULL,
  audio_path  TEXT,
  feature_tag TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_created
  ON messages(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_unplayed
  ON messages(played_at) WHERE played_at IS NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
  spoken_text, transcript,
  content='messages', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, spoken_text, transcript)
  VALUES (new.rowid, new.spoken_text, new.transcript);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, spoken_text, transcript)
  VALUES ('delete', old.rowid, old.spoken_text, old.transcript);
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, spoken_text, transcript)
  VALUES ('delete', old.rowid, old.spoken_text, old.transcript);
  INSERT INTO messages_fts(rowid, spoken_text, transcript)
  VALUES (new.rowid, new.spoken_text, new.transcript);
END;
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.OperationalError as err:
        raise sqlite3.OperationalError(f"{err} (path={db_path})") from err
    conn.row_factory = sqlite3.Row
    # NOT using WAL — under launchd, creating the -wal / -shm sidecar files
    # sometimes hits TCC and the connection then errors with "unable to open
    # database file" on subsequent connects. Plain rollback journal works fine
    # for a single-writer server.
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.executescript(_SCHEMA)
        # Idempotent column adds — sqlite has no IF NOT EXISTS for ADD COLUMN,
        # so we swallow the duplicate-column error.
        for col_sql in [
            "ALTER TABLE messages ADD COLUMN feature_tag TEXT",
            "ALTER TABLE messages ADD COLUMN category TEXT",
            "ALTER TABLE messages ADD COLUMN iterm_session_id TEXT",
        ]:
            try:
                conn.execute(col_sql)
            except sqlite3.OperationalError as err:
                if "duplicate column" not in str(err).lower():
                    raise


def insert_message(db_path: Path, msg: Message) -> str:
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO messages
              (id, created_at, played_at, session_id, skill, branch, cwd_label,
               spoken_text, transcript, audio_path, feature_tag, category,
               iterm_session_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                msg.id,
                msg.created_at,
                msg.played_at,
                msg.session_id,
                msg.skill,
                msg.branch,
                msg.cwd_label,
                msg.spoken_text,
                msg.transcript,
                msg.audio_path,
                msg.feature_tag,
                msg.category,
                msg.iterm_session_id,
            ),
        )
    return msg.id


def _row_to_message(row: sqlite3.Row) -> Message:
    keys = row.keys()
    return Message(
        id=row["id"],
        created_at=row["created_at"],
        played_at=row["played_at"],
        session_id=row["session_id"],
        skill=row["skill"],
        branch=row["branch"],
        cwd_label=row["cwd_label"],
        spoken_text=row["spoken_text"],
        transcript=row["transcript"],
        audio_path=row["audio_path"],
        feature_tag=row["feature_tag"] if "feature_tag" in keys else None,
        category=row["category"] if "category" in keys else None,
        iterm_session_id=row["iterm_session_id"] if "iterm_session_id" in keys else None,
    )


def list_messages(db_path: Path, limit: int = 100) -> list[Message]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM messages
            ORDER BY (played_at IS NULL) DESC, created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [_row_to_message(row) for row in rows]


def get_message(db_path: Path, msg_id: str) -> Message | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return _row_to_message(row) if row else None


def mark_played(db_path: Path, msg_id: str) -> None:
    now = _now_ms()
    with _connect(db_path) as conn:
        conn.execute("UPDATE messages SET played_at = ? WHERE id = ?", (now, msg_id))


def mark_all_played(db_path: Path) -> int:
    now = _now_ms()
    with _connect(db_path) as conn:
        cur = conn.execute("UPDATE messages SET played_at = ? WHERE played_at IS NULL", (now,))
        return cur.rowcount


def delete_all_messages(db_path: Path) -> int:
    """Truncate the queue. History is gone — used by the menu bar 'Clear all'."""
    with _connect(db_path) as conn:
        cur = conn.execute("DELETE FROM messages")
        return cur.rowcount


def unread_count(db_path: Path) -> int:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM messages WHERE played_at IS NULL"
        ).fetchone()
    return row["c"]


def list_unplayed(db_path: Path) -> list[Message]:
    """Oldest-first — for sequential 'Play all' walk-through."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE played_at IS NULL ORDER BY created_at ASC"
        ).fetchall()
    return [_row_to_message(row) for row in rows]


def search_messages(db_path: Path, query: str, limit: int = 50) -> list[Message]:
    if not query.strip():
        return []
    # FTS5 quoted phrase keeps it safe from operator characters
    quoted = '"' + query.replace('"', '""') + '"'
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT m.* FROM messages m
            JOIN messages_fts ON messages_fts.rowid = m.rowid
            WHERE messages_fts MATCH ?
            ORDER BY m.created_at DESC
            LIMIT ?
            """,
            (quoted, limit),
        ).fetchall()
    return [_row_to_message(row) for row in rows]

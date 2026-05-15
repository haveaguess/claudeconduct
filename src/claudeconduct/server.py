"""FastAPI server — the only process that talks to the queue DB and the player.

Hooks POST messages here; the menu bar polls and triggers playback here.
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import classify, db, settings as settings_module
from .player import Player

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path.home() / ".grobot" / "queue.db"


class IngestRequest(BaseModel):
    session_id: str
    transcript: str
    cwd_label: str | None = None
    branch: str | None = None
    skill: str | None = None
    # Optional: caller can short-circuit Haiku by passing a pre-built sentence.
    spoken_text: str | None = None
    # iTerm's unique session id for the tab running this Claude Code instance.
    # Captured by hooks/stop-queue.sh from $ITERM_SESSION_ID. Used by the menu
    # bar's "click to focus the source tab" action.
    iterm_session_id: str | None = None


class MessageView(BaseModel):
    id: str
    created_at: int
    played_at: int | None
    session_id: str
    skill: str | None
    branch: str | None
    cwd_label: str | None
    spoken_text: str
    transcript: str
    feature_tag: str | None = None
    category: str | None = None
    iterm_session_id: str | None = None

    @classmethod
    def from_message(cls, msg: db.Message) -> "MessageView":
        return cls(
            id=msg.id,
            created_at=msg.created_at,
            played_at=msg.played_at,
            session_id=msg.session_id,
            skill=msg.skill,
            branch=msg.branch,
            cwd_label=msg.cwd_label,
            spoken_text=msg.spoken_text,
            transcript=msg.transcript,
            feature_tag=msg.feature_tag,
            category=msg.category,
            iterm_session_id=msg.iterm_session_id,
        )


class IngestResponse(BaseModel):
    id: str | None  # null when the turn was triaged as SILENT and dropped
    spoken_text: str
    feature_tag: str | None = None
    category: str


class UnreadResponse(BaseModel):
    unread: int


class SettingsView(BaseModel):
    say_immediately: bool


class SettingsPatch(BaseModel):
    say_immediately: bool | None = None


class OkResponse(BaseModel):
    ok: bool = True


def _build_tag(req: IngestRequest) -> str | None:
    parts = [p for p in (req.skill, req.branch or req.cwd_label) if p]
    return " / ".join(parts) if parts else None


_FOCUS_APPLESCRIPT = r"""
on run argv
  set targetId to item 1 of argv
  tell application "iTerm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          try
            if (unique id of s) is targetId then
              tell t to select
              tell w to set index to 1
              activate
              return "ok"
            end if
          end try
        end repeat
      end repeat
    end repeat
    return "not_found"
  end tell
end run
"""


def _focus_iterm_session(target_id: str) -> None:
    """Tell iTerm to activate the tab whose session has `unique id = target_id`.

    `try` wraps the session access so a buried split-pane doesn't crash the
    whole sweep (otherwise iTerm errors with -10000).

    First call ever from this app surfaces a TCC Automation prompt asking
    the user to allow claudeconduct → iTerm — long timeout so they have
    time to find and click the dialog. Subsequent calls are silent.
    """
    import subprocess
    proc = subprocess.run(
        ["osascript", "-", target_id],
        input=_FOCUS_APPLESCRIPT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"osascript failed: {proc.stderr.strip()}")
    result = proc.stdout.strip()
    if result == "not_found":
        raise RuntimeError(f"iterm session {target_id} not found (tab closed?)")
    if result != "ok":
        raise RuntimeError(f"unexpected osascript result: {result!r}")


def _truncate_with_tag(text: str, tag: str | None) -> str:
    """Fallback for when triage didn't produce a summary."""
    import re
    flat = re.sub(r"\s+", " ", text).strip()
    words = flat.split()[:10]
    base = " ".join(words)
    return f"{tag}: {base}" if tag else base


async def _speak_and_mark(player: Player, db_path: Path, msg_id: str, text: str) -> None:
    """Fire-and-forget: speak a message and mark it played. Used by say-
    immediately mode so the user hears each new turn as it lands."""
    try:
        await player.speak(text)
        db.mark_played(db_path, msg_id)
    except Exception:
        logger.exception("say-immediately speak failed for %s", msg_id)


def create_app(
    *,
    db_path: Path | None = None,
    player: Player | None = None,
    summariser=classify.summarise,
    tagger=classify.feature_tag,
    triager=classify.triage,
    settings_loader=settings_module.load,
) -> FastAPI:
    """Build a fully-wired FastAPI app. Pass a stub player + summariser in tests.

    settings_loader is injectable so tests don't read the developer's real
    ~/.grobot/config.json — otherwise the say_immediately flag on the dev
    machine leaks into test runs and silently marks messages played.
    """
    db_path = db_path or DEFAULT_DB_PATH
    db.init_db(db_path)
    active_player = player or Player()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info("claudeconduct server starting (db=%s)", db_path)
        yield
        await active_player.stop()
        logger.info("claudeconduct server stopped")

    app = FastAPI(lifespan=lifespan, title="claudeconduct")

    @app.get("/healthz", response_model=OkResponse)
    async def healthz() -> OkResponse:
        return OkResponse()

    @app.post("/messages", response_model=IngestResponse)
    async def ingest(req: IngestRequest) -> IngestResponse:
        # Triage decides whether this turn warrants a message at all.
        # Run triage + tag in parallel (both Haiku); summariser is no longer
        # used here — triage already produces a short, audio-shaped summary.
        triage_result, tag = await asyncio.gather(
            asyncio.to_thread(triager, req.transcript),
            asyncio.to_thread(tagger, req.transcript),
        )
        category = triage_result["category"]
        summary = triage_result["summary"]

        if category == classify.CATEGORY_SILENT:
            logger.info(
                "dropped silent turn (feature=%s, session=%s)",
                tag, req.session_id,
            )
            return IngestResponse(
                id=None, spoken_text="", feature_tag=tag, category=category,
            )

        # spoken_text override still wins (used by tests / direct posts).
        # When triage gives us a summary, prefix it with the feature tag so the
        # audio identifies which Claude Code session is talking — otherwise
        # multiple queued messages blur together.
        if req.spoken_text:
            spoken = req.spoken_text
        elif summary:
            spoken = f"{tag}: {summary}" if tag else summary
        else:
            spoken = _truncate_with_tag(req.transcript, tag)

        msg = db.Message(
            session_id=req.session_id,
            skill=req.skill,
            branch=req.branch,
            cwd_label=req.cwd_label,
            spoken_text=spoken,
            transcript=req.transcript,
            feature_tag=tag,
            category=category,
            iterm_session_id=req.iterm_session_id,
        )
        msg_id = db.insert_message(db_path, msg)
        logger.info(
            "queued message %s (category=%s, feature=%s)",
            msg_id, category, tag,
        )
        # Say-immediately mode: speak each newly-queued message right away.
        # We mark it played after speaking so it doesn't replay on Play All.
        if settings_loader().say_immediately:
            asyncio.create_task(_speak_and_mark(active_player, db_path, msg_id, spoken))
        return IngestResponse(
            id=msg_id, spoken_text=spoken, feature_tag=tag, category=category,
        )


    @app.get("/messages", response_model=list[MessageView])
    async def list_endpoint(q: str | None = None, limit: int = 100) -> list[MessageView]:
        if q:
            rows = db.search_messages(db_path, q, limit=limit)
        else:
            rows = db.list_messages(db_path, limit=limit)
        return [MessageView.from_message(r) for r in rows]

    @app.get("/unread", response_model=UnreadResponse)
    async def unread() -> UnreadResponse:
        return UnreadResponse(unread=db.unread_count(db_path))

    @app.post("/messages/{msg_id}/focus", response_model=OkResponse)
    async def focus(msg_id: str) -> OkResponse:
        """Jump iTerm to the tab that produced this message. Requires
        $ITERM_SESSION_ID to have been captured at hook time. Returns 404
        if the message doesn't exist, 409 if it has no iterm_session_id
        recorded (older messages predate the field), 502 if the AppleScript
        bridge fails."""
        msg = db.get_message(db_path, msg_id)
        if not msg:
            raise HTTPException(status_code=404, detail="message not found")
        if not msg.iterm_session_id:
            raise HTTPException(
                status_code=409,
                detail="no iterm_session_id on message (queued before tab-tracking landed)",
            )
        try:
            await asyncio.to_thread(_focus_iterm_session, msg.iterm_session_id)
        except RuntimeError as err:
            raise HTTPException(status_code=502, detail=str(err))
        # Listening to a message implies you've seen it — clear unread.
        db.mark_played(db_path, msg_id)
        return OkResponse()

    @app.post("/messages/{msg_id}/play", response_model=OkResponse)
    async def play(msg_id: str) -> OkResponse:
        msg = db.get_message(db_path, msg_id)
        if not msg:
            raise HTTPException(status_code=404, detail="message not found")
        await active_player.speak(msg.spoken_text)
        db.mark_played(db_path, msg_id)
        return OkResponse()

    @app.post("/messages/{msg_id}/mark-played", response_model=OkResponse)
    async def mark_played(msg_id: str) -> OkResponse:
        if not db.get_message(db_path, msg_id):
            raise HTTPException(status_code=404, detail="message not found")
        db.mark_played(db_path, msg_id)
        return OkResponse()

    @app.post("/mark-all-played", response_model=OkResponse)
    async def mark_all() -> OkResponse:
        db.mark_all_played(db_path)
        return OkResponse()

    @app.delete("/messages", response_model=OkResponse)
    async def clear_all() -> OkResponse:
        """Hard-delete every message. The 'Clear all' menu bar action calls
        this so Play All afterwards only ever speaks fresh turns."""
        await active_player.stop()
        db.delete_all_messages(db_path)
        return OkResponse()

    @app.post("/play-all", response_model=OkResponse)
    async def play_all() -> OkResponse:
        """Walk the unplayed queue. Pre-fetch the NEXT message's audio while
        the current one plays so we don't wait on kokoro between every line.

        Honours Stop: setting player._cancelled in /stop terminates ffplay AND
        breaks the loop here, so a single Stop click halts the whole walk."""
        active_player.reset()
        queue = db.list_unplayed(db_path)
        if not queue:
            return OkResponse()

        # Pipeline: while message N is playing, prefetch message N+1's audio
        # from kokoro. speak() takes the lock, prefetch() doesn't — they run
        # concurrently and the second iteration's speak() finds the audio
        # already buffered in self._next_audio.
        for i, msg in enumerate(queue):
            if active_player.is_cancelled():
                logger.info("play-all cancelled after %d/%d messages", i, len(queue))
                break
            # Kick off the NEXT prefetch BEFORE awaiting the current speak.
            if i + 1 < len(queue):
                active_player.prefetch(queue[i + 1].spoken_text)
            await active_player.speak(msg.spoken_text)
            db.mark_played(db_path, msg.id)
        return OkResponse()

    @app.post("/stop", response_model=OkResponse)
    async def stop() -> OkResponse:
        await active_player.stop()
        return OkResponse()

    @app.get("/settings", response_model=SettingsView)
    async def get_settings() -> SettingsView:
        s = settings_module.load()
        return SettingsView(say_immediately=s.say_immediately)

    @app.patch("/settings", response_model=SettingsView)
    async def update_settings(patch: SettingsPatch) -> SettingsView:
        s = settings_module.load()
        if patch.say_immediately is not None:
            s.say_immediately = patch.say_immediately
        settings_module.save(s)
        logger.info("settings updated: say_immediately=%s", s.say_immediately)
        return SettingsView(say_immediately=s.say_immediately)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    )
    host = os.environ.get("CLAUDECONDUCT_HOST", "127.0.0.1")
    port = int(os.environ.get("CLAUDECONDUCT_PORT", "8891"))
    app = create_app()
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()

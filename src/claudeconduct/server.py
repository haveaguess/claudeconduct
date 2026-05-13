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

from . import classify, db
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
        )


class IngestResponse(BaseModel):
    id: str
    spoken_text: str
    feature_tag: str | None = None


class UnreadResponse(BaseModel):
    unread: int


class OkResponse(BaseModel):
    ok: bool = True


def _build_tag(req: IngestRequest) -> str | None:
    parts = [p for p in (req.skill, req.branch or req.cwd_label) if p]
    return " / ".join(parts) if parts else None


def create_app(
    *,
    db_path: Path | None = None,
    player: Player | None = None,
    summariser=classify.summarise,
    tagger=classify.feature_tag,
) -> FastAPI:
    """Build a fully-wired FastAPI app. Pass a stub player + summariser in tests."""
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
        # Run summariser + tagger in parallel — both are independent Haiku
        # calls. Halves the time spent waiting on the API.
        tag_task = asyncio.to_thread(tagger, req.transcript)
        if req.spoken_text:
            tag = await tag_task
            spoken = req.spoken_text
        else:
            spoken, tag = await asyncio.gather(
                asyncio.to_thread(summariser, req.transcript, _build_tag(req)),
                tag_task,
            )

        msg = db.Message(
            session_id=req.session_id,
            skill=req.skill,
            branch=req.branch,
            cwd_label=req.cwd_label,
            spoken_text=spoken,
            transcript=req.transcript,
            feature_tag=tag,
        )
        msg_id = db.insert_message(db_path, msg)
        logger.info(
            "queued message %s (feature=%s, skill=%s, branch=%s)",
            msg_id, tag, req.skill, req.branch,
        )
        return IngestResponse(id=msg_id, spoken_text=spoken, feature_tag=tag)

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

    @app.post("/play-all", response_model=OkResponse)
    async def play_all() -> OkResponse:
        for msg in db.list_unplayed(db_path):
            await active_player.speak(msg.spoken_text)
            db.mark_played(db_path, msg.id)
        return OkResponse()

    @app.post("/stop", response_model=OkResponse)
    async def stop() -> OkResponse:
        await active_player.stop()
        return OkResponse()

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

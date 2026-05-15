from pathlib import Path

import httpx
import pytest
from asgi_lifespan import LifespanManager  # type: ignore[import-untyped]

from claudeconduct.server import create_app


class StubPlayer:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.stopped = False
        self.prefetched: list[str] = []
        self._cancelled = False

    async def speak(self, text: str) -> None:
        self.spoken.append(text)

    async def stop(self) -> None:
        self.stopped = True
        self._cancelled = True

    def prefetch(self, text: str) -> None:
        self.prefetched.append(text)

    def reset(self) -> None:
        self._cancelled = False

    def is_cancelled(self) -> bool:
        return self._cancelled


def fake_summariser(text: str, tag: str | None) -> str:
    return f"{tag}: {text[:30]}" if tag else f"sum: {text[:30]}"


def fake_tagger(text: str) -> str:
    return "test feat"


def fake_triager(text: str) -> dict:
    # By default treat every test turn as NOTABLE so existing tests still
    # see a row inserted. Tests that need SILENT override this fixture.
    return {"category": "NOTABLE", "summary": f"NOTABLE: {text[:30]}"}


def fake_settings_loader():
    # Tests must never read the developer's real ~/.grobot/config.json —
    # say_immediately=True there silently marks every test message played.
    from claudeconduct.settings import Settings
    return Settings(say_immediately=False)


@pytest.fixture
async def client(tmp_path: Path):
    player = StubPlayer()
    app = create_app(
        db_path=tmp_path / "queue.db",
        player=player,  # type: ignore[arg-type]
        summariser=fake_summariser,
        tagger=fake_tagger,
        triager=fake_triager,
        settings_loader=fake_settings_loader,
    )
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.player = player  # type: ignore[attr-defined]
            yield c


async def _ingest(client: httpx.AsyncClient, **overrides) -> dict:
    body = {
        "session_id": "sess-1",
        "transcript": "Finished CI runs, three jobs green.",
        "skill": "release",
        "branch": "feat-pivot",
        "cwd_label": "example-repo",
    }
    body.update(overrides)
    r = await client.post("/messages", json=body)
    r.raise_for_status()
    return r.json()


async def test_healthz(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["ok"] is True


async def test_ingest_uses_triager_summary(client: httpx.AsyncClient) -> None:
    body = await _ingest(client)
    # spoken text is "{tag}: {triage-summary}" — the feature-tag prefix
    # tells the listener which Claude Code session is talking.
    assert body["spoken_text"] == "test feat: NOTABLE: Finished CI runs, three jobs g"
    assert body["category"] == "NOTABLE"
    assert body["feature_tag"] == "test feat"


async def test_ingest_accepts_prebuilt_spoken_text(client: httpx.AsyncClient) -> None:
    body = await _ingest(client, spoken_text="explicit one-liner")
    assert body["spoken_text"] == "explicit one-liner"


async def test_list_returns_inserted(client: httpx.AsyncClient) -> None:
    inserted = await _ingest(client)
    r = await client.get("/messages")
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["id"] == inserted["id"]


async def test_unread_count(client: httpx.AsyncClient) -> None:
    await _ingest(client)
    await _ingest(client, transcript="another")
    r = await client.get("/unread")
    assert r.json()["unread"] == 2


async def test_play_invokes_player_and_marks_played(client: httpx.AsyncClient) -> None:
    inserted = await _ingest(client)
    r = await client.post(f"/messages/{inserted['id']}/play")
    assert r.status_code == 200

    player: StubPlayer = client.player  # type: ignore[attr-defined]
    assert player.spoken == [inserted["spoken_text"]]

    unread = (await client.get("/unread")).json()["unread"]
    assert unread == 0


async def test_play_404_for_unknown_message(client: httpx.AsyncClient) -> None:
    r = await client.post("/messages/does-not-exist/play")
    assert r.status_code == 404


async def test_focus_404_for_unknown_message(client: httpx.AsyncClient) -> None:
    r = await client.post("/messages/does-not-exist/focus")
    assert r.status_code == 404


async def test_focus_409_when_no_iterm_session_id(client: httpx.AsyncClient) -> None:
    """Ingest without iterm_session_id (the default) — /focus should refuse
    with 409 rather than launch a doomed AppleScript call."""
    body = await _ingest(client)
    r = await client.post(f"/messages/{body['id']}/focus")
    assert r.status_code == 409


async def test_ingest_round_trips_iterm_session_id(client: httpx.AsyncClient) -> None:
    """The iterm_session_id sent at ingest time should appear on the message
    view, so the menu bar can render it / the /focus endpoint can use it."""
    body = await _ingest(client, iterm_session_id="ABC-123")
    msg = (await client.get("/messages")).json()[0]
    assert msg["id"] == body["id"]
    assert msg["iterm_session_id"] == "ABC-123"


async def test_play_all_walks_through_unplayed(client: httpx.AsyncClient) -> None:
    await _ingest(client, transcript="first")
    await _ingest(client, transcript="second")
    await _ingest(client, transcript="third")

    r = await client.post("/play-all")
    assert r.status_code == 200

    player: StubPlayer = client.player  # type: ignore[attr-defined]
    assert len(player.spoken) == 3
    # oldest-first walkthrough
    assert "first" in player.spoken[0]
    assert "third" in player.spoken[2]

    assert (await client.get("/unread")).json()["unread"] == 0


async def test_search_endpoint(client: httpx.AsyncClient) -> None:
    # Override skill so the fake-summariser tag prefix doesn't contaminate the
    # FTS match — we're testing search of the transcript here.
    await _ingest(client, transcript="supabase pipeline failed", skill="release")
    await _ingest(client, transcript="onboarding decision pending", skill="onboard")

    r = await client.get("/messages", params={"q": "supabase"})
    rows = r.json()
    assert len(rows) == 1
    assert "supabase" in rows[0]["transcript"]


async def test_silent_turn_is_dropped(tmp_path: Path) -> None:
    """SILENT triage means the message never reaches the DB."""
    def silent_triager(text: str) -> dict:
        return {"category": "SILENT", "summary": ""}

    player = StubPlayer()
    app = create_app(
        db_path=tmp_path / "queue.db",
        player=player,  # type: ignore[arg-type]
        summariser=fake_summariser,
        tagger=fake_tagger,
        triager=silent_triager,
    )
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.post("/messages", json={
                "session_id": "s1",
                "transcript": "Routine status update.",
                "cwd_label": "example-repo",
            })
            body = r.json()
            assert body["id"] is None
            assert body["category"] == "SILENT"
            # Confirm nothing was inserted
            rows = (await c.get("/messages")).json()
            assert rows == []


async def test_mark_all_played(client: httpx.AsyncClient) -> None:
    await _ingest(client)
    await _ingest(client)
    r = await client.post("/mark-all-played")
    assert r.status_code == 200
    assert (await client.get("/unread")).json()["unread"] == 0

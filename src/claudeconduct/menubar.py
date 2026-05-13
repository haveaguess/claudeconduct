"""rumps menu bar app — displays the queue and dispatches playback.

The app polls the server every few seconds for `unread` count + the list of
messages. Click a row → POST /play. Click "Play all" → POST /play-all. The
icon swaps to the template (greyscale/auto-inverted) image when the queue is
empty.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import rumps  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

SERVER_URL = os.environ.get("CLAUDECONDUCT_URL", "http://127.0.0.1:8891")
POLL_INTERVAL_SEC = float(os.environ.get("CLAUDECONDUCT_POLL", "3.0"))
ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
ICON_ACTIVE = str(ASSETS_DIR / "icon-active.png")
ICON_EMPTY = str(ASSETS_DIR / "icon-empty-template.png")
MAX_VISIBLE_MESSAGES = 12


def _format_age(created_at_ms: int) -> str:
    delta = max(0, int(time.time() - created_at_ms / 1000))
    if delta < 60:
        return f"{delta}s"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


def _format_label(msg: dict[str, Any]) -> str:
    parts = [p for p in (msg.get("skill"), msg.get("branch") or msg.get("cwd_label")) if p]
    context = " / ".join(parts) if parts else "claude code"
    age = _format_age(msg["created_at"])
    spoken = msg["spoken_text"]
    if len(spoken) > 70:
        spoken = spoken[:67] + "…"
    marker = "•" if msg.get("played_at") is None else " "
    return f"{marker} {context}  {age}  —  {spoken}"


class ClaudeConductApp(rumps.App):
    def __init__(self) -> None:
        super().__init__("claudeconduct", icon=ICON_EMPTY, template=True, quit_button=None)
        self._client = httpx.Client(base_url=SERVER_URL, timeout=2.0)
        self._messages: list[dict[str, Any]] = []
        self._unread = 0
        self._build_static_menu()
        self._rebuild_menu()

        # Polling thread keeps the menu bar in sync without blocking rumps.
        self._stop = threading.Event()
        threading.Thread(target=self._poll_loop, daemon=True).start()

    def _build_static_menu(self) -> None:
        self.menu.add(rumps.MenuItem("Play all", callback=self._on_play_all))
        self.menu.add(rumps.MenuItem("Stop playback", callback=self._on_stop))
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("(no messages)"))
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("Mark all played", callback=self._on_mark_all))
        self.menu.add(rumps.MenuItem("Open queue db…", callback=self._on_open_db))
        self.menu.add(rumps.MenuItem("Quit claudeconduct", callback=self._on_quit))

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._refresh()
            except httpx.HTTPError as err:
                logger.debug("poll failed: %s", err)
            self._stop.wait(POLL_INTERVAL_SEC)

    def _refresh(self) -> None:
        r = self._client.get("/messages", params={"limit": MAX_VISIBLE_MESSAGES})
        r.raise_for_status()
        messages = r.json()
        unread = sum(1 for m in messages if m.get("played_at") is None)
        if messages != self._messages or unread != self._unread:
            self._messages = messages
            self._unread = unread
            self._apply_icon_and_title()
            self._rebuild_menu()

    def _apply_icon_and_title(self) -> None:
        if self._unread > 0:
            self.icon = ICON_ACTIVE
            self.template = False
            self.title = f" {self._unread}"
        else:
            self.icon = ICON_EMPTY
            self.template = True
            self.title = ""

    def _rebuild_menu(self) -> None:
        # rumps gives us no "clear all items" — we rebuild the items list each
        # time the queue changes. The first two and last three items are
        # static; everything in between is the message list.
        to_remove: list[str] = []
        seen_static = 0
        for title in list(self.menu.keys()):
            if title in {
                "Play all",
                "Stop playback",
                "Mark all played",
                "Open queue db…",
                "Quit claudeconduct",
            } or title.startswith("---"):
                seen_static += 1
                continue
            to_remove.append(title)
        for t in to_remove:
            del self.menu[t]

        # Insert messages after the first separator. rumps doesn't have an
        # `insert` API, so we re-add the trailing static items after appending
        # the message rows.
        # Easier path: blow the menu away entirely and rebuild deterministically.
        self.menu.clear()
        self.menu.add(rumps.MenuItem("Play all", callback=self._on_play_all))
        self.menu.add(rumps.MenuItem("Stop playback", callback=self._on_stop))
        self.menu.add(rumps.separator)
        if not self._messages:
            self.menu.add(rumps.MenuItem("(no messages)"))
        else:
            for msg in self._messages:
                item = rumps.MenuItem(_format_label(msg), callback=self._on_message_click)
                # rumps key is the label itself — we stash the id on the item.
                item.message_id = msg["id"]  # type: ignore[attr-defined]
                self.menu.add(item)
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("Mark all played", callback=self._on_mark_all))
        self.menu.add(rumps.MenuItem("Open queue db…", callback=self._on_open_db))
        self.menu.add(rumps.MenuItem("Quit claudeconduct", callback=self._on_quit))

    # --- Callbacks --------------------------------------------------------

    def _on_message_click(self, sender: rumps.MenuItem) -> None:
        msg_id = getattr(sender, "message_id", None)
        if not msg_id:
            return
        threading.Thread(target=self._play_message, args=(msg_id,), daemon=True).start()

    def _play_message(self, msg_id: str) -> None:
        try:
            self._client.post(f"/messages/{msg_id}/play", timeout=120.0)
            self._refresh()
        except httpx.HTTPError as err:
            logger.warning("play %s failed: %s", msg_id, err)

    def _on_play_all(self, _sender) -> None:
        threading.Thread(target=self._play_all_bg, daemon=True).start()

    def _play_all_bg(self) -> None:
        try:
            self._client.post("/play-all", timeout=600.0)
            self._refresh()
        except httpx.HTTPError as err:
            logger.warning("play-all failed: %s", err)

    def _on_stop(self, _sender) -> None:
        try:
            self._client.post("/stop", timeout=2.0)
        except httpx.HTTPError as err:
            logger.warning("stop failed: %s", err)

    def _on_mark_all(self, _sender) -> None:
        try:
            self._client.post("/mark-all-played", timeout=5.0)
            self._refresh()
        except httpx.HTTPError as err:
            logger.warning("mark-all failed: %s", err)

    def _on_open_db(self, _sender) -> None:
        os.system(f"open '{Path.home() / '.grobot' / 'queue.db'}'")

    def _on_quit(self, _sender) -> None:
        self._stop.set()
        rumps.quit_application()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    ClaudeConductApp().run()


if __name__ == "__main__":
    main()

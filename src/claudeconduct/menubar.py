"""rumps menu bar app — displays the queue and dispatches playback.

Embedded server: the server runs inside this process (uvicorn on a daemon
thread) rather than as a separate launchd agent. Macros: launchd-spawned
agents on macOS 26+ can decode audio through ffplay but produce no sound
because they lack an audio session. Running both inside the foreground-
launched menu bar process gives ffplay the same audio session as Terminal.

Threading: polling runs on a rumps.Timer, which fires on the main run loop.
AppKit's NSMenu is main-thread-only, so we MUST NOT touch self.menu from a
background thread (will crash with EXC_BREAKPOINT). Network and audio calls
that block (POST /play) can run in a worker thread; they just must not write
to the menu themselves — they trigger a follow-up refresh via the same timer.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import rumps  # type: ignore[import-untyped]
import uvicorn

# AppKit/Quartz access for the global hotkey. rumps already pulls PyObjC in.
from AppKit import (  # type: ignore[import-untyped]
    NSApplication,
    NSEvent,
    NSEventMaskKeyDown,
)

from .server import create_app

# The § / ± key on UK Mac keyboards has keyCode 10. On US keyboards the
# physical position is occupied by ` (backtick) which has a different keyCode
# (50). We listen for 10 because that's what the user explicitly asked for.
GLOBAL_HOTKEY_KEYCODE = 10

logger = logging.getLogger(__name__)

SERVER_URL = os.environ.get("CLAUDECONDUCT_URL", "http://127.0.0.1:8891")
POLL_INTERVAL_SEC = float(os.environ.get("CLAUDECONDUCT_POLL", "3.0"))


def _resolve_assets_dir() -> Path:
    """Look first at the install location (~/.grobot/assets), then fall back
    to the repo's assets/ for dev runs from inside the source tree."""
    runtime = Path.home() / ".grobot" / "assets"
    if (runtime / "icon-active.png").is_file():
        return runtime
    return Path(__file__).resolve().parents[2] / "assets"


ASSETS_DIR = _resolve_assets_dir()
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
    # Order of preference:
    #   1. Haiku-derived feature_tag — what the work is ABOUT.
    #   2. branch — only useful when feature_tag is missing.
    #   3. skill / cwd_label — last resort.
    feature_tag = msg.get("feature_tag")
    branch = msg.get("branch")
    skill = msg.get("skill")
    cwd_label = msg.get("cwd_label")
    if feature_tag:
        context = feature_tag
    elif branch:
        context = branch
    elif skill and cwd_label:
        context = f"{skill} / {cwd_label}"
    else:
        context = skill or cwd_label or "claude code"

    age = _format_age(msg["created_at"])
    spoken = _strip_redundant_prefix(msg["spoken_text"], context)
    if len(spoken) > 70:
        spoken = spoken[:67] + "…"
    marker = "•" if msg.get("played_at") is None else " "
    return f"{marker} {context}  {age}  —  {spoken}"


def _strip_redundant_prefix(spoken: str, context: str) -> str:
    """Drop the leading '<tag>: ' from the spoken text if it just echoes the
    context label (case- and space-insensitive). The audio prefix is useful
    out loud — in the menu bar it's just duplication."""
    if ":" not in spoken:
        return spoken
    head, rest = spoken.split(":", 1)
    norm = lambda s: "".join(ch for ch in s.lower() if ch.isalnum())
    if norm(head) and norm(head) in norm(context):
        return rest.lstrip()
    return spoken


class ClaudeConductApp(rumps.App):
    def __init__(self) -> None:
        super().__init__("claudeconduct", icon=ICON_EMPTY, template=True, quit_button=None)
        self._client = httpx.Client(base_url=SERVER_URL, timeout=2.0)
        self._messages: list[dict[str, Any]] = []
        self._unread = 0
        self._title_to_id: dict[str, str] = {}
        self._say_immediately = False  # synced by poll loop
        self._rebuild_menu()  # initial render
        # Schedule periodic refresh on the main run loop. Calling
        # rumps.Timer.start() registers an NSTimer; callbacks fire on the
        # main thread, so menu mutations inside them are safe.
        self._poll_timer = rumps.Timer(self._tick_poll, POLL_INTERVAL_SEC)
        self._poll_timer.start()
        # Global hotkey: pressing § from any app fires Play All. Registered
        # once via the rumps before_start event so the run loop is ready.
        rumps.events.before_start.register(self._install_global_hotkey)

    def _install_global_hotkey(self) -> None:
        """Listen for the § key system-wide. Requires Accessibility permission
        (System Settings → Privacy & Security → Accessibility → claudeconduct).
        Without it, the monitor silently never fires."""

        def on_key(event):  # type: ignore[no-untyped-def]
            try:
                if event.keyCode() == GLOBAL_HOTKEY_KEYCODE:
                    logger.info("global hotkey § pressed → fire Play All")
                    threading.Thread(target=self._play_all_bg, daemon=True).start()
            except Exception:
                logger.exception("global hotkey handler crashed")

        # Hold a strong reference — PyObjC GCs the monitor handle otherwise.
        self._hotkey_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskKeyDown, on_key
        )
        logger.info("global hotkey § installed (Accessibility permission required)")

    def _tick_poll(self, _sender) -> None:
        try:
            r = self._client.get("/messages", params={"limit": MAX_VISIBLE_MESSAGES})
            r.raise_for_status()
            messages = r.json()
            s = self._client.get("/settings").json()
            say_now = bool(s.get("say_immediately"))
        except httpx.HTTPError as err:
            logger.debug("poll failed: %s", err)
            return
        unread = sum(1 for m in messages if m.get("played_at") is None)
        # Detect NEW unread messages and notify the user. We compare ids
        # rather than counts so we don't miss a swap (one played + one new).
        prev_unread_ids = {m["id"] for m in self._messages if m.get("played_at") is None}
        new_unread = [m for m in messages
                      if m.get("played_at") is None and m["id"] not in prev_unread_ids]
        changed = (
            messages != self._messages
            or unread != self._unread
            or say_now != self._say_immediately
        )
        if changed:
            self._messages = messages
            self._unread = unread
            self._say_immediately = say_now
            self._apply_icon_and_title()
            self._rebuild_menu()
        # Notify AFTER state update so the click handler sees the new message.
        # Skip notifications when say-immediately is on (audio is the notify).
        if new_unread and not say_now:
            for msg in new_unread:
                self._notify(msg)

    def _notify(self, msg: dict[str, Any]) -> None:
        """Post a clickable macOS notification for a newly-queued message."""
        feature = msg.get("feature_tag") or msg.get("branch") or "claude code"
        try:
            rumps.notification(
                title=feature,
                subtitle=msg.get("category") or "",
                message=msg.get("spoken_text") or "",
                data={"msg_id": msg["id"]},
                sound=False,  # we have our own audio path
            )
        except Exception:
            logger.exception("notification failed for %s", msg.get("id"))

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
        """Main-thread only. Rebuilds the entire menu deterministically."""
        self.menu.clear()
        self._title_to_id.clear()
        # ▶ Play all is the first item with key "p" — once the menu is open,
        # pressing P (no modifier) fires it. Two keystrokes from anywhere:
        # click icon, press P.
        play_all = rumps.MenuItem(
            "▶ Play all unheard",
            callback=self._on_play_all,
            key="p",
        )
        self.menu.add(play_all)
        self.menu.add(rumps.MenuItem("⏸ Stop playback", callback=self._on_stop, key="s"))
        self.menu.add(rumps.separator)
        if not self._messages:
            self.menu.add(rumps.MenuItem("(no messages)"))
        else:
            for msg in self._messages:
                title = _format_label(msg)
                self._title_to_id[title] = msg["id"]
                self.menu.add(rumps.MenuItem(title, callback=self._on_message_click))
        self.menu.add(rumps.separator)
        # ✓ tick prefix shows current state — rumps doesn't have a built-in
        # checkmark for menu items, so we draw it ourselves.
        toggle_label = (
            "✓ Say immediately"
            if self._say_immediately
            else "  Say immediately"
        )
        self.menu.add(rumps.MenuItem(toggle_label, callback=self._on_toggle_say_immediately))
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("Mark all played", callback=self._on_mark_all))
        self.menu.add(rumps.MenuItem("Clear all messages…", callback=self._on_clear_all))
        self.menu.add(rumps.MenuItem("Open queue db…", callback=self._on_open_db))
        self.menu.add(rumps.MenuItem("Quit claudeconduct", callback=self._on_quit))

    # --- Callbacks (all fire on main thread; long ops dispatch to bg) ----

    def _on_message_click(self, sender: rumps.MenuItem) -> None:
        # Look up the message id by title (rumps menu key) — attribute access
        # on MenuItem can lose custom attrs when the item is re-added via
        # rebuild, so we resolve from the current message list instead.
        msg_id = self._title_to_id.get(sender.title)
        logger.info("click: title=%r resolved msg_id=%s", sender.title, msg_id)
        if not msg_id:
            return
        # Click jumps to the originating iTerm tab. If we don't have a tab
        # recorded for that message (e.g. older queue entries) or the tab is
        # gone, fall back to playing the audio so the click still does
        # something useful.
        threading.Thread(
            target=self._focus_or_play_bg, args=(msg_id,), daemon=True
        ).start()

    def _focus_or_play_bg(self, msg_id: str) -> None:
        try:
            r = self._client.post(f"/messages/{msg_id}/focus", timeout=10.0)
            if r.status_code == 200:
                return
            # 409 (no iterm_session_id) or 502 (tab gone / AppleScript error)
            # — degrade to playing the message audio.
            logger.info(
                "focus %s returned %d (%s) — falling back to play",
                msg_id, r.status_code, r.text[:120],
            )
        except httpx.HTTPError as err:
            logger.warning("focus %s failed: %s — falling back to play", msg_id, err)
        try:
            self._client.post(f"/messages/{msg_id}/play", timeout=120.0)
        except httpx.HTTPError as err:
            logger.warning("play %s failed: %s", msg_id, err)

    def _on_play_all(self, _sender) -> None:
        threading.Thread(target=self._play_all_bg, daemon=True).start()

    def _play_all_bg(self) -> None:
        try:
            self._client.post("/play-all", timeout=600.0)
        except httpx.HTTPError as err:
            logger.warning("play-all failed: %s", err)

    def _on_stop(self, _sender) -> None:
        try:
            self._client.post("/stop", timeout=2.0)
        except httpx.HTTPError as err:
            logger.warning("stop failed: %s", err)

    def _on_toggle_say_immediately(self, _sender) -> None:
        new_value = not self._say_immediately
        try:
            self._client.patch(
                "/settings",
                json={"say_immediately": new_value},
                timeout=5.0,
            )
        except httpx.HTTPError as err:
            logger.warning("toggle say_immediately failed: %s", err)
            return
        self._say_immediately = new_value
        self._rebuild_menu()

    def _on_mark_all(self, _sender) -> None:
        try:
            self._client.post("/mark-all-played", timeout=5.0)
        except httpx.HTTPError as err:
            logger.warning("mark-all failed: %s", err)
        # Timer refresh will pick up the change.

    def _on_clear_all(self, _sender) -> None:
        # LSUIElement menu bar apps don't auto-activate, so NSAlert.runModal()
        # can hang behind other windows with no way for the user to dismiss it.
        # Force-activate first so the dialog comes to the front.
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        response = rumps.alert(
            title="Clear all messages?",
            message="This deletes every message in the queue. "
                    "History is gone — Play All afterwards only speaks new turns.",
            ok="Clear all",
            cancel="Cancel",
        )
        if not response:
            return  # user cancelled
        try:
            self._client.delete("/messages", timeout=5.0)
        except httpx.HTTPError as err:
            logger.warning("clear-all failed: %s", err)

    def _on_open_db(self, _sender) -> None:
        os.system(f"open '{Path.home() / '.grobot' / 'queue.db'}'")

    def _on_quit(self, _sender) -> None:
        self._poll_timer.stop()
        rumps.quit_application()


def _start_embedded_server() -> None:
    """Boot uvicorn on a background thread inside this process.

    Running the server inside the menu bar .app means ffplay subprocesses
    inherit the .app's audio session — launchd-spawned agents on macOS 26+
    can decode audio but produce no sound. The trade-off: a server crash
    takes the menu bar with it. Acceptable for a local dev tool.
    """
    host = os.environ.get("CLAUDECONDUCT_HOST", "127.0.0.1")
    port = int(os.environ.get("CLAUDECONDUCT_PORT", "8891"))
    app = create_app()
    config = uvicorn.Config(app, host=host, port=port, log_level="info", access_log=False)
    server = uvicorn.Server(config)

    def run() -> None:
        asyncio.run(server.serve())

    threading.Thread(target=run, daemon=True, name="claudeconduct-server").start()


@rumps.notifications
def _on_notification_clicked(notification) -> None:
    """Fires when the user clicks a banner. The data dict carries msg_id; we
    POST /play for that specific message rather than play-all so the user
    hears the one they clicked. Falls back to play-all if data is missing."""
    msg_id = (notification.get("data") or {}).get("msg_id")
    if not msg_id:
        return
    try:
        httpx.post(f"{SERVER_URL}/messages/{msg_id}/play", timeout=120.0)
    except httpx.HTTPError as err:
        logger.warning("notification-click play failed: %s", err)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    _start_embedded_server()
    # Give the server a moment to bind the port before the menu bar starts
    # polling. 1s is generous — uvicorn binds in ~50ms locally.
    time.sleep(1.0)
    ClaudeConductApp().run()


if __name__ == "__main__":
    main()

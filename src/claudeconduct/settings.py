"""Persisted user settings — survives restarts via ~/.grobot/config.json."""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path.home() / ".grobot" / "config.json"
_lock = threading.Lock()


@dataclass
class Settings:
    # When True, the server speaks every newly-queued NEEDS_YOU/MILESTONE/
    # NOTABLE/BLOCKED message as it arrives. SILENT messages stay silent.
    # When False (default), messages queue silently until the user clicks.
    say_immediately: bool = False


def load(path: Path = DEFAULT_PATH) -> Settings:
    if not path.is_file():
        return Settings()
    try:
        data = json.loads(path.read_text())
        return Settings(**{k: v for k, v in data.items() if k in Settings.__dataclass_fields__})
    except (OSError, json.JSONDecodeError, TypeError) as err:
        logger.warning("settings load failed (%s) — using defaults", err)
        return Settings()


def save(settings: Settings, path: Path = DEFAULT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        path.write_text(json.dumps(asdict(settings), indent=2) + "\n")

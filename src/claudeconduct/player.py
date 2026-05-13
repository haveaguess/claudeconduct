"""kokoro TTS → ffplay audio playback.

A single `asyncio.Lock` serialises playback so the menu bar can't kick off
overlapping audio when you mash 'Play all'. The lock lives inside the server
process — the old `stop-tts.sh` flock on `/tmp/stop-tts.lock` is a different
queue and never touched here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass

logger = logging.getLogger(__name__)

KOKORO_URL = os.environ.get("KOKORO_URL", "http://localhost:8880/v1/audio/speech")
DEFAULT_VOICE = os.environ.get("CLAUDECONDUCT_VOICE", "bf_emma")
DEFAULT_PLAYBACK_SPEED = float(os.environ.get("CLAUDECONDUCT_SPEED", "2.0"))


@dataclass
class PlayerConfig:
    kokoro_url: str = KOKORO_URL
    voice: str = DEFAULT_VOICE
    playback_speed: float = DEFAULT_PLAYBACK_SPEED


class Player:
    def __init__(self, config: PlayerConfig | None = None) -> None:
        self.config = config or PlayerConfig()
        self._lock = asyncio.Lock()
        self._current: asyncio.subprocess.Process | None = None
        self._cancelled = False

    async def speak(self, text: str) -> None:
        """Play `text` through kokoro+ffplay. Awaits until playback finishes."""
        if not text.strip():
            return
        async with self._lock:
            self._cancelled = False
            await self._play_once(text)

    async def stop(self) -> None:
        """Cancel any currently-playing or queued speech."""
        self._cancelled = True
        proc = self._current
        if proc and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass

    async def _play_once(self, text: str) -> None:
        payload = json.dumps(
            {
                "model": "kokoro",
                "input": text,
                "voice": self.config.voice,
                "speed": 1.0,
                "response_format": "mp3",
            }
        ).encode("utf-8")

        curl = await asyncio.create_subprocess_exec(
            "curl",
            "-sN",
            "--max-time",
            "60",
            "-X",
            "POST",
            self.config.kokoro_url,
            "-H",
            "Content-Type: application/json",
            "-d",
            "@-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        ffplay = await asyncio.create_subprocess_exec(
            "ffplay",
            "-autoexit",
            "-nodisp",
            "-loglevel",
            "error",
            "-af",
            f"atempo={self.config.playback_speed}",
            "-i",
            "pipe:0",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._current = ffplay

        assert curl.stdin is not None
        curl.stdin.write(payload)
        await curl.stdin.drain()
        curl.stdin.close()

        # Pump curl's mp3 chunks into ffplay's stdin as they arrive.
        async def pump() -> None:
            assert curl.stdout is not None
            assert ffplay.stdin is not None
            try:
                while not self._cancelled:
                    chunk = await curl.stdout.read(4096)
                    if not chunk:
                        break
                    ffplay.stdin.write(chunk)
                    await ffplay.stdin.drain()
            finally:
                if ffplay.stdin and not ffplay.stdin.is_closing():
                    ffplay.stdin.close()

        try:
            await asyncio.gather(pump(), ffplay.wait())
        finally:
            self._current = None
            if curl.returncode is None:
                try:
                    curl.terminate()
                except ProcessLookupError:
                    pass
            await curl.wait()


async def _cli(text: str) -> None:
    logging.basicConfig(level=logging.INFO)
    player = Player()
    await player.speak(text)


def main() -> None:
    import sys

    if len(sys.argv) < 2:
        print("usage: python -m claudeconduct.player '<text>'", file=sys.stderr)
        sys.exit(1)
    asyncio.run(_cli(" ".join(sys.argv[1:])))


if __name__ == "__main__":
    main()

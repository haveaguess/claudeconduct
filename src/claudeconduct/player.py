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
        # Pre-fetched mp3 bytes for the NEXT speak(). Populated by prefetch();
        # consumed by speak() if the text matches. Halves the dead-air between
        # messages during play-all.
        self._next_text: str | None = None
        self._next_audio: asyncio.Task[bytes] | None = None

    def is_cancelled(self) -> bool:
        return self._cancelled

    def reset(self) -> None:
        """Clear the cancelled flag — call before starting a new play loop."""
        self._cancelled = False

    async def speak(self, text: str) -> None:
        """Play `text` through kokoro+ffplay. Awaits until playback finishes."""
        if not text.strip():
            return
        async with self._lock:
            self._cancelled = False
            # If we prefetched audio for this exact text, use it; otherwise
            # fall through to the streaming path which fetches fresh.
            audio = None
            if self._next_text == text and self._next_audio is not None:
                try:
                    audio = await self._next_audio
                except Exception:
                    audio = None
            self._next_text = None
            self._next_audio = None

            if audio is not None:
                await self._play_bytes(audio)
            else:
                await self._play_streaming(text)

    def prefetch(self, text: str) -> None:
        """Kick off a background kokoro generation for the next message so
        that by the time speak() arrives, the audio is already in memory.

        Caller must invoke this BEFORE the current speak() completes. Cheap to
        call; the request goes out immediately and the bytes accumulate in
        the task's result."""
        if not text or not text.strip():
            return
        # Replace any prior prefetch — only one slot.
        if self._next_audio is not None and not self._next_audio.done():
            self._next_audio.cancel()
        self._next_text = text
        self._next_audio = asyncio.create_task(self._fetch_bytes(text))

    async def _fetch_bytes(self, text: str) -> bytes:
        """Buffer the full kokoro mp3 stream into memory. Used by prefetch."""
        proc = await asyncio.create_subprocess_exec(
            "curl",
            "-sN", "--max-time", "60", "-X", "POST",
            self.config.kokoro_url,
            "-H", "Content-Type: application/json",
            "-d", "@-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdin is not None
        proc.stdin.write(self._kokoro_payload(text))
        await proc.stdin.drain()
        proc.stdin.close()
        out, _ = await proc.communicate()
        return out

    async def stop(self) -> None:
        """Cancel any currently-playing or queued speech."""
        self._cancelled = True
        proc = self._current
        if proc and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        # Drop any pending prefetch too.
        if self._next_audio is not None and not self._next_audio.done():
            self._next_audio.cancel()
        self._next_text = None
        self._next_audio = None

    def _kokoro_payload(self, text: str) -> bytes:
        return json.dumps({
            "model": "kokoro",
            "input": text,
            "voice": self.config.voice,
            "speed": 1.0,
            "response_format": "mp3",
        }).encode("utf-8")

    async def _play_streaming(self, text: str) -> None:
        """Stream kokoro mp3 chunks straight into ffplay as they arrive.
        Lowest latency for a first-listen — audio starts before generation is
        complete."""
        curl = await asyncio.create_subprocess_exec(
            "curl",
            "-sN", "--max-time", "60", "-X", "POST",
            self.config.kokoro_url,
            "-H", "Content-Type: application/json",
            "-d", "@-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        ffplay = await self._spawn_ffplay()
        self._current = ffplay

        assert curl.stdin is not None
        curl.stdin.write(self._kokoro_payload(text))
        await curl.stdin.drain()
        curl.stdin.close()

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

    async def _play_bytes(self, audio: bytes) -> None:
        """Pipe pre-fetched mp3 bytes into ffplay. Used when prefetch() has
        already pulled the whole stream from kokoro."""
        ffplay = await self._spawn_ffplay()
        self._current = ffplay
        try:
            assert ffplay.stdin is not None
            ffplay.stdin.write(audio)
            await ffplay.stdin.drain()
            ffplay.stdin.close()
            await ffplay.wait()
        finally:
            self._current = None

    async def _spawn_ffplay(self) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            "ffplay",
            "-autoexit", "-nodisp",
            "-loglevel", "error",
            "-af", f"atempo={self.config.playback_speed}",
            "-i", "pipe:0",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )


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

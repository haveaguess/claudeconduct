"""Haiku one-sentence summariser for queued voice messages.

Ports the prompt + model from ~/.claude/hooks/stop-tts.sh:259-297. Reads
ANTHROPIC_API_KEY from env or falls back to the GrowthNation .env file (the
same load order the bash hook uses).
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

_API_URL = "https://api.anthropic.com/v1/messages"
_MODEL = "claude-haiku-4-5-20251001"
_KEY_FALLBACK_FILES = [
    Path.home() / "Documents/GitHub/GrowthNation/.env",
    Path.home() / "Documents/GitHub/GrowthNation/.env.preview-backup",
]


def _load_key_from(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        for line in path.read_text().splitlines():
            if line.startswith("ANTHROPIC_API_KEY="):
                value = line.split("=", 1)[1].strip().strip("\"'")
                if len(value) >= 100:
                    return value
    except OSError:
        return None
    return None


def get_api_key() -> str | None:
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        return key
    for candidate in _KEY_FALLBACK_FILES:
        if key := _load_key_from(candidate):
            return key
    return None


def _build_prompt(reply_text: str, tag: str | None) -> str:
    tag = (tag or "").strip()
    tag_instruction = (
        f"You MUST begin the spoken sentence with the literal tag '{tag}:' "
        "(including the colon and a trailing space). "
        if tag
        else ""
    )
    return (
        "Summarise this assistant reply for the user to HEAR via TTS while "
        "they're working on something else.\n\n"
        + tag_instruction
        + "Rules:\n"
        "- ONE short sentence, max 12 words.\n"
        "- Say what's DONE or what NEEDS the user. Skip everything else.\n"
        "- NEVER include: PR numbers, deployment IDs, commit hashes, dates, "
        "URLs, file paths, or other numeric identifiers — they're noise when "
        "spoken aloud.\n"
        "- Use feature names ('LinkedIn OAuth', 'release pipeline'), not "
        "ticket numbers.\n"
        "- No filler ('I will', 'great news', 'I have'), no greetings, no "
        "markdown, no quotes around the sentence.\n"
        "- Plain spoken English. If the reply is just an acknowledgement, "
        "say so in <8 words.\n\n"
        f"<reply>\n{reply_text}\n</reply>\n\n"
        "Spoken sentence:"
    )


def summarise(
    reply_text: str,
    tag: str | None = None,
    *,
    api_key: str | None = None,
    timeout: float = 8.0,
) -> str:
    """Return a one-sentence TTS-ready summary of `reply_text`. Falls back to
    a truncated copy of the input if the API call fails or no key is found."""
    api_key = api_key or get_api_key()
    if not api_key or not reply_text.strip():
        return _truncate_fallback(reply_text, tag)

    body = {
        "model": _MODEL,
        "max_tokens": 120,
        "messages": [{"role": "user", "content": _build_prompt(reply_text, tag)}],
    }
    try:
        resp = httpx.post(
            _API_URL,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["content"][0]["text"].strip()
        return _strip_quotes(text) or _truncate_fallback(reply_text, tag)
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as err:
        logger.warning("haiku summarise failed: %s", err)
        return _truncate_fallback(reply_text, tag)


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] in {'"', "'", "“", "‘"} and text[-1] in {'"', "'", "”", "’"}:
        text = text[1:-1].strip()
    return text


_TAG_PROMPT = (
    "Read this assistant reply and return a 2-3 word feature label that "
    "describes WHAT the work is about (not what happened in this turn). "
    "Lowercase. No punctuation. No filler like 'the' or 'a'. Examples: "
    "'spark survey', 'auth callback', 'release pipeline', 'hubspot sync'. "
    "If the reply is just an acknowledgement with no feature context, "
    "return the literal word 'general'. Output ONLY the label, nothing else.\n\n"
    "<reply>\n{text}\n</reply>\n\n"
    "Label:"
)


def feature_tag(
    reply_text: str,
    *,
    api_key: str | None = None,
    timeout: float = 8.0,
) -> str:
    """Return a 2-3 word feature label for the menu bar row context."""
    api_key = api_key or get_api_key()
    if not api_key or not reply_text.strip():
        return "general"
    body = {
        "model": _MODEL,
        "max_tokens": 30,
        "messages": [{"role": "user", "content": _TAG_PROMPT.format(text=reply_text)}],
    }
    try:
        resp = httpx.post(
            _API_URL,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["content"][0]["text"].strip().lower()
        text = _strip_quotes(text)
        # Defensive cleanup: kill quotes, periods, anything beyond first line.
        text = text.split("\n")[0].strip().strip(".'\" ")
        # Cap at 4 words; Haiku occasionally over-elaborates.
        words = text.split()
        return " ".join(words[:4]) or "general"
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as err:
        logger.warning("haiku feature_tag failed: %s", err)
        return "general"


def _truncate_fallback(reply_text: str, tag: str | None) -> str:
    flat = re.sub(r"\s+", " ", reply_text).strip()
    words = flat.split()
    summary = " ".join(words[:25])
    if len(words) > 25:
        summary += "..."
    if tag:
        return f"{tag.strip()}: {summary}"
    return summary

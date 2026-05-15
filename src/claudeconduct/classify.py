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
        cleaned = _strip_quotes(text) or _truncate_fallback(reply_text, tag)
        return to_speech(cleaned)
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as err:
        logger.warning("haiku summarise failed: %s", err)
        return to_speech(_truncate_fallback(reply_text, tag))


# Compiled once at import time — these regexes run on every queued message.
_RE_HYPHEN_NUM_RANGE = re.compile(r"(\d+)\s*[-–—]\s*(\d+)")
_RE_TILDE_NUM = re.compile(r"~\s*(\d)")
_RE_NUM_UNIT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(GB|MB|KB|TB|gb|mb|kb|tb|ms|sec|hr|min|%|s|h|m)(?![a-zA-Z])"
)
_UNIT_WORDS = {
    "gb": "gigabytes", "mb": "megabytes", "kb": "kilobytes", "tb": "terabytes",
    "ms": "milliseconds", "sec": "seconds", "s": "seconds",
    "hr": "hours", "h": "hours", "min": "minutes", "m": "minutes",
    "%": "percent",
}


def to_speech(text: str) -> str:
    """Normalise a string for TTS playback.

    Kokoro reads hyphens as "minus", reads abbreviations letter-by-letter, and
    reads `/` as "slash". This pass catches the common offenders so spoken
    output sounds like English, not log output.
    """
    if not text:
        return text

    out = text
    # "5-8 GB" → "5 to 8 GB" (unit conversion happens in the next pass)
    out = _RE_HYPHEN_NUM_RANGE.sub(r"\1 to \2", out)
    # "~600MB" → "around 600MB"
    out = _RE_TILDE_NUM.sub(r"around \1", out)
    # "5GB" / "5 GB" → "5 gigabytes"; "30s" → "30 seconds"; "50%" → "50 percent"
    def _unit_sub(m: re.Match) -> str:
        num, unit = m.group(1), m.group(2).lower()
        return f"{num} {_UNIT_WORDS.get(unit, unit)}"
    out = _RE_NUM_UNIT.sub(_unit_sub, out)
    # File path segments — replace runs of "/foo/bar" with words.
    out = re.sub(r"/(?=[a-zA-Z])", " slash ", out)
    return out


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] in {'"', "'", "“", "‘"} and text[-1] in {'"', "'", "”", "’"}:
        text = text[1:-1].strip()
    return text


_TRIAGE_PROMPT = """You are filtering Claude Code turn-end events into an audio inbox for a busy CPTO.

The summary you produce will be SPOKEN ALOUD by a TTS engine that reads
hyphens as the word "minus", slashes as "slash", and abbreviations
letter-by-letter. So:
  - Write "five to eight gigabytes", not "5-8 GB"
  - Write "around 600 megabytes", not "~600MB"
  - Write "PR twelve forty-five" only if you can't drop the number entirely (you usually can — drop it)
  - Write "the API endpoint", not "/api/v1/messages"
  - Spell out small numbers under 20 ("three deploys", not "3 deploys")
  - Avoid unit symbols and number ranges altogether where possible

Most turns should NOT play. The user only wants to hear about: meaningful
DECISIONS (theirs to make), PROGRESS (work that landed and is verified),
or things that have been TESTED. Everything else is noise.

Keep these:
- NEEDS_YOU: a decision or action is genuinely on the user. They have to
  approve, review, choose, or test something Claude cannot do alone.
- MILESTONE: a big-picture moment — major feature shipped AND verified,
  strategic pivot, first reference customer, first revenue, big launch.
- NOTABLE: a smaller user-visible event that has actually completed and
  been verified ("deployed to prod and smoke-tested", "feature live and
  confirmed working", "outage resolved and verified"). The work must be
  DONE and TESTED — not "deploying", not "should be live", not "if CI passes".
- BLOCKED: work is stuck and Claude cannot proceed without the user
  ("permission needed", "credentials missing", "user must decide between X
  and Y", "test fails and I don't know why"). A failure Claude is actively
  retrying or investigating is NOT blocked — that's SILENT.

Drop everything else as SILENT. The bar is HIGH. When in doubt, SILENT.
- ANY in-flight work: "retesting", "bumped timeout", "trying again",
  "investigating", "monitoring CI", "polling for", "waiting to see",
  "should pass next time"
- ANY routine pipeline chatter: CI green, CI red but retrying, deploy
  starting, build running, tests running
- Routine merges, branch deletes, worktree cleanup, file moves
- "I will now…", "still working on…", "found the root cause" (without a
  shipped+verified fix), "standing by", "let me know"
- Bug fixes that aren't user-visible yet, or aren't verified yet
- Summaries of internal work with no shipped outcome
- Acknowledgements, status updates, progress-without-completion

Two tests for the keep/drop call:
  1. "Is the work DONE and VERIFIED, or does the user have to act?"
     If neither — SILENT.
  2. "Will the user be annoyed to hear this while doing something else?"
     If yes — SILENT.

MILESTONE bar is HIGH — reserve for genuine "this is a big deal" moments.
If unsure between MILESTONE and NOTABLE, pick NOTABLE. If unsure between
NOTABLE and SILENT, pick SILENT.

Output ONLY a JSON object on a single line:
{"category": "NEEDS_YOU|MILESTONE|NOTABLE|BLOCKED|SILENT", "summary": "<imperative one-liner, max 10 words>"}

Summary rules when not SILENT:
- Imperative ("Come and test X", "Approve Y", "Decide on Z") or event ("X is live", "Y deployed", "Z failed")
- NO numbers (PR numbers, deploy IDs, commit hashes, ticket IDs)
- Use feature names, not infrastructure names
- No filler ("I have", "just", "now", "great news")
- For SILENT, summary can be empty string

<reply>
{text}
</reply>

JSON:"""


_TAG_PROMPT = (
    "Return a 2-3 word label naming the FEATURE, PRODUCT, or BUG being "
    "worked on — the durable subject that would still make sense a week "
    "later. Not what happened this turn, not the tool or technique used.\n\n"
    "Good (subject of the work):\n"
    "  'spark survey', 'auth callback', 'release pipeline', 'hubspot sync',\n"
    "  'realtime auth', 'menubar app', 'audio inbox', 'onboarding flow'\n\n"
    "Bad (describes the action or this turn, not the subject):\n"
    "  'app bundling macos' → use 'menubar app' (the subject being bundled)\n"
    "  'dialog hang fix' → use 'menubar app' (the thing with the bug)\n"
    "  'permission grant' → use the app/feature needing the permission\n"
    "  'code review', 'debugging', 'testing', 'refactor', 'investigation' —\n"
    "    these are activities, not subjects. Name what's being reviewed/tested.\n"
    "  'ci monitoring' is OK only if CI itself is the project; otherwise name\n"
    "    the feature whose tests are running.\n\n"
    "Rules:\n"
    "- Lowercase, no punctuation, no filler ('the', 'a', 'fix', 'update')\n"
    "- Name the SUBJECT (the noun under discussion), not the VERB\n"
    "- If the reply is just an acknowledgement with no feature context, "
    "return the literal word 'general'\n"
    "- Output ONLY the label, nothing else\n\n"
    "<reply>\n{text}\n</reply>\n\n"
    "Label:"
)


CATEGORY_SILENT = "SILENT"
CATEGORY_NEEDS_YOU = "NEEDS_YOU"
CATEGORY_MILESTONE = "MILESTONE"
CATEGORY_NOTABLE = "NOTABLE"
CATEGORY_BLOCKED = "BLOCKED"
_VALID_CATEGORIES = {
    CATEGORY_SILENT,
    CATEGORY_NEEDS_YOU,
    CATEGORY_MILESTONE,
    CATEGORY_NOTABLE,
    CATEGORY_BLOCKED,
}


def triage(
    reply_text: str,
    *,
    api_key: str | None = None,
    timeout: float = 8.0,
) -> dict:
    """Classify a turn-end into the action inbox.

    Returns {"category": "<CATEGORY>", "summary": "<one-liner>"}. SILENT
    means the message should not be added to the queue at all.
    """
    api_key = api_key or get_api_key()
    if not api_key or not reply_text.strip():
        # Fail-closed: without triage we can't tell signal from noise, and
        # the user has been clear that noise is worse than missing one ask.
        # The full transcript is still in the queue db for later review.
        return {"category": CATEGORY_SILENT, "summary": ""}

    body = {
        "model": _MODEL,
        "max_tokens": 120,
        "messages": [{
            "role": "user",
            "content": _TRIAGE_PROMPT.replace("{text}", reply_text),
        }],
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
        raw = data["content"][0]["text"].strip()
        return _parse_triage_response(raw, reply_text)
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as err:
        logger.warning("haiku triage failed: %s", err)
        # Fail-closed — see comment in the api_key check above.
        return {"category": CATEGORY_SILENT, "summary": ""}


def _parse_triage_response(raw: str, reply_text: str) -> dict:
    """Pull the first JSON object out of Haiku's response. Be liberal about
    surrounding prose or markdown fences — Haiku occasionally adds them."""
    import json
    import re

    # Look for {"category": ..., "summary": ...} anywhere in the text.
    match = re.search(r"\{[^{}]*\"category\"[^{}]*\}", raw, re.DOTALL)
    if not match:
        logger.warning("triage: no JSON in response: %s", raw[:200])
        return {"category": CATEGORY_SILENT, "summary": ""}
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"category": CATEGORY_SILENT, "summary": ""}

    category = (obj.get("category") or "").strip().upper()
    if category not in _VALID_CATEGORIES:
        category = CATEGORY_NOTABLE
    summary = (obj.get("summary") or "").strip()
    summary = _strip_quotes(summary)
    summary = to_speech(summary)
    return {"category": category, "summary": summary}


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

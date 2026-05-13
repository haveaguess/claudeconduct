# claudeconduct

Click-to-hear voice messages from Claude Code, queued in a macOS menu bar instead of speaking at you live.

## Why

The default Claude Code stop-hook TTS speaks every turn aloud through ffplay. If you have three sessions running you can't tell which one is talking, and you can't pause it to listen later. claudeconduct adds a parallel stop hook that posts a labelled message to a local queue. A menu bar app shows an unread count; click a message to hear it, or "Play all" for a meeting-debrief walk-through.

The original TTS hook is **not modified** — you can roll back claudeconduct by toggling a single line in `~/.claude/settings.json`.

## Quickstart

```bash
git clone <this repo>
cd claudeconduct
./scripts/install.sh
```

Install:
- Adds a `stop-queue.sh` Stop hook alongside the existing TTS hook
- Starts a FastAPI server on `127.0.0.1:8891` via launchd
- Starts the menu bar app on login

Uninstall:

```bash
./scripts/uninstall.sh
```

## Layout

| Path | What |
|---|---|
| `src/claudeconduct/db.py` | SQLite + FTS5 schema, message CRUD |
| `src/claudeconduct/player.py` | kokoro + ffplay TTS playback |
| `src/claudeconduct/classify.py` | Haiku one-sentence summariser |
| `src/claudeconduct/server.py` | FastAPI app — POST/GET messages, play |
| `src/claudeconduct/menubar.py` | rumps menu bar UI |
| `hooks/stop-queue.sh` | Claude Code Stop hook (symlinked into ~/.claude/hooks/) |
| `assets/` | Menu bar icons (active + template) |
| `launchd/com.claudeconduct.plist` | Auto-start server + menubar on login |

## Runtime state

| Path | What |
|---|---|
| `~/.grobot/queue.db` | SQLite — messages table + FTS5 index |
| `~/.grobot/server.log` | Server log |
| `~/.claude/logs/stop-queue.log` | Hook audit log (JSONL) |

## Architecture

See the plan file at `~/.claude/plans/i-would-like-it-buzzing-tulip.md` for the full design rationale.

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
- Installs a runtime venv at `~/.grobot/venv/` (outside `~/Documents/` so launchd can read it)
- Starts the menu bar app on login via launchd — the FastAPI server runs *inside* the menu bar process on `127.0.0.1:8891`

Uninstall:

```bash
./scripts/uninstall.sh
```

### Why the server lives inside the menu bar

macOS 26+ withholds audio session access from launchd-spawned agents. A standalone server would decode mp3 fine but produce no sound. Running uvicorn on a background thread inside the menu bar process gives `ffplay` the same audio session as the menu bar itself, which has one. Coupling cost: a server crash takes the menu bar with it. Worth it for a personal tool.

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

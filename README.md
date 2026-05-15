# claudeconduct

A voice inbox for Claude Code. Instead of every turn-end shouting at you
through TTS, important turns land as messages in a macOS menu bar. Click
a message to **jump back to the iTerm tab that produced it**, Play All
to walk the queue as audio, or press `§` from any app to play
everything that's queued.

A Haiku classifier triages each turn into NEEDS_YOU, MILESTONE, NOTABLE,
BLOCKED, or SILENT — most turns are dropped. You only hear about
decisions you have to make, work that landed and was verified, or things
that are stuck on you.

## Quickstart

```bash
git clone https://github.com/<your-org>/claudeconduct.git
cd claudeconduct
cp .env.example .env       # then edit .env and set ANTHROPIC_API_KEY
./scripts/install.sh
```

First launch: macOS will block the app with a Gatekeeper warning
because the bundle is ad-hoc signed (no Apple Developer cert). Find
`claudeconduct.app` in `~/Applications/`, **right-click → Open**, and
confirm. macOS remembers the choice. Then:

- **System Settings → Privacy & Security → Accessibility** — enable
  `claudeconduct` (needed for the `§` global hotkey).
- **System Settings → Notifications → claudeconduct** — allow
  notifications (so clickable banners work).

## What `install.sh` does

| Step | Why |
|---|---|
| Creates `~/.grobot/venv/` and installs the project | Runtime venv outside `~/Documents/` (macOS TCC blocks launchd-spawned processes from reading protected dirs) |
| Installs the kokoro TTS server at `~/.grobot/kokoro/` | Local TTS endpoint on port 8880 — `scripts/install_kokoro.sh` clones [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) and registers a launchd agent. Skipped if kokoro is already up. |
| Builds and signs `claudeconduct.app` | py2app alias-mode bundle with ad-hoc codesign so macOS gives the menu bar a stable identity for Accessibility / Notifications / TCC |
| Adds a `stop-queue.sh` Stop hook to `~/.claude/settings.json` | This is what feeds the queue — every Claude Code turn-end POSTs to the local server |
| Registers two launchd agents | `com.claudeconduct.menubar` and `com.claudeconduct.kokoro` — both start at login and restart on crash |

Re-runs are idempotent.

## API key

claudeconduct uses Anthropic's Haiku to classify and summarise turn-ends.
You provide the key one of three ways (first match wins):

1. `ANTHROPIC_API_KEY` environment variable
2. `~/.grobot/.env` (the durable per-user location)
3. `<repo>/.env` (dev convenience when running from a source checkout)

Without a key, every turn is dropped as SILENT — the menu bar still
works, but nothing is queued. The real `.env` file is gitignored;
`.env.example` is the template.

## Uninstall

```bash
./scripts/uninstall.sh                # menu bar + hook only
./scripts/uninstall.sh --with-kokoro  # also remove kokoro and its launchd agent
```

The queue database at `~/.grobot/queue.db` is preserved either way.
`rm -rf ~/.grobot` to wipe history too.

## Architecture

```
Claude Code turn-end
       │
       ▼  Stop hook fires
hooks/stop-queue.sh ──── POST /messages ────► FastAPI (inside menu bar process)
                                                  │
                                                  ▼  classify + tag via Haiku
                                          ┌───────────────────┐
                                          │ SQLite queue.db   │
                                          └───────────────────┘
                                                  │  poll every 3s
                                                  ▼
                                            rumps menu bar
                                                  │  click / hotkey
                                                  ▼  speak via kokoro → ffplay
                                          ┌───────────────────┐
                                          │ kokoro on :8880   │
                                          └───────────────────┘
```

The menu bar process owns the audio session. macOS 26+ won't route audio
for processes launched directly by launchd, so the FastAPI server runs
*inside* the menu bar process — `ffplay` inherits the menu bar's audio
session and produces sound. Trade-off: a server crash takes the menu
bar with it. Fine for a local-only tool.

## Layout

| Path | What |
|---|---|
| `src/claudeconduct/db.py` | SQLite + FTS5 schema, message CRUD |
| `src/claudeconduct/player.py` | kokoro → ffplay TTS playback, prefetch pipeline |
| `src/claudeconduct/classify.py` | Haiku triage + feature-tag prompts, key lookup |
| `src/claudeconduct/server.py` | FastAPI app — POST/GET messages, play, settings |
| `src/claudeconduct/menubar.py` | rumps menu bar UI, global hotkey, notifications |
| `hooks/stop-queue.sh` | Claude Code Stop hook (symlinked into `~/.claude/hooks/`) |
| `scripts/install.sh` | End-to-end installer |
| `scripts/install_kokoro.sh` | Stands up Kokoro-FastAPI on port 8880 |
| `scripts/build_app.sh` | Builds + ad-hoc signs `claudeconduct.app` |
| `launchd/*.plist` | Auto-start agents for menu bar and kokoro |

## Runtime state

| Path | What |
|---|---|
| `~/.grobot/queue.db` | SQLite — messages table + FTS5 index |
| `~/.grobot/menubar.log` | Combined server + menu bar log |
| `~/.grobot/logs/kokoro.{out,err}.log` | Kokoro server logs |
| `~/.grobot/.env` | API key (mode 600, gitignored) |
| `~/Applications/claudeconduct.app` | Installed bundle |
| `~/Library/LaunchAgents/com.claudeconduct.{menubar,kokoro}.plist` | Login agents |
| `~/.claude/logs/stop-queue.log` | Stop-hook audit log (JSONL) |

## Configuration

Environment variables (set in your shell or in `.env`):

| Var | Default | What |
|---|---|---|
| `ANTHROPIC_API_KEY` | (required) | Haiku triage |
| `KOKORO_URL` | `http://localhost:8880/v1/audio/speech` | Set if you have an existing kokoro elsewhere; `install_kokoro.sh` will skip if this isn't the default |
| `CLAUDECONDUCT_VOICE` | `bf_emma` | Any kokoro voice id |
| `CLAUDECONDUCT_SPEED` | `2.0` (`1.5` under launchd) | Playback speed multiplier |
| `CLAUDECONDUCT_URL` | `http://127.0.0.1:8891` | Where the hook posts |
| `CLAUDECONDUCT_POLL` | `3.0` | Menu bar poll interval (seconds) |

## Troubleshooting

**Menu bar icon present but no audio.** Check kokoro:
`launchctl print "gui/$(id -u)/com.claudeconduct.kokoro" | grep state`
should say `state = running`. Tail `~/.grobot/logs/kokoro.err.log` for
model-download or port-conflict errors. `ffplay` also has to be on
`PATH` — `brew install ffmpeg` if missing.

**Hotkey § does nothing.** Accessibility permission isn't granted yet.
System Settings → Privacy & Security → Accessibility → toggle
`claudeconduct` on. The app silently no-ops without it.

**Clicking a queued message doesn't jump to the iTerm tab.** First time
the app calls iTerm, macOS asks for Automation permission. The prompt
can hide behind other windows because claudeconduct is a menu bar app
that doesn't auto-activate. If you don't see it after a click, check
System Settings → Privacy & Security → Automation → claudeconduct →
make sure iTerm is ticked. Click a message again afterwards. If the
originating tab has been closed, the click falls back to playing the
audio.

**No messages ever appear.** The Stop hook in
`~/.claude/settings.json` is what feeds the queue. Check the audit log
at `~/.claude/logs/stop-queue.log` — if it's empty, the hook isn't
firing. Re-run `./scripts/install.sh` to re-add the hook entry.

**"Goal achieved" turns are still SILENT.** Triage is fail-closed: any
classifier failure (missing API key, network error, malformed
response) drops the turn. Check `~/.grobot/menubar.log` for
`ANTHROPIC_API_KEY not found` or `haiku triage failed`.

**Gatekeeper still blocks the app.** Right-click → Open from Finder
(not double-click) the first time, then macOS remembers. Or
`xattr -d com.apple.quarantine ~/Applications/claudeconduct.app`.

## License

MIT — see [LICENSE](LICENSE).

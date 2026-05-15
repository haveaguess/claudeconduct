#!/usr/bin/env bash
# Idempotent installer for claudeconduct.
#
# What it does:
#   - creates ~/.grobot/{venv, assets}
#   - installs the project into the runtime venv
#   - copies menu bar icons to ~/.grobot/assets/
#   - symlinks hooks/stop-queue.sh into ~/.claude/hooks/
#   - adds a second Stop entry to ~/.claude/settings.json (if not already there)
#   - installs the menu bar launchd plist (which runs the embedded server too)
#
# Why ~/.grobot/ instead of the repo directory:
#   macOS TCC blocks launchd-spawned processes from reading files under
#   ~/Documents/, ~/Desktop/, ~/Downloads/. The runtime venv has to live
#   outside those protected paths.
#
# Why the menu bar runs the server:
#   macOS 26+ withholds audio session access from launchd-spawned agents.
#   ffplay decodes mp3 but produces no sound. Running uvicorn inside the
#   menu bar process gives ffplay the same audio session as the menu bar.
#
# Safe to re-run. Doesn't touch ~/.claude/hooks/stop-tts.sh.

set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOOK_SRC="$REPO/hooks/stop-queue.sh"
HOOK_DST="$HOME/.claude/hooks/stop-queue.sh"
SETTINGS="$HOME/.claude/settings.json"
LAUNCHD_DIR="$HOME/Library/LaunchAgents"
MENUBAR_PLIST_SRC="$REPO/launchd/com.claudeconduct.menubar.plist"
MENUBAR_PLIST_DST="$LAUNCHD_DIR/com.claudeconduct.menubar.plist"

# --- 0. Runtime dirs outside ~/Documents -----------------------------------
mkdir -p "$HOME/.grobot" "$HOME/.grobot/assets" \
         "$HOME/.claude/hooks" "$HOME/.claude/logs" "$LAUNCHD_DIR"

# --- 1. Runtime venv at ~/.grobot/venv -------------------------------------
if [[ ! -x "$HOME/.grobot/venv/bin/claudeconduct-menubar" ]]; then
  echo "→ creating runtime venv at ~/.grobot/venv"
  python3 -m venv "$HOME/.grobot/venv"
fi
echo "→ installing claudeconduct into runtime venv"
"$HOME/.grobot/venv/bin/pip" install -q --force-reinstall --no-deps "$REPO"
"$HOME/.grobot/venv/bin/pip" install -q "$REPO" >/dev/null

# --- 1b. Kokoro TTS server (port 8880) -------------------------------------
# Without this, the menu bar can queue messages but won't speak them. We
# don't fail the whole install if kokoro setup hits a snag — a teammate
# on a flaky network can re-run scripts/install_kokoro.sh later.
if "$REPO/scripts/install_kokoro.sh"; then
  :
else
  echo "⚠ kokoro install failed — menu bar will install but audio won't play"
  echo "  until you re-run $REPO/scripts/install_kokoro.sh successfully."
fi

# --- 2. Copy menu bar icons (must be outside ~/Documents) ------------------
cp "$REPO/assets/icon-active.png" "$HOME/.grobot/assets/"
cp "$REPO/assets/icon-empty-template.png" "$HOME/.grobot/assets/"
echo "→ copied icons to ~/.grobot/assets"

# --- 2b. Build + install the signed .app bundle ----------------------------
# Running as a real .app gives macOS a stable code-signed identity for
# Accessibility, Notifications, and TCC — without that, every launch can be
# treated as a fresh "Python" process and permissions silently reset.
echo "→ building signed claudeconduct.app"
"$REPO/scripts/build_app.sh" >/dev/null
mkdir -p "$HOME/Applications"
rm -rf "$HOME/Applications/claudeconduct.app"
cp -R "$REPO/dist/claudeconduct.app" "$HOME/Applications/"
echo "→ installed ~/Applications/claudeconduct.app"

# --- 3. Symlink the hook ---------------------------------------------------
if [[ -L "$HOOK_DST" ]]; then
  echo "→ hook symlink already in place: $HOOK_DST"
elif [[ -e "$HOOK_DST" ]]; then
  echo "✗ $HOOK_DST exists and is not a symlink. Move it aside before retrying."
  exit 1
else
  ln -s "$HOOK_SRC" "$HOOK_DST"
  echo "→ linked $HOOK_DST → $HOOK_SRC"
fi

# --- 4. Patch settings.json (idempotent) -----------------------------------
# When invoked via the Claude Code plugin (/claudeconduct-setup), the Stop
# hook is already registered by the plugin's hooks/hooks.json — patching
# settings.json on top would fire stop-queue.sh twice per turn.
if [[ -n "${CLAUDE_PLUGIN_ROOT:-}" ]]; then
  echo "→ plugin-managed hook detected (CLAUDE_PLUGIN_ROOT set) — skipping settings.json patch"
else
python3 - "$SETTINGS" "$HOOK_DST" <<'PY'
import json, os, sys
from pathlib import Path

settings_path, hook_path = Path(sys.argv[1]), sys.argv[2]
settings_path.parent.mkdir(parents=True, exist_ok=True)

if settings_path.exists():
    settings = json.loads(settings_path.read_text())
else:
    settings = {}

hooks = settings.setdefault('hooks', {})
stops = hooks.setdefault('Stop', [])

def already_installed(stops):
    for entry in stops:
        for h in entry.get('hooks', []) or []:
            if h.get('command') == hook_path:
                return True
    return False

if already_installed(stops):
    print("→ settings.json already contains stop-queue.sh entry")
else:
    stops.append({
        "matcher": "*",
        "hooks": [{"type": "command", "command": hook_path}]
    })
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"→ added stop-queue.sh Stop hook to {settings_path}")
PY
fi

# --- 5. Render the menu bar plist and load it ------------------------------
sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" \
    "$MENUBAR_PLIST_SRC" > "$MENUBAR_PLIST_DST"
echo "→ wrote $MENUBAR_PLIST_DST"

launchctl bootout "gui/$(id -u)/com.claudeconduct.menubar" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$MENUBAR_PLIST_DST"
echo "→ loaded com.claudeconduct.menubar (server runs in-process)"

# --- 6. Also clean up any stray standalone-server plist from older installs
OLD_SERVER_PLIST="$LAUNCHD_DIR/com.claudeconduct.server.plist"
if [[ -f "$OLD_SERVER_PLIST" ]]; then
  launchctl bootout "gui/$(id -u)/com.claudeconduct.server" 2>/dev/null || true
  rm "$OLD_SERVER_PLIST"
  echo "→ removed legacy $OLD_SERVER_PLIST (server is now embedded)"
fi

echo
echo "✓ claudeconduct installed."
echo "  Menubar log: $HOME/.grobot/menubar.log"
echo "  Hook log:    $HOME/.claude/logs/stop-queue.log"
echo
echo "Roll back: comment out the stop-queue.sh entry in $SETTINGS,"
echo "           then re-run scripts/uninstall.sh to remove the menu bar."

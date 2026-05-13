#!/usr/bin/env bash
# Idempotent installer:
#   - ensures ~/.grobot/ exists
#   - symlinks hooks/stop-queue.sh into ~/.claude/hooks/
#   - adds a second Stop entry to ~/.claude/settings.json (if not already there)
#   - installs launchd plists for server + menu bar
#
# Safe to re-run. Doesn't touch ~/.claude/hooks/stop-tts.sh.

set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOOK_SRC="$REPO/hooks/stop-queue.sh"
HOOK_DST="$HOME/.claude/hooks/stop-queue.sh"
SETTINGS="$HOME/.claude/settings.json"
LAUNCHD_DIR="$HOME/Library/LaunchAgents"
SERVER_PLIST_SRC="$REPO/launchd/com.claudeconduct.server.plist"
SERVER_PLIST_DST="$LAUNCHD_DIR/com.claudeconduct.server.plist"
MENUBAR_PLIST_SRC="$REPO/launchd/com.claudeconduct.menubar.plist"
MENUBAR_PLIST_DST="$LAUNCHD_DIR/com.claudeconduct.menubar.plist"

# --- 0. Sanity check virtualenv ----------------------------------------------
if [[ ! -x "$REPO/.venv/bin/claudeconduct-server" ]]; then
  echo "→ creating venv and installing project"
  python3 -m venv "$REPO/.venv"
  "$REPO/.venv/bin/pip" install -q -e "$REPO"
fi

# --- 1. Runtime state dir ----------------------------------------------------
mkdir -p "$HOME/.grobot" "$HOME/.claude/hooks" "$HOME/.claude/logs" "$LAUNCHD_DIR"

# --- 2. Symlink the hook -----------------------------------------------------
if [[ -L "$HOOK_DST" ]]; then
  echo "→ hook symlink already in place: $HOOK_DST"
elif [[ -e "$HOOK_DST" ]]; then
  echo "✗ $HOOK_DST exists and is not a symlink. Move it aside before retrying."
  exit 1
else
  ln -s "$HOOK_SRC" "$HOOK_DST"
  echo "→ linked $HOOK_DST → $HOOK_SRC"
fi

# --- 3. Patch settings.json (idempotent) -------------------------------------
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

# Walk existing entries — bail if any inner hook already points at our script.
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

# --- 4. Render launchd plists with paths and load them -----------------------
render_plist() {
  local src="$1"
  local dst="$2"
  sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" "$src" > "$dst"
  echo "→ wrote $dst"
}

reload_plist() {
  local label="$1"
  local path="$2"
  launchctl unload "$path" 2>/dev/null || true
  launchctl load "$path"
  echo "→ loaded $label"
}

render_plist "$SERVER_PLIST_SRC" "$SERVER_PLIST_DST"
render_plist "$MENUBAR_PLIST_SRC" "$MENUBAR_PLIST_DST"
reload_plist com.claudeconduct.server "$SERVER_PLIST_DST"
reload_plist com.claudeconduct.menubar "$MENUBAR_PLIST_DST"

echo
echo "✓ claudeconduct installed."
echo "  Server log:  $HOME/.grobot/server.log"
echo "  Menubar log: $HOME/.grobot/menubar.log"
echo "  Hook log:    $HOME/.claude/logs/stop-queue.log"
echo
echo "Roll back by commenting out the stop-queue.sh entry in $SETTINGS."

#!/usr/bin/env bash
# Reverses install.sh. Idempotent.
# Leaves the queue.db and ~/.grobot/ history intact.

set -euo pipefail

HOOK_DST="$HOME/.claude/hooks/stop-queue.sh"
SETTINGS="$HOME/.claude/settings.json"
LAUNCHD_DIR="$HOME/Library/LaunchAgents"
MENUBAR_PLIST_DST="$LAUNCHD_DIR/com.claudeconduct.menubar.plist"
LEGACY_SERVER_PLIST="$LAUNCHD_DIR/com.claudeconduct.server.plist"

# --- Unload launchd ----------------------------------------------------------
for plist in "$MENUBAR_PLIST_DST" "$LEGACY_SERVER_PLIST"; do
  if [[ -f "$plist" ]]; then
    label=$(basename "$plist" .plist)
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    rm "$plist"
    echo "→ removed $plist"
  fi
done

# --- Symlink ----------------------------------------------------------------
if [[ -L "$HOOK_DST" ]]; then
  rm "$HOOK_DST"
  echo "→ removed hook symlink $HOOK_DST"
fi

# --- settings.json ----------------------------------------------------------
if [[ -f "$SETTINGS" ]]; then
  python3 - "$SETTINGS" "$HOOK_DST" <<'PY'
import json, sys
from pathlib import Path
settings_path, hook_path = Path(sys.argv[1]), sys.argv[2]
settings = json.loads(settings_path.read_text())
stops = settings.get('hooks', {}).get('Stop', [])
new_stops = []
removed = 0
for entry in stops:
    inner = entry.get('hooks', []) or []
    kept = [h for h in inner if h.get('command') != hook_path]
    if not kept:
        removed += 1
        continue
    if kept != inner:
        entry = dict(entry)
        entry['hooks'] = kept
        removed += 1
    new_stops.append(entry)
if removed:
    settings['hooks']['Stop'] = new_stops
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"→ removed stop-queue.sh entry from {settings_path}")
else:
    print(f"→ no stop-queue.sh entry found in {settings_path}")
PY
fi

echo
echo "✓ claudeconduct uninstalled."
echo "  Queue DB preserved at $HOME/.grobot/queue.db"
echo "  Remove it manually if you want a clean slate: rm -rf $HOME/.grobot"

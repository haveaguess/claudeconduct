#!/usr/bin/env bash
#
# Install + run kokoro-fastapi as a launchd agent at ~/.grobot/kokoro.
#
# Kokoro is the local TTS server claudeconduct streams audio from. It
# isn't bundled with the menu bar app (1GB+ of model weights), so we
# clone the upstream repo and register a sibling launchd agent that
# runs it on port 8880.
#
# Idempotent: a re-run skips the install if kokoro is already up.
#
# Skips entirely if KOKORO_URL is set to anything other than localhost
# — assume the user is pointed at a different kokoro (e.g. voicemode's
# at ~/.voicemode/services/kokoro) and stay out of their way.

set -euo pipefail

KOKORO_URL_DEFAULT="http://localhost:8880/v1/audio/speech"
KOKORO_URL="${KOKORO_URL:-$KOKORO_URL_DEFAULT}"
KOKORO_DIR="$HOME/.grobot/kokoro"
KOKORO_LOGS="$HOME/.grobot/logs"
PLIST_SRC="$(cd "$(dirname "$0")/.." && pwd)/launchd/com.claudeconduct.kokoro.plist"
PLIST_DST="$HOME/Library/LaunchAgents/com.claudeconduct.kokoro.plist"
REPO_UPSTREAM="https://github.com/remsky/Kokoro-FastAPI"

probe() {
  # 2xx/3xx/4xx all mean "something is answering on port 8880". 4xx is
  # fine — POSTing nothing returns 422, which still proves kokoro is up.
  curl -s -o /dev/null -w "%{http_code}" --max-time 3 "$KOKORO_URL" || echo "000"
}

# --- 0. Honour an explicit non-default URL -----------------------------------
if [[ "$KOKORO_URL" != "$KOKORO_URL_DEFAULT" ]]; then
  echo "→ KOKORO_URL is set to $KOKORO_URL — assuming you have your own kokoro, skipping install."
  exit 0
fi

# --- 1. Skip if kokoro is already serving on 8880 ----------------------------
code="$(probe)"
if [[ "$code" =~ ^(2|3|4)[0-9]{2}$ ]]; then
  echo "→ ✓ kokoro already running on port 8880 (HTTP $code), skipping install."
  exit 0
fi

# --- 2. Prerequisite: uv (kokoro-fastapi's start scripts call it) ------------
if ! command -v uv >/dev/null 2>&1; then
  echo "→ installing uv (kokoro-fastapi needs it to manage its venv)"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # The installer drops uv into ~/.local/bin; make it available for the rest of this script.
  export PATH="$HOME/.local/bin:$PATH"
fi

# --- 3. Clone (or refresh) kokoro-fastapi ------------------------------------
mkdir -p "$KOKORO_LOGS"
if [[ -d "$KOKORO_DIR/.git" ]]; then
  echo "→ kokoro repo present at $KOKORO_DIR — pulling latest"
  git -C "$KOKORO_DIR" pull --ff-only --quiet || true
else
  echo "→ cloning $REPO_UPSTREAM into $KOKORO_DIR (~50MB, model weights download on first run)"
  rm -rf "$KOKORO_DIR"
  git clone --depth 1 --quiet "$REPO_UPSTREAM" "$KOKORO_DIR"
fi

# --- 4. Pick the right start script for this Mac -----------------------------
arch="$(uname -m)"
if [[ "$arch" == "arm64" ]]; then
  START_SCRIPT="$KOKORO_DIR/start-gpu_mac.sh"  # MPS / Apple Silicon
else
  START_SCRIPT="$KOKORO_DIR/start-cpu.sh"      # Intel
fi
chmod +x "$KOKORO_DIR"/start-*.sh

if [[ ! -x "$START_SCRIPT" ]]; then
  echo "✗ expected $START_SCRIPT — upstream layout may have changed."
  echo "  Inspect $KOKORO_DIR and adjust scripts/install_kokoro.sh."
  exit 1
fi

# --- 5. Render and load the launchd plist ------------------------------------
mkdir -p "$(dirname "$PLIST_DST")"
sed -e "s|__HOME__|$HOME|g" -e "s|__START_SCRIPT__|$START_SCRIPT|g" \
    "$PLIST_SRC" > "$PLIST_DST"
echo "→ wrote $PLIST_DST"

launchctl bootout "gui/$(id -u)/com.claudeconduct.kokoro" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
echo "→ loaded com.claudeconduct.kokoro"

# --- 6. Wait for kokoro to come up (first-run model download dominates) ------
echo "→ waiting for kokoro on port 8880 (first run downloads model weights, can take a few minutes)"
deadline=$(( $(date +%s) + 300 ))
while [[ "$(date +%s)" -lt "$deadline" ]]; do
  code="$(probe)"
  if [[ "$code" =~ ^(2|3|4)[0-9]{2}$ ]]; then
    echo "→ ✓ kokoro responding (HTTP $code) after $(( 300 - (deadline - $(date +%s)) ))s"
    exit 0
  fi
  sleep 3
done

echo
echo "✗ kokoro didn't come up within 5 minutes."
echo "  Check $KOKORO_LOGS/kokoro.err.log and $KOKORO_LOGS/kokoro.out.log."
echo "  You can re-run scripts/install_kokoro.sh once you've sorted the error."
exit 1

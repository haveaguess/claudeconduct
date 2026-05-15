#!/usr/bin/env bash
# claudeconduct queue hook — posts the closing assistant text to the local
# server, which Haiku-summarises it and stores it for click-to-play.
#
# Runs ALONGSIDE ~/.claude/hooks/stop-tts.sh, not instead of it. Either can
# be toggled off independently via ~/.claude/settings.json.
#
# Inputs (stdin): Claude Code Stop hook event JSON.
# Output: silent. Fails open on every error — never breaks a Claude turn.

set -uo pipefail

SERVER_URL="${CLAUDECONDUCT_URL:-http://127.0.0.1:8891}"
LOG_DIR="$HOME/.claude/logs"
CLASSIFIER_LOG="$LOG_DIR/stop-classify.log"
QUEUE_LOG="$LOG_DIR/stop-queue.log"
mkdir -p "$LOG_DIR"

log_event() {
  python3 - "$1" "$2" "$QUEUE_LOG" <<'PY' 2>/dev/null || true
import json, sys
from datetime import datetime, timezone
status, detail, path = sys.argv[1], sys.argv[2], sys.argv[3]
entry = {
    "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "status": status,
    "detail": detail,
}
with open(path, "a") as f:
    f.write(json.dumps(entry) + "\n")
PY
}

debug() { [[ "${STOP_QUEUE_DEBUG:-0}" == "1" ]] && echo "[stop-queue] $*" >&2 || true; }

# --- 0. Server reachable? ------------------------------------------------
if ! curl -sS --max-time 1 -o /dev/null "$SERVER_URL/healthz" 2>/dev/null; then
  log_event "skip" "server_unreachable"
  exit 0
fi

# --- 1. Read hook event --------------------------------------------------
HOOK_INPUT=$(cat || true)
if [[ -z "$HOOK_INPUT" ]]; then
  log_event "skip" "no_input"
  exit 0
fi

export HOOK_INPUT

# --- 2. Mirror the classifier-block skip from stop-tts.sh ---------------
if [[ -r "$CLASSIFIER_LOG" ]]; then
  RECENT_BLOCK=$(CLASSIFIER_LOG="$CLASSIFIER_LOG" python3 <<'PY' 2>/dev/null || true
import json, os, sys
from datetime import datetime, timezone, timedelta
log = os.environ['CLASSIFIER_LOG']
cutoff = datetime.now(timezone.utc) - timedelta(seconds=15)
try:
    with open(log) as f:
        lines = f.readlines()[-20:]
except Exception:
    sys.exit(0)
for line in lines:
    try:
        entry = json.loads(line)
    except Exception:
        continue
    ts_str = entry.get('ts', '')
    try:
        ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
    except Exception:
        continue
    if ts < cutoff:
        continue
    decision = entry.get('decision', {})
    if isinstance(decision, dict) and decision.get('decision') == 'block':
        print('BLOCK')
        sys.exit(0)
PY
)
  if [[ "$RECENT_BLOCK" == "BLOCK" ]]; then
    log_event "skip" "classifier_block"
    exit 0
  fi
fi

# --- 3. Skip if turn used ScheduleWakeup --------------------------------
TRANSCRIPT_PATH=$(echo "$HOOK_INPUT" | python3 -c "
import json, sys
try:
    print(json.load(sys.stdin).get('transcript_path', ''))
except Exception:
    pass
" 2>/dev/null || true)

if [[ -z "$TRANSCRIPT_PATH" || ! -r "$TRANSCRIPT_PATH" ]]; then
  log_event "skip" "no_transcript"
  exit 0
fi

SKIP_FOR_WAKEUP=$(TRANSCRIPT_PATH="$TRANSCRIPT_PATH" python3 <<'PY' 2>/dev/null || true
import json, os, sys
path = os.environ['TRANSCRIPT_PATH']
try:
    with open(path) as f:
        events = [json.loads(line) for line in f if line.strip()]
except Exception:
    sys.exit(0)
last_user_idx = -1
for i in range(len(events) - 1, -1, -1):
    evt = events[i]
    role = (evt.get('message') or {}).get('role') or evt.get('type')
    if role == 'user':
        last_user_idx = i
        break
current_turn = events[last_user_idx + 1:] if last_user_idx >= 0 else events
for evt in current_turn:
    msg = evt.get('message') or {}
    if msg.get('role') != 'assistant' and evt.get('type') != 'assistant':
        continue
    for block in msg.get('content', []) or []:
        if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') == 'ScheduleWakeup':
            print('SKIP')
            sys.exit(0)
PY
)
if [[ "$SKIP_FOR_WAKEUP" == "SKIP" ]]; then
  log_event "skip" "schedule_wakeup"
  exit 0
fi

# --- 4. Extract the last assistant text from the transcript ------------
ASSISTANT_TEXT=$(TRANSCRIPT_PATH="$TRANSCRIPT_PATH" python3 <<'PY' 2>/dev/null || true
import json, os, sys
path = os.environ['TRANSCRIPT_PATH']
last = None
try:
    with open(path) as f:
        for line in f:
            try:
                evt = json.loads(line)
            except Exception:
                continue
            msg = evt.get('message') or evt
            if msg.get('role') != 'assistant' and evt.get('type') != 'assistant':
                continue
            content = msg.get('content', [])
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = [b.get('text', '') for b in content
                         if isinstance(b, dict) and b.get('type') == 'text']
                text = '\n'.join(p for p in parts if p)
            else:
                continue
            if text and text.strip():
                last = text.strip()
except Exception:
    sys.exit(0)
if not last:
    sys.exit(0)
if len(last) > 3000:
    last = last[-3000:]
print(last)
PY
)

if [[ -z "$ASSISTANT_TEXT" ]]; then
  log_event "skip" "no_assistant_text"
  exit 0
fi

# --- 5. Get current git branch (best effort, separate from python heredoc) ---
HOOK_CWD=$(echo "$HOOK_INPUT" | python3 -c "
import json, sys
try:
    print(json.load(sys.stdin).get('cwd', ''))
except Exception:
    pass
" 2>/dev/null || true)

GIT_BRANCH=""
if [[ -n "$HOOK_CWD" && -d "$HOOK_CWD" ]]; then
  GIT_BRANCH=$(git -C "$HOOK_CWD" branch --show-current 2>/dev/null || true)
fi

# --- 6. Build POST body and send ---------------------------------------
# Labelling logic:
#   - If the cwd is under .../worktrees/<name>/, prefer <name> as the label
#     (that IS the feature branch's friendly name).
#   - Otherwise, prefer the git branch (so "main" sessions get tagged "main"
#     instead of the repo name, and feature branches without a worktree get
#     their real branch name).
#   - Last resort: cwd basename. Used when not in a git repo.
PAYLOAD=$(HOOK_INPUT="$HOOK_INPUT" ASSISTANT_TEXT="$ASSISTANT_TEXT" \
          GIT_BRANCH="$GIT_BRANCH" python3 <<'PY' 2>/dev/null || true
import json, os
GENERIC = {'Users', 'Documents', 'GitHub', 'home', 'src',
           'code', 'repos', 'workspaces', os.environ.get('USER', '')}
try:
    d = json.loads(os.environ.get('HOOK_INPUT', '') or '{}')
except Exception:
    d = {}

cwd = d.get('cwd') or ''
parts = [p for p in cwd.split('/') if p]
branch = (os.environ.get('GIT_BRANCH') or '').strip() or None

cwd_label = None
if 'worktrees' in parts:
    i = parts.index('worktrees')
    if i + 1 < len(parts):
        cwd_label = parts[i + 1].replace('_', ' ').replace('-', ' ')
elif branch:
    # Plain repo checkout — branch is more informative than repo name.
    cwd_label = branch.replace('_', ' ').replace('-', ' ').replace('/', ' / ')
if not cwd_label:
    for seg in reversed(parts):
        if seg and seg not in GENERIC:
            cwd_label = seg.replace('_', ' ').replace('-', ' ')
            break

session_id = d.get('session_id') or 'unknown'

# $ITERM_SESSION_ID is set by iTerm in every shell it spawns, formatted as
# "wXtYpZ:<UUID>". The UUID is iTerm's `unique id of session` — that's
# what we need to jump back to this tab later.
iterm_raw = os.environ.get('ITERM_SESSION_ID', '')
iterm_session_id = iterm_raw.split(':', 1)[1] if ':' in iterm_raw else None

body = {
    'session_id': session_id,
    'transcript': os.environ['ASSISTANT_TEXT'],
    'cwd_label': cwd_label or None,
    'branch': branch,
    'skill': None,
    'iterm_session_id': iterm_session_id,
}
print(json.dumps(body))
PY
)

if [[ -z "$PAYLOAD" ]]; then
  log_event "skip" "payload_build_failed"
  exit 0
fi

RESPONSE=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' \
  -X POST "$SERVER_URL/messages" \
  -H 'Content-Type: application/json' \
  -d "$PAYLOAD" 2>/dev/null || echo "000")

if [[ "$RESPONSE" == "200" ]]; then
  log_event "queued" "ok"
else
  log_event "error" "http_$RESPONSE"
fi

exit 0

---
description: Install or update claudeconduct — builds the menu bar app, registers launchd agents, sets up kokoro TTS.
allowed-tools: Bash, Read
---

You are about to run the claudeconduct installer for the user. This builds a
macOS menu bar app, registers two launchd agents (the menu bar app itself
and a local kokoro TTS server on port 8880), and wires up the Claude Code
Stop hook that feeds the queue.

## What to do

1. **Check the API key.** claudeconduct needs an Anthropic API key for
   Haiku triage. Tell the user the lookup order before running anything:
   - `ANTHROPIC_API_KEY` environment variable
   - `~/.grobot/.env`
   - `<repo>/.env`

   If they don't have one set, tell them to put it in `~/.grobot/.env`
   (template at `${CLAUDE_PLUGIN_ROOT}/.env.example`) before re-running
   this command. Without a key every turn drops to SILENT — the menu bar
   installs fine but nothing will be queued.

2. **Run the installer.** Execute:

   ```
   "${CLAUDE_PLUGIN_ROOT}/scripts/install.sh"
   ```

   via the Bash tool. The script is idempotent and safe to re-run. First
   run takes up to 5 minutes because kokoro downloads ~1GB of model
   weights. Stream output so the user sees progress.

3. **Surface the manual steps.** When the script finishes, tell the user
   they need to do two things in System Settings that the installer
   cannot do for them:
   - **Gatekeeper:** The first time they click `~/Applications/claudeconduct.app`,
     macOS will block it because it's ad-hoc signed. They need to
     **right-click → Open** (not double-click) once. macOS remembers.
   - **Permissions:** In System Settings → Privacy & Security:
     - **Accessibility** → enable `claudeconduct` (so the `§` global hotkey works)
     - **Notifications** → allow `claudeconduct` (so clickable banners work)
     - **Automation** → enable `claudeconduct` → `iTerm` (so clicking a
       queued message jumps to its source tab). The Automation prompt
       appears the first time they click a message, not now.

4. **Smoke-test.** Verify both launchd agents are running:

   ```
   launchctl print "gui/$(id -u)/com.claudeconduct.menubar" | grep state
   launchctl print "gui/$(id -u)/com.claudeconduct.kokoro" | grep state
   curl -sf http://127.0.0.1:8891/healthz
   ```

   All three should show running / `{"ok":true}`. If kokoro isn't up yet,
   the model weights are still downloading — tail
   `~/.grobot/logs/kokoro.out.log` to confirm progress.

## Notes

- The installer detects when it's invoked from this plugin (via the
  `$CLAUDE_PLUGIN_ROOT` env var) and **skips** patching the user's
  `~/.claude/settings.json` — the plugin already registers the Stop hook
  via `hooks/hooks.json`. Don't be surprised if step 4 of the script log
  is silent on the hook side.
- If the user has run `scripts/install.sh` manually in the past, their
  `~/.claude/settings.json` may still contain a duplicate Stop hook entry
  pointing at `~/.claude/hooks/stop-queue.sh`. Offer to clean it up —
  the duplicate would fire the hook twice per turn.

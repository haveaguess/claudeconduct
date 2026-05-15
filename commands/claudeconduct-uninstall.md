---
description: Uninstall claudeconduct — removes launchd agents, the menu bar app, and the Stop hook.
allowed-tools: Bash, Read
---

You are about to uninstall claudeconduct for the user. This tears down the
launchd agents and removes the bundled menu bar app, but **preserves** the
queue history at `~/.grobot/queue.db` and the per-user `~/.grobot/.env` so
re-installing later doesn't lose state.

## What to do

1. **Ask first** whether they want to also remove kokoro
   (`~/.grobot/kokoro/` plus its launchd agent). Default is to leave it
   in place — they might have other tools using kokoro on port 8880.

2. **Run the uninstaller.** With kokoro preserved:

   ```
   "${CLAUDE_PLUGIN_ROOT}/scripts/uninstall.sh"
   ```

   With kokoro removed too:

   ```
   "${CLAUDE_PLUGIN_ROOT}/scripts/uninstall.sh" --with-kokoro
   ```

3. **Remove the plugin afterwards.** Tell the user to run
   `/plugin remove claudeconduct@claudeconduct` so Claude Code stops
   loading the Stop hook. The uninstaller only tears down the macOS app
   side — it doesn't touch the plugin's own registration.

4. **Optional cleanup the script leaves behind:**
   - `~/.grobot/queue.db` — message history. `rm -rf ~/.grobot` to wipe.
   - `~/.grobot/.env` — API key. Delete only if they don't plan to
     re-install.
   - `~/Applications/claudeconduct.app` — the script removes this; if
     it's still there for any reason, `rm -rf` it.

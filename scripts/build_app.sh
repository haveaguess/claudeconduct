#!/usr/bin/env bash
#
# Build claudeconduct.app via py2app (alias mode) and ad-hoc codesign it.
# Alias mode symlinks the source into the bundle — fast rebuilds, only valid
# on this machine, which is exactly the deployment target.
#
# Ad-hoc signing (`codesign -s -`) gives the app a stable code signing
# identity hash so macOS treats it as a distinct app in Accessibility,
# Notifications and TCC — without that, every launch can be flagged as a
# new "Python" process and permissions reset.

set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
VENV_PY="$HOME/.grobot/venv/bin/python"

cd "$REPO"

if [ ! -x "$VENV_PY" ]; then
  echo "✗ runtime venv missing — run scripts/install.sh first" >&2
  exit 1
fi

echo "→ cleaning previous build"
rm -rf build dist

# py2app 0.28.10 + modern setuptools chokes when pyproject.toml's [project]
# section is present (auto-promoted to install_requires which setuptools
# rejects). Hide pyproject.toml during the py2app invocation only — the
# project's dependencies are already installed in the runtime venv, so they
# don't need to be declared again at bundle-build time.
trap 'if [ -f pyproject.toml.build-hidden ]; then mv pyproject.toml.build-hidden pyproject.toml; fi' EXIT
mv pyproject.toml pyproject.toml.build-hidden

echo "→ building claudeconduct.app (py2app alias mode)"
"$VENV_PY" setup.py py2app -A

mv pyproject.toml.build-hidden pyproject.toml
trap - EXIT

APP="$REPO/dist/claudeconduct.app"
if [ ! -d "$APP" ]; then
  echo "✗ build produced no .app bundle" >&2
  exit 1
fi

echo "→ ad-hoc signing the bundle"
# --deep signs nested frameworks/dylibs too. --force overwrites any prior sig.
codesign --force --deep --sign - "$APP"

echo "→ verifying signature"
codesign --verify --verbose "$APP"

echo
echo "✓ built $APP"
echo "  Identifier: $(codesign -d --extract-certificates /dev/null "$APP" 2>&1 | grep Identifier | head -1 || true)"

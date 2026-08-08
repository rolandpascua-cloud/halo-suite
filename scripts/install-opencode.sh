#!/usr/bin/env bash
# Installs the OpenCode CLI so the embedded terminal (backend/terminal/session.py)
# can launch it. Best-effort: the app never blocks on this script having been run.
#
# Installs LOCALLY under vendor/opencode-ai/, not `npm install -g`. A global
# install writes into npm's system prefix (e.g. /usr/local/lib/node_modules),
# which is root-owned on a typical Debian/Ubuntu box and fails with EACCES for
# an ordinary user -- reproduced directly running this the naive way before
# switching to a local install. This app should never need sudo to set up.
#
# backend/terminal/session.py's agent-detection prepends this directory's
# node_modules/.bin to PATH before checking, so a locally-vendored opencode
# is found the same way a system-PATH one would be, with no extra config.
set -euo pipefail
cd "$(dirname "$0")/.."

if command -v opencode >/dev/null 2>&1; then
    echo "opencode already installed: $(command -v opencode)"
    exit 0
fi
if [ -x "vendor/opencode-ai/node_modules/.bin/opencode" ]; then
    echo "opencode already installed: vendor/opencode-ai/node_modules/.bin/opencode"
    exit 0
fi

if ! command -v npm >/dev/null 2>&1; then
    echo "error: npm not found -- install Node.js, or skip this: the terminal" >&2
    echo "falls back to aider, then a plain shell, automatically at session-start." >&2
    exit 1
fi

echo "Installing opencode into vendor/opencode-ai/ (local install, no sudo needed)..."
mkdir -p vendor/opencode-ai
if npm install --prefix vendor/opencode-ai opencode-ai; then
    echo "opencode installed: vendor/opencode-ai/node_modules/.bin/opencode"
else
    echo "warning: npm install failed. The terminal will fall back to aider or a" >&2
    echo "plain shell at session-start; install opencode manually to use it." >&2
    exit 1
fi

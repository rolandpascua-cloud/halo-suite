#!/usr/bin/env bash
# One-shot setup for a fresh clone: venv + pinned deps + bundled Lemonade.
#
# Debian 13 (and most current distros) mark the system Python as
# externally-managed (PEP 668, /usr/lib/python3*/EXTERNALLY-MANAGED) -- a
# bare `pip install` against it hard-errors, and `--break-system-packages`
# is exactly what this script exists to avoid. Everything installs into a
# project-local .venv instead.
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"

echo "== Python =="
"$PYTHON" --version

if [ ! -d .venv ]; then
    if command -v uv >/dev/null 2>&1; then
        echo "Creating .venv with uv..."
        uv venv .venv --python "$PYTHON"
    else
        echo "Creating .venv with venv..."
        "$PYTHON" -m venv .venv
    fi
fi

echo "== Installing pinned dependencies (into .venv, never system Python) =="
if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -e ".[dev]"
else
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -e ".[dev]"
fi

echo "== Bundled Lemonade (tier-3 fallback; skipped if already present) =="
if [ -x vendor/lemonade/lemond ]; then
    echo "vendor/lemonade/lemond already present, skipping fetch."
else
    ./scripts/fetch-lemonade.sh
fi

echo "== Frontend vendor assets (xterm.js, marked) =="
if [ -x scripts/vendor-assets.sh ]; then
    ./scripts/vendor-assets.sh
fi

if [ -x scripts/install-opencode.sh ]; then
    echo "== OpenCode (embedded terminal agent; optional) =="
    ./scripts/install-opencode.sh || echo "OpenCode install failed; the terminal will fall back to a plain shell."
fi

cat <<'EOF'

Bootstrap complete.

  ./scripts/dev-run.sh

will start halo-suite on http://127.0.0.1:10011. If a system-wide
Lemonade Server is already running on :13305 it will be adopted; otherwise
the bundled copy under vendor/lemonade/ is spawned automatically.
EOF

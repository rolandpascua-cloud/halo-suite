#!/usr/bin/env bash
# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
# Development launcher: runs halo-suite as the invoking user, no systemd.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
    echo "error: .venv not found -- run ./scripts/bootstrap.sh first" >&2
    exit 1
fi

export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export HALO_SUITE_FRONTEND="${HALO_SUITE_FRONTEND:-$PWD/frontend/dist}"
exec .venv/bin/python -m uvicorn backend.main:app \
    --host "${HALO_SUITE_HOST:-127.0.0.1}" \
    --port "${HALO_SUITE_PORT:-10011}" \
    --workers 1 \
    "$@"

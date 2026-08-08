#!/usr/bin/env bash
# Fetch the embeddable Lemonade binary for tier-3 (no system Lemonade
# present). Never hand-build the download URL from the release tag: the tag
# carries a leading "v" (e.g. v11.5.2) but the asset filename strips it
# (lemonade-embeddable-11.5.2-...), so a hand-built URL 404s. Instead ask the
# GitHub API for the asset by its stable name pattern and use the URL it
# returns.
set -euo pipefail
cd "$(dirname "$0")/.."

VENDOR_DIR="vendor/lemonade"
ASSET_PATTERN="lemonade-embeddable-*-ubuntu-x64.tar.gz"

mkdir -p "$VENDOR_DIR"

echo "Resolving latest Lemonade release..."
ASSET_URL=$(curl -sf https://api.github.com/repos/lemonade-sdk/lemonade/releases/latest | python3 -c "
import json, sys, fnmatch
data = json.load(sys.stdin)
for asset in data['assets']:
    if fnmatch.fnmatch(asset['name'], '$ASSET_PATTERN'):
        print(asset['browser_download_url'])
        break
")

if [ -z "$ASSET_URL" ]; then
    echo "error: no asset matching $ASSET_PATTERN found in the latest release" >&2
    exit 1
fi

echo "Downloading $ASSET_URL"
curl -Lf "$ASSET_URL" | tar -xz --strip-components=1 -C "$VENDOR_DIR"

# Sanity check: resources/ must be nested under vendor/lemonade/, not
# flattened -- lemond starts and passes /health with only the binary present,
# then fails on every model and backend request. This is the failure mode
# that a missing resources/ produces, so catch it here instead.
if ! ls "$VENDOR_DIR"/resources/*.json >/dev/null 2>&1; then
    echo "error: $VENDOR_DIR/resources/*.json missing after extraction -- re-run this script" >&2
    exit 1
fi

if [ ! -x "$VENDOR_DIR/lemond" ]; then
    echo "error: $VENDOR_DIR/lemond missing or not executable after extraction" >&2
    exit 1
fi

echo "Lemonade embeddable ready at $VENDOR_DIR ($("$VENDOR_DIR/lemond" --version 2>&1 | head -1))"

# Backend install is intentionally NOT done here. It happens once lemond is
# actually running, via POST /api/v1/install after probing /api/v1/system-info
# (see backend/lemonade/launcher.py) -- not at fetch time, since it needs a
# live server to talk to.

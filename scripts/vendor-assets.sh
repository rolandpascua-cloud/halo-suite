#!/usr/bin/env bash
# Fetches third-party frontend assets into frontend/dist/vendor/ -- gitignored,
# never committed, and never loaded from a CDN at runtime (see the strict-offline
# rule in README.md). Re-run after bumping a pinned version below.
set -euo pipefail
cd "$(dirname "$0")/.."

MARKED_VERSION="12.0.2"
XTERM_VERSION="5.3.0"
XTERM_FIT_VERSION="0.8.0"

OUT="frontend/dist/vendor"
mkdir -p "$OUT"

echo "Fetching marked ${MARKED_VERSION}..."
curl -sL "https://cdn.jsdelivr.net/npm/marked@${MARKED_VERSION}/lib/marked.umd.js" -o "$OUT/marked.min.js"
curl -sL "https://raw.githubusercontent.com/markedjs/marked/v${MARKED_VERSION}/LICENSE.md" -o "$OUT/marked.LICENSE.md"

echo "Fetching xterm.js ${XTERM_VERSION}..."
curl -sL "https://cdn.jsdelivr.net/npm/xterm@${XTERM_VERSION}/lib/xterm.js" -o "$OUT/xterm.min.js"
curl -sL "https://cdn.jsdelivr.net/npm/xterm@${XTERM_VERSION}/css/xterm.css" -o "$OUT/xterm.css"
curl -sL "https://raw.githubusercontent.com/xtermjs/xterm.js/${XTERM_VERSION}/LICENSE" -o "$OUT/xterm.LICENSE.txt"

echo "Fetching xterm-addon-fit ${XTERM_FIT_VERSION}..."
curl -sL "https://cdn.jsdelivr.net/npm/xterm-addon-fit@${XTERM_FIT_VERSION}/lib/xterm-addon-fit.js" -o "$OUT/xterm-addon-fit.min.js"

# Sanity check: a failed fetch (network blip, renamed asset) silently produces
# a tiny error-page HTML file instead of the real script -- catch that here
# rather than shipping a broken vendor bundle that only fails in the browser.
for f in marked.min.js xterm.min.js xterm-addon-fit.min.js; do
    size=$(wc -c < "$OUT/$f")
    if [ "$size" -lt 1000 ]; then
        echo "error: $OUT/$f is suspiciously small (${size} bytes) -- fetch likely failed" >&2
        exit 1
    fi
done

echo "Vendored assets written to $OUT/"

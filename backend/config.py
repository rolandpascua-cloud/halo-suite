# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
"""Static configuration: tool paths, sysfs nodes, timeouts, cache TTLs.

Every external tool is referenced by ABSOLUTE PATH, resolving through PATH
only as a fallback. See backend/core/runner.py.

Sysfs/proc nodes are declared here as RELATIVE path components (no leading
slash) and resolved through backend.core.hostroot.hpath() at read time, not
joined here -- see hostroot.py for why.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "halo-suite"
API_PREFIX = "/api/v1"

HOST = os.environ.get("HALO_SUITE_HOST", "127.0.0.1")
PORT = int(os.environ.get("HALO_SUITE_PORT", "10011"))

# Origins permitted to issue state-changing requests (report generation,
# terminal session creation). Binding to loopback does not stop a page in the
# user's browser from POSTing here.
ALLOWED_ORIGINS = (f"http://{HOST}:{PORT}", f"http://localhost:{PORT}")
WRITE_HEADER = "X-Halo-Suite"

# ---------------------------------------------------------------------------
# Tool paths
# ---------------------------------------------------------------------------

TOOLS: dict[str, str] = {
    "rocm-smi": "/opt/rocm/bin/rocm-smi",
    "rocminfo": "/opt/rocm/bin/rocminfo",
    "amd-smi": "/opt/rocm/bin/amd-smi",
    "xrt-smi": "/usr/bin/xrt-smi",
    "amd-ttm": "/usr/bin/amd-ttm",  # optional; may be absent
    "dpkg-query": "/usr/bin/dpkg-query",
    "systemctl": "/usr/bin/systemctl",
    "systemd-analyze": "/usr/bin/systemd-analyze",
    "dmesg": "/usr/bin/dmesg",
    "journalctl": "/usr/bin/journalctl",
    "uname": "/usr/bin/uname",
    "npm": "/usr/bin/npm",
}

INSTALL_HINTS: dict[str, str] = {
    "amd-ttm": "Install amd-debug-tools for a friendlier TTM readout (sysfs is used regardless).",
    "rocm-smi": "Install the ROCm userspace tools: https://rocm.docs.amd.com",
    "xrt-smi": "Install the XRT runtime for XDNA2 NPU status.",
}

# Per-tool subprocess deadlines (seconds).
TIMEOUTS: dict[str, float] = {
    "rocm-smi": 8.0,
    "rocminfo": 30.0,
    "amd-smi": 10.0,
    "xrt-smi": 10.0,
    "amd-ttm": 5.0,
    "dpkg-query": 20.0,
    "systemctl": 8.0,
    "systemd-analyze": 10.0,
    "dmesg": 5.0,
    "journalctl": 10.0,
    "uname": 3.0,
    "npm": 120.0,
}
DEFAULT_TIMEOUT = 10.0

# Cache TTLs in seconds. None == cache once at startup and never expire.
CACHE_TTL: dict[str, float | None] = {
    "rocminfo": None,
    "rocm_smi": 2.0,
    "amd_ttm": 60.0,
    "xrt": 5.0,
    "history": 300.0,
    "os_packages": 900.0,
    "uma": 2.0,
    "npu": 5.0,
    "services": 10.0,
    "boot": None,
    "models": 30.0,
}

# ---------------------------------------------------------------------------
# sysfs / proc (relative components -- resolved via core.hostroot.hpath)
# ---------------------------------------------------------------------------

TTM_PAGES_LIMIT = ("sys", "module", "ttm", "parameters", "pages_limit")
VRAM_TOTAL = ("sys", "class", "drm", "card0", "device", "mem_info_vram_total")
GTT_TOTAL = ("sys", "class", "drm", "card0", "device", "mem_info_gtt_total")
NPU_DEVICE = ("dev", "accel", "accel0")
PROC_CMDLINE = ("proc", "cmdline")
DMI_BIOS_VERSION = ("sys", "class", "dmi", "id", "bios_version")
DMI_BIOS_DATE = ("sys", "class", "dmi", "id", "bios_date")
DMI_PRODUCT_NAME = ("sys", "class", "dmi", "id", "product_name")
GRUB_DEFAULT = ("etc", "default", "grub")
APT_HISTORY = ("var", "log", "apt", "history.log")

# ---------------------------------------------------------------------------
# Terminal history sources, in priority order
# ---------------------------------------------------------------------------

HISTORY_FILES = (".zsh_history", ".bash_history")
HISTORY_MAX_LINES = 2000

# ---------------------------------------------------------------------------
# Lemonade
# ---------------------------------------------------------------------------

# Tier 1 escape hatch: if set, used verbatim, no probing.
LEMONADE_BASE_URL_OVERRIDE = os.environ.get("LEMONADE_BASE_URL")
# Tier 2: the well-known system-wide Lemonade Server port.
LEMONADE_SYSTEM_URL = "http://localhost:13305/api/v1"
LEMONADE_HEALTH_TIMEOUT = 1.0  # tier-2 probe: fail fast, don't stall startup
# This was previously hardcoded a second time, separately, directly in
# agent/lemonade.py's make_client() -- so changing this value here did
# nothing. Fixed to be the single source; also made env-overridable, since a
# large HALO_SUITE_REPORT_MAX_TOKENS needs a proportionally larger timeout
# or the HTTP client aborts the generation before the model finishes, which
# looks like a connection failure rather than what's actually happening.
LEMONADE_REQUEST_TIMEOUT = float(os.environ.get("HALO_SUITE_LEMONADE_TIMEOUT", "300.0"))
LEMONADE_MODEL = os.environ.get("LEMONADE_MODEL")  # unset => user picks in the UI

# Agent prompt/completion budgets. Conservative on purpose: the OpenAI-compatible
# /models endpoint reports a model's architectural max_context_window, but NOT
# the --ctx-size a given llama-server instance actually launched with -- there
# is no way to discover that at runtime through this API. Verified directly
# against this deployment: the running instance was launched with --ctx-size
# 4096 despite the model's reported max_context_window being 262144, and a
# report prompt built without a tight budget blew straight past it, producing
# an empty response instead of a clean truncation error. These defaults are
# sized to fit comfortably within a 4096-token deployment; override upward via
# env vars for a deployment known to run with a larger --ctx-size.
LEMONADE_TOOL_CALLING_MAX_TOKENS = int(os.environ.get("HALO_SUITE_TOOL_CALLING_MAX_TOKENS", "256"))
# Verified against a real reasoning model (Qwen3.6-27B-MTP): its visible
# chain-of-thought alone can run past 700 tokens before it reaches an actual
# answer, so the completion budget needs real headroom, not just enough for
# the answer text -- 700 measurably truncated mid-thought every time.
LEMONADE_REPORT_MAX_TOKENS = int(os.environ.get("HALO_SUITE_REPORT_MAX_TOKENS", "1600"))
LEMONADE_TOOL_RESULT_MAX_BYTES = int(os.environ.get("HALO_SUITE_TOOL_RESULT_MAX_BYTES", "600"))
# Prompt Lab budget. Its system prompt is large (~700 tokens of fixed
# meta-prompt) and the useful output is a full agent prompt plus a breakdown,
# so this needs meaningfully more completion room than a tool-calling turn --
# while still fitting a small-context deployment alongside that system prompt.
LEMONADE_PROMPTLAB_MAX_TOKENS = int(os.environ.get("HALO_SUITE_PROMPTLAB_MAX_TOKENS", "1600"))

# Tier 3: bundled lemond, used only if tier 1/2 are unavailable.
VENDOR_DIR = Path(os.environ.get("HALO_SUITE_VENDOR_DIR", "vendor/lemonade"))
LEMONADE_CACHE_DIR = Path(
    os.environ.get("HALO_SUITE_LEMONADE_CACHE", str(Path.home() / ".cache" / "halo-suite" / "lemonade"))
)
# Verified against the real Lemonade catalog (GET /models?show_all=true, 137
# entries): small (2.5 GB), 'tool-calling' labeled (needed for the Step-1
# investigation stage), and deliberately NOT 'reasoning'-labeled -- a
# reasoning model's chain-of-thought overhead is exactly what made
# Qwen3.6-27B-MTP unable to complete a report at all on a small-context
# deployment (see the token-budget notes above). An earlier default here,
# Qwen2.5-Coder-7B-Instruct-GGUF, does not exist in this catalog at all and
# would have failed model_not_found on every fresh install.
LEMONADE_DEFAULT_MODEL = "Qwen3-4B-Instruct-2507-GGUF"
LEMONADE_FIRST_RUN_HEALTH_TIMEOUT = 90.0
LEMONADE_HEALTH_TIMEOUT_WARM = 30.0

# scripts/install-opencode.sh installs here, not via `npm install -g`: a global
# install writes into npm's system prefix, which is root-owned on a typical
# Debian/Ubuntu box and fails with EACCES for an ordinary user (reproduced
# directly running the naive `-g` form before switching to this). This app
# should never need sudo. backend/terminal/session.py prepends this bin dir to
# the child's PATH before checking for opencode, so a locally-vendored install
# is found the same way a system-PATH one would be.
OPENCODE_VENDOR_BIN = Path("vendor/opencode-ai/node_modules/.bin")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_here = Path(__file__).resolve().parent
_repo_dist = _here.parent / "frontend" / "dist"

if _env_frontend := os.environ.get("HALO_SUITE_FRONTEND"):
    FRONTEND_DIST = Path(_env_frontend)
else:
    FRONTEND_DIST = _repo_dist

REPORTS_DIR = Path(os.environ.get("HALO_SUITE_REPORTS_DIR", "reports"))
# Prompt Lab artifacts live in their own directory rather than mixing into
# REPORTS_DIR: they're a different kind of thing, and interleaving them would
# pollute the Analysis tab's history list with entries that aren't reports.
# Same on-disk format and same store functions (agent/report.py's
# save/list/read all already take a directory), so they're browsable
# identically without duplicating any persistence code.
PROMPTS_DIR = Path(os.environ.get("HALO_SUITE_PROMPTS_DIR", "prompts"))
# Prompt Lab session/telemetry/rating data. stdlib sqlite3 -- no new
# dependency (the upstream project used better-sqlite3).
PROMPTLAB_DB = Path(os.environ.get("HALO_SUITE_PROMPTLAB_DB", "prompts/promptlab.db"))

# ---------------------------------------------------------------------------
# Repo Auditor
# ---------------------------------------------------------------------------

REPOAUDIT_DIR = Path(os.environ.get("HALO_SUITE_REPOAUDIT_DIR", "repo_audits"))
LEMONADE_REPOAUDIT_TOOL_CALLING_MAX_TOKENS = int(
    os.environ.get("HALO_SUITE_REPOAUDIT_TOOL_CALLING_MAX_TOKENS", "384")
)
# Same 4096-token-deployment caution as LEMONADE_REPORT_MAX_TOKENS (see above)
# -- a 5-section architectural audit needs more room than the system-state
# report's sections, so this defaults a bit higher.
LEMONADE_REPOAUDIT_REPORT_MAX_TOKENS = int(os.environ.get("HALO_SUITE_REPOAUDIT_REPORT_MAX_TOKENS", "8000"))
# Wider than LEMONADE_TOOL_RESULT_MAX_BYTES: a file tree or manifest listing
# is naturally larger than a host telemetry snapshot and less useful truncated.
LEMONADE_REPOAUDIT_RESULT_MAX_BYTES = int(os.environ.get("HALO_SUITE_REPOAUDIT_RESULT_MAX_BYTES", "2000"))

# ---------------------------------------------------------------------------
# Folder Assistant
# ---------------------------------------------------------------------------

FOLDERASSIST_DIR = Path(os.environ.get("HALO_SUITE_FOLDERASSIST_DIR", "folder_assist"))
LEMONADE_FOLDERASSIST_TOOL_CALLING_MAX_TOKENS = int(
    os.environ.get("HALO_SUITE_FOLDERASSIST_TOOL_CALLING_MAX_TOKENS", "384")
)
# An open-ended answer's length is inherently unpredictable (could be a
# one-line file lookup or a full walkthrough) -- sized closer to the system
# report's budget than the audit's, as a middle-ground default.
LEMONADE_FOLDERASSIST_ANSWER_MAX_TOKENS = int(os.environ.get("HALO_SUITE_FOLDERASSIST_ANSWER_MAX_TOKENS", "4000"))
LEMONADE_FOLDERASSIST_RESULT_MAX_BYTES = int(os.environ.get("HALO_SUITE_FOLDERASSIST_RESULT_MAX_BYTES", "2000"))

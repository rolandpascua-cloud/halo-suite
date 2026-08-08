# halo-suite

An AI-driven system state analyzer and optimizer for AMD Strix Halo
(Ryzen AI MAX+ 300-series) hosts running Debian or Ubuntu.

It collects host telemetry that normally lives in a dozen unrelated
places -- the TTM unified-memory pages limit, IOMMU mode, GRUB `amdgpu`
parameters, installed ROCm/XRT packages, systemd service health, and your
recent shell history -- hands it to a **local** language model over
[Lemonade](https://lemonade-server.ai), and produces a Markdown report
inferring the machine's primary workload with concrete, actionable tuning
suggestions. An embedded web terminal running [OpenCode](https://opencode.ai)
lets you follow up with the same local model, directly in the browser.

Nothing leaves the machine: the model runs on the same APU it is analyzing.

## Requirements

- Debian or Ubuntu, x86-64, AMD Strix Halo hardware (works in a reduced
  capacity on other AMD platforms -- ROCm/XRT-specific panels degrade
  gracefully when the hardware or tools are absent).
- Python 3.10+.
- No prior Lemonade install required. If one is already running on
  `:13305`, halo-suite uses it. Otherwise it spawns its own bundled copy
  automatically -- see [How Lemonade is resolved](#how-lemonade-is-resolved).

## Quick start

```bash
git clone https://github.com/<you>/halo-suite.git
cd halo-suite
./scripts/bootstrap.sh
./scripts/dev-run.sh
```

Open <http://127.0.0.1:10011>.

## Tabs

- **Overview** -- live CPU/GPU/unified-memory/NPU cards, polled every ~2s.

  ![Overview tab](docs/screenshots/overview.png)

- **Analysis** -- runs the host-telemetry report described above ("Execute
  AI Snapshot"): tool-calling investigation stage, then a streamed Markdown
  report with a token-usage footer and history.

  ![Analysis tab](docs/screenshots/analysis.png)

- **Prompt Lab** -- turns a one-line agent idea into a structured system
  prompt (Role / Objective & Constraints / Instructions / Output Format),
  with per-model rating (speed, load time, measured JSON-validity rate from
  real attempt history), saved-prompt export (JSON/Markdown), and an
  activity log.

  ![Prompt Lab tab](docs/screenshots/promptlab.png)

- **Repo Audit** -- point it at a local repository path and it runs a fixed
  5-step architectural audit (repo mapping, dependency/supply-chain
  analysis, design-pattern identification, hotspot/complexity analysis, and
  prioritized refactoring recommendations), grounded in the repo's real file
  tree, dependency manifests, and file contents via tool calls -- not
  invented from the path name alone.

  ![Repo Audit tab](docs/screenshots/repoaudit.png)

- **Folder Assistant** -- point it at any local folder and ask an
  open-ended question; it investigates the folder's file tree and reads
  specific files on demand, then answers, adapting its persona to whatever
  the question needs (debugging, data lookup, technical writing, ...)
  rather than following a fixed report structure.

  ![Folder Assistant tab](docs/screenshots/folderassist.png)

- **Terminal** -- an embedded web terminal running [OpenCode](https://opencode.ai)
  (or a plain shell fallback), pointed at the same local Lemonade model.

  ![Terminal tab](docs/screenshots/terminal.png)

Every model-driven tab shares the same building blocks: a model picker with
an explicit context-size-before-load control (`GET/POST /api/v1/lemonade/*`),
a live token-usage meter in the header that updates as a run streams, and an
explicit Cancel button -- SSE transport-disconnect detection was tried and
found unreliable in this environment (see `backend/core/cancellation.py`),
so cancellation is a dedicated request-response call instead.

`bootstrap.sh` creates a project-local virtualenv (`.venv/`) and installs
pinned dependencies there -- it never touches system Python, and works even
on distros that mark system Python as externally managed (PEP 668). It also
fetches the ~7 MB embeddable Lemonade binary into `vendor/lemonade/` (used
only if no system-wide Lemonade Server is found at runtime) and vendors the
frontend's third-party JS assets.

## How Lemonade is resolved

At startup, in order, first match wins:

1. **`LEMONADE_BASE_URL`** env var, if set -- used verbatim, no probing.
2. **System-wide Lemonade Server** at `http://localhost:13305/api/v1` --
   adopted if it answers `/health`. This is what happens if you already run
   [Lemonade Server](https://lemonade-server.ai) for other apps; no second
   copy or model cache is created.
3. **Bundled `lemond`** under `vendor/lemonade/` -- spawned as a private
   subprocess on a free localhost port with a fresh, per-launch API key.
   Shut down cleanly when halo-suite exits.

Check which tier is active via `GET /api/v1/health`, or the startup log.

### Choosing a model for report generation

The Analysis tab lets you pick any downloaded model (`GET /api/v1/analysis/models`).
Two things matter for that choice, both discovered by testing directly against
a real deployment rather than assumed:

- **Context size isn't visible through the API.** `/models` reports a model's
  architectural maximum, not the `--ctx-size` the running server instance was
  actually launched with. A deployment running a small context (verified: 4096
  tokens on one real box) needs the prompt and completion budgets kept well
  under that ceiling -- see `HALO_SUITE_TOOL_RESULT_MAX_BYTES`,
  `HALO_SUITE_TOOL_CALLING_MAX_TOKENS`, and `HALO_SUITE_REPORT_MAX_TOKENS`
  in `backend/config.py`. The defaults are conservative for exactly this
  reason; raise them if your deployment is known to run a larger context.
- **Reasoning models spend real budget on chain-of-thought before answering.**
  A heavy reasoning model can burn 1500+ tokens "thinking" before producing any
  report text, on top of whatever the actual report needs. Combined with a
  small context window, this can mean a reasoning model genuinely cannot
  complete a report in that deployment -- the app detects and reports this
  cleanly as a `MODEL_TRUNCATED` error rather than shipping a cut-off report,
  but if you hit it consistently, pick a faster, non-reasoning (or smaller)
  model, or a deployment with more context.

## Running as a service

`./scripts/dev-run.sh` is a foreground dev launcher. To keep halo-suite
running in the background, install the included **user** systemd unit (not a
system service like strix-dash's -- this app never needs root; see
`packaging/halo-suite.service`'s comments for why):

```bash
mkdir -p ~/.config/systemd/user
sed "s|%h/halo-suite|$PWD|" packaging/halo-suite.service \
  > ~/.config/systemd/user/halo-suite.service
systemctl --user daemon-reload
systemctl --user enable --now halo-suite
```

## Project layout

```
backend/     FastAPI app: collectors, the Lemonade agent, the terminal
  agent/       Lemonade client, per-tab orchestration (analyzer, promptlab, repoaudit, folderassist), Markdown report assembly
  api/         FastAPI routers, one per tab plus telemetry/lemonade/logs
  repoaudit/   local-filesystem scanning shared by Repo Audit and Folder Assistant
  promptlab/   SQLite persistence + model rating for Prompt Lab
  core/        cross-cutting: errors, cache, cancellation, activity log
frontend/    Static dashboard (vanilla JS + Tailwind, committed build)
scripts/     bootstrap, dev-run, asset-fetch scripts
vendor/      fetched at bootstrap time, gitignored -- never commit this
reports/     generated Analysis reports, gitignored
prompts/     generated Prompt Lab sessions + its SQLite DB, gitignored
repo_audits/ generated Repo Audit reports, gitignored
folder_assist/ generated Folder Assistant sessions, gitignored
tests/       pytest, no hardware required
```

## What it does *not* do

halo-suite recommends. It does not apply. The generated report suggests
GRUB parameters, sysfs tuning, and package changes -- you review and apply
them yourself. No optimization is ever written to disk or run automatically.

## License

MIT -- see [LICENSE](LICENSE). Portions adapted from
[strix-dash](https://github.com/rolandpascua-cloud/strix-dash) (also MIT);
see [NOTICE](NOTICE) for attribution.

// Prompt Lab tab: expand a rough idea into a structured agent prompt.
// Ported behaviour from lemonade-prompt-optimizer (MIT); see
// backend/agent/promptlab.py for what was taken and why.

import { ApiError, get, post, postStream } from "./api.js";
import { esc } from "./fmt.js";
import { addLiveChars, clearContextRun, finishContextRun, startContextRun, wireLoadControl } from "./lemonade.js";

const $ = (id) => document.getElementById(id);

let loaded = false;
let running = false;
let activeController = null;
let activeRunId = null;

function renderMarkdownInto(el, text) {
  el.innerHTML = window.marked ? window.marked.parse(text) : `<pre>${esc(text)}</pre>`;
}

function setBusy(busy) {
  running = busy;
  $("pl-run").disabled = busy;
  $("pl-run").textContent = busy ? "Optimizing…" : "Optimize";
  $("pl-cancel").hidden = !busy;
}

function renderCancelledBanner() {
  // Prepended to whatever raw/parsed content already rendered -- real
  // content the user watched generate, kept rather than wiped, same salvage
  // rule as a truncated run. Nothing more arrives after this: the
  // connection is closed, so there is no further "done" event to wait for.
  const banner = document.createElement("div");
  banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-ink-700/40 border border-ink-600";
  banner.innerHTML = `
    <span class="badge badge-idle shrink-0">cancelled</span>
    <p class="text-xs text-ink-400">Stopped by request. What's shown is real, generated content up to that point.</p>`;
  $("pl-output").prepend(banner);
}

function renderError(error) {
  $("pl-output").innerHTML = `
    <div class="flex flex-col gap-2">
      <span class="badge badge-crit">${esc(error.code || "ERROR")}</span>
      <p class="text-sm text-ink-300">${esc(error.message || String(error))}</p>
      ${error.hint ? `<p class="text-xs text-ink-400">${esc(error.hint)}</p>` : ""}
    </div>`;
}

function renderResult(event) {
  const out = $("pl-output");
  out.innerHTML = "";

  if (event.truncated) {
    const banner = document.createElement("div");
    banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-warn-500/10 border border-warn-500/30";
    banner.innerHTML = `
      <span class="badge badge-warn shrink-0">cut short</span>
      <p class="text-xs text-warn-300">
        ${esc(event.truncation_reason || "The model stopped before finishing.")}
        ${event.truncation_hint ? esc(event.truncation_hint) : ""}
      </p>`;
    out.appendChild(banner);
  }

  if (!event.parsed) {
    // The model didn't return usable JSON. Show what it did produce rather
    // than an empty pane -- it's usually still readable and salvageable.
    const note = document.createElement("p");
    note.className = "text-xs text-ink-400 mb-2";
    note.textContent =
      "The model did not return the expected JSON structure. Showing its raw output:";
    out.appendChild(note);
    const pre = document.createElement("pre");
    pre.className = "text-xs bg-ink-950 border border-ink-700 rounded p-3 overflow-x-auto whitespace-pre-wrap";
    pre.textContent = event.raw_text || "";
    out.appendChild(pre);
    return;
  }

  const promptSection = document.createElement("div");
  promptSection.innerHTML = `
    <div class="flex items-center gap-2 mb-2">
      <span class="card-title">Agent prompt</span>
      <button id="pl-copy" class="btn ml-auto text-xs">Copy</button>
    </div>`;
  const promptBody = document.createElement("div");
  promptBody.id = "pl-agent-prompt";
  renderMarkdownInto(promptBody, event.agent_prompt || "");
  promptSection.appendChild(promptBody);
  out.appendChild(promptSection);

  const hr = document.createElement("div");
  hr.className = "border-t border-ink-700 my-4";
  out.appendChild(hr);

  const breakdownSection = document.createElement("div");
  breakdownSection.innerHTML = `<div class="card-title mb-2">Breakdown</div>`;
  const breakdownBody = document.createElement("div");
  breakdownBody.id = "pl-breakdown";
  renderMarkdownInto(breakdownBody, event.breakdown || "");
  breakdownSection.appendChild(breakdownBody);
  out.appendChild(breakdownSection);

  $("pl-copy").addEventListener("click", async (ev) => {
    // navigator.clipboard is unavailable on non-HTTPS origins in some
    // browsers; this page is plain http on loopback, so a failure here is
    // expected rather than exceptional and must not look like a crash.
    try {
      await navigator.clipboard.writeText(event.agent_prompt || "");
      ev.currentTarget.textContent = "Copied";
    } catch {
      ev.currentTarget.textContent = "Copy failed — select manually";
    }
    setTimeout(() => {
      const btn = $("pl-copy");
      if (btn) btn.textContent = "Copy";
    }, 2000);
  });
}

const TIER_TONE = {
  excellent: "text-ok-300",
  good: "text-ok-300",
  fair: "text-warn-300",
  poor: "text-warn-300",
  broken: "text-crit-300",
  unknown: "text-ink-400",
};

async function loadModels() {
  const select = $("pl-model");
  try {
    // /promptlab/models is /analysis/models plus locally-measured ratings --
    // same underlying catalog, so the two tabs can't disagree about what is
    // actually loadable.
    const { data } = await get("/promptlab/models");
    const models = data.models || [];
    if (!models.length) {
      select.innerHTML = `<option value="">No downloaded models</option>`;
      select.disabled = true;
      return;
    }
    // Best-rated first, so the dropdown's default is the sensible choice.
    const ordered = [...models].sort((a, b) => (b.rating.overall ?? -1) - (a.rating.overall ?? -1));
    select.innerHTML = ordered
      .map((m) => {
        const rec = m.id === data.recommended ? " ★" : "";
        return `<option value="${esc(m.id)}">${esc(m.id)} — ${esc(m.rating.label)}${rec}</option>`;
      })
      .join("");
    select.disabled = false;
    if (data.recommended) select.value = data.recommended;
    renderRatingNote(ordered, select.value);

    const byId = Object.fromEntries(ordered.map((m) => [m.id, m]));
    const ctxInput = $("pl-ctx-size");
    const updateHints = () => {
      renderRatingNote(ordered, select.value);
      const m = byId[select.value];
      ctxInput.placeholder = m?.max_context_window ? `max ${m.max_context_window}` : "ctx size";
    };
    select.addEventListener("change", updateHints);
    updateHints();
  } catch (error) {
    select.innerHTML = `<option value="">unavailable</option>`;
    select.disabled = true;
    if (error instanceof ApiError) console.error("model list failed:", error.message);
  }
}

function renderRatingNote(models, selectedId) {
  const el = $("pl-rating");
  if (!el) return;
  const m = models.find((x) => x.id === selectedId);
  if (!m) {
    el.textContent = "";
    return;
  }
  el.className = `text-xs ${TIER_TONE[m.rating.tier] || "text-ink-400"}`;
  el.textContent = m.rating.notes || "";
}

async function loadTelemetry() {
  const el = $("pl-telemetry");
  if (!el) return;
  try {
    const { data } = await get("/promptlab/telemetry");
    if (!data.total_prompts) {
      el.innerHTML = `<p class="text-xs text-ink-500">No runs recorded yet.</p>`;
      return;
    }
    const secs = (ms) => (ms ? `${(ms / 1000).toFixed(1)}s` : "—");
    el.innerHTML = `
      <div class="grid grid-cols-2 gap-x-4">
        ${kvRow("Runs", data.total_prompts)}
        ${kvRow("Avg tok/s", data.avg_tokens_per_sec ? data.avg_tokens_per_sec.toFixed(1) : "—")}
        ${kvRow("Avg time to first token", secs(data.avg_ttft_ms))}
        ${kvRow("Avg total", secs(data.avg_total_ms))}
      </div>
      ${
        data.model_usage.length
          ? `<div class="mt-3 pt-2 border-t border-ink-800/60">
               <div class="text-[0.68rem] uppercase tracking-wide text-ink-500 mb-1">By model</div>
               ${data.model_usage
                 .map((u) => kvRow(u.model, `${u.count} run${u.count === 1 ? "" : "s"}`))
                 .join("")}
             </div>`
          : ""
      }`;
  } catch {
    el.innerHTML = `<p class="text-xs text-ink-500">Unavailable.</p>`;
  }
}

function kvRow(k, v) {
  return `<div class="kv"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`;
}

let lastLogId = null;
let logTimer = null;

const LOG_TONE = { info: "text-ink-400", warn: "text-warn-300", error: "text-crit-300" };

async function pollLogs() {
  const el = $("pl-logs");
  if (!el) return;
  try {
    const { data } = await get("/logs", lastLogId != null ? { since: lastLogId } : {});
    const entries = data.entries || [];
    if (entries.length) {
      lastLogId = data.last_id ?? lastLogId;
      if (el.dataset.empty === "1") {
        el.innerHTML = "";
        delete el.dataset.empty;
      }
      for (const e of entries) {
        const line = document.createElement("div");
        line.className = `${LOG_TONE[e.level] || "text-ink-400"} whitespace-pre-wrap`;
        const time = (e.timestamp || "").slice(11, 19);
        const ctx = e.context && Object.keys(e.context).length ? ` ${JSON.stringify(e.context)}` : "";
        line.textContent = `${time} ${e.message}${ctx}`;
        el.appendChild(line);
      }
      // Bound the DOM the same way the server bounds the buffer.
      while (el.children.length > 200) el.removeChild(el.firstChild);
      el.scrollTop = el.scrollHeight;
    }
  } catch {
    // A transient poll failure is not worth surfacing -- the next tick retries.
  }
}

async function loadHistory() {
  try {
    const { data } = await get("/promptlab/prompts");
    const items = data || [];
    $("pl-history").innerHTML = items.length
      ? items
          .map((r) => {
            const speed = r.tokens_per_sec ? `${r.tokens_per_sec.toFixed(0)} tok/s` : "";
            return `<button class="block w-full text-left py-1.5 border-b border-ink-800/60 last:border-0
                             hover:bg-ink-800/40" data-prompt-id="${esc(r.id)}">
                      <span class="block text-xs text-ink-200 truncate">${esc(r.preview || r.id)}</span>
                      <span class="block text-[0.65rem] text-ink-500 font-mono">
                        ${esc(r.model || "")}${speed ? ` · ${esc(speed)}` : ""}
                      </span>
                    </button>`;
          })
          .join("")
      : `<p class="text-xs text-ink-500">No saved prompts yet.</p>`;

    $("pl-history").querySelectorAll("[data-prompt-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const { data: saved } = await get(`/promptlab/prompts/${encodeURIComponent(btn.dataset.promptId)}`);
        renderMarkdownInto($("pl-output"), saved.markdown);
        // No usage figure is tracked for a re-viewed saved prompt here, so
        // the meter is cleared rather than showing stale or fabricated data.
        clearContextRun();
      });
    });
  } catch {
    $("pl-history").innerHTML = `<p class="text-xs text-ink-500">Unavailable.</p>`;
  }
}

async function runOptimize() {
  if (running) return;
  const model = $("pl-model").value;
  const idea = $("pl-idea").value.trim();
  if (!model || !idea) return;

  setBusy(true);
  let raw = "";
  const out = $("pl-output");
  out.innerHTML = `<p class="text-ink-500 text-sm">Waiting for the model…</p>`;
  await startContextRun(model);

  activeController = new AbortController();
  // A random id sent with the run and, on Cancel, sent again to a dedicated
  // endpoint the server actually receives regardless of what happens to this
  // SSE connection -- see backend/core/cancellation.py's docstring for why
  // aborting the fetch alone is not enough to reliably stop generation.
  activeRunId = crypto.randomUUID();
  try {
    await postStream(
      "/promptlab/optimize",
      { model, idea, run_id: activeRunId },
      (event) => {
        if (event.type === "chunk") {
          // Raw JSON in flight isn't meaningful to read, but on local
          // hardware this stage can run for a minute -- showing it proves
          // liveness.
          if (!raw) out.innerHTML = `<pre id="pl-raw" class="text-xs text-ink-500 whitespace-pre-wrap"></pre>`;
          raw += event.text;
          const pre = $("pl-raw");
          if (pre) {
            pre.textContent = raw.slice(-1200);
            pre.scrollTop = pre.scrollHeight;
          }
          addLiveChars(event.text);
        } else if (event.type === "done") {
          renderResult(event);
          finishContextRun(event.usage?.total_tokens);
          // Both refresh: a finished run changes history AND the aggregate
          // metrics, and a failed-to-parse run changes the model's rating.
          loadHistory();
          loadTelemetry();
        } else if (event.type === "error") {
          // A bare error event only reaches here when nothing streamed yet
          // (see api/promptlab.py's salvage rule) -- nothing honest to show.
          clearContextRun();
          renderError(event.error);
        }
      },
      { signal: activeController.signal }
    );
  } catch (error) {
    if (error?.name === "AbortError") {
      // Whatever streamed via the chunk handler above is already shown as
      // raw text -- keep it, just note it stopped early. The backend
      // salvages and records it the same way (see api/promptlab.py's
      // CancelledError handler, recorded as "cancelled" not "error" so it
      // doesn't unfairly hurt this model's rating), so it also shows up in
      // history and telemetry shortly.
      if (raw) renderCancelledBanner();
      // No real token count exists for a cancelled run -- leave the meter
      // frozen at its last live estimate rather than finalizing it, which
      // would falsely claim precision it doesn't have.
      loadHistory();
      loadTelemetry();
    } else {
      clearContextRun();
      renderError(error instanceof ApiError ? error : { code: "TRANSPORT", message: String(error) });
    }
  } finally {
    activeController = null;
    activeRunId = null;
    setBusy(false);
  }
}

export async function initPromptLab() {
  if (loaded) return;
  loaded = true;
  // Disabled until the listener is attached -- same race as the Analysis
  // tab's run button (both loads below are real network round trips).
  $("pl-run").disabled = true;
  $("pl-logs").dataset.empty = "1";
  await Promise.all([loadModels(), loadHistory(), loadTelemetry()]);
  $("pl-run").addEventListener("click", runOptimize);
  $("pl-run").disabled = false;
  $("pl-cancel").addEventListener("click", () => {
    // Both matter: abort() stops the local fetch/UI immediately, but the
    // server only reliably learns about it via this separate call -- see
    // backend/core/cancellation.py's docstring for why aborting alone
    // isn't enough.
    if (activeRunId) post("/promptlab/optimize/cancel", { run_id: activeRunId }).catch(() => {});
    activeController?.abort();
  });
  wireLoadControl({ selectId: "pl-model", ctxInputId: "pl-ctx-size", buttonId: "pl-model-load" });

  $("pl-export-json").addEventListener("click", () => {
    window.location.href = "/api/v1/promptlab/prompts/export?format=json";
  });
  $("pl-export-md").addEventListener("click", () => {
    window.location.href = "/api/v1/promptlab/prompts/export?format=md";
  });

  pollLogs();
  if (logTimer) clearInterval(logTimer);
  logTimer = setInterval(pollLogs, 3000);
}

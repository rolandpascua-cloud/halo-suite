// Analysis tab: model picker, "Execute AI Snapshot" (SSE), streamed Markdown
// rendering, token-usage footer, and report history.

import { ApiError, get, post, postStream } from "./api.js";
import { esc, num } from "./fmt.js";
import { addLiveChars, clearContextRun, finishContextRun, startContextRun, wireLoadControl } from "./lemonade.js";

const $ = (id) => document.getElementById(id);

let loaded = false;
let running = false;
let activeController = null;
let activeRunId = null;

function setStage(stage) {
  const order = ["collecting", "tool_calling", "generating", "done"];
  const labels = { collecting: "collecting", tool_calling: "tool calling", generating: "generating", done: "done" };
  const idx = order.indexOf(stage);
  $("analysis-stages").innerHTML = order
    .map((s, i) => {
      const active = i === idx;
      const past = idx >= 0 && i < idx;
      const tone = active ? "bg-accent-500/20 text-accent-300" : past ? "bg-ok-500/15 text-ok-300" : "bg-ink-700/60 text-ink-400";
      return `<span class="badge ${tone}">${i + 1} ${labels[s]}</span>`;
    })
    .join("");
}

function renderMarkdown(text) {
  const html = window.marked ? window.marked.parse(text) : `<pre>${esc(text)}</pre>`;
  $("analysis-report").innerHTML = html;
}

function renderUsageTable(rows, totals) {
  const stageLabel = { tool_calling: "Tool calling", report_generation: "Report generation" };
  const body = rows
    .map(
      (r) => `<tr class="text-ink-300">
        <td class="py-1">${esc(stageLabel[r.stage] || r.stage)}</td>
        <td class="text-right tabular">${num(r.prompt_tokens)}</td>
        <td class="text-right tabular">${num(r.completion_tokens)}</td>
        <td class="text-right tabular">${num(r.total_tokens)}</td>
        <td class="text-right tabular">${(r.wall_ms / 1000).toFixed(1)}s</td>
      </tr>`
    )
    .join("");
  $("analysis-usage").innerHTML = `
    <div class="text-[0.68rem] uppercase tracking-wide text-ink-500 mb-2">Token usage estimate</div>
    <table class="w-full text-xs">
      <thead><tr class="text-ink-500 text-left">
        <th class="font-normal py-1">Stage</th>
        <th class="font-normal text-right">Prompt</th>
        <th class="font-normal text-right">Completion</th>
        <th class="font-normal text-right">Total</th>
        <th class="font-normal text-right">Wall</th>
      </tr></thead>
      <tbody>${body}
        <tr class="text-ink-50 font-semibold border-t border-ink-700">
          <td class="py-1">Total</td>
          <td class="text-right tabular">${num(totals.prompt_tokens)}</td>
          <td class="text-right tabular">${num(totals.completion_tokens)}</td>
          <td class="text-right tabular">${num(totals.total_tokens)}</td>
          <td class="text-right tabular">${(totals.wall_ms / 1000).toFixed(1)}s</td>
        </tr>
      </tbody>
    </table>`;
  $("analysis-usage").hidden = false;
}

function renderTruncatedBanner(reason, hint) {
  // reason/hint come straight from the backend's ToolError, which picks
  // different advice depending on WHY generation stopped (genuinely hit the
  // requested cap vs. hit the deployment's real, invisible-through-the-API
  // context ceiling well short of it) -- a fixed message here would
  // sometimes tell the user to do something that contradicts the reason
  // just given, which is exactly the bug this replaced.
  const banner = document.createElement("div");
  banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-warn-500/10 border border-warn-500/30";
  banner.innerHTML = `
    <span class="badge badge-warn shrink-0">cut short</span>
    <p class="text-xs text-warn-300">
      ${esc(reason || "The model hit its completion token cap before finishing.")}
      ${hint ? esc(hint) : ""}
    </p>`;
  $("analysis-report").prepend(banner);
}

function renderRunError(error) {
  $("analysis-report").innerHTML = `
    <div class="flex flex-col gap-2">
      <span class="badge badge-crit">${esc(error.code)}</span>
      <p class="text-sm text-ink-300">${esc(error.message)}</p>
      ${error.hint ? `<p class="text-xs text-ink-400">${esc(error.hint)}</p>` : ""}
      ${error.retryable ? '<p class="text-xs text-ink-500">This is typically transient -- try again.</p>' : ""}
    </div>`;
}

function renderCancelledBanner() {
  // Prepended to whatever markdown already rendered from streamed chunks --
  // real content the user watched generate, kept rather than wiped, same
  // salvage rule as a truncated run. Nothing more arrives after this: the
  // connection is closed, so there is no further "done" event to wait for.
  const banner = document.createElement("div");
  banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-ink-700/40 border border-ink-600";
  banner.innerHTML = `
    <span class="badge badge-idle shrink-0">cancelled</span>
    <p class="text-xs text-ink-400">Stopped by request. What's shown is real, generated content up to that point.</p>`;
  $("analysis-report").prepend(banner);
}

async function loadModels() {
  const select = $("model-select");
  try {
    const { data } = await get("/analysis/models");
    const models = data.models || [];
    if (!models.length) {
      select.innerHTML = `<option value="">No downloaded models</option>`;
      select.disabled = true;
      return;
    }
    select.innerHTML = models
      .map((m) => `<option value="${esc(m.id)}">${esc(m.id)}${m.labels?.includes("reasoning") ? " (reasoning)" : ""}</option>`)
      .join("");
    select.disabled = false;

    // The ctx-size input's placeholder shows the selected model's
    // architectural ceiling as a hint -- NOT what it will actually be loaded
    // with (that's server-launch-time state, invisible here), just an upper
    // bound worth knowing before typing a number.
    const byId = Object.fromEntries(models.map((m) => [m.id, m]));
    const ctxInput = $("model-ctx-size");
    const updateHint = () => {
      const m = byId[select.value];
      ctxInput.placeholder = m?.max_context_window ? `max ${m.max_context_window}` : "ctx size";
    };
    select.addEventListener("change", updateHint);
    updateHint();
  } catch (error) {
    select.innerHTML = `<option value="">unavailable</option>`;
    select.disabled = true;
    if (error instanceof ApiError) console.error("model list failed:", error.message);
  }
}

async function loadReportHistory() {
  try {
    const { data } = await get("/analysis/reports");
    const reports = data || [];
    $("report-history").innerHTML = reports.length
      ? reports
          .map(
            (r) => `<button class="block w-full text-left text-xs text-ink-300 hover:text-ink-50 py-1
                             border-b border-ink-800/60 last:border-0" data-report-id="${esc(r.id)}">
                       ${esc(r.id)}
                     </button>`
          )
          .join("")
      : `<p class="text-xs text-ink-500">No reports yet.</p>`;

    $("report-history").querySelectorAll("[data-report-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const { data: report } = await get(`/analysis/reports/${encodeURIComponent(btn.dataset.reportId)}`);
        renderMarkdown(report.markdown);
        $("analysis-usage").hidden = true;
        // No usage figure is tracked for a re-viewed historical report here,
        // so the meter is cleared rather than showing stale or fabricated data.
        clearContextRun();
      });
    });
  } catch {
    $("report-history").innerHTML = `<p class="text-xs text-ink-500">Unavailable.</p>`;
  }
}

async function runAnalysis() {
  if (running) return;
  const model = $("model-select").value;
  if (!model) return;

  running = true;
  $("run-analysis").disabled = true;
  $("cancel-analysis").hidden = false;
  $("analysis-usage").hidden = true;
  $("analysis-stages").hidden = false;
  setStage("collecting");
  let text = "";
  $("analysis-report").innerHTML = `<p class="text-ink-500 text-sm">Waiting for the model...</p>`;
  await startContextRun(model);

  activeController = new AbortController();
  // A random id sent with the run and, on Cancel, sent again to a dedicated
  // endpoint the server actually receives regardless of what happens to this
  // SSE connection -- see backend/core/cancellation.py's docstring for why
  // aborting the fetch alone is not enough to reliably stop generation.
  activeRunId = crypto.randomUUID();
  try {
    await postStream(
      "/analysis/run",
      { model, run_id: activeRunId },
      (event) => {
        if (event.type === "stage") {
          setStage(event.stage === "generating" ? "generating" : "tool_calling");
        } else if (event.type === "chunk") {
          if (!text) $("analysis-report").innerHTML = "";
          text += event.text;
          renderMarkdown(text);
          addLiveChars(event.text);
        } else if (event.type === "done") {
          setStage("done");
          if (event.truncated) renderTruncatedBanner(event.truncation_reason, event.truncation_hint);
          renderUsageTable(event.rows, event.usage);
          finishContextRun(event.usage?.total_tokens);
          loadReportHistory();
        } else if (event.type === "error") {
          // A bare error event only reaches here when nothing streamed yet
          // (see api/analysis.py's salvage rule) -- nothing honest to show.
          clearContextRun();
          renderRunError(event.error);
        }
      },
      { signal: activeController.signal }
    );
  } catch (error) {
    if (error?.name === "AbortError") {
      // Whatever streamed via the chunk handler above is already rendered
      // in #analysis-report -- keep it, just note that it stopped early.
      // The backend salvages and saves it the same way (see api/analysis.py's
      // CancelledError handler), so it also shows up in history shortly.
      if (text) renderCancelledBanner();
      // No real token count exists for a cancelled run -- leave the meter
      // frozen at its last live estimate (still "~"-prefixed) rather than
      // finalizing it, which would falsely claim precision it doesn't have.
      loadReportHistory();
    } else {
      clearContextRun();
      renderRunError(error instanceof ApiError ? error : { code: "TRANSPORT", message: String(error) });
    }
  } finally {
    running = false;
    activeController = null;
    activeRunId = null;
    $("run-analysis").disabled = false;
    $("cancel-analysis").hidden = true;
  }
}

export async function initAnalysis() {
  if (loaded) return;
  loaded = true;
  // Disabled until the click listener is actually attached below -- otherwise
  // a click landing in that gap (both loads are real network round trips) is
  // silently swallowed rather than starting a run.
  $("run-analysis").disabled = true;
  await Promise.all([loadModels(), loadReportHistory()]);
  $("run-analysis").addEventListener("click", runAnalysis);
  $("run-analysis").disabled = false;
  $("cancel-analysis").addEventListener("click", () => {
    // Both matter: abort() stops the local fetch/UI immediately, but the
    // server only reliably learns about it via this separate call -- see
    // backend/core/cancellation.py's docstring for why aborting alone
    // isn't enough.
    if (activeRunId) post("/analysis/run/cancel", { run_id: activeRunId }).catch(() => {});
    activeController?.abort();
  });
  wireLoadControl({ selectId: "model-select", ctxInputId: "model-ctx-size", buttonId: "model-load" });
}

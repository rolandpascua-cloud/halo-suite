// Folder Assistant tab: local folder path + open-ended query, model picker,
// "Ask" (SSE), streamed Markdown rendering, token-usage footer, and session
// history. Mirrors repoaudit.js's shape (same SSE framing, same explicit
// cancellation, same live context meter) with a free-form query in place of
// a fixed audit structure.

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
  $("fa-stages").innerHTML = order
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
  $("fa-answer").innerHTML = html;
}

function renderUsageTable(rows, totals) {
  const stageLabel = { tool_calling: "Tool calling", answer_generation: "Answer generation" };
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
  $("fa-usage").innerHTML = `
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
  $("fa-usage").hidden = false;
}

function renderTruncatedBanner(reason, hint) {
  const banner = document.createElement("div");
  banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-warn-500/10 border border-warn-500/30";
  banner.innerHTML = `
    <span class="badge badge-warn shrink-0">cut short</span>
    <p class="text-xs text-warn-300">
      ${esc(reason || "The model hit its completion token cap before finishing.")}
      ${hint ? esc(hint) : ""}
    </p>`;
  $("fa-answer").prepend(banner);
}

function renderCancelledBanner() {
  const banner = document.createElement("div");
  banner.className = "flex items-start gap-2 mb-3 px-3 py-2 rounded bg-ink-700/40 border border-ink-600";
  banner.innerHTML = `
    <span class="badge badge-idle shrink-0">cancelled</span>
    <p class="text-xs text-ink-400">Stopped by request. What's shown is real, generated content up to that point.</p>`;
  $("fa-answer").prepend(banner);
}

function renderRunError(error) {
  $("fa-answer").innerHTML = `
    <div class="flex flex-col gap-2">
      <span class="badge badge-crit">${esc(error.code)}</span>
      <p class="text-sm text-ink-300">${esc(error.message)}</p>
      ${error.hint ? `<p class="text-xs text-ink-400">${esc(error.hint)}</p>` : ""}
      ${error.retryable ? '<p class="text-xs text-ink-500">This is typically transient -- try again.</p>' : ""}
    </div>`;
}

async function loadModels() {
  const select = $("fa-model");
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

    const byId = Object.fromEntries(models.map((m) => [m.id, m]));
    const ctxInput = $("fa-ctx-size");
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

async function loadSessionHistory() {
  try {
    const { data } = await get("/folderassist/reports");
    const reports = data || [];
    $("fa-history").innerHTML = reports.length
      ? reports
          .map(
            (r) => `<button class="block w-full text-left text-xs text-ink-300 hover:text-ink-50 py-1
                             border-b border-ink-800/60 last:border-0" data-report-id="${esc(r.id)}">
                       ${esc(r.id)}
                     </button>`
          )
          .join("")
      : `<p class="text-xs text-ink-500">No sessions yet.</p>`;

    $("fa-history").querySelectorAll("[data-report-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const { data: report } = await get(`/folderassist/reports/${encodeURIComponent(btn.dataset.reportId)}`);
        renderMarkdown(report.markdown);
        $("fa-usage").hidden = true;
        clearContextRun();
      });
    });
  } catch {
    $("fa-history").innerHTML = `<p class="text-xs text-ink-500">Unavailable.</p>`;
  }
}

async function validatePath() {
  const path = $("fa-path").value.trim();
  const status = $("fa-path-status");
  if (!path) {
    status.innerHTML = `<span class="text-ink-500">Enter a path first.</span>`;
    return false;
  }
  try {
    const { data } = await post("/folderassist/validate", { path });
    if (data.valid) {
      status.innerHTML = `<span class="text-ok-300">Valid: ${esc(data.resolved_path)}</span>`;
      return true;
    }
    status.innerHTML = `<span class="text-crit-300">${esc(data.reason)}</span>`;
    return false;
  } catch (error) {
    status.innerHTML = `<span class="text-crit-300">${esc(error instanceof ApiError ? error.message : String(error))}</span>`;
    return false;
  }
}

async function runFolderAssist() {
  if (running) return;
  const model = $("fa-model").value;
  const path = $("fa-path").value.trim();
  const query = $("fa-query").value.trim();
  if (!model || !path || !query) return;

  running = true;
  $("fa-run").disabled = true;
  $("fa-cancel").hidden = false;
  $("fa-usage").hidden = true;
  $("fa-stages").hidden = false;
  setStage("collecting");
  let text = "";
  $("fa-answer").innerHTML = `<p class="text-ink-500 text-sm">Waiting for the model...</p>`;
  await startContextRun(model);

  activeController = new AbortController();
  activeRunId = crypto.randomUUID();
  try {
    await postStream(
      "/folderassist/run",
      { model, path, query, run_id: activeRunId },
      (event) => {
        if (event.type === "stage") {
          setStage(event.stage === "generating" ? "generating" : "tool_calling");
        } else if (event.type === "chunk") {
          if (!text) $("fa-answer").innerHTML = "";
          text += event.text;
          renderMarkdown(text);
          addLiveChars(event.text);
        } else if (event.type === "done") {
          setStage("done");
          if (event.truncated) renderTruncatedBanner(event.truncation_reason, event.truncation_hint);
          renderUsageTable(event.rows, event.usage);
          finishContextRun(event.usage?.total_tokens);
          loadSessionHistory();
        } else if (event.type === "error") {
          clearContextRun();
          renderRunError(event.error);
        }
      },
      { signal: activeController.signal }
    );
  } catch (error) {
    if (error?.name === "AbortError") {
      if (text) renderCancelledBanner();
      loadSessionHistory();
    } else {
      clearContextRun();
      renderRunError(error instanceof ApiError ? error : { code: "TRANSPORT", message: String(error) });
    }
  } finally {
    running = false;
    activeController = null;
    activeRunId = null;
    $("fa-run").disabled = false;
    $("fa-cancel").hidden = true;
  }
}

export async function initFolderAssist() {
  if (loaded) return;
  loaded = true;
  $("fa-run").disabled = true;
  await Promise.all([loadModels(), loadSessionHistory()]);
  $("fa-validate").addEventListener("click", validatePath);
  $("fa-run").addEventListener("click", async () => {
    if (!$("fa-query").value.trim()) return;
    if (!(await validatePath())) return;
    runFolderAssist();
  });
  $("fa-run").disabled = false;
  $("fa-cancel").addEventListener("click", () => {
    if (activeRunId) post("/folderassist/run/cancel", { run_id: activeRunId }).catch(() => {});
    activeController?.abort();
  });
  wireLoadControl({ selectId: "fa-model", ctxInputId: "fa-ctx-size", buttonId: "fa-model-load" });
}

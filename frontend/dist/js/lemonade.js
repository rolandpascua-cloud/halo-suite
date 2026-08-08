// Shared Lemonade model/context-size control: the header widget and both
// tabs' "Load" actions all go through here, so there is one source of truth
// for what is currently loaded rather than each tab tracking its own guess.

import { ApiError, get, post } from "./api.js";
import { esc, loadTone, meter, num } from "./fmt.js";

const $ = (id) => document.getElementById(id);

let loading = false;
let lastStatus = null;
const listeners = new Set();

/** The most recently known status (model, ctx_size, ...), or null before the
 * first refresh completes. Synchronous -- for callers (the per-tab context
 * meters) that need "whatever we currently know" without awaiting a fetch. */
export function getLastStatus() {
  return lastStatus;
}

export function onStatusChange(fn) {
  listeners.add(fn);
}

function notify(status) {
  lastStatus = status;
  for (const fn of listeners) fn(status);
}

function renderHeader(status) {
  const modelEl = $("lemonade-model");
  const ctxEl = $("lemonade-ctx");
  if (!modelEl) return;
  if (!status || !status.model) {
    modelEl.textContent = "no model loaded";
    ctxEl.textContent = "";
    return;
  }
  modelEl.textContent = status.model;
  ctxEl.textContent = status.ctx_size ? `ctx ${status.ctx_size.toLocaleString()}` : "ctx unknown";
}

function setLoadingUi(isLoading) {
  loading = isLoading;
  const bar = $("lemonade-progress");
  const label = $("lemonade-status-text");
  if (bar) bar.hidden = !isLoading;
  if (label) label.textContent = isLoading ? "loading…" : "";
  document.querySelectorAll("[data-lemonade-load]").forEach((btn) => {
    btn.disabled = isLoading;
  });
}

export async function refreshStatus() {
  try {
    const { data } = await get("/lemonade/status");
    renderHeader(data);
    notify(data);
    return data;
  } catch (error) {
    if (error instanceof ApiError) console.error("lemonade status failed:", error.message);
    return null;
  }
}

/** Unload whatever is loaded and load `modelName` at `ctxSize` (or the
 * server's default when omitted). Blocking: awaits the real result rather
 * than optimistically updating, since a load can fail (bad ctx_size for the
 * model's memory footprint) and the UI must reflect what actually happened. */
export async function loadModel(modelName, ctxSize, { onError } = {}) {
  if (loading || !modelName) return null;
  setLoadingUi(true);
  try {
    const { data } = await post("/lemonade/load", {
      model_name: modelName,
      ctx_size: ctxSize || null,
    });
    renderHeader(data);
    notify(data);
    return data;
  } catch (error) {
    const err = error instanceof ApiError ? error : { code: "TRANSPORT", message: String(error) };
    if (onError) onError(err);
    else console.error("model load failed:", err.message);
    return null;
  } finally {
    setLoadingUi(false);
  }
}

/** Wires a model <select> + ctx-size <input> + Load <button> triple, the
 * same pattern used identically in the Analysis and Prompt Lab tabs. */
export function wireLoadControl({ selectId, ctxInputId, buttonId }) {
  const btn = $(buttonId);
  if (!btn) return;
  btn.dataset.lemonadeLoad = "1";
  btn.addEventListener("click", async () => {
    const modelName = $(selectId)?.value;
    const ctxSize = parseInt($(ctxInputId)?.value, 10);
    if (!modelName) return;
    const original = btn.textContent;
    btn.textContent = "Loading…";
    await loadModel(modelName, Number.isFinite(ctxSize) && ctxSize > 0 ? ctxSize : null, {
      onError: (err) => {
        btn.title = `${err.code}: ${esc(err.message)}`;
      },
    });
    btn.textContent = original;
  });
}

// --- Context-usage meter: lives in the header, next to the model/ctx
// display, and updates LIVE while a run streams -- not just once at the end.
//
// This is the ctx_size that took effect at load time (see
// backend/lemonade/control.py's docstring for why that is NOT the same as
// the model's catalog-advertised max_context_window), read fresh at the
// start of a run rather than trusted from a stale cache.
//
// True token counts don't exist until the final `usage` field arrives with
// the "done" event -- there is no per-token count during streaming, only
// text. So while live, this shows an ESTIMATE (~4 chars/token, the same rule
// of thumb used throughout this app's own token-budget comments) and is
// labelled "~" to say so honestly; `finishContextRun` replaces it with the
// real number. The estimate can jump at that point -- it only ever counted
// this stage's own streamed text, not the tool-calling stage's prompt/
// completion tokens that the real total also includes -- and that jump is
// expected, not a bug to hide.

let liveState = null; // { estTokens, ctxSize, model, live }

function renderContextMeterEl() {
  const el = $("lemonade-context-meter");
  if (!el) return;
  if (!liveState || !liveState.ctxSize) {
    el.innerHTML = "";
    el.hidden = true;
    return;
  }
  el.hidden = false;
  const pct = (liveState.estTokens / liveState.ctxSize) * 100;
  const approx = liveState.live ? "~" : "";
  el.innerHTML = `
    <span class="tabular text-ink-500">${approx}${num(liveState.estTokens)}/${num(liveState.ctxSize)}</span>
    ${meter(pct, loadTone(pct))}
    <span class="tabular text-ink-500">${pct.toFixed(0)}%</span>`;
}

/** Call once, right when a run's request goes out. Seeds ctxSize from the
 * freshest available status (awaits one fetch, since a model may have just
 * been lazy-loaded for the first time and only now has a real ctx_size). */
export async function startContextRun(model) {
  const status = (await refreshStatus()) || lastStatus;
  liveState = { estTokens: 0, ctxSize: status?.ctx_size ?? null, model, live: true };
  renderContextMeterEl();
}

/** Call on every streamed chunk. Purely additive and synchronous -- no
 * network round trip per chunk, so this can't fall behind a fast stream. */
export function addLiveChars(text) {
  if (!liveState || !text) return;
  liveState.estTokens += Math.ceil(text.length / 4);
  renderContextMeterEl();
}

/** Call once a run finishes with a real total_tokens figure -- replaces the
 * estimate with ground truth and drops the "~" prefix. */
export function finishContextRun(totalTokens) {
  if (!liveState) return;
  if (typeof totalTokens === "number") liveState.estTokens = totalTokens;
  liveState.live = false;
  renderContextMeterEl();
}

/** Call when a run ends with nothing salvageable (a hard error before any
 * content streamed) -- there is nothing honest left to show. */
export function clearContextRun() {
  liveState = null;
  renderContextMeterEl();
}

export async function initLemonadeHeader() {
  await refreshStatus();
  // Cheap and infrequent -- this is global server state another browser tab
  // (or the Terminal's opencode session) can also change, so polling is the
  // only way this tab finds out.
  setInterval(refreshStatus, 10000);
}

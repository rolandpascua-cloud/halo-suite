// Entry point: wires tabs, registers pollers, boots the dashboard.

import { get } from "./api.js";
import { poller } from "./poller.js";
import * as panels from "./panels.js";
import { initAnalysis } from "./analysis.js";
import { initLemonadeHeader } from "./lemonade.js";
import { initPromptLab } from "./promptlab.js";
import { initRepoAudit } from "./repoaudit.js";
import { initFolderAssist } from "./folderassist.js";
import { initTerminal } from "./terminal.js";

const $ = (id) => document.getElementById(id);

// Pages whose content is fetched once on first visit rather than polled.
const lazyPages = {
  analysis: initAnalysis,
  promptlab: initPromptLab,
  repoaudit: initRepoAudit,
  folderassist: initFolderAssist,
  terminal: initTerminal,
};
const loaded = new Set();

function setConnection(state) {
  const el = $("conn");
  if (!el) return;
  const map = {
    live: ["badge badge-ok", "● live"],
    stale: ["badge badge-warn", "● reconnecting"],
    down: ["badge badge-crit", "● offline"],
  };
  const [cls, label] = map[state] || map.down;
  el.className = cls;
  el.textContent = label;
}

/** Wrap a fetch+render pair so a failure renders panel state, not a crash. */
function job(id, page, intervalMs, path, render, targetId) {
  return {
    id, page, intervalMs,
    run: async ({ force }) => {
      const { data } = await get(path, force ? { force: true } : {});
      render(data);
      panels.stamp();
      setConnection("live");
    },
    onError: (error, failures) => {
      panels.renderError(targetId, error);
      if (error.status !== 200) setConnection(failures >= 3 ? "down" : "stale");
    },
  };
}

function registerJobs() {
  // One round trip for the whole Overview grid -- see telemetry/all's
  // docstring for why it's this subset and not everything.
  poller.register({
    id: "overview-all",
    page: "overview",
    intervalMs: 2000,
    run: async ({ force }) => {
      const { data } = await get("/telemetry/all", force ? { force: true } : {});
      panels.host(data.host);
      panels.uma(data.uma);
      panels.gpu(data.gpu);
      panels.npu(data.npu);
      panels.stamp();
      setConnection("live");
    },
    onError: (error, failures) => {
      if (error.status !== 200) setConnection(failures >= 3 ? "down" : "stale");
    },
  });
}

function showPage(page) {
  document.querySelectorAll("section[data-page]").forEach((section) => {
    section.hidden = section.dataset.page !== page;
  });
  document.querySelectorAll(".tab").forEach((tab) => {
    const active = tab.dataset.page === page;
    tab.classList.toggle("tab-active", active);
    tab.setAttribute("aria-selected", String(active));
  });
  history.replaceState(null, "", `#${page}`);
  poller.setPage(page);

  if (lazyPages[page] && !loaded.has(page)) {
    loaded.add(page);
    lazyPages[page]().catch((error) => console.error(`${page} init failed`, error));
  }
}

async function loadHostname() {
  try {
    const { data } = await get("/telemetry/host/static");
    $("host-name").textContent = data.hostname || "";
  } catch {
    // non-essential chrome; leave blank on failure
  }
}

function main() {
  registerJobs();
  loadHostname();
  initLemonadeHeader();

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => showPage(tab.dataset.page));
  });

  $("refresh")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await poller.refreshNow(true);
    } finally {
      button.disabled = false;
    }
  });

  const initial = (location.hash || "#overview").slice(1);
  const known = [...document.querySelectorAll("section[data-page]")].map((s) => s.dataset.page);
  showPage(known.includes(initial) ? initial : "overview");
}

main();

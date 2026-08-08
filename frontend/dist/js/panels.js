// Overview panel renderers. Each takes fetched data and returns/injects HTML;
// none of them fetch, so they stay easy to reason about in isolation.
// Bound against the live shapes of GET /api/v1/telemetry/all, re-verified by
// hitting the real endpoint on this machine rather than assumed.

import { badge, bytes, duration, esc, kv, loadTone, meter, num, pct, text } from "./fmt.js";

const $ = (id) => document.getElementById(id);

function setBadge(id, tone, label) {
  const el = $(id);
  if (el) el.outerHTML = badge(tone, label).replace("<span", `<span id="${id}"`);
}

/** Render an ApiError as panel state rather than an error message. */
export function renderError(targetId, error) {
  const degraded = error.status === 200;
  const tone = degraded ? "warn" : "crit";
  const el = $(targetId);
  if (!el) return;
  el.innerHTML = `
    <div class="flex flex-col gap-2">
      <div>${badge(tone, error.code)}</div>
      <p class="text-sm text-ink-300">${esc(error.message)}</p>
      ${error.hint ? `<p class="text-xs text-ink-400">${esc(error.hint)}</p>` : ""}
    </div>`;
}

export function stamp() {
  const el = $("last-update");
  if (el) el.textContent = new Date().toLocaleTimeString(undefined, { hour12: false });
}

export function host(data) {
  const cpuTone = loadTone(data.cpu_percent);
  setBadge("cpu-badge", cpuTone, `${num(data.cpu_percent, "%", 0)}`);

  const mem = data.memory || {};
  const load = data.load || {};
  const temps = Object.entries(data.temperatures || {})
    .filter(([, v]) => v !== null && v !== undefined)
    .slice(0, 4);

  $("host-panel").innerHTML = `
    <div class="mb-3">
      ${meter(data.cpu_percent, cpuTone)}
      <div class="flex justify-between text-xs text-ink-400 mt-1">
        <span>${data.cpu_freq_mhz ? `${num(data.cpu_freq_mhz)} MHz` : ""}</span>
        <span>load ${num(load["1m"], "", 2)} / ${num(load["5m"], "", 2)} / ${num(load["15m"], "", 2)}</span>
      </div>
    </div>
    ${kv("Host RAM", `${bytes(mem.used)} / ${bytes(mem.total)} (${pct(mem.percent)})`)}
    ${kv("Disk /", data.disk_root ? `${pct(data.disk_root.percent)} used` : "—")}
    ${kv("Uptime", duration(data.uptime_s))}
    ${kv("Processes", num(data.processes))}
    ${kv("Battery", data.battery ? `${num(data.battery.percent, "%", 0)}${data.battery.plugged ? " (plugged)" : ""}` : "—")}
    ${temps.length
      ? `<div class="mt-2 pt-2 border-t border-ink-800/60">
          ${temps.map(([k, v]) => kv(k, `${num(v, "°C", 1)}`)).join("")}
        </div>`
      : ""}`;
}

export function uma(data) {
  const mem = data.memory || {};
  const primary = mem.primary || {};
  const secondary = mem.secondary || {};
  const tone = loadTone(primary.percent);
  setBadge("mem-badge", tone, pct(primary.percent));

  const verdictLabel = { capped_below_installed_ram: "capped below installed RAM", healthy: "healthy" }[data.verdict]
    || text(data.verdict);

  $("memory-panel").innerHTML = `
    <div class="mb-1 text-xs text-ink-400">${esc(primary.label || "Unified (GTT)")}</div>
    ${meter(primary.percent, tone)}
    <div class="text-sm text-ink-100 mt-1 mb-3">${bytes(primary.used)} / ${bytes(primary.total)}</div>
    ${kv("VRAM carveout", `${bytes(secondary.used)} / ${bytes(secondary.total)} (${pct(secondary.percent)})`)}
    ${kv("TTM limit", mem.ttm ? `${num(mem.ttm.limit_gb, " GB", 1)}` : "—")}
    ${kv("Headroom", data.headroom_gb !== undefined ? `${num(data.headroom_gb, " GB", 1)} unused` : "—")}
    ${kv("Status", verdictLabel)}
    ${data.suggestion
      ? `<div class="mt-2 pt-2 border-t border-ink-800/60">
          <div class="text-[0.68rem] uppercase tracking-wide text-ink-500 mb-1">Suggested GRUB append</div>
          <code class="text-xs bg-ink-950 border border-ink-700 rounded px-2 py-1 font-mono
                       text-ink-300 break-all block">${esc(data.suggestion.grub_cmdline_append)}</code>
        </div>`
      : ""}`;
}

export function gpu(data) {
  const tone = loadTone(data.gpu_percent);
  setBadge("gpu-badge", tone, `${num(data.gpu_percent, "%", 0)}`);

  $("gpu-panel").innerHTML = `
    ${meter(data.gpu_percent, tone)}
    <div class="mt-3">
      ${kv("Temperature", num(data.temperature_c, "°C", 0))}
      ${kv("Power", num(data.power_w, " W", 1))}
      ${kv("GTT used", `${bytes(data.gtt_used)} / ${bytes(data.gtt_total)}`)}
      ${kv("VRAM used", `${bytes(data.vram_used)} / ${bytes(data.vram_total)}`)}
    </div>`;
}

export function npu(data) {
  const tone = data.device_present && data.driver_loaded ? "ok" : "crit";
  setBadge("npu-badge", tone, data.device_present ? "present" : "absent");

  const xrt = data.xrt_examine || {};
  $("npu-panel").innerHTML = `
    ${kv("Device", data.device_path || "—")}
    ${kv("Driver", data.driver_loaded ? "loaded" : "not loaded")}
    ${kv("Permissions", data.permissions?.mode || "—")}
    ${kv("Memlock", data.memlock?.sufficient ? "sufficient" : "insufficient")}
    ${xrt.xrt_version
      ? `<div class="mt-2 pt-2 border-t border-ink-800/60">
          ${kv("XRT", xrt.xrt_version)}
          ${kv("NPU firmware", xrt.npu_firmware_version || "—")}
          ${kv("Power mode", xrt.power_mode || "—")}
        </div>`
      : ""}`;
}

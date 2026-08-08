// Embedded terminal: mints a single-use WS token, spawns opencode/aider/bash
// server-side, and bridges it through xterm.js.

import { ApiError, post } from "./api.js";
import { esc } from "./fmt.js";

let term = null;
let fitAddon = null;
let ws = null;
let resizeObserver = null;

function b64encode(str) {
  return btoa(String.fromCharCode(...new TextEncoder().encode(str)));
}

function b64decode(b64) {
  return new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)));
}

function banner(text) {
  return `\x1b[90m[halo-suite]\x1b[0m ${text}\r\n`;
}

function connect(container, statusEl) {
  const selectedModel = document.getElementById("model-select")?.value || null;

  post("/terminal/session", { model: selectedModel })
    .then(({ data }) => {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${scheme}://${location.host}/api/v1/terminal/ws?token=${encodeURIComponent(data.token)}`);

      ws.addEventListener("open", () => {
        statusEl.textContent = "connecting...";
      });

      ws.addEventListener("message", (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === "ready") {
          statusEl.textContent = `${msg.agent} → lemonade`;
          statusEl.className = "badge badge-ok";
          if (msg.fallback_reason) {
            term.write(banner(`falling back to ${msg.agent} (${msg.fallback_reason})`));
          } else {
            term.write(banner(`${msg.agent} ready, routed to the local Lemonade endpoint`));
          }
          fitAddon.fit();
          sendResize();
        } else if (msg.type === "data") {
          term.write(b64decode(msg.data));
        } else if (msg.type === "exit") {
          term.write(banner("session ended"));
          statusEl.textContent = "ended";
          statusEl.className = "badge badge-idle";
        }
      });

      ws.addEventListener("close", () => {
        statusEl.textContent = "disconnected";
        statusEl.className = "badge badge-crit";
        term.write(banner("connection closed. Click Reconnect to start a new session."));
      });

      ws.addEventListener("error", () => {
        statusEl.textContent = "error";
        statusEl.className = "badge badge-crit";
      });
    })
    .catch((error) => {
      const message = error instanceof ApiError ? error.message : String(error);
      term.write(banner(`failed to start terminal session: ${esc(message)}`));
      statusEl.textContent = "error";
      statusEl.className = "badge badge-crit";
    });
}

function sendResize() {
  if (ws && ws.readyState === WebSocket.OPEN && term) {
    ws.send(JSON.stringify({ type: "resize", rows: term.rows, cols: term.cols }));
  }
}

export async function initTerminal() {
  const panel = document.getElementById("terminal-panel");
  if (!panel) return;

  panel.innerHTML = `
    <div class="flex items-center gap-2 px-3 py-2 border-b border-ink-700">
      <span id="terminal-status" class="badge badge-idle">connecting...</span>
      <button id="terminal-reconnect" class="btn ml-auto text-xs">Reconnect</button>
    </div>
    <div id="terminal-xterm" style="height:22rem"></div>`;

  const statusEl = document.getElementById("terminal-status");
  const container = document.getElementById("terminal-xterm");

  term = new window.Terminal({
    convertEol: true,
    fontFamily: "ui-monospace, SF Mono, Menlo, monospace",
    fontSize: 13,
    theme: { background: "#0d1014", foreground: "#e8eaee" },
  });
  fitAddon = new window.FitAddon.FitAddon();
  term.loadAddon(fitAddon);
  term.open(container);
  fitAddon.fit();

  term.onData((data) => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "data", data: b64encode(data) }));
    }
  });

  // Debounced: a live drag-resize of the window fires many times a second,
  // and each one is both a layout reflow (fit()) and a message to the server.
  let resizeTimer = null;
  resizeObserver = new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      fitAddon.fit();
      sendResize();
    }, 150);
  });
  resizeObserver.observe(container);

  document.getElementById("terminal-reconnect").addEventListener("click", () => {
    if (ws) ws.close();
    term.reset();
    connect(container, statusEl);
  });

  connect(container, statusEl);
}

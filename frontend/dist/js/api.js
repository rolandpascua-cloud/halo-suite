// API wrapper: unwraps the standard envelope and routes writes through the
// CSRF header the backend requires.
// Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.

const BASE = "/api/v1";
const WRITE_HEADER = "X-Halo-Suite";

export class ApiError extends Error {
  constructor(payload, status) {
    super(payload?.message || "Request failed");
    this.code = payload?.code || "UNKNOWN";
    this.hint = payload?.hint || null;
    this.detail = payload?.detail || {};
    this.retryable = payload?.retryable ?? false;
    this.status = status;
  }
}

/** GET an endpoint. Returns {data, meta}.
 *
 *  Degraded-but-understood states (tool missing, daemon down) arrive as HTTP
 *  200 with ok:false; they still throw ApiError so a panel renders its reason,
 *  but they are distinguishable from transport failures by `status === 200`.
 */
export async function get(path, params = {}) {
  const url = new URL(BASE + path, window.location.origin);
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null) url.searchParams.set(k, v);
  });

  const response = await fetch(url, { headers: { Accept: "application/json" } });
  const payload = await response.json().catch(() => null);

  if (!payload) throw new ApiError({ message: `HTTP ${response.status}` }, response.status);
  if (!payload.ok) throw new ApiError(payload.error, response.status);
  return { data: payload.data, meta: payload.meta || {} };
}

/** POST a state-changing request that returns the standard JSON envelope. */
export async function post(path, body = null) {
  const response = await fetch(BASE + path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      [WRITE_HEADER]: "1", // required; also forces a cross-origin preflight
    },
    body: body === null ? null : JSON.stringify(body),
  });
  const payload = await response.json().catch(() => null);

  if (!payload) throw new ApiError({ message: `HTTP ${response.status}` }, response.status);
  if (!payload.ok) throw new ApiError(payload.error, response.status);
  return { data: payload.data, meta: payload.meta || {} };
}

/** POST that streams a Server-Sent-Events body back (the analysis run).
 *
 *  Not a native EventSource -- those can't POST or carry the CSRF header
 *  this write path requires (see backend/api/analysis.py's docstring).
 *  Frames are "data: <json>\n\n"; onEvent receives the parsed payload for
 *  each one as it arrives. Throws ApiError for a non-2xx before any frame.
 */
export async function postStream(path, body, onEvent, { signal } = {}) {
  const response = await fetch(BASE + path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      [WRITE_HEADER]: "1",
    },
    body: JSON.stringify(body),
    signal,
  });

  if (!response.ok || !response.body) {
    const payload = await response.json().catch(() => null);
    throw new ApiError(payload?.error || { message: `HTTP ${response.status}` }, response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sep;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const line = frame.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      const payload = JSON.parse(line.slice(6));
      onEvent(payload);
    }
  }
}

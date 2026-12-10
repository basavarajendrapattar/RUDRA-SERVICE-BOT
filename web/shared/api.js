// API client. Tokens live in sessionStorage (never in URLs); every call goes to /api/v1.
export class ApiError extends Error {
  constructor(status, body) { super(body?.error?.message || "Request failed"); this.status = status; this.code = body?.error?.code || "error"; this.requestId = body?.error?.request_id; }
}
const mem = {};
export const kv = {
  get(k) { try { return sessionStorage.getItem(k) ?? mem[k] ?? null; } catch { return mem[k] ?? null; } },
  set(k, v) { mem[k] = v; try { sessionStorage.setItem(k, v); } catch { /* storage unavailable: memory only */ } },
  del(k) { delete mem[k]; try { sessionStorage.removeItem(k); } catch { /* ignore */ } },
};
export function client(tokenKey, onAuthLost) {
  const hdr = (extra) => ({ ...(kv.get(tokenKey) ? { Authorization: "Bearer " + kv.get(tokenKey) } : {}), ...extra });
  async function call(method, path, body, opts = {}) {
    const res = await fetch("/api/v1" + path, { method, headers: hdr(body !== undefined && !opts.raw ? { "Content-Type": "application/json" } : {}), body: opts.raw ? body : body !== undefined ? JSON.stringify(body) : undefined });
    if (opts.blob) { if (!res.ok) throw new ApiError(res.status, await res.json().catch(() => null)); return res.blob(); }
    const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
    if (!res.ok) {
      if (res.status === 401 && onAuthLost && !opts.noAuthLost) onAuthLost();
      const e = new ApiError(res.status, data); e.retryAfter = Number(res.headers.get("retry-after")) || 0; throw e;
    }
    return data;
  }
  // Server-sent events over fetch so the Authorization header can be used (EventSource cannot set headers).
  async function stream(method, path, body, onEvent, signal) {
    const res = await fetch("/api/v1" + path, { method, signal, headers: hdr({ Accept: "text/event-stream", ...(body !== undefined ? { "Content-Type": "application/json" } : {}) }), body: body !== undefined ? JSON.stringify(body) : undefined });
    if (!res.ok) { if (res.status === 401 && onAuthLost) onAuthLost(); const e = new ApiError(res.status, await res.json().catch(() => null)); e.retryAfter = Number(res.headers.get("retry-after")) || 0; throw e; }
    const rd = res.body.getReader(), dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { done, value } = await rd.read(); if (done) return;
      buf += dec.decode(value, { stream: true });
      let i; while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        let ev = "message", data = "";
        for (const line of block.split("\n")) { if (line.startsWith("event:")) ev = line.slice(6).trim(); else if (line.startsWith("data:")) data += line.slice(5).trim(); }
        if (data) { try { onEvent(ev, JSON.parse(data)); } catch { /* ignore malformed frame */ } }
      }
    }
  }
  return { get: (p) => call("GET", p), post: (p, b) => call("POST", p, b ?? {}), put: (p, b) => call("PUT", p, b), patch: (p, b) => call("PATCH", p, b),
    upload: (p, file) => call("POST", p, file, { raw: true }), blob: (p) => call("GET", p, undefined, { blob: true }), call, stream };
}
export const publicApi = client("none");

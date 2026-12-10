import { client, kv, publicApi } from "/static/shared/api.js";
import { h, $, mount, icon, toast } from "/static/shared/dom.js";

const root = $("#app");
const TOK = "st";
let me = null, route = "overview", unsubscribe = [], navCounts = { waiting: 0, approvals: 0 }, live = null;
const api = client(TOK, () => { kv.del(TOK); me = null; login("Your session expired. Sign in again."); });
export const ctx = { api, can: (p) => !!me?.permissions.includes(p), get me() { return me; }, go, onLive: (fn) => { unsubscribe.push(fn); }, refreshCounts };

const VIEWS = [
  { id: "overview", label: "Overview", icon: "grid", perm: "conv:read", sec: "Operate" },
  { id: "inbox", label: "Conversations", icon: "inbox", perm: "conv:read", badge: "waiting" },
  { id: "approvals", label: "Approvals", icon: "check", perm: "action:read", badge: "approvals" },
  { id: "tickets", label: "Tickets", icon: "ticket", perm: "ticket:read" },
  { id: "customers", label: "Customers", icon: "users", perm: "cust:read" },
  { id: "analytics", label: "Analytics", icon: "chart", perm: "analytics:read", sec: "Insight" },
  { id: "knowledge", label: "Knowledge base", icon: "book", perm: "kb:read", sec: "Configure" },
  { id: "ai", label: "AI management", icon: "cpu", perm: "ai:read" },
  { id: "team", label: "Team & audit", icon: "shield", perm: "users:manage" },
];

async function boot() {
  if (kv.get(TOK)) { try { me = await api.get("/me"); if (me.kind !== "staff") throw 0; } catch { kv.del(TOK); me = null; } }
  if (me) return shell();
  if (new URLSearchParams(location.search).has("demo")) { const d = await publicApi.get("/demo").catch(() => ({})); if (d.enabled && (await demoSignIn(d.slug))) return; }
  login();
}
async function demoSignIn(slug) {
  try { const s = await publicApi.post(`/orgs/${encodeURIComponent(slug)}/demo-session`, { as: "staff" }); kv.set(TOK, s.token); me = await api.get("/me"); history.replaceState(null, "", "/console"); shell(); return true; }
  catch { return false; }
}
async function login(msg) {
  closeLive();
  const demo = await publicApi.get("/demo").catch(() => ({ enabled: false }));
  const slug = h("input", { class: "input lg", value: kv.get("slug") || (demo.enabled ? demo.slug : ""), autocomplete: "organization", autocapitalize: "none", spellcheck: "false", placeholder: "your-store" }), email = h("input", { class: "input lg", type: "email", autocomplete: "username", autocapitalize: "none" });
  const pw = h("input", { class: "input lg", type: "password", autocomplete: "current-password" }), err = h("p", { class: "err", role: "alert", id: "login-err" }, msg || "");
  const eye = h("button", { class: "btn ghost sm", type: "button", "aria-pressed": "false", onclick: () => { const show = pw.type === "password"; pw.type = show ? "text" : "password"; eye.textContent = show ? "Hide" : "Show"; eye.setAttribute("aria-pressed", String(show)); eye.setAttribute("aria-label", show ? "Hide password" : "Show password"); } }, "Show");
  mount(root, h("div", { class: "login" }, h("form", { class: "card", "aria-describedby": "login-err", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    try { const s = await publicApi.post(`/orgs/${encodeURIComponent(slug.value.trim().toLowerCase())}/login`, { email: email.value.trim(), password: pw.value });
      kv.set(TOK, s.token); kv.set("slug", slug.value.trim().toLowerCase()); me = await api.get("/me"); shell(); }
    catch (x) { err.textContent = x.status === 429 ? `Too many attempts. Try again in ${x.retryAfter || 60}s.` : x.status === 423 ? "Account temporarily locked after repeated failures." : x.status === 401 ? "Email, password or organisation is incorrect." : x.message; }
  } }, h("div", { class: "row" }, h("span", { class: "mark" }, "R"), h("strong", {}, "Rudra console")),
    h("div", {}, h("h1", {}, demo.enabled ? "Welcome" : "Sign in"), h("p", { class: "muted small" }, "Use the credentials for your organisation.")),
    demo.enabled && h("div", { class: "stack" }, h("p", { class: "demo-note" }, "Just reviewing? Open the demo with no account. It is read-only and uses a sample store."),
      h("button", { class: "btn primary lg", type: "button", onclick: async () => { if (!(await demoSignIn(demo.slug))) err.textContent = "The demo is unavailable right now."; } }, "Explore the demo (no login)"),
      h("div", { class: "sep" }, "or sign in with your team account")),
    h("div", { class: "field" }, h("label", {}, "Organisation"), slug), h("div", { class: "field" }, h("label", {}, "Email"), email), h("div", { class: "field" }, h("label", {}, "Password"), h("div", { class: "pwrow" }, pw, eye)),
    h("button", { class: demo.enabled ? "btn lg" : "btn primary lg", type: "submit" }, "Sign in"), err)));
  (demo.enabled ? $(".login .btn.primary") : email).focus();
}

function shell() {
  const allowed = VIEWS.filter((v) => ctx.can(v.perm));
  const nav = h("nav", { class: "nav", id: "nav", "aria-label": "Main" }, h("div", { class: "org" }, h("span", { class: "mark" }, me.org.name[0].toUpperCase()), h("span", { class: "trunc" }, me.org.name)),
    allowed.map((v) => [v.sec && h("div", { class: "sec" }, v.sec), h("a", { class: "lnk", href: "#/" + v.id, "data-id": v.id }, icon(v.icon), v.label, v.badge && h("span", { class: "cnt hidden", id: "cnt-" + v.badge }))]),
    h("div", { class: "me" }, h("div", {}, h("strong", {}, me.name), " · ", me.role), h("div", { class: "row" }, h("span", { class: "live off", id: "live", title: "Live updates" }), h("span", { id: "livetxt" }, "Connecting"),
      h("button", { class: "btn ghost sm right", onclick: signOut }, icon("logout"), "Sign out"))));
  mount(root, h("div", { class: "app" }, nav, h("div", { class: "content" }, h("div", { class: "topbar" }, h("button", { class: "btn ghost menu-btn", "aria-label": "Menu", onclick: () => nav.classList.toggle("open") }, icon("inbox")), h("h1", { id: "title" }), h("div", { class: "grow" }), h("div", { id: "actions", class: "row" })), h("main", { id: "view", class: "page" }))));
  window.onhashchange = render; render(); openLive(); refreshCounts();
}
function go(path) { location.hash = "#/" + path; }
async function render() {
  const [id, ...arg] = (location.hash.replace(/^#\//, "") || "overview").split("/");
  const v = VIEWS.find((x) => x.id === id && ctx.can(x.perm)) || VIEWS.find((x) => ctx.can(x.perm));
  route = v.id; unsubscribe = [];
  document.querySelectorAll(".nav a.lnk").forEach((a) => a.dataset.id === route ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  $("#nav")?.classList.remove("open");
  const view = $("#view"); view.classList.toggle("fill", route === "inbox"); $("#title").textContent = v.label; mount($("#actions")); mount(view, h("span", { class: "spin" }));
  try { const mod = await import(`/static/console/views/${route}.js`); await mod.default(view, { ...ctx, arg: arg.join("/"), setActions: (...k) => mount($("#actions"), ...k) }); }
  catch (e) { mount(view, h("div", { class: "empty" }, h("strong", {}, "Couldn't load this page"), e.message || String(e))); }
}
async function refreshCounts() {
  try {
    if (ctx.can("conv:read")) navCounts.waiting = (await api.get("/staff/conversations?status=waiting_human&per_page=1")).total;
    if (ctx.can("action:read")) navCounts.approvals = (await api.get("/staff/actions?status=pending_approval&per_page=1")).total;
  } catch { return; }
  for (const k of ["waiting", "approvals"]) { const el = $("#cnt-" + k); if (el) { el.textContent = navCounts[k]; el.classList.toggle("hidden", !navCounts[k]); } }
}
// Live updates: one org-wide event stream; views subscribe via ctx.onLive.
async function openLive() {
  closeLive(); live = new AbortController(); const sig = live.signal; let backoff = 1000;
  const dot = (on, t) => { $("#live")?.classList.toggle("off", !on); const e = $("#livetxt"); if (e) e.textContent = t; };
  while (!sig.aborted && me) {
    try {
      await api.stream("GET", "/staff/events", undefined, (ev, d) => {
        if (ev === "ready") { dot(true, "Live"); backoff = 1000; return; }
        if (["handoff", "action.pending", "conversation.created", "conversation.updated", "ticket.created"].includes(ev)) refreshCounts();
        if (ev === "handoff") toast("A customer is waiting for a human agent");
        unsubscribe.forEach((fn) => fn(ev, d));
      }, sig);
    } catch { /* reconnect below */ }
    if (sig.aborted) return; dot(false, "Reconnecting"); await new Promise((r) => setTimeout(r, backoff)); backoff = Math.min(backoff * 2, 15000);
  }
}
function closeLive() { if (live) { live.abort(); live = null; } }
function signOut() { api.post("/logout").catch(() => {}); closeLive(); kv.del(TOK); me = null; login(); }
boot();

import { h, mount, toast, when, label, formDialog } from "/static/shared/dom.js";
import { statusBadge, table, pager } from "./common.js";

export default async function (el, ctx) {
  let tab = "team", page = 1, filter = ""; const tabs = h("div", { class: "tabs" }), body = h("div");
  const paint = () => mount(tabs, [["team", "Team"], ...(ctx.can("audit:read") ? [["audit", "Audit log"]] : [])].map(([k, t]) => h("button", { class: "tab", "aria-selected": String(k === tab), onclick: () => { tab = k; paint(); show(); } }, t)));
  mount(el, tabs, h("div", { class: "card" }, body));
  async function show() { tab === "team" ? team() : audit(); }
  async function team() {
    const { items } = await ctx.api.get("/staff/users");
    ctx.setActions(h("button", { class: "btn primary", onclick: add }, "Add team member"));
    mount(body, table([{ h: "Name", r: (u) => h("strong", {}, u.name || "—") }, { h: "Email", r: (u) => u.email }, { h: "Role", r: (u) => label(u.role) }, { h: "Status", r: (u) => statusBadge(u.status === "active" ? "approved" : "rejected") && h("span", { class: "badge " + (u.status === "active" ? "ok" : "bad") }, label(u.status)) }, { h: "Last sign-in", r: (u) => (u.last_login ? when(u.last_login) : "Never") }], items, edit));
  }
  const roles = ["agent", "analyst", "admin", ...(ctx.me.role === "owner" ? ["owner"] : [])];
  async function add() {
    const v = await formDialog("Add team member", [{ name: "name", label: "Name", max: 120 }, { name: "email", label: "Email", type: "email" }, { name: "role", label: "Role", options: roles.map((r) => ({ value: r, label: label(r) })), value: "agent" }, { name: "password", label: "Temporary password", type: "password", hint: "At least 10 characters with an upper-case letter and a digit." }], "Add");
    if (!v) return; try { await ctx.api.post("/staff/users", v); toast("Team member added"); team(); } catch (e) { toast(e.message, true); }
  }
  async function edit(u) {
    const v = await formDialog("Edit " + (u.name || u.email), [{ name: "role", label: "Role", options: roles.map((r) => ({ value: r, label: label(r) })), value: u.role }, { name: "status", label: "Status", options: [{ value: "active", label: "Active" }, { value: "disabled", label: "Disabled (signs out immediately)" }], value: u.status }, { name: "password", label: "Reset password (optional)", type: "password" }]);
    if (!v) return; const body = { role: v.role, status: v.status }; if (v.password) body.password = v.password;
    try { await ctx.api.patch("/staff/users/" + u.id, body); toast("Updated"); team(); } catch (e) { toast(e.message, true); }
  }
  async function audit() {
    ctx.setActions();
    const r = await ctx.api.get(`/staff/audit?page=${page}&per_page=50${filter ? "&action=" + encodeURIComponent(filter) : ""}`);
    mount(body, h("div", { class: "fl bd" }, h("input", { class: "input", placeholder: "Filter by action, e.g. ai. or customer.", value: filter, "aria-label": "Filter audit log", onchange: (e) => { filter = e.target.value.trim(); page = 1; audit(); } })),
      table([{ h: "Time", r: (x) => when(x.at, false) }, { h: "Actor", r: (x) => h("span", { class: "mono small" }, `${x.role}:${String(x.actor).slice(-6)}`) }, { h: "Action", r: (x) => h("strong", {}, x.action) }, { h: "Resource", r: (x) => h("span", { class: "mono small" }, x.resource) }, { h: "Outcome", r: (x) => h("span", { class: "badge " + (x.outcome === "ok" || x.outcome === "approved" ? "ok" : "") }, x.outcome) }, { h: "Detail", r: (x) => h("span", { class: "xs muted" }, JSON.stringify(x.detail).slice(0, 90)) }], r.items), pager(r, (p) => { page = p; audit(); }));
  }
  paint(); await show();
}

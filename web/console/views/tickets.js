import { h, mount, toast, when, label, formDialog } from "/static/shared/dom.js";
import { statusBadge, pager, table, debounce, dueCell } from "./common.js";

export default async function (el, ctx) {
  const f = { q: "", status: "", priority: "", overdue: false, page: 1 }, canW = ctx.can("ticket:write");
  let team = ctx.can("users:manage") ? (await ctx.api.get("/staff/users")).items.filter((u) => u.status === "active") : [];
  const body = h("div"), opt = (arr, all) => [h("option", { value: "" }, all), ...arr.map((v) => h("option", { value: v }, label(v)))];
  mount(el, h("div", { class: "filters" }, h("input", { class: "input", type: "search", placeholder: "Search subject or #", "aria-label": "Search", oninput: debounce((e) => { f.q = e.target.value.trim(); f.page = 1; load(); }) }),
    h("select", { class: "select", "aria-label": "Status", onchange: (e) => { f.status = e.target.value; f.page = 1; load(); } }, opt(["open", "in_progress", "waiting_customer", "resolved", "closed"], "All statuses")),
    h("select", { class: "select", "aria-label": "Priority", onchange: (e) => { f.priority = e.target.value; f.page = 1; load(); } }, opt(["urgent", "high", "normal", "low"], "All priorities")),
    h("label", { class: "row small" }, h("input", { type: "checkbox", onchange: (e) => { f.overdue = e.target.checked; f.page = 1; load(); } }), "Overdue only"),
    canW && h("button", { class: "btn primary right", onclick: create }, "New ticket")), h("div", { class: "card" }, body));
  async function create() {
    const v = await formDialog("New ticket", [{ name: "subject", label: "Subject", max: 200 }, { name: "category", label: "Category", options: ["delivery", "damaged", "refund", "payment", "product", "account", "complaint", "other"] },
      { name: "priority", label: "Priority", options: ["low", "normal", "high", "urgent"], value: "normal" }, { name: "order_number", label: "Order number (optional)" }, { name: "description", label: "Details", long: true, max: 4000 }], "Create");
    if (!v || !v.subject.trim()) return;
    try { await ctx.api.post("/staff/tickets", { ...v, order_number: v.order_number.trim() || undefined }); toast("Ticket created"); load(); } catch (e) { toast(e.message, true); }
  }
  async function edit(t) {
    const full = await ctx.api.get("/staff/tickets/" + t.id);
    const v = await formDialog(`#${full.number} · ${full.subject}`, [{ name: "status", label: "Status", options: ["open", "in_progress", "waiting_customer", "resolved", "closed"], value: full.status }, { name: "priority", label: "Priority", options: ["low", "normal", "high", "urgent"], value: full.priority },
      { name: "assignee_id", label: "Assignee", options: [{ value: "", label: "Unassigned" }, ...team.map((u) => ({ value: u.id, label: u.name || u.email }))], value: full.assignee_id || "" }], canW ? "Save" : "Close");
    if (!v || !canW) return;
    try { await ctx.api.patch("/staff/tickets/" + t.id, { status: v.status, priority: v.priority, assignee_id: v.assignee_id || null }); toast("Ticket updated"); load(); } catch (e) { toast(e.message, true); }
  }
  async function load() {
    const qs = new URLSearchParams({ page: f.page, per_page: 25 }); if (f.q) qs.set("q", f.q); if (f.status) qs.set("status", f.status); if (f.priority) qs.set("priority", f.priority); if (f.overdue) qs.set("overdue", "1");
    const r = await ctx.api.get("/staff/tickets?" + qs);
    mount(body, r.items.length ? [table([{ h: "#", r: (t) => t.number, cls: "num" }, { h: "Subject", r: (t) => t.subject }, { h: "Customer", r: (t) => t.customer_name || "—" }, { h: "Category", r: (t) => label(t.category) },
      { h: "Priority", r: (t) => statusBadge(t.priority) }, { h: "Status", r: (t) => statusBadge(t.status) }, { h: "Due", r: dueCell }, { h: "Assignee", r: (t) => (team.find((u) => u.id === t.assignee_id)?.name || (t.assignee_id ? "Assigned" : "—")) }], r.items, edit),
      pager(r, (p) => { f.page = p; load(); })] : h("div", { class: "empty" }, h("strong", {}, "No tickets"), "Nothing matches these filters."));
  }
  await load(); ctx.onLive((ev) => (ev === "ticket.created" || ev === "ticket.updated") && load().catch(() => {}));
}

import { h, mount, toast, money, when, label, formDialog } from "/static/shared/dom.js";
import { statusBadge, pager } from "./common.js";

export default async function (el, ctx) {
  let status = "pending_approval", page = 1;
  const body = h("div"), sel = h("select", { class: "select", "aria-label": "Status", onchange: (e) => { status = e.target.value; page = 1; load(); } }, [["pending_approval", "Pending"], ["approved", "Approved"], ["rejected", "Rejected"], ["denied", "Denied by rules"], ["", "All"]].map(([v, t]) => h("option", { value: v }, t)));
  mount(el, h("div", { class: "filters" }, sel, h("span", { class: "muted small" }, "Refunds and cancellations outside your auto-approval rules wait here. Rules are configured under AI management.")), h("div", { class: "card" }, body));
  async function decide(a, approve) {
    const f = await formDialog(approve ? "Approve " + a.kind : "Decline " + a.kind, [{ name: "note", label: "Message to customer (optional)", long: true, max: 500 }], approve ? "Approve" : "Decline");
    if (!f) return;
    try { await ctx.api.post(`/staff/actions/${a.id}/decide`, { approve, note: f.note }); toast(approve ? "Approved" : "Declined"); load(); ctx.refreshCounts(); } catch (e) { toast(e.message, true); load(); }
  }
  async function load() {
    const r = await ctx.api.get(`/staff/actions?status=${status}&page=${page}&per_page=20`);
    mount(body, r.items.length ? [h("div", { class: "tbl-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["Request", "Order", "Amount", "Rule check", "Status", "When", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, r.items.map((a) => h("tr", {}, h("td", {}, h("strong", {}, label(a.kind)), a.reason && h("div", { class: "xs muted" }, a.reason)), h("td", { class: "mono" }, a.order_number), h("td", { class: "num" }, money(a.amount_cents)),
        h("td", {}, h("div", { class: "trace" }, a.trace.map((t) => h("div", { class: t.passed ? "ok" : "no" }, (t.passed ? "✓ " : "✗ ") + t.detail)))), h("td", {}, statusBadge(a.status)), h("td", { class: "small" }, when(a.created_at)),
        h("td", {}, a.status === "pending_approval" && ctx.can("action:decide") ? h("div", { class: "row" }, h("button", { class: "btn sm primary", onclick: () => decide(a, true) }, "Approve"), h("button", { class: "btn sm danger", onclick: () => decide(a, false) }, "Decline"))
          : a.conversation_id && h("a", { class: "small", href: "#/inbox/" + a.conversation_id }, "Conversation"))))))), pager(r, (p) => { page = p; load(); })]
      : h("div", { class: "empty" }, h("strong", {}, "Nothing here"), "No requests match this filter."));
  }
  await load(); ctx.onLive((ev) => ev === "action.pending" && load().catch(() => {}));
}

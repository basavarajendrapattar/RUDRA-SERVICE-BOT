import { h, mount, when, label, money } from "/static/shared/dom.js";
import { statusBadge, pager, table, debounce, dueCell } from "./common.js";

export default async function (el, ctx) {
  if (ctx.arg) return profile(el, ctx, ctx.arg);
  let q = "", page = 1; const body = h("div");
  mount(el, h("div", { class: "filters" }, h("input", { class: "input", type: "search", placeholder: "Search name or email", "aria-label": "Search customers", oninput: debounce((e) => { q = e.target.value.trim(); page = 1; load(); }) }),
    !ctx.can("cust:pii") && h("span", { class: "hint" }, "Contact details are masked for your role.")), h("div", { class: "card" }, body));
  async function load() {
    const r = await ctx.api.get(`/staff/customers?page=${page}&per_page=25${q ? "&q=" + encodeURIComponent(q) : ""}`);
    mount(body, r.items.length ? [table([{ h: "Name", r: (c) => h("strong", {}, c.name || "—") }, { h: "Email", r: (c) => c.email || "—" }, { h: "Phone", r: (c) => c.phone || "—" }, { h: "Since", r: (c) => when(c.created_at, false) }], r.items, (c) => ctx.go("customers/" + c.id)), pager(r, (p) => { page = p; load(); })]
      : h("div", { class: "empty" }, h("strong", {}, "No customers"), "Customers appear when your store data is imported or they verify in chat."));
  }
  await load();
}
async function profile(el, ctx, id) {
  const c = await ctx.api.get("/staff/customers/" + id);
  ctx.setActions(h("a", { class: "btn", href: "#/customers" }, "← All customers"));
  mount(el, h("div", { class: "cols2" }, h("div", { class: "col gap4" },
    h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, c.name || "Customer"), h("span", { class: "muted small" }, c.email), ctx.can("cust:pii") ? null : h("span", { class: "badge right" }, "Masked")), h("div", { class: "bd" }, h("dl", { class: "kv" }, h("dt", {}, "Phone"), h("dd", {}, c.phone || "—"), h("dt", {}, "Customer since"), h("dd", {}, when(c.created_at, false)), h("dt", {}, "Orders"), h("dd", {}, c.orders.length), h("dt", {}, "Conversations"), h("dd", {}, c.conversations.length), h("dt", {}, "Complaints"), h("dd", {}, c.complaints.length)))),
    h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Orders")), c.orders.length ? table([{ h: "Order", r: (o) => h("span", { class: "mono" }, o.number) }, { h: "Placed", r: (o) => when(o.placed_at, false) }, { h: "Status", r: (o) => label(o.status) }, { h: "Payment", r: (o) => label(o.payment_status) }, { h: "Total", r: (o) => money(o.total_cents, o.currency), cls: "num" }], c.orders) : h("div", { class: "empty" }, "No orders")),
    h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Support tickets")), c.tickets.length ? table([{ h: "#", r: (t) => t.number }, { h: "Subject", r: (t) => t.subject }, { h: "Category", r: (t) => label(t.category) }, { h: "Status", r: (t) => statusBadge(t.status) }, { h: "Due", r: dueCell }], c.tickets) : h("div", { class: "empty" }, "No tickets"))),
    h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Conversation history")), c.conversations.length ? table([{ h: "Subject", r: (x) => x.subject || label(x.topic || "conversation") }, { h: "Status", r: (x) => statusBadge(x.status) }, { h: "CSAT", r: (x) => x.csat || "—" }, { h: "Updated", r: (x) => when(x.updated_at) }], c.conversations, (x) => ctx.go("inbox/" + x.id)) : h("div", { class: "empty" }, "No conversations"))));
}

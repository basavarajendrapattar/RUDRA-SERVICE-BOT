import { h, mount, money, when, dur, pct, label } from "/static/shared/dom.js";
import { bars } from "/static/shared/charts.js";
import { statusBadge } from "./common.js";

export default async function (el, ctx) {
  const days = 30;
  async function load() {
    const o = await ctx.api.get(`/staff/overview?days=${days}`);
    const k = (l, v, d) => h("div", { class: "kpi" }, h("div", { class: "l" }, l), h("div", { class: "v" }, v), d && h("div", { class: "d" }, d));
    mount(el,
      h("div", { class: "kpis" }, k("Total conversations", o.total_conversations, `last ${days} days`), k("Active now", o.active_conversations, o.waiting_for_agent ? `${o.waiting_for_agent} waiting for an agent` : "none waiting"),
        k("Resolved", o.resolved_conversations), k("Unresolved with humans", o.unresolved_issues), k("Avg first response", dur(o.avg_response_time_ms)),
        k("Customer satisfaction", o.csat == null ? "—" : o.csat + " / 5", `${o.csat_responses} ratings`), k("AI resolution rate", pct(o.ai_resolution_rate), "resolved without a human"), k("Escalation rate", pct(o.human_escalation_rate), `${o.escalated} handed off`)),
      h("div", { class: "cols2" },
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Conversation volume"), h("span", { class: "muted small" }, `last ${days} days`)),
          h("div", { class: "bd" }, o.volume.length ? bars(o.volume, "conversations") : h("div", { class: "empty" }, "No conversations in this period"))),
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Needs attention")),
          h("div", { class: "bd col gap3" },
            h("div", { class: "row" }, h("span", { class: "grow" }, "Open tickets"), h("a", { href: "#/tickets" }, o.open_tickets)),
            h("div", { class: "row" }, h("span", { class: "grow" }, "Overdue tickets"), h("a", { href: "#/tickets", class: o.overdue_tickets ? "badge bad" : "" }, o.overdue_tickets)),
            h("div", { class: "row" }, h("span", { class: "grow" }, "Refund / cancel approvals"), h("a", { href: "#/approvals", class: o.pending_actions ? "badge warn" : "" }, o.pending_actions)))) ),
      h("div", { class: "cols2e" },
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Waiting for a human"), h("a", { class: "right small", href: "#/inbox" }, "Open inbox")),
          o.queue.length ? h("div", { class: "tbl-wrap" }, h("table", {}, h("tbody", {}, o.queue.map((c) => h("tr", { class: "click", onclick: () => ctx.go("inbox/" + c.id) }, h("td", {}, h("strong", {}, c.customer_name || "Guest"), h("div", { class: "xs muted trunc" }, c.last_message)), h("td", { class: "small" }, when(c.updated_at)))))))
            : h("div", { class: "empty" }, h("strong", {}, "Queue is clear"), "No customers are waiting.")),
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Pending approvals")),
          o.pending_approvals.length ? h("div", { class: "tbl-wrap" }, h("table", {}, h("tbody", {}, o.pending_approvals.map((a) => h("tr", { class: "click", onclick: () => ctx.go("approvals") }, h("td", {}, h("strong", {}, label(a.kind)), " · ", h("span", { class: "mono" }, a.order_number)), h("td", { class: "num" }, money(a.amount_cents)), h("td", { class: "small" }, when(a.created_at)))))))
            : h("div", { class: "empty" }, h("strong", {}, "Nothing to approve"), "Requests outside your auto-approval rules appear here."))));
  }
  await load();
  let t = null; ctx.onLive((ev) => { if (ev === "message" || ev === "action.pending" || ev === "handoff") { clearTimeout(t); t = setTimeout(() => load().catch(() => {}), 1500); } });
}

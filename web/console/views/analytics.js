import { h, mount, toast, pct, dur, label } from "/static/shared/dom.js";
import { bars, hbars } from "/static/shared/charts.js";
import { table } from "./common.js";

export default async function (el, ctx) {
  let days = 30; const body = h("div", { class: "col gap4" });
  const sel = h("select", { class: "select", "aria-label": "Period", onchange: (e) => { days = +e.target.value; load(); } }, [7, 30, 90].map((d) => h("option", { value: d, selected: d === 30 }, `Last ${d} days`)));
  async function dl(kind) {
    try { const b = await ctx.api.blob(`/staff/export/${kind}?days=${days}`); const a = h("a", { href: URL.createObjectURL(b), download: `${kind}-${days}d.csv` }); document.body.append(a); a.click(); a.remove(); }
    catch (e) { toast(e.status === 429 ? "Too many exports, wait a moment" : e.message, true); }
  }
  ctx.setActions(sel, h("button", { class: "btn", onclick: () => dl("conversations") }, "Export conversations"), h("button", { class: "btn", onclick: () => dl("tickets") }, "Export tickets"));
  mount(el, body);
  async function load() {
    const [vol, iss, ag, ai] = await Promise.all(["volume", "issues", "agents", "ai"].map((n) => ctx.api.get(`/staff/analytics/${n}?days=${days}`).then((r) => r.data)));
    const sat = vol.filter((v) => v.csat != null).map((v) => ({ day: v.day, csat: Math.round(v.csat * 100) / 100 }));
    mount(body,
      h("div", { class: "cols2e" },
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Conversation volume")), h("div", { class: "bd" }, vol.length ? bars(vol, "conversations") : h("div", { class: "empty" }, "No data in this period"))),
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Customer satisfaction trend"), h("span", { class: "muted small" }, "average rating per day")), h("div", { class: "bd" }, sat.length ? bars(sat, "csat", "day", { fmt: (v) => v + " / 5" }) : h("div", { class: "empty" }, "No ratings yet")))),
      h("div", { class: "cols2e" },
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Frequently reported issues")), h("div", { class: "bd" }, iss.topics.length ? hbars(iss.topics.map((t) => ({ ...t, topic: label(t.topic) })), "topic", "n") : h("div", { class: "empty" }, "No data"))),
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Ticket categories")), h("div", { class: "bd" }, iss.ticket_categories.length ? hbars(iss.ticket_categories.map((t) => ({ ...t, category: label(t.category) })), "category", "n") : h("div", { class: "empty" }, "No tickets")))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Products with the most complaints"), h("span", { class: "muted small" }, "tickets tied to an order containing the product")),
        iss.product_complaints.length ? table([{ h: "Product", r: (p) => p.product }, { h: "SKU", r: (p) => h("span", { class: "mono" }, p.sku) }, { h: "Complaint tickets", r: (p) => p.tickets, cls: "num" }], iss.product_complaints) : h("div", { class: "empty" }, "No product-linked complaints")),
      h("div", { class: "cols2e" },
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "AI performance")), h("div", { class: "bd" }, h("dl", { class: "kv" },
          h("dt", {}, "AI resolution rate"), h("dd", {}, pct(ai.ai_resolution_rate)), h("dt", {}, "Escalation rate"), h("dd", {}, pct(ai.human_escalation_rate)), h("dt", {}, "AI replies"), h("dd", {}, ai.ai_replies), h("dt", {}, "Grounded in knowledge base"), h("dd", {}, ai.kb_grounded_replies),
          h("dt", {}, "Replies blocked by fact-check"), h("dd", {}, ai.guard_rejections), h("dt", {}, "Helpful / not helpful"), h("dd", {}, `${ai.thumbs_up} / ${ai.thumbs_down}`), h("dt", {}, "Avg first response"), h("dd", {}, dur(ai.avg_response_time_ms))))),
        h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Agent performance")),
          ag.length ? table([{ h: "Agent", r: (a) => a.name || "—" }, { h: "Handled", r: (a) => a.conversations, cls: "num" }, { h: "Resolved", r: (a) => a.resolved, cls: "num" }, { h: "CSAT", r: (a) => (a.csat ? a.csat.toFixed(2) : "—"), cls: "num" }, { h: "Tickets open", r: (a) => a.tickets_open, cls: "num" }], ag) : h("div", { class: "empty" }, "No agents"))));
  }
  await load();
}

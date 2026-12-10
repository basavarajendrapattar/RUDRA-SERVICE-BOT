import { h, $, mount, icon, toast, when, label, money, confirmDialog } from "/static/shared/dom.js";
import { statusBadge, pager, debounce } from "./common.js";

export default async function (el, ctx) {
  let q = "", status = "", mine = false, page = 1, selected = ctx.arg || null, list = null, team = [];
  const canWrite = ctx.can("conv:write"), canAssign = ctx.can("conv:assign");
  if (canAssign && ctx.can("users:manage")) team = (await ctx.api.get("/staff/users")).items.filter((u) => u.status === "active" && u.role !== "analyst");
  const split = h("div", { class: "split" }), listCol = h("div", { class: "ilist" }), thread = h("div", { class: "thread" }), side = h("div", { class: "side" });
  mount(split, listCol, thread, side); mount(el, split);
  ctx.setActions(h("span", { class: "muted small" }, "Live"));

  const search = h("input", { class: "input", type: "search", placeholder: "Search messages, customers, IDs", "aria-label": "Search conversations", oninput: debounce((e) => { q = e.target.value.trim(); page = 1; loadList(); }) });
  const st = h("select", { class: "select", "aria-label": "Status", onchange: (e) => { status = e.target.value; page = 1; loadList(); } }, [["", "All statuses"], ["waiting_human", "Waiting for agent"], ["human", "With agent"], ["ai", "AI handling"], ["resolved", "Resolved"], ["closed", "Closed"]].map(([v, t]) => h("option", { value: v }, t)));
  const rows = h("div", { class: "rows" }), pg = h("div");
  mount(listCol, h("div", { class: "fl" }, search, h("div", { class: "row" }, st, h("label", { class: "row small" }, h("input", { type: "checkbox", onchange: (e) => { mine = e.target.checked; page = 1; loadList(); } }), "Mine"))), rows, pg);

  async function loadList() {
    const qs = new URLSearchParams({ page, per_page: 30 }); if (q) qs.set("q", q); if (status) qs.set("status", status); if (mine) qs.set("assignee", ctx.me.user_id);
    list = await ctx.api.get("/staff/conversations?" + qs);
    mount(rows, list.items.length ? list.items.map((c) => h("button", { class: "crow", "aria-current": String(c.id === selected), onclick: () => { selected = c.id; history.replaceState(null, "", "#/inbox/" + c.id); split.classList.add("open"); paintList(); openConv(); } },
      h("div", { class: "row" }, h("span", { class: "n grow trunc" }, c.customer_name || "Guest"), statusBadge(c.status)), h("div", { class: "p trunc" }, c.last_message || c.subject || ""), h("div", { class: "p" }, when(c.updated_at), c.assignee_id === ctx.me.user_id ? " · assigned to you" : c.assignee_id ? " · assigned" : ""))) : h("div", { class: "empty" }, h("strong", {}, "No conversations"), "Try clearing filters."));
    mount(pg, pager(list, (p) => { page = p; loadList(); }));
  }
  const paintList = () => rows.querySelectorAll(".crow").forEach((b, i) => b.setAttribute("aria-current", String(list.items[i].id === selected)));

  let detail = null;
  async function openConv() {
    if (!selected) return mount(thread, h("div", { class: "empty" }, h("strong", {}, "Select a conversation"), "Pick one from the list to read and respond."));
    try { detail = await ctx.api.get("/staff/conversations/" + selected); } catch (e) { return mount(thread, h("div", { class: "empty" }, e.message)); }
    paintThread(); paintSide();
  }
  function bubble(m) {
    const who = { customer: detail.customer?.name || "Customer", ai: "AI assistant", agent: "Agent", note: "Internal note", system: "" }[m.role];
    return h("div", { class: "bub " + m.role }, who && h("div", { class: "w" }, who, " · ", when(m.created_at, false)), h("div", { class: "b" }, m.meta?.attachment ? "📎 " + m.meta.attachment.name : m.text),
      m.role === "ai" && (m.meta?.guard_rejected || m.meta?.injection_flagged) && h("div", { class: "xs muted" }, m.meta.guard_rejected ? "Reply blocked by fact-check; fallback sent" : "Customer message flagged for prompt-injection patterns"));
  }
  function paintThread() {
    const c = detail.conversation, human = ["human", "waiting_human"].includes(c.status), mineConv = c.assignee_id === ctx.me.user_id, closed = ["resolved", "closed"].includes(c.status);
    const ta = h("textarea", { class: "textarea", placeholder: human ? "Reply to the customer…" : "Take over to reply, or leave an internal note", "aria-label": "Message", disabled: !canWrite });
    const act = async (fn, ok) => { try { await fn(); if (ok) toast(ok); await openConv(); loadList(); ctx.refreshCounts(); } catch (e) { toast(e.message, true); } };
    const reply = () => ta.value.trim() && act(async () => { await ctx.api.post(`/staff/conversations/${selected}/reply`, { text: ta.value.trim() }); });
    const noteBtn = () => ta.value.trim() && act(async () => { await ctx.api.post(`/staff/conversations/${selected}/notes`, { text: ta.value.trim() }); }, "Note added");
    mount(thread, h("div", { class: "tb" }, h("button", { class: "btn ghost menu-btn", onclick: () => split.classList.remove("open") }, "← Back"), h("strong", { class: "grow trunc" }, detail.customer?.name || "Guest"), statusBadge(c.status),
      canWrite && !closed && !mineConv && h("button", { class: "btn primary", onclick: () => act(() => ctx.api.post(`/staff/conversations/${selected}/takeover`), "You've taken over") }, icon("headset"), "Take over"),
      canWrite && !closed && human && mineConv && h("button", { class: "btn", onclick: () => act(() => ctx.api.post(`/staff/conversations/${selected}/release`), "Handed back to AI") }, "Hand back to AI"),
      canWrite && (closed ? h("button", { class: "btn", onclick: () => act(() => ctx.api.post(`/staff/conversations/${selected}/status`, { status: "ai" }), "Reopened") }, "Reopen")
        : h("button", { class: "btn", onclick: () => act(() => ctx.api.post(`/staff/conversations/${selected}/status`, { status: "resolved" }), "Marked resolved") }, icon("check"), "Resolve"))),
      h("div", { class: "ms", id: "ms", role: "log" }, detail.messages.map(bubble)),
      canWrite && h("div", { class: "cp" }, ta, h("div", { class: "row" }, h("span", { class: "hint grow" }, human ? "Replies are sent to the customer immediately." : "AI is handling this conversation."),
        h("button", { class: "btn", onclick: noteBtn }, "Add internal note"), h("button", { class: "btn primary", disabled: !human, title: human ? "" : "Take over first", onclick: reply }, icon("send"), "Send reply"))));
    const ms = $("#ms"); if (ms) ms.scrollTop = ms.scrollHeight;
    ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && human) reply(); });
  }
  function paintSide() {
    const c = detail.conversation, cu = detail.customer;
    mount(side,
      h("section", { class: "col" }, h("h3", {}, "Customer"), cu ? h("dl", { class: "kv" }, h("dt", {}, "Name"), h("dd", {}, cu.name || "—"), h("dt", {}, "Email"), h("dd", {}, cu.email || "—"), h("dt", {}, "Identity"), h("dd", {}, cu.verified ? h("span", { class: "badge ok" }, "Verified") : h("span", { class: "badge" }, "Guest")))
        : h("span", { class: "muted small" }, "—"), cu?.verified && ctx.can("cust:read") && h("a", { class: "small", href: "#/customers/" + cu.id }, "Open profile")),
      h("section", { class: "col" }, h("h3", {}, "Conversation"), h("dl", { class: "kv" }, h("dt", {}, "Started"), h("dd", {}, when(c.created_at, false)), h("dt", {}, "First reply"), h("dd", {}, c.first_response_ms == null ? "—" : Math.round(c.first_response_ms / 1000) + " s"),
        h("dt", {}, "CSAT"), h("dd", {}, c.csat ? c.csat + " / 5" : "—"), h("dt", {}, "Language"), h("dd", {}, c.language || "—")),
        canAssign && h("div", { class: "field" }, h("label", {}, "Assigned to"), h("select", { class: "select", onchange: async (e) => { try { await ctx.api.post(`/staff/conversations/${selected}/assign`, { assignee_id: e.target.value || null }); toast("Assignment updated"); openConv(); loadList(); } catch (x) { toast(x.message, true); } } },
          h("option", { value: "" }, "Unassigned"), team.map((u) => h("option", { value: u.id, selected: u.id === c.assignee_id }, u.name || u.email))))),
      detail.actions.length > 0 && h("section", { class: "col" }, h("h3", {}, "Actions requested"), detail.actions.map((a) => h("div", { class: "col" }, h("div", { class: "row" }, h("strong", {}, label(a.kind)), statusBadge(a.status), h("span", { class: "mono small right" }, a.order_number)),
        h("div", { class: "trace" }, (a.trace || []).map((t) => h("div", { class: t.passed ? "ok" : "no" }, (t.passed ? "✓ " : "✗ ") + t.detail))),
        a.status === "pending_approval" && ctx.can("action:decide") && h("a", { class: "small", href: "#/approvals" }, "Review in approvals")))),
      h("section", { class: "col" }, h("h3", {}, "Tickets"), detail.tickets.length ? detail.tickets.map((t) => h("div", { class: "row small" }, h("span", {}, "#" + t.number), h("span", { class: "grow trunc" }, t.subject), statusBadge(t.status))) : h("span", { class: "muted small" }, "None linked"),
        ctx.can("ticket:write") && h("button", { class: "btn sm", onclick: createTicket }, icon("plus"), "Create ticket")));
  }
  async function createTicket() {
    const { formDialog } = await import("/static/shared/dom.js");
    const f = await formDialog("Create ticket from conversation", [{ name: "subject", label: "Subject", max: 200 }, { name: "category", label: "Category", options: ["delivery", "damaged", "refund", "payment", "product", "account", "complaint", "other"] },
      { name: "priority", label: "Priority", options: ["low", "normal", "high", "urgent"], value: "normal" }, { name: "description", label: "Details", long: true, max: 4000 }], "Create");
    if (!f || !f.subject.trim()) return;
    try { await ctx.api.post("/staff/tickets", { ...f, customer_id: detail.conversation.customer_id || detail.customer?.id, conversation_id: selected }); toast("Ticket created"); openConv(); } catch (e) { toast(e.message, true); }
  }
  await loadList(); await openConv();
  let t = null; ctx.onLive((ev, d) => { if (["message", "conversation.created", "conversation.updated", "handoff"].includes(ev)) { clearTimeout(t); t = setTimeout(() => { loadList().catch(() => {}); if (selected && d.conversation_id === selected) openConv(); }, 400); } });
}

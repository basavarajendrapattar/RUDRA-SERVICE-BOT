import { client, kv, publicApi } from "/static/shared/api.js";
import { h, $, mount, icon, toast, money, when, label, confirmDialog } from "/static/shared/dom.js";

const slug = decodeURIComponent(location.pathname.split("/").filter(Boolean)[1] || "");
const TOK = "ct:" + slug;
const root = $("#app");
let org = null, me = null, convs = [], cur = null, view = "chat", busy = false, pendingStream = null, events = null;
const api = client(TOK, () => { kv.del(TOK); me = null; start(); });

async function start() {
  try { org = await publicApi.get(`/orgs/${encodeURIComponent(slug)}/public`); }
  catch { return mount(root, h("div", { class: "welcome" }, h("div", { class: "card" }, h("h1", {}, "Store not found"), h("p", { class: "muted" }, "Check the link you were given.")))); }
  document.title = org.name + " support";
  if (kv.get(TOK)) { try { me = await api.get("/me"); if (me.kind !== "customer") throw 0; } catch { kv.del(TOK); me = null; } }
  me ? shell() : welcome();
}

// ------------------------------------------------------------------ sign-in
async function welcome() {
  const err = h("p", { class: "err", role: "alert", id: "w-err" });
  const email = h("input", { class: "input lg", type: "email", autocomplete: "email", autocapitalize: "none", placeholder: "you@example.com" });
  const order = h("input", { class: "input lg", placeholder: "e.g. NW-10234", autocomplete: "off", autocapitalize: "characters" });
  const name = h("input", { class: "input lg", placeholder: "Optional", autocomplete: "name" });
  const demo = await publicApi.get("/demo").catch(() => ({ enabled: false }));
  const isDemo = demo.enabled && demo.slug === slug;
  async function go(guest, asDemo) {
    err.textContent = "";
    try {
      const body = guest ? { name: name.value.trim() || undefined } : { email: email.value.trim(), order_number: order.value.trim() };
      const s = asDemo ? await publicApi.post(`/orgs/${encodeURIComponent(slug)}/demo-session`, { as: "customer" }) : await publicApi.post(`/orgs/${encodeURIComponent(slug)}/customer-session`, body);
      kv.set(TOK, s.token); me = await api.get("/me"); shell();
    } catch (e) { err.textContent = e.status === 401 ? "We couldn't match that email and order number. Check them, or just start chatting as a guest." : e.status === 429 ? "Too many attempts. Please wait a moment and try again." : e.message; }
  }
  const start = h("button", { class: "btn primary lg", type: "button", onclick: () => go(true) }, "Start chatting");
  mount(root, h("main", { class: "welcome" }, h("div", { class: "card" },
    h("div", { class: "brand" }, h("span", { class: "mark", "aria-hidden": "true" }, org.name[0].toUpperCase()), org.name),
    h("div", {}, h("h1", {}, "How can we help?"), h("p", { class: "muted small" }, "Chat with our assistant. No account needed, and a person is always one click away.")),
    h("div", { class: "field" }, h("label", {}, "Your name"), name), start,
    isDemo && h("button", { class: "btn lg", type: "button", onclick: () => go(false, true) }, "Try with a sample customer (can see orders)"),
    h("div", { class: "sep" }, "have an order to ask about?"),
    h("form", { class: "stack", "aria-describedby": "w-err", onsubmit: (e) => { e.preventDefault(); go(false); } },
      h("div", { class: "field" }, h("label", {}, "Email on your order"), email), h("div", { class: "field" }, h("label", {}, "Order number"), order),
      h("button", { class: "btn lg", type: "submit" }, "Verify and continue"), err,
      h("p", { class: "hint" }, "Verifying lets the assistant look up your orders and shipments. Guests can still ask about policies and products.")))));
  start.focus();
}

// ------------------------------------------------------------------ shell
async function shell() {
  try { convs = (await api.get("/customer/conversations")).items; } catch { convs = []; }
  render();
  if (convs.length) openConv(convs[0].id); else newConv();
}
function render() {
  const rail = h("aside", { class: "rail", id: "rail" },
    h("div", { class: "top" }, h("span", { class: "mark" }, org.name[0].toUpperCase()), h("strong", { class: "grow trunc" }, org.name),
      h("button", { class: "btn sm", onclick: newConv, title: "Start a new conversation" }, icon("plus"), "New")),
    h("div", { class: "tabs", role: "tablist" }, ...[["chat", "Conversations"], ["orders", "Orders"], ["tickets", "Tickets"]].map(([k, t]) =>
      h("button", { class: "tab", role: "tab", "aria-selected": String(view === k), onclick: () => { view = k; render(); if (k !== "chat") showPanel(k); else if (cur) openConv(cur.id); } }, t))),
    h("div", { class: "list", id: "list" }, listItems()),
    h("div", { class: "foot" }, icon("user"), h("span", { class: "grow trunc" }, me.name || "Guest", me.verified ? " · verified" : " · guest"),
      h("button", { class: "btn ghost sm", onclick: signOut }, "Sign out")));
  mount(root, h("div", { class: "shell" }, rail, h("main", { class: "main", id: "main" })));
  if (view === "chat" && cur) paintChat();
}
function listItems() {
  if (view === "chat") return convs.length ? convs.map((c) => h("button", { class: "item", "aria-current": String(cur?.id === c.id), onclick: () => openConv(c.id) },
    h("div", { class: "t trunc" }, c.subject || (c.last_message || "").slice(0, 60) || "New conversation"), h("div", { class: "s" }, ({ ai: "With assistant", waiting_human: "Waiting for our team", human: "With our team" })[c.status] || label(c.status), " · ", when(c.updated_at)))) : h("div", { class: "empty" }, "No conversations yet");
  return h("div", { class: "empty small" }, view === "orders" ? "Your orders appear here." : "Your tickets appear here.");
}
function signOut() { api.post("/logout").catch(() => {}); closeEvents(); kv.del(TOK); me = null; cur = null; welcome(); }
function closeEvents() { if (events) { events.abort(); events = null; } }

// ------------------------------------------------------------------ chat
async function newConv() {
  try { const c = await api.post("/customer/conversations", {}); convs = (await api.get("/customer/conversations")).items; view = "chat"; render(); await openConv(c.id); }
  catch (e) { toast(e.message, true); }
}
let msgs = [];
async function openConv(id) {
  closeEvents(); view = "chat";
  try {
    const r = await api.get(`/customer/conversations/${id}/messages`);
    cur = r.conversation; msgs = r.messages;
  } catch (e) { return toast(e.message, true); }
  render(); document.getElementById("rail")?.classList.remove("open");
  const ctl = (events = new AbortController());
  api.stream("GET", `/customer/conversations/${id}/events`, undefined, (ev, d) => {
    if (ev === "message" && !busy && !msgs.some((m) => m.id === d.id)) { msgs.push(d); paintMsgs(); }   // while a reply is streaming, the stream delivers it
    if (ev === "status" && cur) { cur.status = d.status; cur.assigned = d.assigned; paintHeader(); }
  }, ctl.signal).catch(() => {});
}
function paintChat() {
  const main = $("#main");
  mount(main, h("div", { class: "bar", id: "bar" }), h("div", { id: "banner" }), h("div", { class: "msgs", id: "msgs", role: "log", "aria-live": "polite" }), composer());
  paintHeader(); paintMsgs();
}
function paintHeader() {
  const bar = $("#bar"); if (!bar) return;
  const human = ["waiting_human", "human"].includes(cur.status);
  mount(bar, h("button", { class: "btn ghost menu-btn", "aria-label": "Menu", onclick: () => $("#rail").classList.toggle("open") }, icon("inbox")),
    h("div", { class: "grow" }, h("strong", {}, "Rudra assistant"), h("div", { class: "xs muted" },
      cur.status === "waiting_human" ? "Waiting for a team member…" : cur.status === "human" ? "You're chatting with our team" : ["resolved", "closed"].includes(cur.status) ? "Conversation ended" : "Replies instantly · can look up orders")),
    !human && !["resolved", "closed"].includes(cur.status) && h("button", { class: "btn", onclick: askHuman }, icon("headset"), "Talk to a person"));
  const ban = $("#banner");
  if (ban) mount(ban, !me.verified && h("div", { class: "banner" }, icon("shield"), h("span", { class: "grow" }, "Verify your email and order number so I can look up your orders."), h("button", { class: "btn", onclick: verifyDialog }, "Verify")),
    cur.status === "waiting_human" && h("div", { class: "banner warn" }, icon("headset"), "A team member has been notified and will reply here. You can keep adding details."));
}
async function askHuman() {
  try { const r = await api.post(`/customer/conversations/${cur.id}/handoff`); cur.status = r.status; paintHeader(); msgs = (await api.get(`/customer/conversations/${cur.id}/messages`)).messages; paintMsgs(); }
  catch (e) { toast(e.message, true); }
}
function verifyDialog() {
  const email = h("input", { class: "input", type: "email" }), order = h("input", { class: "input" }), err = h("p", { class: "err" });
  const d = h("dialog", {}, h("form", { method: "dialog" }, h("div", { class: "hd" }, h("h2", {}, "Verify your identity")),
    h("div", { class: "bd col gap3" }, h("div", { class: "field" }, h("label", {}, "Email on your order"), email), h("div", { class: "field" }, h("label", {}, "Order number"), order), err),
    h("div", { class: "ft" }, h("button", { class: "btn", value: "no", formnovalidate: true }, "Cancel"), h("button", { class: "btn primary", value: "go" }, "Verify"))));
  d.addEventListener("close", async () => { d.remove(); });
  d.querySelector("form").addEventListener("submit", async (e) => {
    if (e.submitter?.value !== "go") return; e.preventDefault();
    try { await api.post("/customer/verify", { email: email.value.trim(), order_number: order.value.trim() }); me = await api.get("/me"); d.close(); toast("Verified"); paintHeader(); }
    catch (x) { err.textContent = x.status === 401 ? "That email and order number don't match." : x.message; }
  });
  document.body.append(d); d.showModal();
}
function msgView(m) {
  if (m.meta?.attachment) {
    const a = m.meta.attachment;
    return h("div", { class: "m " + m.role }, h("div", { class: "who" }, "You"), h("a", { class: "att", href: "#", onclick: (e) => { e.preventDefault(); openFile(a); } }, icon("file"), a.name));
  }
  const who = m.role === "customer" ? "You" : m.role === "agent" ? "Support team" : m.role === "ai" ? "Assistant" : "";
  const up = (v) => async (e) => {
    try { await api.post(`/customer/conversations/${cur.id}/messages/${m.id}/feedback`, { up: v }); e.currentTarget.parentNode.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === e.currentTarget))); }
    catch (x) { toast(x.message, true); }
  };
  return h("div", { class: "m " + m.role, "data-id": m.id }, who && h("div", { class: "who" }, who), h("div", { class: "body" }, m.text),
    m.role === "ai" && !m.meta?.greeting && h("div", { class: "meta" }, h("button", { class: "btn ghost", "aria-label": "Helpful", "aria-pressed": "false", onclick: up(true) }, icon("up")),
      h("button", { class: "btn ghost", "aria-label": "Not helpful", "aria-pressed": "false", onclick: up(false) }, icon("dn"))));
}
async function openFile(a) {
  try { const b = await api.blob(`/uploads/${a.id}`); window.open(URL.createObjectURL(b), "_blank", "noopener"); } catch (e) { toast(e.message, true); }
}
function paintMsgs(stream) {
  const box = $("#msgs"); if (!box) return;
  const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  const last = msgs.filter((m) => m.role === "ai" && !m.meta?.greeting).length;
  mount(box, h("div", { class: "thread" }, msgs.map(msgView), stream,
    ["resolved", "closed"].includes(cur.status) && !cur.csat && h("div", { class: "card bd col" }, h("strong", {}, "How was this conversation?"),
      h("div", { class: "csat" }, [1, 2, 3, 4, 5].map((n) => h("button", { "aria-label": n + " out of 5", onclick: () => rate(n) }, n))), h("span", { class: "hint" }, "1 = poor, 5 = excellent")),
    cur.csat && h("div", { class: "m system" }, h("div", { class: "body" }, "Thanks for your feedback"))));
  if (stick || stream) box.scrollTop = box.scrollHeight;
  const chips = $("#chips"); if (chips) chips.classList.toggle("hidden", msgs.length > 2);
}
async function rate(n) { try { await api.post(`/customer/conversations/${cur.id}/feedback`, { rating: n }); cur.csat = n; paintMsgs(); } catch (e) { toast(e.message, true); } }

function composer() {
  const ta = h("textarea", { rows: 1, placeholder: "Message " + org.name + "…", "aria-label": "Message", maxlength: 4000 });
  const fileIn = h("input", { type: "file", class: "hidden", accept: "image/png,image/jpeg,image/gif,image/webp,application/pdf", onchange: async () => {
    const f = fileIn.files[0]; if (!f) return; fileIn.value = "";
    if (f.size > 5_000_000) return toast("Files must be under 5 MB", true);
    try { await api.upload(`/customer/conversations/${cur.id}/uploads?filename=${encodeURIComponent(f.name)}`, f); msgs = (await api.get(`/customer/conversations/${cur.id}/messages`)).messages; paintMsgs(); }
    catch (e) { toast(e.message, true); } } });
  const send = h("button", { class: "btn primary", type: "submit", "aria-label": "Send" }, icon("send"));
  const submit = async () => { const text = ta.value.trim(); if (!text || busy) return; ta.value = ""; ta.style.height = "auto"; await sendText(text); };
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
  ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 140) + "px"; });
  const suggestions = me.verified ? ["Where is my order?", "I want to return an item", "What is your refund policy?", "Talk to a person"] : ["What is your refund policy?", "How long does shipping take?", "What payment methods do you accept?"];
  return h("div", { class: "composer" }, h("div", { class: "chips", id: "chips" }, suggestions.map((s) => h("button", { class: "chip", type: "button", onclick: () => (s === "Talk to a person" ? askHuman() : sendText(s)) }, s))),
    h("div", { class: "box" }, h("form", { onsubmit: (e) => { e.preventDefault(); submit(); } }, h("button", { class: "btn ghost", type: "button", "aria-label": "Attach a file", onclick: () => fileIn.click() }, icon("paperclip")), fileIn, ta, send),
      h("p", { class: "note" }, "AI can make mistakes. For refunds and cancellations we always confirm with you first.")));
}
async function sendText(text) {
  if (busy || !cur) return; busy = true;
  const typing = h("div", { class: "typing" }, h("span", { class: "spin" }), h("span", { id: "tstat" }, "Thinking…"));
  const live = h("div", { class: "m ai" }, h("div", { class: "who" }, "Assistant"), h("div", { class: "body", id: "livebody" }));
  let acc = "", mine = null;
  msgs.push({ id: "tmp", role: "customer", text, meta: {} }); paintMsgs(typing);
  try {
    await api.stream("POST", `/customer/conversations/${cur.id}/messages`, { text }, (ev, d) => {
      if (ev === "message" && d.role === "customer") { mine = d; const i = msgs.findIndex((m) => m.id === "tmp"); if (i >= 0) msgs[i] = d; else if (!msgs.some((m) => m.id === d.id)) msgs.push(d); }
      else if (ev === "status") { const s = $("#tstat"); if (s) s.textContent = ({ lookup_order: "Looking up your order…", track_shipment: "Checking shipment…", search_products: "Searching products…", kb_search: "Checking our policies…" })[d.tool] || "Working on it…"; }
      else if (ev === "token") { acc += d.text; const b = $("#livebody"); if (b) b.textContent = acc; else paintMsgs(live); const lb = $("#livebody"); if (lb) lb.textContent = acc; const box = $("#msgs"); if (box) box.scrollTop = box.scrollHeight; }
      else if (ev === "final") { if (!msgs.some((m) => m.id === d.id)) msgs.push(d); }
      else if (ev === "done") { if (d.handoff) { cur.status = "waiting_human"; paintHeader(); } }
      else if (ev === "error") throw new Error(d.message);
    });
    if (cur.status === "resolved" || cur.status === "closed") cur.status = "ai";
  } catch (e) {
    toast(e.status === 429 ? `You're sending messages too quickly. Try again in ${e.retryAfter || 5}s.` : "Message not delivered: " + e.message, true);
    msgs = (await api.get(`/customer/conversations/${cur.id}/messages`).catch(() => ({ messages: msgs }))).messages;
  }
  busy = false; paintMsgs();
  api.get("/customer/conversations").then((r) => { convs = r.items; const l = $("#list"); if (l && view === "chat") mount(l, listItems()); }).catch(() => {});
}

// ------------------------------------------------------------------ orders & tickets
async function showPanel(kind) {
  closeEvents();
  const main = $("#main"); mount(main, h("div", { class: "bar" }, h("button", { class: "btn ghost menu-btn", onclick: () => $("#rail").classList.toggle("open") }, icon("inbox")), h("strong", {}, kind === "orders" ? "Your orders" : "Support tickets")),
    h("div", { class: "panel", id: "panel" }, h("span", { class: "spin" })));
  const p = $("#panel");
  try { kind === "orders" ? await ordersView(p) : await ticketsView(p); } catch (e) {
    mount(p, e.code === "verification_required" ? h("div", { class: "empty" }, h("strong", {}, "Verify to see your orders"), h("button", { class: "btn primary", onclick: verifyDialog }, "Verify identity")) : h("div", { class: "empty" }, e.message));
  }
}
async function ordersView(p) {
  const { items } = await api.get("/customer/orders");
  if (!items.length) return mount(p, h("div", { class: "empty" }, h("strong", {}, "No orders found"), "Orders linked to your email will appear here."));
  mount(p, h("div", { class: "card tbl-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["Order", "Placed", "Status", "Total"].map((x) => h("th", {}, x)))),
    h("tbody", {}, items.map((o) => h("tr", { class: "click", tabindex: 0, onclick: () => orderDetail(p, o.number), onkeydown: (e) => e.key === "Enter" && orderDetail(p, o.number) },
      h("td", { class: "mono" }, o.number), h("td", {}, when(o.placed_at, false)), h("td", {}, h("span", { class: "badge " + (o.status === "delivered" ? "ok" : o.status === "cancelled" ? "bad" : "info") }, label(o.status))), h("td", { class: "num" }, money(o.total_cents, o.currency))))))));
}
async function orderDetail(p, number) {
  const o = await api.get(`/customer/orders/${encodeURIComponent(number)}`);
  mount(p, h("div", {}, h("button", { class: "btn ghost sm", onclick: () => ordersView(p) }, "← All orders")),
    h("div", { class: "card" }, h("div", { class: "hd" }, h("strong", { class: "mono" }, o.number), h("span", { class: "badge info" }, label(o.status)), h("span", { class: "badge" }, "Payment: " + label(o.payment_status)),
      h("button", { class: "btn sm right", onclick: () => { view = "chat"; render(); sendText(`Where is my order ${o.number}?`); } }, "Ask the assistant")),
      h("div", { class: "bd col" }, o.items.map((i) => h("div", { class: "row" }, h("span", { class: "grow" }, i.qty + " × " + i.name), h("span", { class: "num" }, money(i.price_cents * i.qty, o.currency)))),
        h("div", { class: "row" }, h("strong", { class: "grow" }, "Total"), h("strong", { class: "num" }, money(o.total_cents, o.currency))))),
    o.shipment ? h("div", { class: "card" }, h("div", { class: "hd" }, h("strong", {}, "Shipment"), h("span", { class: "muted small" }, [o.shipment.carrier, o.shipment.tracking_no].filter(Boolean).join(" · ")), o.shipment.eta && h("span", { class: "badge right" }, "ETA " + o.shipment.eta)),
      h("div", { class: "bd" }, h("ul", { class: "timeline" }, [...(o.shipment.events || [])].reverse().map((e) => h("li", {}, h("div", {}, e.status || e.description || ""), h("div", { class: "xs muted" }, [e.location, e.at && when(e.at, false)].filter(Boolean).join(" · "))))))) : h("p", { class: "muted small" }, "No shipment details yet."));
}
async function ticketsView(p) {
  const { items } = await api.get("/customer/tickets");
  mount(p, h("div", { class: "row" }, h("p", { class: "muted small grow" }, "Tickets are tracked by our team until resolved."), h("button", { class: "btn primary", onclick: () => ticketDialog(p) }, icon("plus"), "New ticket")),
    items.length ? h("div", { class: "card tbl-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["#", "Subject", "Category", "Status", "Due"].map((x) => h("th", {}, x)))),
      h("tbody", {}, items.map((t) => h("tr", {}, h("td", { class: "num" }, "#" + t.number), h("td", {}, t.subject), h("td", {}, label(t.category)), h("td", {}, h("span", { class: "badge " + (["resolved", "closed"].includes(t.status) ? "ok" : "info") }, label(t.status))), h("td", { class: "small" }, when(t.due_at, false))))))) : h("div", { class: "empty" }, h("strong", {}, "No tickets"), "Create one if you need follow-up from our team."));
}
async function ticketDialog(p) {
  const cats = ["delivery", "damaged", "refund", "payment", "product", "account", "complaint", "other"];
  const subj = h("input", { class: "input", maxlength: 200 }), cat = h("select", { class: "select" }, cats.map((c) => h("option", { value: c }, label(c)))), desc = h("textarea", { class: "textarea", maxlength: 4000 }), ord = h("input", { class: "input", placeholder: "Optional" }), err = h("p", { class: "err" });
  const d = h("dialog", {}, h("form", { method: "dialog" }, h("div", { class: "hd" }, h("h2", {}, "New support ticket")),
    h("div", { class: "bd col gap3" }, h("div", { class: "field" }, h("label", {}, "Subject"), subj), h("div", { class: "field" }, h("label", {}, "Category"), cat), h("div", { class: "field" }, h("label", {}, "Details"), desc),
      me.verified && h("div", { class: "field" }, h("label", {}, "Order number"), ord), err),
    h("div", { class: "ft" }, h("button", { class: "btn", value: "no", formnovalidate: true }, "Cancel"), h("button", { class: "btn primary", value: "go" }, "Create ticket"))));
  d.addEventListener("close", () => d.remove());
  d.querySelector("form").addEventListener("submit", async (e) => {
    if (e.submitter?.value !== "go") return; e.preventDefault();
    try { await api.post("/customer/tickets", { subject: subj.value, category: cat.value, description: desc.value, order_number: ord.value.trim() || undefined }); d.close(); toast("Ticket created"); ticketsView(p); }
    catch (x) { err.textContent = x.message; }
  });
  document.body.append(d); d.showModal();
}

start();

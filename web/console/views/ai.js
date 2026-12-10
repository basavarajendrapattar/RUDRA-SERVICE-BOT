import { h, mount, toast, when, label, money, formDialog, confirmDialog } from "/static/shared/dom.js";
import { bars } from "/static/shared/charts.js";
import { table, statusBadge } from "./common.js";

export default async function (el, ctx) {
  const canW = ctx.can("ai:write"); let tab = "config", cfg = null;
  const tabs = h("div", { class: "tabs", role: "tablist" }), body = h("div", { class: "col gap4" });
  mount(el, tabs, body);
  const TABS = [["config", "Model & behaviour"], ["rules", "Business rules"], ["usage", "Usage"], ["quality", "Feedback & errors"], ...(canW ? [["versions", "Versions"]] : [])];
  const paintTabs = () => mount(tabs, TABS.map(([k, t]) => h("button", { class: "tab", role: "tab", "aria-selected": String(k === tab), onclick: () => { tab = k; paintTabs(); show(); } }, t)));
  const field = (l, input, hint) => h("div", { class: "field" }, h("label", {}, l), input, hint && h("span", { class: "hint" }, hint));
  const inp = (v, o = {}) => h("input", { class: "input", value: v ?? "", disabled: !canW, ...o });
  const chk = (v, text) => h("label", { class: "row small" }, h("input", { type: "checkbox", checked: v ? true : null, disabled: !canW }), text);
  async function save(patch, note) { try { cfg = await ctx.api.put("/staff/ai/config", { ...patch, note }); toast(`Saved as version ${cfg.version}`); show(); } catch (e) { toast(e.message, true); } }

  async function show() {
    if (tab === "config") return config();
    if (tab === "rules") return rules();
    if (tab === "usage") return usage();
    if (tab === "quality") return quality();
    return versions();
  }
  async function config() {
    cfg = await ctx.api.get("/staff/ai/config");
    const m = cfg.model, b = cfg.behaviour, r = cfg.retrieval;
    const prov = h("select", { class: "select", disabled: !canW }, ["offline", "anthropic"].map((p) => h("option", { value: p, selected: p === m.provider }, p === "offline" ? "Offline (rules-based, no API)" : "Anthropic Claude")));
    const name = inp(m.name), temp = inp(m.temperature, { type: "number", step: "0.1", min: 0, max: 1 }), maxt = inp(m.max_tokens, { type: "number", min: 1, max: 4096 });
    const tone = h("select", { class: "select", disabled: !canW }, ["friendly", "formal", "concise", "empathetic"].map((t) => h("option", { value: t, selected: t === cfg.tone }, label(t))));
    const prompt = h("textarea", { class: "textarea", rows: 7, disabled: !canW || cfg.system_prompt === undefined }, cfg.system_prompt ?? "Restricted: only administrators can view the system prompt.");
    const greet = inp(b.greeting), kw = inp(b.handoff_keywords.join(", ")), maxc = inp(b.max_clarifications, { type: "number", min: 0 }), maxf = inp(b.max_failed_answers, { type: "number", min: 1 });
    const neg = chk(b.handoff_on_negative, "Escalate to a human when the customer is clearly frustrated");
    const topk = inp(r.top_k, { type: "number", min: 1, max: 10 }), mins = inp(r.min_score, { type: "number", step: "0.1", min: 0, max: 1 }), chunk = inp(r.chunk_words, { type: "number", min: 30, max: 400 });
    const key = h("input", { class: "input", type: "password", placeholder: cfg.api_key_set ? "•••••••• (saved, enter a new key to replace)" : "sk-ant-…", autocomplete: "off", disabled: !canW });
    mount(body,
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Model"), h("span", { class: "badge right" }, "Config v" + cfg.version)), h("div", { class: "bd col gap3" },
        h("div", { class: "cols2e" }, field("Provider", prov), field("Model name", name)), h("div", { class: "cols2e" }, field("Temperature", temp, "0 = most consistent"), field("Max response tokens", maxt)),
        field("Anthropic API key", key, "Stored encrypted and never shown again. Required before selecting Anthropic."),
        h("p", { class: "hint" }, "The offline provider answers using your knowledge base and live order data without calling an external model. Every provider's replies go through the same fact-check and rules."))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "System prompt and tone")), h("div", { class: "bd col gap3" }, field("Instructions", prompt, "Use {org_name} for your store name. The assistant cannot be configured to skip business rules or fact-checks."), field("Tone", tone))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Behaviour")), h("div", { class: "bd col gap3" }, field("Greeting", greet), field("Human hand-off keywords", kw, "Comma separated"), h("div", { class: "cols2e" }, field("Max clarifying questions", maxc), field("Hand off after unanswered questions", maxf)), neg)),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Retrieval")), h("div", { class: "bd cols2e" }, field("Passages per answer", topk), field("Minimum relevance", mins, "0 to 1: share of your question's key terms a passage must contain. Below this the assistant says it doesn't know"), field("Passage size (words)", chunk, "Applies on next publish"))),
      canW && h("div", { class: "row" }, h("button", { class: "btn primary", onclick: async () => {
        try {
          if (key.value.trim()) { await ctx.api.put("/staff/ai/secret", { anthropic_api_key: key.value.trim() }); key.value = ""; }
          const patch = { model: { provider: prov.value, name: name.value.trim(), temperature: +temp.value, max_tokens: +maxt.value }, tone: tone.value, retrieval: { top_k: +topk.value, min_score: +mins.value, chunk_words: +chunk.value },
            behaviour: { greeting: greet.value, handoff_keywords: kw.value.split(",").map((s) => s.trim()).filter(Boolean), max_clarifications: +maxc.value, max_failed_answers: +maxf.value, handoff_on_negative: neg.querySelector("input").checked } };
          if (cfg.system_prompt !== undefined) patch.system_prompt = prompt.value;
          await save(patch, "Updated from console");
        } catch (e) { toast(e.message, true); }
      } }, "Save changes"), h("span", { class: "hint" }, "Each save creates a version you can roll back to.")));
  }
  async function rules() {
    cfg = await ctx.api.get("/staff/ai/config"); const r = cfg.rules, sla = r.sla_hours;
    const win = inp(r.return_window_days, { type: "number", min: 0 }), lim = inp(r.refund_auto_limit_cents / 100, { type: "number", min: 0 });
    const out = h("select", { class: "select", disabled: !canW }, [["review", "Send to a human for approval"], ["deny", "Decline automatically"]].map(([v, t]) => h("option", { value: v, selected: v === r.outside_window }, t)));
    const canc = chk(r.cancel_auto, "Approve eligible cancellations automatically"), ver = chk(r.require_verified_for_orders, "Require identity verification before sharing order details");
    const slaIn = Object.fromEntries(["urgent", "high", "normal", "low"].map((k) => [k, inp(sla[k], { type: "number", min: 1 })]));
    mount(body, h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Refunds, returns and cancellations"), h("span", { class: "muted small" }, "enforced by the platform, never by the model")), h("div", { class: "bd col gap3" },
      h("div", { class: "cols2e" }, field("Return window (days after delivery)", win), field("Auto-approve refunds up to (₹)", lim, "Larger amounts wait for a human")), field("Requests outside the return window", out), canc, ver)),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Ticket deadlines (SLA)")), h("div", { class: "bd cols2e" }, Object.entries(slaIn).map(([k, i]) => field(label(k) + " priority (hours)", i)))),
      canW && h("div", { class: "row" }, h("button", { class: "btn primary", onclick: () => save({ rules: { ...r, return_window_days: +win.value, refund_auto_limit_cents: Math.round(+lim.value * 100), outside_window: out.value, cancel_auto: canc.querySelector("input").checked, require_verified_for_orders: ver.querySelector("input").checked, sla_hours: Object.fromEntries(Object.entries(slaIn).map(([k, i]) => [k, +i.value])) } }, "Business rules updated") }, "Save rules")));
  }
  async function usage() {
    const u = await ctx.api.get("/staff/ai/usage?days=30");
    const k = (l, v) => h("div", { class: "kpi" }, h("div", { class: "l" }, l), h("div", { class: "v" }, v));
    mount(body, h("div", { class: "kpis" }, k("Model calls", u.calls), k("Input tokens", u.input_tokens.toLocaleString()), k("Output tokens", u.output_tokens.toLocaleString()), k("Avg latency", u.avg_latency_ms + " ms"), k("Errors", u.errors)),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Tokens per day")), h("div", { class: "bd" }, u.daily.length ? bars(u.daily, "tokens", "day", { fmt: (v) => v.toLocaleString() }) : h("div", { class: "empty" }, "No usage yet"))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "By model")), u.by_model.length ? table([{ h: "Provider", r: (x) => x.provider }, { h: "Model", r: (x) => x.model }, { h: "Calls", r: (x) => x.calls, cls: "num" }, { h: "Input", r: (x) => x.input_tokens.toLocaleString(), cls: "num" }, { h: "Output", r: (x) => x.output_tokens.toLocaleString(), cls: "num" }, { h: "Errors", r: (x) => x.errors, cls: "num" }], u.by_model) : h("div", { class: "empty" }, "No data")));
  }
  async function quality() {
    const [f, e] = await Promise.all([ctx.api.get("/staff/ai/feedback"), ctx.api.get("/staff/ai/errors")]);
    mount(body, h("div", { class: "kpis" }, h("div", { class: "kpi" }, h("div", { class: "l" }, "Helpful"), h("div", { class: "v" }, f.thumbs_up)), h("div", { class: "kpi" }, h("div", { class: "l" }, "Not helpful"), h("div", { class: "v" }, f.thumbs_down)), h("div", { class: "kpi" }, h("div", { class: "l" }, "Avg CSAT"), h("div", { class: "v" }, f.csat ?? "—"))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Recent customer feedback")), f.items.length ? table([{ h: "Type", r: (x) => (x.kind === "csat" ? "Rating " + x.rating + "/5" : x.rating > 0 ? "👍 Helpful" : "👎 Not helpful") }, { h: "Reply / comment", r: (x) => h("span", { class: "small" }, (x.message_text || x.comment || "—").slice(0, 140)) }, { h: "When", r: (x) => when(x.created_at) }, { h: "", r: (x) => x.conversation_id && ctx.can("conv:read") && h("a", { href: "#/inbox/" + x.conversation_id }, "Open") }], f.items) : h("div", { class: "empty" }, "No feedback yet")),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Model errors")), e.items.length ? table([{ h: "When", r: (x) => when(x.at) }, { h: "Model", r: (x) => `${x.provider} / ${x.model}` }, { h: "Error", r: (x) => h("span", { class: "small" }, x.error) }], e.items) : h("div", { class: "empty" }, h("strong", {}, "No errors"), "Provider failures appear here.")));
  }
  async function versions() {
    const v = (await ctx.api.get("/staff/ai/config/versions")).items; cfg = cfg || (await ctx.api.get("/staff/ai/config"));
    mount(body, h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Configuration history")), table([{ h: "Version", r: (x) => "v" + x.version }, { h: "Saved", r: (x) => when(x.created_at, false) }, { h: "Note", r: (x) => x.note || "—" },
      { h: "", r: (x) => (x.version === cfg.version ? statusBadge("approved") && h("span", { class: "badge ok" }, "Current") : h("button", { class: "btn sm", onclick: async () => { if (await confirmDialog("Roll back?", `Restore v${x.version} as a new version.`, "Roll back")) { try { await ctx.api.post("/staff/ai/config/rollback", { version: x.version }); toast("Rolled back"); versions(); } catch (e) { toast(e.message, true); } } } }, "Roll back")) }], v)));
  }
  paintTabs(); await show();
}

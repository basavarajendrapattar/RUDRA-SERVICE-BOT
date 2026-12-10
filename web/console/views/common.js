import { h, label, when } from "/static/shared/dom.js";
const TONE = { ai: "accent", waiting_human: "warn", human: "info", resolved: "ok", closed: "", open: "info", in_progress: "info", waiting_customer: "warn", pending_approval: "warn", approved: "ok", rejected: "bad", denied: "bad",
  urgent: "bad", high: "warn", normal: "", low: "", published: "ok", draft: "", archived: "", indexed: "ok", queued: "info", failed: "bad", none: "" };
export const statusBadge = (s) => h("span", { class: "badge " + (TONE[s] ?? "") }, label(s === "ai" ? "AI handling" : s));
export function pager(res, go) {
  const pages = Math.max(1, Math.ceil(res.total / res.per_page));
  return h("div", { class: "pager" }, h("span", { class: "grow" }, `${res.total} result${res.total === 1 ? "" : "s"} · page ${res.page} of ${pages}`),
    h("button", { class: "btn sm", disabled: res.page <= 1, onclick: () => go(res.page - 1) }, "Previous"), h("button", { class: "btn sm", disabled: res.page >= pages, onclick: () => go(res.page + 1) }, "Next"));
}
export function table(cols, rows, onRow) {
  return h("div", { class: "tbl-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, cols.map((c) => h("th", {}, c.h)))),
    h("tbody", {}, rows.map((r) => h("tr", { class: onRow ? "click" : "", tabindex: onRow ? 0 : null, onclick: onRow && (() => onRow(r)), onkeydown: onRow && ((e) => e.key === "Enter" && onRow(r)) }, cols.map((c) => h("td", { class: c.cls || "" }, c.r(r))))))));
}
export const debounce = (fn, ms = 300) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
export const dueCell = (t) => h("span", { class: t.overdue ? "badge bad" : "small" }, t.due_at ? (t.overdue ? "Overdue · " : "") + when(t.due_at, false) : "—");

import { h } from "/static/shared/dom.js";
// Minimal, accessible charts built from DOM nodes. Values carry a title tooltip and an aria-label summary.
export function bars(rows, key, labelKey = "day", { fmt = (v) => v } = {}) {
  const max = Math.max(1, ...rows.map((r) => r[key] || 0));
  const el = h("div", { class: "bars", role: "img", "aria-label": `${key} by ${labelKey}: ` + rows.map((r) => `${r[labelKey]} ${fmt(r[key] || 0)}`).join(", ") });
  rows.forEach((r) => { const b = h("div", { class: "bar", title: `${r[labelKey]}: ${fmt(r[key] || 0)}` }); b.style.height = Math.max(2, ((r[key] || 0) / max) * 100) + "%"; el.append(b); });
  return el;
}
export function hbars(rows, nameKey, valKey, fmt = (v) => v) {
  const max = Math.max(1, ...rows.map((r) => r[valKey] || 0));
  return h("div", { class: "col" }, rows.map((r) => { const f = h("div", { class: "fill" }); f.style.width = ((r[valKey] || 0) / max) * 100 + "%";
    return h("div", { class: "hbar" }, h("span", { class: "trunc", title: r[nameKey] }, r[nameKey]), h("div", { class: "track" }, f), h("span", { class: "num small right" }, fmt(r[valKey] || 0))); }));
}

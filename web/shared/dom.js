// Tiny DOM toolkit: h() builds elements as nodes and text only, so user-supplied text is never parsed as markup.
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
}
export const $ = (s, r = document) => r.querySelector(s);
// Accessibility: every `.field` gets its <label> bound to its control (for/id), wherever it is rendered, including dialogs.
let uid = 0;
export function autoLabel(root = document.body) {
  root.querySelectorAll(".field").forEach((f) => {
    const lab = f.querySelector(":scope > label"), ctl = f.querySelector("input:not([type=checkbox]), select, textarea");
    if (!lab || !ctl || lab.hasAttribute("for")) return;
    if (!ctl.id) ctl.id = "f" + ++uid + "-" + Math.random().toString(36).slice(2, 6);
    lab.setAttribute("for", ctl.id);
    const hint = f.querySelector(":scope > .hint, :scope > .err");
    if (hint) { if (!hint.id) hint.id = ctl.id + "-d"; ctl.setAttribute("aria-describedby", hint.id); }
  });
}
if (typeof MutationObserver !== "undefined") {
  let queued = false;
  new MutationObserver(() => { if (queued) return; queued = true; requestAnimationFrame(() => { queued = false; autoLabel(); }); }).observe(document.documentElement, { childList: true, subtree: true });
}
export const clear = (el) => { while (el.firstChild) el.firstChild.remove(); return el; };
export const mount = (el, ...kids) => { clear(el); add(el, kids); return el; };

const ICONS = {
  send: "M22 2 11 13M22 2l-7 20-4-9-9-4z", paperclip: "m21 11-9.5 9.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-9.5 9.5a2 2 0 0 1-3-3L15 7",
  user: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", inbox: "M22 12h-6l-2 3h-4l-2-3H2M5.5 5h13L22 12v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6z",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z", ticket: "M3 9V6a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v3a3 3 0 0 0 0 6v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-3a3 3 0 0 0 0-6zM13 5v14",
  users: "M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM23 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8",
  book: "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5zM4 19.5V22h16", chart: "M3 3v18h18M7 15l4-4 3 3 5-6", cpu: "M6 6h12v12H6zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4",
  check: "M20 6 9 17l-5-5", x: "M18 6 6 18M6 6l12 12", shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z", file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6",
  logout: "M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9", plus: "M12 5v14M5 12h14", search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3",
  down: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3", up: "M7 10v12M15 5.9 14 10h5.8a2 2 0 0 1 1.9 2.5l-1.4 7a2 2 0 0 1-2 1.5H7V10l4-8a2.6 2.6 0 0 1 4 3.9z",
  dn: "M17 14V2M9 18.1 10 14H4.2a2 2 0 0 1-1.9-2.5l1.4-7A2 2 0 0 1 5.7 3H17v12l-4 8a2.6 2.6 0 0 1-4-3.9z", box: "M21 8 12 3 3 8v8l9 5 9-5zM3 8l9 5 9-5M12 13v8",
  alert: "M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z", headset: "M3 14v-2a9 9 0 0 1 18 0v2M3 14h3v5H3zM18 14h3v5h-3zM21 19a3 3 0 0 1-3 3h-4",
};
export function icon(name, cls = "icon") {
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "1.8"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true"); s.setAttribute("class", cls);
  const p = document.createElementNS(ns, "path"); p.setAttribute("d", ICONS[name] || ICONS.file); s.append(p);
  return s;
}

export function toast(msg, bad = false) {
  let box = $(".toasts");
  if (!box) { box = h("div", { class: "toasts", role: "status", "aria-live": "polite" }); document.body.append(box); }
  const t = h("div", { class: "toast" + (bad ? " bad" : "") }, msg);
  box.append(t); setTimeout(() => t.remove(), bad ? 6000 : 3500);
}

export function money(cents, cur = "INR") {
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency: cur, maximumFractionDigits: cents % 100 ? 2 : 0 }).format((cents || 0) / 100); }
  catch { return `${cur} ${((cents || 0) / 100).toFixed(2)}`; }
}
export function when(iso, rel = true) {
  if (!iso) return "—";
  const d = new Date(iso), diff = (Date.now() - d.getTime()) / 1000;
  if (rel && diff >= 0 && diff < 60) return "just now";
  if (rel && diff >= 0 && diff < 3600) return Math.floor(diff / 60) + " min ago";
  if (rel && diff >= 0 && diff < 86400) return Math.floor(diff / 3600) + " h ago";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
export function dur(ms) { if (ms == null) return "—"; const s = ms / 1000; return s < 90 ? s.toFixed(s < 10 ? 1 : 0) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h"; }
export const pct = (x) => (x == null ? "—" : Math.round(x * 1000) / 10 + "%");
export const label = (s) => String(s || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

export function confirmDialog(title, body, ok = "Confirm", danger = false) {
  return new Promise((res) => {
    const d = h("dialog", {}, h("form", { method: "dialog" }, h("div", { class: "hd" }, h("h2", {}, title)), h("div", { class: "bd" }, body),
      h("div", { class: "ft" }, h("button", { class: "btn", value: "no" }, "Cancel"), h("button", { class: "btn " + (danger ? "danger" : "primary"), value: "yes" }, ok))));
    d.addEventListener("close", () => { res(d.returnValue === "yes"); d.remove(); });
    document.body.append(d); d.showModal();
  });
}
export function formDialog(title, fields, ok = "Save") {
  return new Promise((res) => {
    const inputs = {};
    const body = fields.map((f) => {
      const ctl = f.options ? h("select", { class: "select", name: f.name }, f.options.map((o) => h("option", { value: o.value ?? o }, o.label ?? label(o))))
        : f.long ? h("textarea", { class: "textarea", name: f.name, maxlength: f.max }) : h("input", { class: "input", name: f.name, type: f.type || "text", maxlength: f.max, autocomplete: "off" });
      if (f.value != null) ctl.value = f.value;
      inputs[f.name] = ctl;
      return h("div", { class: "field" }, h("label", {}, f.label), ctl, f.hint && h("span", { class: "hint" }, f.hint));
    });
    const d = h("dialog", {}, h("form", { method: "dialog" }, h("div", { class: "hd" }, h("h2", {}, title)), h("div", { class: "bd col gap3" }, body),
      h("div", { class: "ft" }, h("button", { class: "btn", value: "no", formnovalidate: true }, "Cancel"), h("button", { class: "btn primary", value: "yes" }, ok))));
    d.addEventListener("close", () => { res(d.returnValue === "yes" ? Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.value])) : null); d.remove(); });
    document.body.append(d); d.showModal();
  });
}

import { h, mount, toast, when, label, confirmDialog, formDialog } from "/static/shared/dom.js";
import { statusBadge, table } from "./common.js";

export default async function (el, ctx) {
  const canW = ctx.can("kb:write"); let types = [], sel = null;
  const left = h("div", { class: "card" }), right = h("div", { class: "col gap4" });
  mount(el, h("div", { class: "cols2" }, left, right));
  ctx.setActions(canW && h("button", { class: "btn primary", onclick: () => edit(null) }, "New document"));
  async function loadList() {
    const r = await ctx.api.get("/staff/kb/docs"); types = r.types;
    mount(left, h("div", { class: "hd" }, h("h2", {}, "Documents"), h("span", { class: "muted small" }, r.items.length + " total")),
      r.items.length ? table([{ h: "Title", r: (d) => h("strong", {}, d.title) }, { h: "Type", r: (d) => label(d.doc_type) }, { h: "Status", r: (d) => statusBadge(d.status) },
        { h: "Indexing", r: (d) => (d.status === "published" ? statusBadge(d.indexing_status) : h("span", { class: "muted" }, "—")) }, { h: "Version", r: (d) => `v${d.current_version}${d.published_version ? ` (live v${d.published_version})` : ""}`, cls: "small" }, { h: "Updated", r: (d) => when(d.updated_at) }], r.items, (d) => open(d.id))
        : h("div", { class: "empty" }, h("strong", {}, "No documents yet"), "Add FAQs, policies and product information. The assistant only answers from published documents."));
  }
  async function open(id) {
    sel = id; const d = await ctx.api.get("/staff/kb/docs/" + id);
    mount(right, h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", { class: "trunc" }, d.title), statusBadge(d.status), h("span", { class: "right" }, statusBadge(d.indexing_status))),
      h("div", { class: "bd col gap3" }, d.index_error && h("p", { class: "err" }, "Indexing failed: " + d.index_error), h("div", { class: "row wrap" }, canW && h("button", { class: "btn", onclick: () => edit(d) }, "Edit (new version)"),
        canW && h("button", { class: "btn primary", onclick: () => act(`/staff/kb/docs/${id}/publish`, {}, "Published; indexing queued") }, "Publish current version"), canW && d.status !== "archived" && h("button", { class: "btn danger", onclick: async () => (await confirmDialog("Archive document?", "The assistant will stop using it immediately.", "Archive", true)) && act(`/staff/kb/docs/${id}/archive`, {}, "Archived") }, "Archive")),
        h("pre", { class: "mono small" }, d.content.slice(0, 1500) + (d.content.length > 1500 ? "…" : "")))),
      h("div", { class: "card" }, h("div", { class: "hd" }, h("h2", {}, "Versions")), table([{ h: "Version", r: (v) => "v" + v.version }, { h: "Note", r: (v) => v.note || "—" }, { h: "Saved", r: (v) => when(v.created_at, false) },
        { h: "", r: (v) => canW && v.version !== d.published_version && h("button", { class: "btn sm", onclick: () => act(`/staff/kb/docs/${id}/publish`, { version: v.version }, `v${v.version} published`) }, "Publish this version") }], d.versions)));
  }
  async function act(path, body, msg) { try { await ctx.api.post(path, body); toast(msg); await loadList(); if (sel) await open(sel); } catch (e) { toast(e.message, true); } }
  async function edit(d) {
    const v = await formDialog(d ? "Edit " + d.title : "New document", [{ name: "title", label: "Title", max: 200, value: d?.title }, !d && { name: "doc_type", label: "Type", options: types }, { name: "content", label: "Content", long: true, max: 200000, value: d?.content }, { name: "note", label: "Change note", max: 300 }].filter(Boolean), d ? "Save new version" : "Create draft");
    if (!v) return;
    try { const r = d ? await ctx.api.put("/staff/kb/docs/" + d.id, v) : await ctx.api.post("/staff/kb/docs", v); toast("Saved. Publish it to make it live."); await loadList(); await open(r.id); } catch (e) { toast(e.message, true); }
  }
  await loadList(); ctx.onLive(() => {}); const t = setInterval(() => { if (!el.isConnected) return clearInterval(t); loadList().catch(() => {}); }, 4000);
}

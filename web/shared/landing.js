import { h, mount } from "/static/shared/dom.js";
import { publicApi } from "/static/shared/api.js";

const box = document.getElementById("demo");
try {
  const d = await publicApi.get("/demo");
  mount(box, d.enabled
    ? [h("p", { class: "demo-note" }, "No sign-in needed. The demo is a sample store with fictional customers and orders."),
       h("a", { class: "btn primary lg", href: `/chat/${d.slug}` }, "Try the customer chat"),
       h("a", { class: "btn lg", href: "/console?demo=1" }, "Explore the staff console (read-only)"),
       h("p", { class: "hint" }, "Tip: in the chat, ask \"Where is my order NW-10492?\" or choose \"Talk to a person\", then watch it appear in the console.")]
    : [h("a", { class: "btn primary lg", href: "/console" }, "Staff sign-in"), h("p", { class: "hint" }, "Customers use the chat link their store shares, for example /chat/your-store.")]);
} catch {
  mount(box, h("a", { class: "btn primary lg", href: "/console" }, "Staff sign-in"));
}

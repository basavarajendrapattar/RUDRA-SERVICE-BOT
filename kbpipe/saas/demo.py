"""Development seeding. Populates a demo organisation through the same import and chat code paths a real merchant integration uses
(no hard-coded UI data): run `kbpipe seed-demo`, then open the console."""
from __future__ import annotations

from datetime import timedelta

from ..timeutil import ts

PRODUCTS = [
    ("TS-100", "Trailstride Running Shoe", "footwear", 249900, 14, "Lightweight everyday running shoe with a breathable mesh upper."),
    ("TS-200", "Ridgeline Hiking Boot", "footwear", 449900, 6, "Waterproof leather hiking boot with Vibram sole."),
    ("BG-310", "Summit 30L Daypack", "bags", 189900, 0, "30 litre daypack with rain cover and hydration sleeve."),
    ("AP-410", "Merino Base Layer", "apparel", 119900, 22, "Merino wool long-sleeve base layer, naturally odour resistant."),
    ("AC-520", "Insulated Steel Bottle 750ml", "accessories", 79900, 40, "Keeps drinks cold for 24 hours or hot for 12 hours."),
]
CUSTOMERS = [("meera.k@example.com", "Meera Krishnan", "+919800011111"), ("arjun.p@example.com", "Arjun Patil", "+919800022222"),
             ("sana.i@example.com", "Sana Iqbal", "+919800033333"), ("rohit.s@example.com", "Rohit Shenoy", "+919800044444")]
KB = [
    ("Return and refund policy", "returns", "Items can be returned within 30 days of delivery in unused condition with original packaging. Refunds are issued to the original payment method within 5 to 7 business days after we receive the return. Sale items are final sale and cannot be returned. Return shipping is free for defective or incorrect items."),
    ("Shipping information", "shipping", "Standard shipping takes 3 to 5 business days across India. Express shipping takes 1 to 2 business days and is available in metro cities. Orders above 1500 rupees ship free. You will receive a tracking number by email once your order ships."),
    ("Payment methods", "faq", "We accept UPI, credit and debit cards, net banking and cash on delivery for orders under 5000 rupees. If a payment fails but money was debited, the amount is automatically reversed within 5 to 7 business days."),
    ("Ridgeline Hiking Boot care guide", "product", "Clean the Ridgeline Hiking Boot with a soft brush and lukewarm water. Do not machine wash. Apply leather conditioner every two months. Air dry away from direct heat."),
    ("Order cancellation", "policy", "Orders can be cancelled while they are still in the placed or processing state. Once an order has shipped it cannot be cancelled, but it can be returned after delivery."),
]


def seed(pipeline, slug="northwind", password=None) -> dict:
    import os
    import secrets
    if password is None:   # a publicly reachable demo must not have a published owner password
        password = "Aa1-" + secrets.token_urlsafe(18) if os.environ.get("KB_PUBLIC_DEMO") else "Demo-Password-123"
    plat = pipeline.saas
    clock = pipeline.clock
    try:
        org = plat.org_by_slug(slug)
        return {"slug": slug, "note": "already seeded", "org_id": org["id"]}
    except Exception:  # noqa: BLE001
        pass
    org = plat.create_org("Northwind Outfitters", slug, "owner@northwind.example", password, "Nisha Rao")
    t = plat.tenant(org["id"])
    t.users.create("asha@northwind.example", "Asha Menon", "agent", password)
    t.users.create("vikram@northwind.example", "Vikram Das", "agent", password)
    t.users.create("lead@northwind.example", "Tara Joseph", "admin", password)
    t.users.create("analyst@northwind.example", "Ishaan Roy", "analyst", password)
    t.commerce.import_products([{"sku": s, "name": n, "category": c, "price_cents": p, "stock": st, "description": d} for s, n, c, p, st, d in PRODUCTS])
    t.commerce.import_customers([{"email": e, "name": n, "phone": ph} for e, n, ph in CUSTOMERS])
    now = clock.now()

    def d(days):
        return ts(now - timedelta(days=days))
    item = lambda sku, name, qty, price: {"sku": sku, "name": name, "qty": qty, "price_cents": price}
    t.commerce.import_orders([
        {"number": "NW-10481", "customer_email": CUSTOMERS[0][0], "status": "delivered", "payment_status": "paid", "total_cents": 249900, "placed_at": d(12),
         "delivered_at": d(8), "items": [item("TS-100", "Trailstride Running Shoe", 1, 249900)]},
        {"number": "NW-10492", "customer_email": CUSTOMERS[0][0], "status": "shipped", "payment_status": "paid", "total_cents": 119900, "placed_at": d(3),
         "items": [item("AP-410", "Merino Base Layer", 1, 119900)],
         "shipment": {"carrier": "BlueDart", "tracking_no": "BD7781203", "status": "in_transit", "eta": ts(now + timedelta(days=2))[:10],
                      "events": [{"status": "Picked up", "location": "Bengaluru", "at": d(2)}, {"status": "Arrived at hub", "location": "Hyderabad", "at": d(1)}]}},
        {"number": "NW-10507", "customer_email": CUSTOMERS[1][0], "status": "processing", "payment_status": "paid", "total_cents": 449900, "placed_at": d(1),
         "items": [item("TS-200", "Ridgeline Hiking Boot", 1, 449900)]},
        {"number": "NW-10388", "customer_email": CUSTOMERS[1][0], "status": "delivered", "payment_status": "paid", "total_cents": 189900, "placed_at": d(50),
         "delivered_at": d(45), "items": [item("BG-310", "Summit 30L Daypack", 1, 189900)]},
        {"number": "NW-10511", "customer_email": CUSTOMERS[2][0], "status": "delivered", "payment_status": "paid", "total_cents": 449900, "placed_at": d(9),
         "delivered_at": d(5), "items": [item("TS-200", "Ridgeline Hiking Boot", 1, 449900)]},
        {"number": "NW-10520", "customer_email": CUSTOMERS[3][0], "status": "placed", "payment_status": "pending", "total_cents": 79900, "placed_at": d(0),
         "items": [item("AC-520", "Insulated Steel Bottle 750ml", 1, 79900)]}])
    owner = org["owner_id"]
    for title, typ, body in KB:
        doc = t.kb.create(title, typ, body, owner)
        t.kb.publish(doc["id"], owner)
    plat.run_jobs()

    from ..ai.orchestrator import Orchestrator
    orch = Orchestrator(t)

    def chat(email, order, lines, csat=None, close=False):
        cust = t.commerce.verify_customer(email, order)
        c = t.convs.create(cust["id"])
        t.convs.add_message(c["id"], "ai", t.config.get()["behaviour"]["greeting"], meta={"greeting": 1})
        for ln in lines:
            orch.respond(c["id"], cust["id"], True, ln)
        if close:
            t.convs.set_status(c["id"], "resolved")
        if csat:
            t.convs.csat(c["id"], csat, None, cust["id"])
        return c, cust
    chat(CUSTOMERS[0][0], "NW-10492", ["Where is my order NW-10492?", "thanks"], csat=5, close=True)
    chat(CUSTOMERS[2][0], "NW-10511", ["how many days do I have to return an item?"], csat=4, close=True)
    chat(CUSTOMERS[0][0], "NW-10481", ["I want a refund for NW-10481", "yes"])
    c, cust = chat(CUSTOMERS[3][0], "NW-10520", ["I want to talk to a human agent"])
    t.tickets.create("Payment shows pending after debit", "Customer says money was debited but order shows pending.", "payment", "high", cust["id"], c["id"], "NW-10520", created_by=owner)
    chat(CUSTOMERS[1][0], "NW-10507", ["cancel my order NW-10507", "yes"])
    chat(CUSTOMERS[2][0], "NW-10511", ["this boot sole is peeling off after four days, this is unacceptable and I am furious!!"])
    t.tickets.create("Ridgeline boot sole separating", "Sole peeling after 4 days of use.", "defect", "urgent", None, None, None, created_by=owner)
    pipeline.store.set_kv(f"demo:customer:{org['id']}", {"email": CUSTOMERS[0][0], "order_number": "NW-10492"})
    return {"slug": slug, "org_id": org["id"], "owner": "owner@northwind.example", "password": password if not os.environ.get("KB_PUBLIC_DEMO") else "(random, not shown: the public demo uses one-click read-only access)",
            "customer_login": {"email": CUSTOMERS[0][0], "order_number": "NW-10492"}}

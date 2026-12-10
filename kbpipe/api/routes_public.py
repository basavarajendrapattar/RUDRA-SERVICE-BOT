"""Unauthenticated endpoints: health, organisation public info, sign-in, customer sessions, onboarding."""
from __future__ import annotations

import os

from ..saas.core import Forbidden, PlatformError


def register(r, plat):
    def health(req):
        plat.store.one("SELECT 1 AS ok")
        return {"status": "ok", "time": plat.now().isoformat()}

    def org_public(req, slug):
        org = plat.org_by_slug(slug)
        cfg = plat.tenant(org["id"]).config.get()
        return {"slug": org["slug"], "name": org["name"], "greeting": cfg["behaviour"]["greeting"]}

    def customer_session(req, slug):
        email = req.text("email", max=254, required=False)
        order = req.text("order_number", max=60, required=False)
        if bool(email) != bool(order):
            raise PlatformError("provide both email and order number to verify, or neither to continue as a guest", "validation_error")
        return plat.customer_session(slug, email, order, req.text("name", max=80, required=False), req.ip)

    def demo_info(req):
        return plat.demo_info()

    def demo_session(req, slug):
        return plat.demo_session(slug, req.text("as", max=10), req.ip)

    def login(req, slug):
        return plat.login(slug, req.text("email", max=254), req.text("password", max=200), req.ip)

    def signup(req):
        open_signup = os.environ.get("KB_ALLOW_SIGNUP") == "1" or not plat.store.one("SELECT 1 AS x FROM p_orgs LIMIT 1")
        if not open_signup:
            raise Forbidden("organisation sign-up is disabled on this deployment; ask the platform operator to create your organisation", "signup_disabled")
        org = plat.create_org(req.text("name", max=120), req.text("slug", max=40).lower(), req.text("owner_email", max=254),
                              req.text("owner_password", max=200), req.text("owner_name", max=120, required=False, default="Owner") or "Owner")
        return 201, {"org": org, "session": plat.login(org["slug"], req.text("owner_email", max=254), req.text("owner_password", max=200), req.ip)}

    def me(req):
        p = req.principal
        from ..saas.core import ROLE_PERMS
        return {"kind": p.kind, "name": p.name, "role": p.role, "verified": p.verified, "user_id": p.user_id, "customer_id": p.customer_id,
                "org": {"name": plat.org_name(p.org_id)}, "permissions": sorted(ROLE_PERMS.get(p.role or "", []))}

    def logout(req):
        plat.logout(req.token)
        return {"ok": True}

    a = r.add
    a("GET", "/api/v1/health", health)
    a("GET", "/api/v1/orgs/{slug}/public", org_public)
    a("POST", "/api/v1/orgs/{slug}/customer-session", customer_session, rate="auth")
    a("POST", "/api/v1/orgs/{slug}/login", login, rate="auth")
    a("GET", "/api/v1/demo", demo_info)
    a("POST", "/api/v1/orgs/{slug}/demo-session", demo_session, rate="auth")
    a("POST", "/api/v1/orgs", signup, rate="auth")
    a("GET", "/api/v1/me", me, auth="any")
    a("POST", "/api/v1/logout", logout, auth="any")

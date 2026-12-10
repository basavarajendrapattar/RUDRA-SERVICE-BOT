#!/usr/bin/env python3
"""Check that every URL you plan to submit opens publicly, with no login, permission or approval.

    python3 scripts/check_links.py https://your-app.example.com

Fetches the landing page, every link and asset it references, the customer chat and console pages, and (when the public demo is on)
performs the one-click demo sign-ins and a few real requests. Exits non-zero if anything fails. Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

results: list[tuple[bool, str, str]] = []


def call(base, path, method="GET", body=None, token=None):
    req = urllib.request.Request(urllib.parse.urljoin(base, path), method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), path
    except Exception as e:  # noqa: BLE001
        return 0, str(e), path


def check(name, ok, detail=""):
    results.append((bool(ok), name, detail))
    print(("PASS  " if ok else "FAIL  ") + name + (f"  ({detail})" if detail and not ok else ""))


def main(base: str) -> int:
    base = base.rstrip("/") + "/"
    st, html, final = call(base, "")
    check("landing page opens", st == 200 and "<html" in html.lower(), f"HTTP {st}")
    check("no redirect to a sign-in page", "login" not in urllib.parse.urlparse(final).path.lower() and "sign" not in urllib.parse.urlparse(final).path.lower(), final)
    assets = set(re.findall(r'(?:href|src)="(/[^"#]*)"', html))
    for a in sorted(assets):
        st, _, _ = call(base, a)
        check(f"link/asset {a}", st == 200, f"HTTP {st}")
    st, body, _ = call(base, "api/v1/health")
    check("health endpoint", st == 200 and '"ok"' in body, f"HTTP {st}")
    st, body, _ = call(base, "api/v1/demo")
    demo = json.loads(body) if st == 200 else {}
    check("demo status endpoint", st == 200, f"HTTP {st}")
    for page in ("console", "console?demo=1"):
        st, h, _ = call(base, page)
        check(f"/{page} opens", st == 200 and "<html" in h.lower(), f"HTTP {st}")
    if not demo.get("enabled"):
        print("\nNOTE: the public demo is OFF (set KB_PUBLIC_DEMO=<org slug> on the server). Reviewers would need a login, which your company does not allow.")
        check("public demo enabled (needed for a no-login submission)", False, "KB_PUBLIC_DEMO not set or the demo org is not seeded")
    else:
        slug = demo["slug"]
        st, h, _ = call(base, f"chat/{slug}")
        check(f"/chat/{slug} opens", st == 200 and "<html" in h.lower(), f"HTTP {st}")
        st, body, _ = call(base, f"api/v1/orgs/{slug}/public")
        check("organisation info is public", st == 200, f"HTTP {st}")
        st, body, _ = call(base, f"api/v1/orgs/{slug}/customer-session", "POST", {"name": "Link check"})
        check("guest chat session (no account)", st == 200 and "token" in body, f"HTTP {st}")
        guest = json.loads(body).get("token") if st == 200 else None
        if guest:
            st, body, _ = call(base, "api/v1/customer/conversations", "POST", {}, guest)
            check("guest can start a conversation", st in (200, 201), f"HTTP {st}")
        st, body, _ = call(base, f"api/v1/orgs/{slug}/demo-session", "POST", {"as": "staff"})
        check("one-click staff demo (read-only)", st == 200 and "token" in body, f"HTTP {st}")
        staff = json.loads(body).get("token") if st == 200 else None
        if staff:
            st, body, _ = call(base, "api/v1/staff/overview", token=staff)
            check("demo console data loads", st == 200, f"HTTP {st}")
            st, body, _ = call(base, "api/v1/staff/users", token=staff)
            check("demo cannot manage users (least privilege)", st == 403, f"HTTP {st}")
            st, body, _ = call(base, "api/v1/staff/ai/config", token=staff)
            check("demo cannot read the system prompt", st == 200 and "system_prompt" not in body, f"HTTP {st}")
        st, body, _ = call(base, f"api/v1/orgs/{slug}/demo-session", "POST", {"as": "customer"})
        check("one-click sample customer", st == 200 and "token" in body, f"HTTP {st}")
    bad = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(bad)} passed, {len(bad)} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))

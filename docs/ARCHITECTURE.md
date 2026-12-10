# Rudra, The Service Bot: architecture

Built on the existing `kbpipe` foundation (nothing was replaced; the legacy CLI services and their tests are unchanged). The platform adds three layers:

```
web/            customer app (/chat/<org>), staff console (/console), shared tokens, components, API client (ES modules, no build step)
kbpipe/api/     stdlib HTTP server: routing, validation, auth, rate limits, SSE, security headers, static files   (/api/v1)
kbpipe/ai/      provider interface, tools, verifier, orchestrator
kbpipe/saas/    schema, kernel (orgs, sessions, secrets, audit, jobs), tenant-bound domain layer, rules engine
kbpipe/...      pre-existing: store, clock, injection scanner, masker, chat NLU, textproc, sentiment
```

## Tenancy
One database, `org_id` on every platform row (`p_*` tables). All access goes through `Tenant`, which binds the organisation once;
its query helpers **refuse SQL that does not reference `org_id = :org`** and every insert stamps `org_id`. Tokens map to a
principal carrying the org, so a request can never name another tenant. Per-tenant caches (KB index) are keyed by `org_id`.
Tests: `tests/test_saas.py` and `tests/test_api.py::test_cross_tenant_isolation` cover cross-org reads, writes, ids, tokens, uploads.

## Identity and access
* Staff: email + password (scrypt), 12 h sessions, roles `owner / admin / agent / analyst` mapped to permissions (`ROLE_PERMS`); every route declares its permission.
* Customers: a session per customer. Guests see no order data. Verification = email **and** order number match, producing a verified session.
* Tokens are random, stored only as SHA-256 hashes, revocable (logout, user disable, password change).
* Login lockout (per user and per IP), generic failure messages (no user enumeration), per-route rate limits with `Retry-After`.
* PII (email, phone) is masked for roles without `cust:pii`; viewing PII is audited. System prompts are hidden from roles without `ai:write`.

## AI flow (per customer message)
1. Save the message; scan for injection patterns (flag, never obey); hand-off keywords and sentiment can escalate before any model call.
2. If a human owns the conversation the AI stays silent.
3. Provider loop (max 4 rounds): the model may call tools. **Customer identity and org come from the session, never from model arguments.**
4. Tools: `lookup_order`, `track_shipment`, `list_my_orders`, `search_products`, `search_knowledge`, `request_refund/return/cancellation`, `create_ticket`, `handoff_to_human`.
5. Consequential actions need an explicit customer confirmation turn, then pass the **rules engine** (`saas/rules.py`): return window, auto-approval limit, cancellable statuses, duplicates, idempotency. Outcomes: `approved`, `pending_approval` (staff decide in Approvals), `denied`. Every decision stores its rule trace and is audited.
6. **Verifier**: the reply is checked against this turn's tool results (order numbers, amounts, status/refund/payment claims, prompt or secret leakage). A failing reply is replaced with a safe fallback plus hand-off; the event is logged.
7. Reply is streamed (SSE) after verification, usage (tokens, latency, errors) is recorded per org. Provider outage degrades to human hand-off.

Providers: `offline` (deterministic, rules-based; uses the chat NLU for intents and composes answers only from tool results) and `anthropic` (Messages API via `urllib`, tool-use loop, retries). The key is stored encrypted and is write-only in the console.

## Retrieval
Published KB documents are chunked by a background job (`kb.index`) and indexed per tenant. Terms are stemmed and the title counts as part of each passage.
Relevance is the idf-weighted share of the question's key terms present in a passage (0-1, `min_score`, default 0.6), so it does not depend on corpus size.
It is precision-first: terms that appear nowhere in the KB lower the score, and the assistant then says it has no verified answer and offers a human.
Admins can lower `min_score` to trade precision for recall. Drafts and archived documents are never retrievable; KB content that looks like instructions to the AI is rejected on save.

## API (`/api/v1`)
Public: `health`, `orgs/{slug}/public`, `orgs/{slug}/customer-session`, `orgs/{slug}/login`, `orgs` (first-org onboarding; later orgs need `KB_ALLOW_SIGNUP=1` or the CLI).
Customer: conversations, messages (JSON or SSE), events (SSE), handoff, feedback, uploads (magic-byte sniffed PNG/JPEG/GIF/WebP/PDF, 5 MB, served `sandbox`ed), orders, tickets.
Staff: overview, analytics, CSV export (formula-injection safe), conversations (assign, take over, release, notes, status, reply), customers, tickets, actions (approve/decline),
import (products, customers, orders), KB docs (versions, publish, archive), AI config (versioned, rollback, secret), usage, errors, feedback, users, audit, org event stream.
Errors are `{"error": {"code", "message", "request_id"}}`; internals are never returned. Responses carry CSP, `nosniff`, `DENY` framing and `no-store` on API calls.

## Integration points for a real store
* **Inbound data**: `POST /staff/import/{products|customers|orders}` (idempotent upserts) is the connector surface; call it from the store's webhooks or a sync job.
* **Outbound effects**: `Platform.hooks["action.approved"] = fn(tenant, action)` runs when a refund/return/cancel is approved (automatically or by staff). The default only records the decision; wire it to the payment gateway / OMS.

## Known limits (deliberate, documented)
* Stdlib only: secret encryption is an HMAC-stream stopgap (encrypt-then-MAC); production should use a KMS or `cryptography`/AES-GCM. The master key comes from `KB_SECRET_KEY` or a 0600 file.
* SQLite (WAL) and an in-process event bus mean one server process. Scale-out path in DEPLOYMENT.md.
* The offline provider is rules-based and English-first for composed answers; the Anthropic adapter is verified against a local fake server only (no network was available while building).
* Legacy `tickets` module is not tenant-aware; the platform uses its own tenant-scoped tickets.
* Vector/semantic embeddings are not included; retrieval is lexical with stemming.

## Public demo mode (no login)
Opt-in with `KB_PUBLIC_DEMO=<org slug>`. `Platform.demo_info()` / `demo_session()` (saas/core.py) back `GET /api/v1/demo` and `POST /api/v1/orgs/{slug}/demo-session`.
* `who=staff` lazily creates a `viewer` user (read-only role: no replies, edits, user management, audit log, PII, secrets or system prompt) and issues a normal 12h staff session; `who=customer` signs in as the seeded sample customer.
* Disabled unless the env var matches an existing org; the seeded owner password is random in this mode; sign-in routes are rate limited and audited (`auth.demo`).
* `scripts/check_links.py <url>` verifies every public page, asset and demo sign-in on a deployed URL.

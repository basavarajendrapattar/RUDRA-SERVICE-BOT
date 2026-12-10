# Phase 1 - Audit and roadmap (2026-12-06)

## What exists (preserve)
~12k lines of Python 3.13, stdlib only, 474 passing tests. Services: KB update/rollback pipeline, RAG assistant (versioned,
access-filtered, cited), media/OCR, tickets (routing, SLA, calendar), sentiment + escalation, multilingual chat sessions.
RBAC with hashed tokens, audit log, PII masking, injection detector, per-feature versioned runtime settings, fake-clock
simulation. CLI is the only entry point. Storage: one SQLite file (WAL).

## Gaps against the new brief
| Area | State | Consequence |
|---|---|---|
| Network API | none (CLI + Python calls) | no frontend can talk to it; need HTTP + SSE, validation, rate limits, API versioning |
| Frontend | none | customer UI and org dashboard are both new builds |
| Multi-tenancy | none; `customer_id` is the only scope; one global DB | every table, kv key, vault path and RBAC role needs `org_id`; isolation tests |
| Users | tokens map to roles only | need orgs, users, sessions, password hashing, agent identities |
| Commerce data | no customers/products/orders tables; `_order_lookup` is a hook | need real tables + connector interface; AI must read order facts only from them |
| LLM | none; answers are extractive; `rag_generator` is a hook | need provider interface, tool calling, token/cost accounting, prompt management |
| Actions | none | refund/cancel need a rules engine, approval states, idempotency, audit |
| Live updates | none | SSE for streaming replies and agent inbox; human handoff queue |
| Analytics | counters only | need event tables and aggregate queries (volume, CSAT, AI resolution, agent performance) |
| Feedback / CSAT | none | add ratings and thumbs |
| Ops | single process, SQLite | fine for pilot; Postgres + queue path documented, not built |

## Structural risks
1. `Pipeline` is a god-object holding a single global store: tenant scoping must be enforced in one place (a tenant-bound
   store/repository), not per call site.
2. Chat NLU is lexicon-based; with an LLM available it should become the fallback/guard, not the primary understanding.
3. Customer chat identity currently trusted from caller (`customer_id` string): customer auth/session tokens are required.
4. Secrets (LLM keys) must live server-side, encrypted at rest, never in settings returned to the UI.

## Proposed architecture
- `kbpipe/platform/`: orgs, users, sessions (PBKDF2/scrypt, signed expiring tokens), tenant-scoped repository layer,
  commerce tables (customers, products, orders, shipments), conversations/messages, handoff, feedback, usage events.
- `kbpipe/api/`: stdlib `ThreadingHTTPServer` router (no framework installable offline), JSON schema validation, `/api/v1`,
  SSE streams, rate limiting, request IDs, structured errors, CORS off by default, security headers.
- `kbpipe/ai/`: provider interface (Anthropic/OpenAI-compatible + deterministic offline provider for tests), orchestrator
  (intent -> tools -> RAG -> guarded answer), tool registry (order lookup, track, return/refund request, ticket, handoff),
  business-rules engine, response verifier reusing the RAG claim checker.
- Existing services become tenant-aware modules behind the API; CLI kept.
- `web/`: dependency-free ES-module SPAs (customer widget + org console) with shared design tokens and components, served by the
  API server. (Node exists in the sandbox but package installs are blocked.)

## Roadmap
2 tenancy + data model; 3 API server + auth; 4 AI orchestrator + tools + rules; 5 customer UI; 6 org console (conversations,
customers, tickets, handoff); 7 KB + AI management + usage; 8 security/isolation/load tests; 9 deploy docs (Docker, Postgres path,
backup, runbook). Each phase: implement, test, update README.

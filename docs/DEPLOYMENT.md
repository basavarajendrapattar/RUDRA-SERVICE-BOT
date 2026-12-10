# Deployment and operations

## Run locally
```
python3 -m kbpipe init ./data
python3 -m kbpipe -c ./data/config.json seed-demo          # optional demo org "northwind" (owner@northwind.example / Demo-Password-123)
python3 -m kbpipe -c ./data/config.json serve --port 8080   # customer: /chat/northwind   console: /console
```
Real organisation: `KB_OWNER_PASSWORD=... python3 -m kbpipe -c ./data/config.json org-create --name "My Store" --slug my-store --email you@store.com`.
Python 3.13, no third-party packages.

## Public demo for reviewers (no login)
Some reviewers (for example an internship panel) can only open links that need no login, permission or approval. Set `KB_PUBLIC_DEMO=northwind` on the server and Rudra offers:
* `/` a landing page with two buttons, `/chat/northwind` (guest chat, no account) and `/console?demo=1` (one-click staff console, read-only).
* The staff demo user has the read-only `viewer` role: no replies, edits, users, audit log, secrets or system prompt; customer contact details are masked.
* A sample verified customer (`Try with a sample customer`) so order and shipment questions work.
* The seeded owner account gets a random password that is never shown, so the well-known development login does not exist on a public server.
Leave it unset for a real deployment. Sessions from the demo expire in 12 hours (staff) and 24 hours (customer), and all sign-in routes are rate limited.

Host it where the app can run as a container with a small persistent or ephemeral disk (Render, Railway, Fly.io, a VPS). A serverless platform is a poor fit because the server is long-running and uses SQLite and SSE.
With a Dockerfile host: build `deploy/Dockerfile`, set `KB_PUBLIC_DEMO=northwind` (the image seeds the sample store on start and honours `PORT`), and use the HTTPS URL the host gives you.
**Before submitting, test every link** from a machine that has never signed in (or a private window): `python3 scripts/check_links.py https://your-app.example.com` checks the landing page, every asset, the chat, the console, and the one-click demo sign-ins, and exits non-zero if anything fails or the demo is off.
Free tiers sleep when idle, so the first load can take about a minute; open the link yourself shortly before the review.

## Configuration
| Variable | Purpose |
|---|---|
| `KB_SECRET_KEY` | master key for stored secrets (else generated into `<state>/secret.key`, mode 0600). Back it up separately. |
| `KB_PUBLIC_DEMO` | org slug to expose through the no-login read-only demo (off by default) |
| `KB_ALLOW_SIGNUP=1` | allow `POST /api/v1/orgs` after the first org exists (default: closed) |
| `KB_STREAM_DELAY_MS` | pacing of streamed tokens (default 12) |
Put TLS and the public hostname in a reverse proxy (nginx/Caddy) in front of the server; it speaks plain HTTP and should bind to localhost.
Proxy settings: disable response buffering for `/api/v1/*/events` and message streams (`X-Accel-Buffering: no` is already sent), and pass `X-Forwarded-For`.

## Containers and services
`deploy/Dockerfile` builds a slim image; mount a volume at `/data`. `deploy/kbpipe-platform.service` is a hardened systemd unit.

## Backups and recovery
* Everything is in `<base_dir>`: SQLite database (`*.db`, WAL), `uploads/`, `secret.key`.
* Online backup: `sqlite3 data/kb.db ".backup /backups/kb-$(date +%F).db"`; copy `uploads/` and the key separately. Restore by stopping the service and replacing files.
* Test restores regularly; configuration history (AI config versions, KB versions) is inside the database.

## Operations runbook
* Health: `GET /api/v1/health`. Logs are structured (`--json-logs`) with a request id returned in `X-Request-Id` and in error bodies.
* Model errors: console, AI management, Feedback & errors. Provider outage hands customers to humans automatically.
* KB not updating: Knowledge base shows indexing status; failed jobs retry 3 times and keep the error text.
* Locked-out user: owner resets the password in Team (also revokes sessions). Lockout clears after 15 minutes.
* Compromised staff account: disable the user (sessions revoked immediately), review Team & audit.

## Scaling path
1. Move storage to PostgreSQL: all platform SQL is confined to `saas/` (`schema.py`, `tenant.py`, `core.py`) and parameterised; port the schema and replace `Store` (about 1 file) with a pooled driver. Keep `org_id` on every table and add row-level security as defense in depth.
2. Replace the in-process `EventBus` with Redis pub/sub or Postgres LISTEN/NOTIFY, and run the job worker as its own process against a queue.
3. Run several stateless API processes behind the proxy; rate-limit state moves to the shared store.
4. Replace the secret store with a KMS; add SSO (OIDC) for staff.

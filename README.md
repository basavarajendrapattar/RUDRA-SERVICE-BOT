# Rudra — The Service Bot

An enterprise, multi-organisation generative-AI customer service platform for e-commerce (customer chat, staff console, tenant-isolated API), built on `kbpipe`, a knowledge-base update and monitoring pipeline. The Python package keeps the name `kbpipe`.

## Live Demo & Links

- **Live App:** https://rudra-service-bot-q0po.onrender.com/
- **Customer Chat (no login):** https://rudra-service-bot-q0po.onrender.com/chat/northwind
- **Staff Console (read-only demo):** https://rudra-service-bot-q0po.onrender.com/console?demo=1
- **Datasets (Google Drive):** https://drive.google.com/drive/folders/1RFpjEEylUp8daHIq-6ibr88xrSjnoIDa
- **Docs:** [Architecture](docs/ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT.md)

## kbpipe: knowledge-base update & monitoring pipeline

A production pipeline that keeps a customer-service chatbot's knowledge base up to date, safely.
Pure Python 3.11+ standard library: no third-party dependencies at runtime. Uses `pytest` for tests.

```
 schedule (configurable time, tz-aware)
        │
        ▼
 ┌──────────────┐  fail  ┌───────────────────────────┐
 │ ingest+build │──────▶ │ retry +15m, +30m, +60m    │──▶ failed + critical alert
 └──────┬───────┘        └───────────────────────────┘
        │  only new/modified files · dedupe · quarantine · PII masking
        ▼
 ┌──────────────┐ worse than baseline / below floor
 │ quality gate │──────────────────────────────────▶ rejected (never served)
 └──────┬───────┘   accuracy + grounding on golden set
        ▼
  approved ─ waits ─▶ maintenance window ─▶ ACTIVATE (atomic pointer switch)
                                                │
                                   health watch (5 min): probes + live traffic
                                    │                     │
                                 healthy              unhealthy / outage
                                    ▼                     ▼
                                 STABLE         AUTO-ROLLBACK to previous version
```

## Quick start

```bash
python3 -m kbpipe init ./kb --samples      # prints the admin token once
cd kb
export KB_TOKEN=<admin token>
python3 -m kbpipe update                   # build + evaluate now; activates in the next window
python3 -m kbpipe run                      # scheduler daemon (ticks every 30 s)
python3 -m kbpipe ask "How do I reset my password?"
python3 -m kbpipe status
python3 -m kbpipe metrics --format prom    # Prometheus exposition
python3 -m kbpipe rollback [--to N]        # admin only
python3 -m kbpipe user-add web-frontend agent
python3 -m kbpipe simulate                 # replay every failure scenario on a simulated clock
python3 -m pytest -q tests                 # 550 tests
```

## How each requirement is met

| Requirement | Implementation |
|---|---|
| Process only new or modified docs | SHA-256 of every file is compared with the active version's manifest. Unchanged docs and their chunks carry over without being parsed again. Deleted files are removed. No changes means a `noop` job and no new version. |
| Detect duplicates | **Exact:** hash of normalised text, so whitespace and case variants count. **Near:** 128-permutation MinHash over 5-word shingles, threshold `near_duplicate_threshold` (0.90). The existing doc wins. Duplicates are recorded and not reported again; one becomes eligible if its original is deleted. |
| Quarantine invalid files | Bad extension, empty, too large, binary/NUL, non-UTF-8, broken JSON/CSV, too little text, prompt-injection content (including payloads hidden in base64). Each file is moved (or copied) to `state/quarantine/` with a `.reason.json` file, logged in the DB, and alerted. If an existing doc is changed into an invalid file, its last good version stays in service. |
| Versions + rollback | Every build is an immutable snapshot `state/versions/vNNNNNN/`, written atomically. The active pointer flips inside a DB transaction. `rollback` goes to the previous version or any good version. Old snapshots are pruned (`keep_versions`); the active and previous versions are never pruned. |
| Quality tests before activation | The golden set (`eval/golden.json`) is run against the candidate **and** the current version. **Accuracy** means the expected facts appear in the answer. **Grounding** means the answer cites the expected source and ≥90% of its tokens are in the retrieved context. Unanswerable questions must escalate. The update is rejected if it falls below `min_accuracy`/`min_grounding` or drops more than `max_regression` below the baseline. A missing eval set blocks the update. |
| Configurable schedule | `schedule_time`, `schedule_days`, `timezone` (default Asia/Kolkata). It runs once per day. A missed run is caught up only within `misfire_grace_minutes`. |
| Retry 15/30/60 | `retry_delays_minutes: [15, 30, 60]`, applied to both build and activation failures: 4 attempts in total, then `failed` with a critical alert. Quality rejections are not retried, because they are not transient. |
| Maintenance window only | Approved builds wait for `maintenance_window_start`–`end`. Windows that cross midnight are supported. If a newer approved build arrives, it supersedes the older one. A candidate whose base changed (e.g. after a manual rollback) is rebuilt rather than activated. |
| Auto rollback within 5 min | After activation, every tick runs synthetic probes and checks live traffic since activation: error rate, p95 latency, average confidence, escalation rate. Any failure, or the probe itself failing, rolls back to the previous version at once. A version that passes for `health_check_window_minutes` becomes `stable`. |
| Access control | RBAC (`admin`, `operator`, `auditor`, `agent`) with random bearer tokens that are stored only as SHA-256 hashes. 401/403/429 errors. Every decision goes to the `audit` table. A client is locked out after 5 failures in 10 minutes, for 15 minutes. The internal scheduler identity cannot be reached with a token. |
| Prompt-injection protection | Weighted pattern detector applied after Unicode NFKC normalisation and zero-width stripping. It runs at three points: documents at ingest (quarantined), chunks at index load (dropped), and user queries (refused, escalated, audited). |
| Sensitive-data masking | Email, phone, Luhn-validated card numbers, Aadhaar, PAN, IFSC, SSN, IPv4, API keys/JWTs/private keys, `password: …` style secrets. Masking runs **before indexing**, again on answers, and on every log line (`MaskingFilter`). |
| Monitoring | Per-query latency, confidence, escalation (with reason) and errors. Counters for update failures, rejections, activations, rollbacks, quarantines, duplicates, auth denials and injection blocks. JSON summary or Prometheus text. Alerts are stored and can go to a webhook (`KB_ALERT_WEBHOOK`). |

## Failure behaviour (covered by tests + `simulate`)

| Scenario | Result |
|---|---|
| Duplicate documents | Skipped and recorded; the KB is not rebuilt for duplicates alone |
| Source outage / build error | Retries at +15, +30 and +60 min; the live KB is untouched; recovers automatically |
| All retries fail | Job `failed`, critical alert, previous version keeps serving |
| Serving outage during query | No exception: the user is handed to a human (`service_error`) and the error metric is recorded |
| Health check fails at minute 3 | Automatic rollback within the same tick, critical alert |
| First-ever version unhealthy | The KB is disabled (queries escalate) instead of serving a bad version |
| Unauthorised / forbidden / brute force | 401 / 403 / 429, audited, counted |
| Update approved at 10:00 | Activated at the next window start (02:30) |
| Two schedulers on the same state | File lock: the second one skips the tick (`PipelineBusy`) |

## Configuration (`config.json`)

All keys are optional; unknown keys are rejected. Important ones:

```json
{
  "source_dir": "source", "state_dir": "state", "eval_set_path": "eval/golden.json",
  "timezone": "Asia/Kolkata", "schedule_time": "02:00", "schedule_days": ["mon","tue","wed","thu","fri","sat","sun"],
  "retry_delays_minutes": [15, 30, 60],
  "maintenance_window_start": "02:30", "maintenance_window_end": "04:30",
  "health_check_window_minutes": 5, "tick_interval_seconds": 30,
  "min_accuracy": 0.8, "min_grounding": 0.8, "max_regression": 0.0,
  "confidence_escalation_threshold": 0.45,
  "max_p95_latency_ms": 2000, "max_error_rate": 0.05, "min_avg_confidence": 0.45, "max_escalation_rate": 0.3
}
```

## Plugging into your real chatbot

* **LLM generation:** pass `Pipeline(cfg, generator=my_fn)`. Here `my_fn(question, contexts) -> (answer, sources)`. The grounding check (`support_ratio`) and the escalation logic apply to the LLM output unchanged.
* **Vector store:** replace `BM25Index` in `textproc.py`. Snapshots are already versioned per build, so store embeddings per version (or tag them with the version id) to keep rollback instant.
* **Deploying:** run `python3 -m kbpipe run` under systemd or Kubernetes (`deploy/kbpipe.service`). Scrape `metrics --format prom` or expose it over HTTP.
* **Chaos testing:** `pipeline.faults["build" | "activate" | "probe" | "serve"] = SomeError()` injects failures at each stage.

## Multimodal support (screenshots, invoices, PDFs, product images)

`pipeline.media.submit(token, customer_id, message, files, case_id=None)` analyses a message plus up to 5 files.
Needs system packages `tesseract-ocr` and `poppler-utils` and `pip install .[media]`. Enable with `media_enabled`.

| Requirement | How it is met |
|---|---|
| OCR of order IDs, dates, amounts, products, error codes | Tesseract (3 passes: normal, upscaled sparse, faint-ink) + QR; per-field confidence; PDFs via text layer + render |
| Compare with the message | Per-fact status: match / near / conflict / currency conflict / unverified / not found. Low-confidence reads can neither confirm nor contradict |
| Conflict or low quality | Asks for clarification or another file (max 3 rounds, then escalates to a human). Never picks a side |
| Never invent values | Fields come only from OCR text; ambiguous dates (dd/mm vs mm/dd) are flagged, not resolved; missing fields are asked for |
| Mask personal/payment data | Cards (Luhn), phones, emails, Aadhaar, PAN, UPI, CVV, etc. masked in logs, audit, DB; raw OCR text is never stored |
| Unsafe files / hidden instructions | Magic-byte sniffing, malware signature + clamd hook (fail-closed), re-encode of images, PDF active-content scan, decompression-bomb limits; instruction detector over visible, faint, tiny, QR, PDF text-layer and metadata text. A hit deletes the file at once, audits, alerts, and adds a strike (3/hour blocks the customer). OCR text never reaches the KB engine or an LLM |
| > 30 s | Foreground work is cut at `sync_deadline_seconds`; the job moves to a background queue (retries after 1/5/15 min), the customer is notified, and the result is notified when ready |
| Retention | Files expire after `upload_retention_hours`; enforced at access time and swept on every tick (also orphans) |

Roles: `agent` can submit; `operator`/`auditor` can read cases; customers only see their own cases.
CLI: `analyze`, `media-status`, `media-purge`, `simulate media-blurred|media-mismatch|media-delayed|media-expired|media-injection`.

Limitations: the clamd client is only tested against a fake server; hidden-text detection is best-effort OCR;
free-text names in messages cannot be masked without NER; recognising a product from pixels alone needs a vision
model (`MediaService(vision=...)` hook, off by default); file shredding is best-effort overwrite+unlink; run PDF
parsing in a sandboxed container in production.

## Support tickets from unresolved conversations

`pipeline.tickets.create_from_conversation(token, customer_id, conversation, conversation_id=None, case_id=None, profile=None)`
turns a chat (list of `{role, text}`) into one ticket per distinct issue. Enable with `tickets_enabled`; `Pipeline.tick()` then
also routes queued tickets, re-checks SLAs and sends reminders. All settings below are versioned in the DB and change at runtime.

| Requirement | How it is met |
|---|---|
| Extract customer, order, product, issue, evidence, contact | Order IDs, invoice no., dates, amounts, SKUs, error codes (same extractor as the media flow), product names (catalogue match, else heuristic and flagged *unverified*), issue category, evidence from a media case (only verified, usable files count). Contact comes from the text or a trusted `profile`; it is stored apart and only returned by the restricted `get_contact` |
| Request missing mandatory information | Per-category mandatory fields (`mandatory.by_category`). Missing items become specific questions; the ticket waits in `pending_info` with the SLA clock paused, then is routed on `provide_info`. Reminders, then `closed_no_response`. Severe (S1) tickets bypass the wait. Values are never guessed |
| Priority | Score from severity, sentiment (with legal-threat bonus), waiting time, customer impact (amount, tier, repeat contacts, incident size) and SLA pressure, with the reasons stored. The SLA tier is fixed at creation so aging never silently tightens an SLA |
| Routing | Skill to team (with fallback chain), team availability flag, team business hours (`always_on` for on-call), agent status, shift, proficiency, workload/capacity. Nothing available means the ticket is queued with a reason and re-routed on the next tick or availability change. Tickets of an agent who goes offline are reassigned |
| SLA | Weekends, holidays and special short days are excluded (`business_hours` or `working_days` clock per priority, DST-safe). Warning at `warning_ratio` (75%), breach at the deadline, then the escalation chain: notify leads, re-route to the leads team and raise priority. Waiting on the customer pauses the clock |
| Runtime SLA changes | `update_settings(token, patch, reason, apply_to_open=True)`: validated as a whole, stored as a new version, every open ticket is recomputed at once (deadlines move, warnings/breaches are re-derived, an event records the old and new deadline). `apply_to_open=False` keeps existing tickets on the old policy |
| Duplicates, related, unrelated | Same customer + same order/problem family (or same error code, or similar text with no conflicting order) is attached to the existing ticket as another contact. Resolved within 72h means reopened. Different customers or orders are never merged. Related issues on one order share a `group_id`; the same error from several customers forms an incident (priority impact). Unrelated issues in one chat become separate tickets |
| Masked handoff summary | Built from structured fields plus short excerpts; cards, phones, emails, account numbers and the customer's own name are masked; instruction-like text from the customer is dropped |

CLI: `ticket-create`, `ticket-show [--summary]`, `ticket-list`, `ticket-settings [--patch JSON]`, `ticket-agent`,
`simulate ticket-duplicates|ticket-unavailable-team|ticket-after-hours|ticket-sla-breach|ticket-sla-runtime-change|ticket-multi-issue`.
Roles: `agent` (chat frontend) creates tickets and reads its own customers' tickets; `operator` works tickets and reads contacts;
`auditor` reads; only `admin` changes settings and agents.

Limitations: sentiment and category use a keyword lexicon (swap in a model via the `sentiment_score` argument); contact details
are stored in the database, so use disk/DB encryption; names written in free text are masked only when the name is known (profile
or "my name is ..."); product names without a catalogue are best-effort.

## Knowledge assistant (RAG over versioned, access-controlled documents)

`pipeline.assistant` (`kbpipe/rag/`) answers from product docs, FAQs, policies and troubleshooting guides.

```bash
kbpipe rag-ingest ./docs --token $ADMIN          # *.md/*.txt/*.html, optional <file>.meta.json sidecar (wins over front matter)
kbpipe rag-ask "What was the return policy on 5 March 2024?" --region US --token $BOT
kbpipe rag-ask "What is the refund approval limit?" --level customer --debug --token $ADMIN
kbpipe simulate rag-conflicting rag-restricted rag-expired rag-future rag-historical rag-injection
```

Metadata per document (front matter or sidecar): `doc_id, title, doc_type (policy|product_doc|troubleshooting|faq), version,
access_level (public<customer<agent<internal), effective_date`, optional `expiry_date` (last valid day), `product`, `region`
(codes or groups), `policy_key`, `status`. A published `(doc_id, version)` is immutable; publish a new version instead.

How the rules are met
- **Authorised only:** access, status, date and scope filters run *before* ranking. Restricted text never enters IDF, ranking,
  context, citations, refusals or logs. A hidden topic is refused with exactly the same message as a missing one. A role caps the
  level (`role_levels`); a caller may lower but never raise it (`Forbidden` + audit). Region/product come from trusted parameters.
- **Latest applicable policy:** per document the newest version in force on the question date wins (an expired newest version
  never resurrects an older one). Per `policy_key` the region/product-specific policy beats the global one, then the latest
  effective date. Same scope + same date + different documents = genuine conflict -> refuse. Across documents, contradicting numbers
  (e.g. an old FAQ vs the policy) are resolved by authority (policy > product doc > troubleshooting > FAQ), then newer date.
- **Current vs historical:** current questions ignore future and expired documents. A date in the question (or `as_of`) selects the
  policy active that day, framed "As of <date>, the policy in force was ...". `as_of` beats text. Ambiguous `05/03/2024`, several
  dates, "back then" with no date, or a month/year in which the policy *changed* produce a clarification. Questions about a future
  date are refused for customers (`future_lookup_min_level`).
- **Citations & refusals:** every answered sentence ends with `[n]`; citations carry doc_id, title, version, effective/expiry date,
  section and a quote. Low coverage, no authorised match, an expired/not-yet-effective match (`not_in_force`), conflicts, or a missing
  region/product -> refuse or ask (`status: answered|clarify|refused`).
- **Unsupported claims:** whatever the generator returns (extractive by default; `pipeline.rag_generator` hooks an LLM) is re-checked:
  each sentence needs a valid citation, >=80% of its words must be in the cited chunk and every number/amount/date must appear
  verbatim there. Failing sentences are dropped (`rag_unsupported_claims`); nothing left -> refuse. A wrong premise ("after 45
  days") is corrected from the source.
- **Injection:** instruction-like sentences, HTML comments, hidden elements and invisible characters are removed at ingest; mostly-injected
  documents are rejected; chunks are re-scanned at query time; injected questions are refused; `build_prompt` fences documents as untrusted.
  Secrets/payment numbers are masked at ingest; question text is masked in the audit log.

Limitations: retrieval is lexical (BM25 + synonyms + optional `pipeline.rag_embedder`); claim-conflict detection compares numbers
and units only; metadata is trusted as far as the `rag:ingest` author is; an LLM generator is protected by the post-hoc verifier,
not by its own judgement; date parsing is rule-based and English only.

## Multilingual sentiment, tone and escalation

`pipeline.sentiment` (`kbpipe/sentiment/`; enable the scheduler hook with `sentiment_enabled`) analyses every customer message
in the context of its conversation, adapts the reply tone and decides whether, where and when to escalate.

```python
r = pipeline.sentiment.handle_message(token, conversation_id, customer_id, text, base_reply="<your policy answer>")
r["analysis"]      # primary label, labels, six scores, confidence, risks, language
r["conversation"]  # mood, score, trend, negative_streak, negative_in_window
r["escalation"]    # reason, condition(s), masked summary, queue (agent|oncall), status (queued|scheduled), scheduled_for
r["reply"]         # opener + your reply UNCHANGED + escalation notice
```
`kbpipe sentiment "text" --conversation c1 --customer u1`, `escalations --queue oncall`, `escalation-ack ID [--resolve]`,
`sentiment-settings [--patch JSON]`, `simulate sent-sarcasm sent-calm-risk sent-after-hours sent-repeated sent-unresolved-15min
sent-time-change sent-multilingual`.

| Requirement | How it is met |
|---|---|
| Positive, neutral, negative, frustrated, urgent, sarcastic | Polarity (positive/neutral/negative) plus three flags. Each has a 0-1 score; `confidence` is for the primary label (sarcastic > frustrated > urgent > polarity). Sarcasm makes the *effective* polarity negative |
| Multilingual | English, Hindi (Devanagari and romanised), Spanish, French, German, Kannada (small). All lexicons match at once, so code-mixed text works. Other languages still get emoji/punctuation/risk cues but at reduced confidence |
| Sarcasm | Fixed phrases ("thanks for nothing"), praise next to a bad situation ("Great, another delay"), `/s`, sarcastic emoji, quoted praise, and short praise right after complaints. "Thanks, but the issue persists" and "good morning" are not sarcasm; bare "very helpful" is just praise |
| Current message + history | Per-message analysis uses the earlier messages (sarcasm and frustration cues, negation); conversation mood uses recency-weighted scores, streaks and a trend. A positive or resolved message restarts the count |
| Calm high-risk complaints | Account compromise, duplicate payment, legal threat (plus unauthorised charge and data exposure) are detected from *content* in all supported languages, whatever the tone. Calm ones escalate and the reason says so |
| Repeated negativity | 3 negative messages among the last 5 (or 2 consecutive frustrated ones) since the last positive/resolved message (`repeated_*` settings) |
| Negative > 15 min | `negative_since` is the first message of the current negative stretch; more than `negative_unresolved_minutes` (strictly) without a positive/resolved message escalates, on the next message or the scheduler `tick()`. Fires once; skipped when a human has acknowledged |
| Business hours | Urgent complaint (urgent flag or high risk) outside hours -> **on-call queue**. Any other complaint outside hours -> **scheduled for the next working time** (weekends, holidays and special days from the calendar; due follow-ups become `queued` on tick). In hours, escalations go to the agent queue. Complaints only, so a neutral urgent question after hours creates nothing |
| Escalation record | Every record stores `reason`, `condition` (all activated conditions with times), masked summary (messages, mood, risks; injection-like text withheld), signals, queue/status/priority, and is audited. Later conditions are appended to the open record and may upgrade it (scheduled -> on-call) |
| Tone without changing policy | The reply is `opener + business reply verbatim + notice`. Openers/notices are fixed templates (en/hi/es/fr/de) with no promises, policy statements or numbers, except the follow-up time computed by the router. Styles: warm, friendly, empathetic, de-escalating, composed (sarcasm: acknowledged, never mirrored), urgent, serious (risk) |
| Runtime changes | `update_settings` (admin) is validated, versioned and audited; hours, holidays, thresholds apply from the next message/tick. Time comes from the pipeline clock, so simulated time changes work |

Roles: `agent` (chat frontend) analyses messages; `operator` also reads and works queues; `auditor` reads; only `admin` changes settings.

Limitations: lexicon/rule based (no trained model), so unseen slang, long ironic text or other languages lower accuracy: use the
confidence scores and plug a model in by replacing `analyze_message`. Sarcasm without negative context or history is
indistinguishable from praise. Hindi-in-Latin and Kannada coverage is small. Escalation time counts wall-clock minutes (including
after hours). The business calendar is separate from the ticket calendar.

## Multilingual conversations (`kbpipe.chat`)

`pipeline.chat.message(token, customer_id, text, channel="web", session_id=None)` is the conversation layer in front of the KB,
RAG, ticket and sentiment services. Enable with `"chat_enabled": true`.

- **Languages**: nine ship enabled - en, hi, es, fr, de, pt, kn, ta, te. The three added languages are **Portuguese, Tamil and Telugu**
  (the brief did not name them; any subset is selectable through `languages`). Hindi, Kannada, Tamil and Telugu work in native script
  and romanised ("Hinglish") form.
- **Mixed language and switching**: language is detected per token (script, function words, intent keywords), so one message can carry
  several languages (`mixed: true`, `languages_detected`). The reply follows the dominant language; short/neutral messages ("ok",
  an order ID) keep the session language; "reply in Tamil" / "hindi mein bolo" sets a sticky preference ("auto language" clears it).
  Context survives every switch.
- **Preserved values**: order IDs, product codes, dates and names are extracted *before* any normalisation, swapped for placeholders
  while language/spelling logic runs, and echoed verbatim (`ORD-4471-X`, `x200`, `12 de marzo de 2026`, `José Álvarez-Núñez`). Ambiguous
  numeric dates (07.08.2026) are flagged, never rewritten.
- **Context**: slots (name, orders, focus order, products, dates, last intent, corrections) plus the last `context_turns` (>= 10)
  turns; ordinals and anaphora ("the first one", "and the other?", "पहले वाला") resolve against them.
- **Isolation**: one session per (customer, channel), state reloaded from the database per message, per-customer locks; a `session_id`
  belonging to another customer is `Forbidden`.
- **Clarification** (never a guess): unknown language -> bilingual "which language?" (the original message is replayed once answered);
  intent confidence below `intent_confidence_threshold` or two intents closer than `intent_margin` -> options; several candidate orders
  -> "which order?"; missing order ID -> asked for. After `max_clarifications` in a row the customer is handed to a human.
- **Spelling and transliteration**: Damerau-Levenshtein matching (1 edit for 4-7 letters, 2 for 8+, same first letter), repeated-letter
  folding (kahaan = kahan), romanised keyword lists. **Multiple requests** are split on punctuation/conjunctions (one request per order
  when several are named, capped by `max_requests_per_message`). **Corrections** ("sorry, I meant ORD-112 not ORD-111", "galat tha",
  "perdón, quise decir") replace the slot, confirm old -> new, and fix earlier request context; "X is wrong" asks for the right value.
- **Session timing** (all configurable, versioned, audited, applied at runtime): idle >= `session_idle_minutes` (30) ends the session
  (lazily on the next message and in `tick()`); a return within `restore_window_hours` (24, inclusive, measured from last activity or
  `session_end`) starts a new session seeded with the stored summary and a localised welcome-back line; later returns start clean and
  the raw turns/summary are erased on `tick()` (`purge_expired_after_hours`). Stored turns are PII-masked.

```
python3 -m kbpipe chat "mera order ORD-777 kahaan hai" --customer c1       # one message
python3 -m kbpipe chat-sessions --id S000001                               # turns, state, summary
python3 -m kbpipe chat-settings --patch '{"session_idle_minutes": 45, "languages": ["en","ta","te"]}'
python3 -m kbpipe simulate chat-multilingual chat-corrections chat-ambiguous chat-isolation chat-expiry
```

Hooks: `ChatService(knowledge=fn(question, lang, customer), fulfil=fn(intent, slots, lang, session))`; by default unanswered questions go
to `answer_question` and replies are localised acknowledgements (no order status is invented).
**Limits**: rule/lexicon NLU, not a trained model - unseen slang lowers accuracy, which confidence + clarification are meant to catch.
Tamil/Telugu/Kannada replies are native-script only (Hindi has a romanised variant). KB answers keep the KB's language unless a
translator is plugged in. A bare number without an order word ("paquete 123") is not recognised as an order ID, so it is asked for.

## Rudra: the customer service platform (multi-organisation)

A full customer-support product built on the pipeline above: a customer chat app, a staff console and a tenant-isolated API.

```
python3 -m kbpipe init ./data && python3 -m kbpipe -c ./data/config.json seed-demo
python3 -m kbpipe -c ./data/config.json serve --port 8080
# customer chat: http://localhost:8080/chat/northwind    staff console: http://localhost:8080/console
```
* **Customer**: streaming chat, order status and shipment tracking, returns/refunds/cancellations with explicit confirmation, policy answers from the knowledge base, tickets, image/PDF uploads, one-click human hand-off, history, CSAT and thumbs.
* **Console**: overview KPIs, live inbox (search, filters, assign, take over, internal notes, resolve), approvals for actions outside the auto-approval rules, customers (masked PII by role), tickets with SLA/overdue, analytics with CSV export, knowledge base with versions and indexing status, AI management (model, prompt, retrieval, business rules, usage, errors, feedback, versioned config), team and audit log.
* **Guarantees**: org isolation enforced in one place; the AI cannot state an order status, tracking detail, refund or payment outcome that a tool did not return (a verifier blocks and escalates); refund/cancel decisions come from configurable rules, not the model; every important action is audited.
* **No-login demo for reviewers**: start the server with `KB_PUBLIC_DEMO=northwind` and open `/` (landing), `/chat/northwind` (guest chat) or `/console?demo=1` (one-click read-only console). Check every link with `python3 scripts/check_links.py <url>`; hosting steps are in `docs/DEPLOYMENT.md`.
* Details: `docs/ASSESSMENT.md` (audit and roadmap), `docs/ARCHITECTURE.md` (design, security, limits), `docs/DEPLOYMENT.md` (run, backup, runbook, scaling).

## Layout

```
kbpipe/
  config.py     typed, validated JSON config
  store.py      SQLite (WAL) state + atomic version snapshots
  security.py   RBAC + audit + lockout, injection detector, PII masker
  ingest.py     incremental scan, validation, quarantine, dedupe, chunking
  textproc.py   extraction (md/txt/html/json/csv), MinHash, BM25
  engine.py     grounded answering, confidence, escalation, evaluation, quality gate
  monitor.py    metrics, Prometheus, alerts, health checker
  pipeline.py   orchestrator state machine (tick), activation, rollback, serving entry point
  simulate.py   scenario replays on a fake clock
  cli.py        command line
  sentiment/    multilingual sentiment, sarcasm, risk, tone, escalation (lexicon, analyzer, tone, service, simulate)
  rag/          versioned RAG assistant (ingest, temporal, policy, retrieve, answer, service, simulate)
  chat/         multilingual sessions (lang data, nlu, settings, service, simulate)
  saas/         multi-tenant platform: schema, kernel (orgs, sessions, secrets, audit, jobs), tenant-bound domain layer, rules engine, demo seed
  ai/           provider interface (offline + Anthropic), tools, verifier, orchestrator
  api/          stdlib HTTP server and /api/v1 routes (public, customer, staff), SSE, rate limiting
web/            customer chat app, staff console, shared design tokens/components (vanilla ES modules)
docs/           ASSESSMENT (audit + roadmap), ARCHITECTURE, DEPLOYMENT
deploy/         Dockerfile, systemd units
tests/          550 pytest tests (fake clock; media tests use real Tesseract)
```
# RUDRA-SERVICE-BOT
# RUDRA-SERVICE-BOT

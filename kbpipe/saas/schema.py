"""Every table carries org_id; all access goes through `Tenant` (tenant.py), which binds it."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS p_orgs (
    id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL, status TEXT DEFAULT 'active',
    created_at TEXT, settings_json TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS p_users (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, email TEXT NOT NULL, name TEXT, role TEXT NOT NULL, pw_hash TEXT,
    status TEXT DEFAULT 'active', created_at TEXT, last_login TEXT, UNIQUE(org_id, email));
CREATE TABLE IF NOT EXISTS p_sessions (
    token_hash TEXT PRIMARY KEY, org_id TEXT NOT NULL, kind TEXT NOT NULL, user_id TEXT, customer_id TEXT,
    created_at TEXT, expires_at TEXT, revoked INTEGER DEFAULT 0, ip TEXT);
CREATE INDEX IF NOT EXISTS ix_p_sessions_org ON p_sessions(org_id, kind);
CREATE TABLE IF NOT EXISTS p_login_fail (key TEXT, at TEXT);
CREATE INDEX IF NOT EXISTS ix_p_login_fail ON p_login_fail(key, at);
CREATE TABLE IF NOT EXISTS p_secrets (org_id TEXT NOT NULL, name TEXT NOT NULL, value_enc TEXT, updated_at TEXT, PRIMARY KEY(org_id, name));
CREATE TABLE IF NOT EXISTS p_customers (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, external_id TEXT, email TEXT, name TEXT, phone TEXT, notes TEXT,
    created_at TEXT, UNIQUE(org_id, email));
CREATE INDEX IF NOT EXISTS ix_p_cust_ext ON p_customers(org_id, external_id);
CREATE TABLE IF NOT EXISTS p_products (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, sku TEXT NOT NULL, name TEXT NOT NULL, description TEXT, category TEXT,
    price_cents INTEGER, currency TEXT DEFAULT 'INR', stock INTEGER DEFAULT 0, active INTEGER DEFAULT 1, UNIQUE(org_id, sku));
CREATE TABLE IF NOT EXISTS p_orders (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, customer_id TEXT NOT NULL, number TEXT NOT NULL, status TEXT,
    payment_status TEXT, total_cents INTEGER, currency TEXT DEFAULT 'INR', placed_at TEXT, delivered_at TEXT,
    UNIQUE(org_id, number));
CREATE INDEX IF NOT EXISTS ix_p_orders_cust ON p_orders(org_id, customer_id);
CREATE TABLE IF NOT EXISTS p_order_items (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, order_id TEXT NOT NULL, product_id TEXT, sku TEXT, name TEXT, qty INTEGER,
    price_cents INTEGER);
CREATE TABLE IF NOT EXISTS p_shipments (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, order_id TEXT NOT NULL, carrier TEXT, tracking_no TEXT, status TEXT,
    eta TEXT, events_json TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS p_conversations (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, customer_id TEXT, channel TEXT DEFAULT 'web', status TEXT DEFAULT 'ai',
    assignee_id TEXT, subject TEXT, language TEXT, created_at TEXT, updated_at TEXT, resolved_at TEXT, csat INTEGER,
    handed_off INTEGER DEFAULT 0, first_response_ms INTEGER, last_customer_at TEXT, topic TEXT, state_json TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_p_conv ON p_conversations(org_id, status, updated_at);
CREATE INDEX IF NOT EXISTS ix_p_conv_cust ON p_conversations(org_id, customer_id);
CREATE TABLE IF NOT EXISTS p_messages (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, conversation_id TEXT NOT NULL, seq INTEGER, role TEXT NOT NULL,
    author_id TEXT, text TEXT, meta_json TEXT DEFAULT '{}', created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_p_msg ON p_messages(org_id, conversation_id, seq);
CREATE TABLE IF NOT EXISTS p_tickets (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, number INTEGER, customer_id TEXT, conversation_id TEXT, order_id TEXT,
    subject TEXT, description TEXT, category TEXT, priority TEXT DEFAULT 'normal', status TEXT DEFAULT 'open',
    assignee_id TEXT, due_at TEXT, created_at TEXT, updated_at TEXT, resolved_at TEXT, created_by TEXT);
CREATE INDEX IF NOT EXISTS ix_p_tickets ON p_tickets(org_id, status, due_at);
CREATE TABLE IF NOT EXISTS p_actions (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, conversation_id TEXT, customer_id TEXT, order_id TEXT, kind TEXT NOT NULL,
    status TEXT NOT NULL, amount_cents INTEGER, reason TEXT, requested_by TEXT, decided_by TEXT, decided_at TEXT,
    rule_trace_json TEXT, idem_key TEXT, created_at TEXT, UNIQUE(org_id, idem_key));
CREATE TABLE IF NOT EXISTS p_kb_docs (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, title TEXT NOT NULL, doc_type TEXT, status TEXT DEFAULT 'draft',
    current_version INTEGER DEFAULT 0, published_version INTEGER, indexing_status TEXT DEFAULT 'none', index_error TEXT,
    created_at TEXT, updated_at TEXT, updated_by TEXT);
CREATE TABLE IF NOT EXISTS p_kb_versions (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, doc_id TEXT NOT NULL, version INTEGER, content TEXT, note TEXT,
    created_at TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS p_kb_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, org_id TEXT NOT NULL, doc_id TEXT NOT NULL, version INTEGER, idx INTEGER, text TEXT);
CREATE INDEX IF NOT EXISTS ix_p_kb_chunks ON p_kb_chunks(org_id, doc_id);
CREATE TABLE IF NOT EXISTS p_ai_config (
    org_id TEXT NOT NULL, version INTEGER NOT NULL, config_json TEXT, updated_by TEXT, created_at TEXT, note TEXT,
    PRIMARY KEY(org_id, version));
CREATE TABLE IF NOT EXISTS p_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT, org_id TEXT NOT NULL, at TEXT, kind TEXT, provider TEXT, model TEXT,
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, latency_ms INTEGER, ok INTEGER DEFAULT 1, error TEXT,
    conversation_id TEXT);
CREATE INDEX IF NOT EXISTS ix_p_usage ON p_usage(org_id, at);
CREATE TABLE IF NOT EXISTS p_feedback (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, conversation_id TEXT, message_id TEXT, kind TEXT, rating INTEGER,
    comment TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS p_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, org_id TEXT, at TEXT, actor TEXT, role TEXT, action TEXT, resource TEXT,
    outcome TEXT, detail_json TEXT, ip TEXT);
CREATE INDEX IF NOT EXISTS ix_p_audit ON p_audit(org_id, at);
CREATE TABLE IF NOT EXISTS p_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, org_id TEXT NOT NULL, kind TEXT, payload_json TEXT, status TEXT DEFAULT 'queued',
    attempts INTEGER DEFAULT 0, error TEXT, created_at TEXT, run_after TEXT, finished_at TEXT);
CREATE INDEX IF NOT EXISTS ix_p_jobs ON p_jobs(status, run_after);
CREATE TABLE IF NOT EXISTS p_uploads (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, conversation_id TEXT, customer_id TEXT, filename TEXT, mime TEXT, size INTEGER,
    sha256 TEXT, path TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS p_counters (org_id TEXT NOT NULL, name TEXT NOT NULL, value INTEGER DEFAULT 0, PRIMARY KEY(org_id, name));
"""

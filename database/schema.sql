-- ============================================================
-- FlowForge Customer Success FTE — PostgreSQL CRM Schema
-- Stage 2: Production Database
-- ============================================================
-- This IS the CRM system. No external Salesforce/HubSpot needed.
-- Run this once to initialize: psql $DATABASE_URL < schema.sql
-- ============================================================

-- Enable required extensions
CREATE EXTENSION IF NOT EXISTS "pgcrypto";     -- gen_random_uuid()
CREATE EXTENSION IF NOT EXISTS "vector";        -- pgvector for KB semantic search
CREATE EXTENSION IF NOT EXISTS "pg_trgm";       -- fuzzy text matching for customer ID

-- ============================================================
-- 1. CUSTOMERS — Unified across all channels
-- ============================================================

CREATE TABLE IF NOT EXISTS customers (
    id           UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    email        VARCHAR(255) UNIQUE,
    phone        VARCHAR(50),
    name         VARCHAR(255),
    plan         VARCHAR(50)  DEFAULT 'unknown',    -- starter | growth | business | enterprise
    crm_metadata JSONB        DEFAULT '{}',          -- any extra data from channel
    created_at   TIMESTAMPTZ  DEFAULT NOW(),
    updated_at   TIMESTAMPTZ  DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_customers_email ON customers (email);
CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers (phone);
CREATE INDEX IF NOT EXISTS idx_customers_name  ON customers USING gin (name gin_trgm_ops);

-- ============================================================
-- 2. CUSTOMER IDENTIFIERS — Cross-channel matching table
-- ============================================================
-- One customer can have multiple identifiers (email, phone, WhatsApp number).
-- This is the key to the unified customer ID across channels.

CREATE TABLE IF NOT EXISTS customer_identifiers (
    id               UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id      UUID         NOT NULL REFERENCES customers (id) ON DELETE CASCADE,
    identifier_type  VARCHAR(50)  NOT NULL,   -- email | phone | whatsapp | web_session
    identifier_value VARCHAR(255) NOT NULL,
    verified         BOOLEAN      DEFAULT FALSE,
    created_at       TIMESTAMPTZ  DEFAULT NOW(),
    UNIQUE (identifier_type, identifier_value)
);

CREATE INDEX IF NOT EXISTS idx_customer_identifiers_lookup
    ON customer_identifiers (identifier_type, identifier_value);

CREATE INDEX IF NOT EXISTS idx_customer_identifiers_customer
    ON customer_identifiers (customer_id);

-- ============================================================
-- 3. CONVERSATIONS — One per customer session
-- ============================================================
-- A conversation ties together messages across potentially multiple channels.

CREATE TABLE IF NOT EXISTS conversations (
    id                UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id       UUID        NOT NULL REFERENCES customers (id),
    initial_channel   VARCHAR(50) NOT NULL,   -- email | whatsapp | web_form
    status            VARCHAR(50) DEFAULT 'active',  -- active | escalated | resolved | closed
    sentiment_score   DECIMAL(4,3),           -- 0.000 (furious) → 1.000 (positive)
    sentiment_label   VARCHAR(50),            -- positive | neutral | frustrated | angry | furious
    resolution_type   VARCHAR(50),            -- self_resolved | agent_resolved | escalated
    escalation_tier   VARCHAR(20),            -- none | tier_1 | tier_2 | tier_3
    escalated_to      VARCHAR(255),           -- email address of human team notified
    escalation_reason TEXT,
    started_at        TIMESTAMPTZ DEFAULT NOW(),
    ended_at          TIMESTAMPTZ,
    metadata          JSONB       DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conversations_customer ON conversations (customer_id);
CREATE INDEX IF NOT EXISTS idx_conversations_status   ON conversations (status);
CREATE INDEX IF NOT EXISTS idx_conversations_channel  ON conversations (initial_channel);
CREATE INDEX IF NOT EXISTS idx_conversations_created  ON conversations (started_at DESC);

-- ============================================================
-- 4. MESSAGES — Every inbound + outbound message
-- ============================================================

CREATE TABLE IF NOT EXISTS messages (
    id                 UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id    UUID         NOT NULL REFERENCES conversations (id),
    channel            VARCHAR(50)  NOT NULL,   -- email | whatsapp | web_form
    direction          VARCHAR(20)  NOT NULL,   -- inbound | outbound
    role               VARCHAR(20)  NOT NULL,   -- customer | agent | system
    content            TEXT         NOT NULL,
    created_at         TIMESTAMPTZ  DEFAULT NOW(),

    -- Performance tracking
    tokens_used        INTEGER,
    latency_ms         INTEGER,
    model_used         VARCHAR(100),

    -- Tool execution log (for debugging)
    tool_calls         JSONB        DEFAULT '[]',

    -- Channel-specific external IDs
    channel_message_id VARCHAR(255),            -- Gmail message ID, Twilio SID, etc.

    -- Delivery tracking
    delivery_status    VARCHAR(50)  DEFAULT 'pending',  -- pending | sent | delivered | failed
    delivered_at       TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages (conversation_id);
CREATE INDEX IF NOT EXISTS idx_messages_channel      ON messages (channel);
CREATE INDEX IF NOT EXISTS idx_messages_created      ON messages (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_direction    ON messages (direction, channel);

-- ============================================================
-- 5. TICKETS — Support ticket lifecycle management
-- ============================================================

CREATE TABLE IF NOT EXISTS tickets (
    id               UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id  UUID         NOT NULL REFERENCES conversations (id),
    customer_id      UUID         NOT NULL REFERENCES customers (id),
    source_channel   VARCHAR(50)  NOT NULL,
    subject          VARCHAR(500),
    category         VARCHAR(100),              -- billing | technical | compliance | etc.
    priority         VARCHAR(20)  DEFAULT 'medium',  -- low | medium | high | critical
    status           VARCHAR(50)  DEFAULT 'open',    -- open | escalated | pending | resolved | closed
    tags             TEXT[],
    resolution_notes TEXT,
    created_at       TIMESTAMPTZ  DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  DEFAULT NOW(),
    resolved_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_tickets_customer  ON tickets (customer_id);
CREATE INDEX IF NOT EXISTS idx_tickets_status    ON tickets (status);
CREATE INDEX IF NOT EXISTS idx_tickets_channel   ON tickets (source_channel);
CREATE INDEX IF NOT EXISTS idx_tickets_priority  ON tickets (priority, status);
CREATE INDEX IF NOT EXISTS idx_tickets_created   ON tickets (created_at DESC);

-- ============================================================
-- 6. KNOWLEDGE BASE — Product docs for semantic search
-- ============================================================

CREATE TABLE IF NOT EXISTS knowledge_base (
    id          UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    title       VARCHAR(500) NOT NULL,
    content     TEXT         NOT NULL,
    category    VARCHAR(100),                    -- billing | integrations | security | etc.
    source_file VARCHAR(255),                    -- which .md file this came from
    embedding   VECTOR(1536),                    -- OpenAI text-embedding-3-small dimension
    created_at  TIMESTAMPTZ  DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  DEFAULT NOW()
);

-- IVFFlat index for approximate nearest neighbor search
-- Lists = sqrt(total_rows). For ~1000 rows: 32 lists.
CREATE INDEX IF NOT EXISTS idx_knowledge_embedding
    ON knowledge_base USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 32);

CREATE INDEX IF NOT EXISTS idx_knowledge_category ON knowledge_base (category);

-- ============================================================
-- 7. ESCALATIONS — Full escalation audit trail
-- ============================================================

CREATE TABLE IF NOT EXISTS escalations (
    id                UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id         UUID         NOT NULL REFERENCES tickets (id),
    customer_id       UUID         NOT NULL REFERENCES customers (id),
    tier              VARCHAR(20)  NOT NULL,       -- tier_1 | tier_2 | tier_3
    reason            TEXT         NOT NULL,
    routed_to         VARCHAR(255),                -- billing@flowforge.io etc.
    context_snapshot  TEXT,                        -- full context at time of escalation
    customer_sentiment VARCHAR(50),
    acknowledged_at   TIMESTAMPTZ,                 -- when human agent opened it
    resolved_at       TIMESTAMPTZ,
    sla_breached      BOOLEAN      DEFAULT FALSE,
    created_at        TIMESTAMPTZ  DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_escalations_ticket     ON escalations (ticket_id);
CREATE INDEX IF NOT EXISTS idx_escalations_tier       ON escalations (tier, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_escalations_unresolved ON escalations (resolved_at) WHERE resolved_at IS NULL;

-- ============================================================
-- 8. CHANNEL CONFIGS — Runtime channel configuration
-- ============================================================

CREATE TABLE IF NOT EXISTS channel_configs (
    id                    UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    channel               VARCHAR(50)  UNIQUE NOT NULL,
    enabled               BOOLEAN      DEFAULT TRUE,
    config                JSONB        NOT NULL DEFAULT '{}',  -- API keys, URLs (encrypted)
    max_response_length   INTEGER,
    response_tone         VARCHAR(50),
    created_at            TIMESTAMPTZ  DEFAULT NOW(),
    updated_at            TIMESTAMPTZ  DEFAULT NOW()
);

-- Seed default channel configs
INSERT INTO channel_configs (channel, enabled, max_response_length, response_tone, config)
VALUES
    ('email',    TRUE, 3000, 'formal_warm',    '{"greeting": "Hi {name},", "sign_off": "Best,\nFlowForge Support"}'),
    ('whatsapp', TRUE, 1600, 'casual_direct',   '{"max_sentences": 3, "no_markdown": true}'),
    ('web_form', TRUE, 2500, 'helpful_clear',   '{"greeting": "Hi {name},", "use_bullets": true}')
ON CONFLICT (channel) DO NOTHING;

-- ============================================================
-- 9. AGENT METRICS — Performance & cost tracking
-- ============================================================

CREATE TABLE IF NOT EXISTS agent_metrics (
    id            UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    metric_name   VARCHAR(100) NOT NULL,
    metric_value  DECIMAL(12,4) NOT NULL,
    channel       VARCHAR(50),
    ticket_id     UUID,
    dimensions    JSONB        DEFAULT '{}',
    recorded_at   TIMESTAMPTZ  DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_metrics_name_time ON agent_metrics (metric_name, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_metrics_channel   ON agent_metrics (channel, recorded_at DESC);

-- ============================================================
-- 10. DAILY REPORTS — Pre-aggregated for fast dashboard queries
-- ============================================================

CREATE TABLE IF NOT EXISTS daily_reports (
    id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    report_date         DATE        UNIQUE NOT NULL,
    total_tickets       INTEGER     DEFAULT 0,
    resolved_tickets    INTEGER     DEFAULT 0,
    escalated_tickets   INTEGER     DEFAULT 0,
    avg_response_ms     INTEGER,
    avg_sentiment_score DECIMAL(4,3),
    total_tokens_used   INTEGER     DEFAULT 0,
    estimated_cost_usd  DECIMAL(8,4) DEFAULT 0,
    by_channel          JSONB       DEFAULT '{}',
    by_category         JSONB       DEFAULT '{}',
    sentiment_dist      JSONB       DEFAULT '{}',
    generated_at        TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- HELPER FUNCTIONS
-- ============================================================

-- Auto-update updated_at on any row change
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_customers_updated_at
    BEFORE UPDATE ON customers
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_tickets_updated_at
    BEFORE UPDATE ON tickets
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_knowledge_updated_at
    BEFORE UPDATE ON knowledge_base
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ============================================================
-- USEFUL VIEWS
-- ============================================================

-- Open tickets with customer context
CREATE OR REPLACE VIEW v_open_tickets AS
    SELECT
        t.id            AS ticket_id,
        t.status,
        t.priority,
        t.source_channel,
        t.category,
        t.created_at,
        c.email         AS customer_email,
        c.name          AS customer_name,
        c.plan,
        conv.sentiment_label,
        conv.escalation_tier
    FROM   tickets t
    JOIN   customers c    ON c.id = t.customer_id
    JOIN   conversations conv ON conv.id = t.conversation_id
    WHERE  t.status IN ('open', 'escalated', 'pending')
    ORDER  BY t.created_at DESC;

-- Daily summary for reporting
CREATE OR REPLACE VIEW v_today_summary AS
    SELECT
        COUNT(*)                                                     AS total_tickets,
        COUNT(*) FILTER (WHERE status = 'resolved')                  AS resolved,
        COUNT(*) FILTER (WHERE status = 'escalated')                 AS escalated,
        COUNT(*) FILTER (WHERE source_channel = 'email')             AS email_tickets,
        COUNT(*) FILTER (WHERE source_channel = 'whatsapp')          AS whatsapp_tickets,
        COUNT(*) FILTER (WHERE source_channel = 'web_form')          AS web_form_tickets,
        ROUND(COUNT(*) FILTER (WHERE status = 'escalated')::NUMERIC
              / NULLIF(COUNT(*), 0) * 100, 1)                        AS escalation_rate_pct
    FROM tickets
    WHERE created_at >= CURRENT_DATE;

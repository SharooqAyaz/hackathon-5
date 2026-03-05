# FlowForge Customer Success FTE — Product Specification

**Version:** 1.0.0
**Project:** CRM Digital FTE Factory — Hackathon 5
**Status:** Production-Ready

---

## 1. Executive Summary

FlowForge Customer Success FTE is a 24/7 AI-powered customer support agent that replaces the first-response tier of human support. Operating at < $1,000/year in API costs vs. $75,000/year for a human FTE, it achieves:

- **< 2 minute** average first response time (vs. 4 hours human)
- **24/7** availability across email, WhatsApp, and web form channels
- **85%** autonomous resolution rate (15% escalated to humans)
- **3-tier escalation** preserving human judgment for high-stakes cases

---

## 2. Business Context

| Metric | Human FTE | AI FTE |
|--------|-----------|--------|
| Annual cost | $75,000 | < $1,000 |
| Response time | 4 hours avg | < 2 minutes |
| Availability | 40 hrs/week | 168 hrs/week |
| Consistency | Variable | Standardised |
| Scalability | Linear cost | Near-zero marginal |

---

## 3. Channels

### 3.1 Email (Gmail API)
- **Inbound:** Gmail API polling (Growth plan) or Pub/Sub push (Business+)
- **Outbound:** Gmail API — sends threaded replies from `support@flowforge.io`
- **Volume:** ~8 messages/day
- **Avg response target:** < 5 minutes
- **Format:** Professional HTML + plain text, greeting + sign-off required

### 3.2 WhatsApp (Twilio)
- **Inbound:** Twilio webhook POST (form-encoded)
- **Outbound:** Twilio REST API, `whatsapp:` prefix
- **Volume:** ~12 messages/day
- **Avg response target:** < 2 minutes
- **Format:** Conversational plain text, ≤ 1,600 chars, no markdown

### 3.3 Web Form
- **Inbound:** `/support` POST endpoint (JSON)
- **Outbound:** Logged (future: Gmail API reply-to)
- **Volume:** ~8 messages/day
- **Avg response target:** Immediate acknowledgement + background processing
- **Format:** Friendly, can include HTML formatting

---

## 4. Agent Architecture

```
Customer Message
      │
      ▼
Channel Handler (WhatsApp / Gmail / Web Form)
      │  validates signature, parses payload
      ▼
process_customer_message()          ← main entry point
      │  builds structured user message
      ▼
OpenAI Agents SDK Runner
      │
      ├─► search_knowledge_base    (pgvector semantic search)
      ├─► get_customer_history     (cross-channel CRM lookup)
      ├─► analyze_sentiment        (tone assessment)
      ├─► create_ticket            (CRM ticket creation)
      ├─► escalate_to_human        (Tier 1 / Tier 2 routing)
      ├─► send_response            (channel reply)
      └─► update_ticket            (status update)
      │
      ▼
Result: { response_text, ticket_id, escalated, tool_calls_made }
      │
      ▼
Channel Handler → sends reply
      │
      ▼
Kafka Producer → flowforge.tickets.resolved / .escalated
```

---

## 5. Escalation Policy

### Tier 1 — Immediate Human Routing (DO NOT respond with AI)
Triggers:
- Legal threats ("lawyer", "sue", "court", "chargeback")
- Abuse or harassment
- Data breach or security incidents
- Enterprise / Business churn signals ("cancel Enterprise contract")

Action: Route directly to escalations queue + send acknowledgement only.

### Tier 2 — AI Response + Human Flag
Triggers:
- Unresolved issue after > 48 hours
- Billing dispute > $500
- Feature not in knowledge base
- Explicit "speak to human" request

Action: AI provides best response, creates ticket with `escalation_tier=2`, alerts human via email.

### Tier 3 — AI-Handled, 24h Review
Triggers:
- All Starter plan technical issues
- Standard billing questions
- How-to and documentation queries

Action: AI resolves fully; human reviews ticket within 24 hours.

---

## 6. Knowledge Base

Seeded from `context/product-docs.md` using `database/seed_knowledge_base.py`.

**Chunking strategy:** Heading-based semantic chunking (~800 chars / chunk, 100-char overlap)
**Embedding model:** `text-embedding-3-small` (OpenAI, 1536 dims)
**Search:** pgvector cosine similarity (ivfflat index, 32 lists)
**Fallback:** Keyword ILIKE search on content when vector DB unavailable

---

## 7. Data Model (PostgreSQL)

### Core Tables
| Table | Purpose |
|-------|---------|
| `customers` | Unified customer record |
| `customer_identifiers` | Cross-channel identity resolution (email, phone, name) |
| `conversations` | Thread of messages per channel session |
| `messages` | Individual messages with role, content, token counts |
| `tickets` | Support tickets with priority, status, tags |
| `knowledge_base` | Chunked docs + pgvector embeddings |
| `escalations` | Escalation events with SLA tracking |
| `agent_metrics` | Per-day performance counters |

### Key Views
- `v_open_tickets` — All open tickets with customer info
- `v_today_summary` — Today's volume, CSAT, escalation rate

---

## 8. Performance Targets

| Metric | Target | Measurement |
|--------|--------|-------------|
| First response time (email) | < 5 min | p99 latency |
| First response time (WhatsApp) | < 2 min | p99 latency |
| Autonomous resolution rate | ≥ 85% | tickets closed without escalation |
| Escalation accuracy | ≤ 2% false negatives | Tier 1 triggers missed |
| Agent cost per ticket | < $0.05 | OpenAI tokens |
| Monthly total cost | < $83 | All APIs + infra |

---

## 9. Security

- **Twilio signature validation** — HMAC-SHA1 on every WhatsApp webhook
- **Gmail OAuth2** — scoped to `gmail.readonly`, `gmail.send`, `gmail.modify`
- **Secrets management** — all credentials in env vars / K8s secrets
- **Non-root Docker** — runs as UID 1001
- **CORS** — configurable origins via `WEB_FORM_ALLOWED_ORIGINS`
- **Input validation** — Pydantic models on all API endpoints

---

## 10. Deployment

### Local Development
```bash
cp .env.example .env          # fill in API keys
docker-compose up             # starts postgres + kafka + api + worker
```

### Production (Kubernetes)
```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/secret.yaml     # fill base64 values first
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/api-deployment.yaml
kubectl apply -f k8s/worker-deployment.yaml
```

### Seed Knowledge Base
```bash
python -m database.seed_knowledge_base
```

---

## 11. Cost Model

| Component | Monthly Cost |
|-----------|-------------|
| OpenAI gpt-4o-mini (~800 tickets × $0.03) | $24 |
| OpenAI embeddings (1M tokens) | $0.02 |
| PostgreSQL (managed) | $20 |
| Kafka (managed) | $15 |
| Kubernetes compute | $20 |
| Twilio WhatsApp | < $5 |
| **Total** | **< $84 / month** |

Annual: **< $1,008** vs $75,000 human FTE = **98.6% cost reduction**

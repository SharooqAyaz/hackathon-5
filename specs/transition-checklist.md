# Stage 1 → Stage 2 Transition Checklist

Use this checklist to verify readiness before promoting to production.

---

## Stage 1 Deliverables ✅

- [x] `prototype_core_loop.py` — CLI prototype with Anthropic SDK
- [x] `mcp_server.py` — MCP server exposing 8 tools
- [x] `skills/agent_skills.py` — 5 skill classes + pipeline runner
- [x] `specs/discovery-log.md` — Full context analysis
- [x] All context files loaded and searchable
- [x] Cross-channel identity resolution working
- [x] Three-tier escalation logic implemented
- [x] Channel-specific formatting (WhatsApp ≤1600 chars, email greeting/sign-off)
- [x] `--test` flag runs all sample tickets without errors

---

## Stage 2 Deliverables ✅

### Infrastructure
- [x] `database/schema.sql` — PostgreSQL schema with pgvector
- [x] `database/seed_knowledge_base.py` — KB seeding from product-docs.md
- [x] `docker-compose.yml` — Local dev stack (postgres + kafka + api + worker)
- [x] `Dockerfile` — Multi-stage production container
- [x] `k8s/` — Kubernetes manifests with HPA auto-scaling

### Agent
- [x] `agent/tools.py` — 7 `@function_tool` decorated async functions
- [x] `agent/prompts.py` — Production system prompt with all rules
- [x] `agent/customer_success_agent.py` — OpenAI Agents SDK agent
- [x] `process_customer_message()` returns `{response_text, ticket_id, escalated, tool_calls_made}`
- [x] `MaxTurnsExceeded` handled gracefully (escalates to human)
- [x] All exceptions handled with fallback message

### Channels
- [x] `channels/whatsapp_handler.py` — Twilio signature validation + background processing
- [x] `channels/gmail_handler.py` — OAuth2 authentication + poll_inbox + send_reply
- [x] `api/main.py` — FastAPI with all 6 endpoints
- [x] Web form `POST /support` returns ticket ref immediately

### Workers
- [x] `workers/message_processor.py` — Kafka consumer with DLQ + graceful shutdown
- [x] `workers/metrics_collector.py` — Metrics aggregation worker

### Tests
- [x] `tests/test_agent.py` — Tool parity, output contract, escalation, Pydantic schemas
- [x] `tests/test_channels.py` — WhatsApp, Gmail, web form unit tests
- [x] `tests/test_skills.py` — All 5 skill classes + pipeline
- [x] `pytest.ini` configured with asyncio_mode=auto

---

## Pre-Production Verification

### Environment
- [ ] All env vars in `.env` are filled (copy from `.env.example`)
- [ ] Gmail OAuth token generated (`credentials/gmail_token.json`)
- [ ] Twilio webhook URL configured in Twilio console
- [ ] K8s secrets applied with real base64-encoded values

### Database
- [ ] `docker-compose up postgres` starts cleanly
- [ ] Schema applies without errors (check `docker logs flowforge-postgres`)
- [ ] `python -m database.seed_knowledge_base` completes with ≥ 10 chunks

### Agent
- [ ] `python prototype_core_loop.py --test --limit 5` passes all 5 sample tickets
- [ ] `pytest tests/test_agent.py -m "not integration"` passes
- [ ] `pytest tests/test_channels.py` passes
- [ ] `pytest tests/test_skills.py` passes

### API
- [ ] `docker-compose up api` starts and `/health` returns `{"status": "ok"}`
- [ ] POST to `/support` with test payload returns `{"status": "received", "ticket_id": "TKT-WEB-..."}`
- [ ] Web form at `/form` renders correctly in browser

### Channels
- [ ] WhatsApp: test message via Twilio test webhook returns 200
- [ ] Gmail: test email to support address triggers `poll_inbox()`

### Workers
- [ ] `docker-compose up worker` starts without Kafka connection errors
- [ ] Message produced to `flowforge.tickets.inbound` is consumed and agent runs
- [ ] Failed messages land in `flowforge.tickets.dlq`

---

## Go-Live Checklist

- [ ] DNS: `api.flowforge.io` → K8s LoadBalancer
- [ ] TLS: cert-manager or pre-installed TLS cert
- [ ] Twilio webhook URL updated to `https://api.flowforge.io/webhook/whatsapp`
- [ ] Gmail Pub/Sub push configured (optional — fall back to polling if not)
- [ ] Monitoring alerts set for DLQ size > 5 and escalation rate > 20%
- [ ] On-call runbook linked to escalation tickets
- [ ] First 50 tickets reviewed by human for quality assurance

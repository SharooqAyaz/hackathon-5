# Discovery Log — FlowForge Customer Success FTE
*Stage 1 Incubation | hackathon-05*

---

## Session 1 — Ticket Analysis (2025-01-15)

### Channel Breakdown (55 tickets)
| Channel  | Count | % |
|----------|-------|---|
| WhatsApp | 23    | 41.8% |
| Email    | 16    | 29.1% |
| Web Form | 16    | 29.1% |

### Email Characteristics
- Average body: ~85 words — thorough, complete context
- Always formal: greeting + full name + title + company sign-off
- Zero emojis, zero slang — pure professional correspondence
- Customers self-include: plan tier, dates, charge amounts, workflow IDs
- Multi-part questions → numbered lists in the message itself

### WhatsApp Characteristics
- Average body: ~17 words — 5× shorter than email
- First names only (Dan, Priya, Marcus, Ravi)
- Emoji usage: 17% of tickets (😤 😱 💙 😭) — always emotionally meaningful
- Slang: "bro", "quick q", "quick one", "btw", double question marks "Help??"
- 2 non-English tickets: Portuguese (CUST-2233 Carlos) + French (CUST-5578 Camille)
- Zero sign-offs — message ends abruptly after the question

### Web Form Characteristics
- Average body: ~57 words — between WhatsApp and email
- Often team accounts: "Operations Team", "IT Admin BigCorp", "LogicWave DevOps"
- High technical specificity: includes Workflow IDs, numbered requirements, deadlines
- Zero emojis — professional/structured submissions
- Inconsistent greetings (some have, many don't)

---

## Session 2 — Cross-Channel Customer Sightings

### Confirmed Cross-Channel (actual multi-channel contact)
| Customer   | Channels Used         | Tickets          | Pattern |
|------------|----------------------|------------------|---------|
| CUST-4421 (Sarah Mitchell) | Email + WhatsApp + Email | TKT-001, TKT-011, TKT-038 | Emailed at 9:12am. No response by 2pm → switched to WhatsApp. Manually referenced "TKT-001 i think". Next day emailed back with self-resolved update. |

**Critical finding:** Sarah typed her own ticket ID into WhatsApp. Customers WILL self-identify across channels — the system MUST be able to receive and link that reference.

### Same-Channel Repeaters (also important for unified history)
| Customer   | Pattern |
|------------|---------|
| CUST-1103 (Jennifer K.) | Billing dispute 10:30am → 3h no response → furious follow-up 1:40pm threatening chargeback |
| CUST-3312 (Ryan) | Cancellation request Jan 15 → 25h later changed mind, wanted discount instead |

**Key insight for Ryan:** Without memory of TKT-015, TKT-037 looks like a generic pricing question. The agent would miss the live retention window entirely.

---

## Session 3 — Top Issues Discovered

| # | Topic | Ticket Count | Priority |
|---|-------|-------------|----------|
| 1 | Plan limits & upgrade paths | 5 | High |
| 2 | Trigger not firing / silent failures | 3 | High |
| 3 | Auth failures / OAuth reconnect | 3 | High |
| 4 | Billing disputes & refunds | 4 | Critical (escalation) |
| 5 | Trial expiry anxiety | 2 | Medium (churn risk) |
| 6 | Compliance & legal (GDPR, HIPAA, SOC2) | 4 | Critical (escalation) |
| 7 | Cancellation & churn | 4 | High (revenue risk) |
| 8 | Integration how-tos | 8 | High (volume) |
| 9 | Production-critical failures | 5 | Critical |
| 10 | Enterprise features & upgrades | 7 | High (revenue) |

---

## Session 4 — Edge Cases Found During Testing

| # | Edge Case | How to Handle | Test Case |
|---|-----------|--------------|-----------|
| 1 | Empty message body | Ask clarifying question, create ticket | TKT-XXX |
| 2 | Non-English message (Portuguese, French) | Detect language, respond in same language | TKT-013, TKT-046 |
| 3 | Message references a prior ticket ID | Parse ticket ref, load that ticket's context | TKT-011 |
| 4 | ALL CAPS rage message | Tier 2 escalation, one de-escalation response | TKT-041 |
| 5 | "Is it down?" with no other context | Check status.flowforge.io first, then investigate | TKT-008 |
| 6 | Customer on wrong plan for requested feature | Explain what IS available on their plan, suggest upgrade | TKT-028 |
| 7 | Self-resolved update from customer | Close ticket, no action needed | TKT-038 |
| 8 | Multiple open tickets same customer | Acknowledge prior context, don't re-ask resolved questions | CUST-4421 |
| 9 | Deleted workflow panic | Empathize, escalate immediately — do NOT promise recovery | TKT-035 |
| 10 | Airtable legacy API key (deprecated Jan 2024) | Standard fix: migrate to PAT, give exact steps | TKT-007, TKT-022 |
| 11 | WhatsApp user with no email | Ask for email to create unified CRM record | Multiple |
| 12 | Security incident (data exposure) | STOP — no advice — route to security@flowforge.io + on-call | TKT-049 |
| 13 | HIPAA / BAA request | STOP — NEVER confirm compliance — route to legal | TKT-020 |
| 14 | Chargeback threat | Immediate escalation to billing, confirm 4h SLA | TKT-010 |
| 15 | Workflow "Success" but action didn't execute | Check Slack reconnect — common after workspace change | TKT-016 |

---

## Session 5 — Response Pattern Discoveries

### What worked for Email
- Start with exact fix, not preamble
- `Settings → Integrations → [App] → Reconnect` format is very clear
- Numbered steps for multi-step fixes reduce follow-ups
- Closing with "Let us know if anything else comes up" > "Please don't hesitate"

### What worked for WhatsApp
- "Go to Settings → Integrations → [App] → hit Reconnect. Takes 30 seconds."
- One sentence answer + one action = done
- Emoji OK if customer used one (Sophie 💙 → we can match that register)
- For anxious customers: reassure first, fix second

### What worked for Web Form
- "Hi [Name]," opener + numbered steps + no sign-off = clean and fast
- Medium length — don't under-explain like WhatsApp, don't over-explain like email
- When answering complex multi-part questions, use a small table

---

## Session 6 — Escalation Rule Crystallization

### Tier 1 Keywords (immediate route, no AI response)
- Security: "data breach", "data exposure", "compromised", "hacked", "unauthorized access"
- Legal: "my lawyer", "lawsuit", "sue", "litigation", "GDPR complaint to DPA"
- Chargeback: "dispute with my bank", "chargeback", "will dispute this charge"
- Contract: "DPA amendment", "BAA", "Business Associate Agreement", "NDA"
- HIPAA: "HIPAA", "PHI", "protected health information", "patient data"

### Tier 2 Triggers (one AI response + human flag)
- Refund request (any amount)
- Cancellation intent ("want to cancel", "not using anymore")
- Discount request ("get a discount", "too expensive")
- Data recovery ("deleted workflow", "can it be recovered")
- Production-critical failure (>30 min stuck)
- Account lockout / SSO failure
- ALL CAPS rage writing (3+ all-caps words in message)
- Sentiment: furious or alarmed

### Tier 3 Signals (AI handles + 24h review queue)
- Feature requests
- Partnership/reseller inquiries
- Bug reports with reproducible steps
- Non-English tickets (low translation confidence)
- ALL Enterprise account tickets (higher-touch policy)

---

## Session 7 — Performance Baseline

Tested against 10 sample tickets:
- Average response time: ~2.1 seconds (well under 3s target)
- Correct escalation decision: 9/10 (90%)
- Correct channel formatting: 10/10 (100%)
- Knowledge base coverage: 8/10 queries found relevant docs
- Escalation rate on sample: 4/10 = 40% (above target — investigate why)

**Investigation:** High escalation rate driven by billing/refund tickets in sample.
In production, billing = 15-20% of volume. Acceptable. Other escalations correct.

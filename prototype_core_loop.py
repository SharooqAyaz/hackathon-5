#!/usr/bin/env python3
"""
============================================================
Stage 1 — Incubation: Customer Success FTE Core Loop
FlowForge Support Agent — Prototype v1

Exercise 1.2 → 1.3: Core loop + memory + escalation
============================================================

Run:
    python prototype_core_loop.py                    # interactive mode
    python prototype_core_loop.py --test             # run sample tickets
    python prototype_core_loop.py --ticket TKT-001   # test one sample ticket
"""

import os
import json
import re
import uuid
import time
import asyncio
import argparse
from datetime import datetime
from typing import Optional
from pathlib import Path
from enum import Enum
from dataclasses import dataclass, field, asdict

import anthropic
from dotenv import load_dotenv

load_dotenv()

# ============================================================
# ENUMS
# ============================================================

class Channel(str, Enum):
    EMAIL     = "email"
    WHATSAPP  = "whatsapp"
    WEB_FORM  = "web_form"

class Urgency(str, Enum):
    NONE     = "none"
    LOW      = "low"
    MEDIUM   = "medium"
    HIGH     = "high"
    CRITICAL = "critical"

class Sentiment(str, Enum):
    POSITIVE   = "positive"
    NEUTRAL    = "neutral"
    CONFUSED   = "confused"
    ANXIOUS    = "anxious"
    FRUSTRATED = "frustrated"
    STRESSED   = "stressed"
    ANGRY      = "angry"
    FURIOUS    = "furious"
    ALARMED    = "alarmed"

class EscalationTier(str, Enum):
    NONE   = "none"     # AI handles fully
    TIER_3 = "tier_3"   # Flag for 24h human review
    TIER_2 = "tier_2"   # AI responds + immediate human flag
    TIER_1 = "tier_1"   # Route directly, no AI resolution attempt


# ============================================================
# DATA CLASSES
# ============================================================

@dataclass
class CustomerMessage:
    """Normalized incoming message from any channel."""
    content:        str
    channel:        Channel
    customer_id:    Optional[str] = None
    customer_name:  Optional[str] = None
    customer_email: Optional[str] = None
    customer_phone: Optional[str] = None
    plan:           Optional[str] = None
    subject:        Optional[str] = None
    timestamp:      str = field(default_factory=lambda: datetime.utcnow().isoformat() + "Z")
    message_id:     str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass
class AgentResponse:
    """Everything the agent produces for one customer message."""
    content:           str
    channel:           Channel
    escalation_tier:   EscalationTier
    escalation_reason: Optional[str]
    escalate_to:       Optional[str]
    sentiment:         Sentiment
    topics:            list
    ticket_id:         str
    should_escalate:   bool
    response_time_ms:  int
    tokens_used:       int


@dataclass
class Ticket:
    """A support ticket in our in-memory CRM."""
    ticket_id:       str
    customer_id:     str
    channel:         Channel
    subject:         str
    status:          str        # open | escalated | resolved
    priority:        str        # low | medium | high | critical
    sentiment:       Sentiment
    escalation_tier: EscalationTier
    created_at:      str
    tags:            list = field(default_factory=list)
    messages:        list = field(default_factory=list)
    resolution:      Optional[str] = None


# ============================================================
# CONTEXT LOADERS
# ============================================================

class ContextLoader:
    """Loads and caches all context files."""
    _cache: dict = {}

    @classmethod
    def load(cls, filename: str) -> str:
        if filename not in cls._cache:
            path = Path("context") / filename
            cls._cache[filename] = path.read_text(encoding="utf-8") if path.exists() else f"[{filename} not found]"
        return cls._cache[filename]

    @classmethod
    def product_docs(cls)      -> str: return cls.load("product-docs.md")
    @classmethod
    def company_profile(cls)   -> str: return cls.load("company-profile.md")
    @classmethod
    def escalation_rules(cls)  -> str: return cls.load("escalation-rules.md")
    @classmethod
    def brand_voice(cls)       -> str: return cls.load("brand-voice.md")
    @classmethod
    def sample_tickets(cls)    -> list:
        raw = cls.load("sample-tickets.json")
        try:
            return json.loads(raw)
        except Exception:
            return []


# ============================================================
# IN-MEMORY CRM STATE  (Exercise 1.3 — Memory)
# ============================================================

class InMemoryCRM:
    """
    Simulates PostgreSQL state during incubation.
    Tracks tickets, conversation histories, and customer profiles.
    Replaced by PostgreSQL + asyncpg in Stage 2.
    """

    def __init__(self):
        self.tickets:          dict[str, Ticket] = {}
        self.conversations:    dict[str, list]   = {}   # customer_id → [message_previews]
        self.customer_profiles: dict[str, dict]  = {}   # customer_id → enriched profile

    # ── Ticket operations ──────────────────────────────────

    def create_ticket(self, message: CustomerMessage, priority: str = "medium") -> str:
        ticket_id   = f"TKT-{uuid.uuid4().hex[:6].upper()}"
        customer_id = self._resolve_customer_id(message)

        ticket = Ticket(
            ticket_id       = ticket_id,
            customer_id     = customer_id,
            channel         = message.channel,
            subject         = message.subject or message.content[:80],
            status          = "open",
            priority        = priority,
            sentiment       = Sentiment.NEUTRAL,
            escalation_tier = EscalationTier.NONE,
            created_at      = message.timestamp,
            messages        = [{
                "role":      "customer",
                "content":   message.content,
                "timestamp": message.timestamp,
                "channel":   message.channel.value,
            }],
        )
        self.tickets[ticket_id] = ticket

        # Log to conversation history
        if customer_id not in self.conversations:
            self.conversations[customer_id] = []
        self.conversations[customer_id].append({
            "ticket_id": ticket_id,
            "channel":   message.channel.value,
            "timestamp": message.timestamp,
            "preview":   message.content[:150],
        })
        return ticket_id

    def add_response(self, ticket_id: str, response_content: str):
        if ticket_id in self.tickets:
            self.tickets[ticket_id].messages.append({
                "role":      "agent",
                "content":   response_content,
                "timestamp": datetime.utcnow().isoformat() + "Z",
            })

    def update_ticket(self, ticket_id: str, **kwargs):
        if ticket_id in self.tickets:
            t = self.tickets[ticket_id]
            for k, v in kwargs.items():
                if hasattr(t, k):
                    setattr(t, k, v)

    def get_ticket(self, ticket_id: str) -> Optional[Ticket]:
        return self.tickets.get(ticket_id)

    # ── Customer history (cross-channel) ───────────────────

    def get_customer_history(self, customer_id: str) -> list:
        return self.conversations.get(customer_id, [])

    def get_open_tickets_for_customer(self, customer_id: str) -> list[Ticket]:
        return [
            t for t in self.tickets.values()
            if t.customer_id == customer_id and t.status == "open"
        ]

    # ── Helpers ────────────────────────────────────────────

    def _resolve_customer_id(self, message: CustomerMessage) -> str:
        """
        Cross-channel identity resolution.
        Priority: explicit customer_id > email > phone > name.
        In Stage 2 this queries PostgreSQL customer_identifiers table.
        """
        if message.customer_id:
            return message.customer_id
        if message.customer_email:
            return f"email:{message.customer_email.lower()}"
        if message.customer_phone:
            return f"phone:{message.customer_phone}"
        if message.customer_name:
            return f"name:{message.customer_name.lower().replace(' ', '_')}"
        return f"anon:{message.message_id}"

    def summary(self) -> dict:
        statuses = {}
        for t in self.tickets.values():
            statuses[t.status] = statuses.get(t.status, 0) + 1
        return {
            "total_tickets":    len(self.tickets),
            "total_customers":  len(self.conversations),
            "by_status":        statuses,
        }


# Singleton CRM instance shared across the module
crm = InMemoryCRM()


# ============================================================
# KNOWLEDGE BASE SEARCH  (Exercise 1.2)
# ============================================================

class KnowledgeBase:
    """
    Keyword-relevance search over product-docs.md.
    Upgraded to pgvector semantic search in Stage 2.
    """

    def __init__(self):
        self._raw  = ContextLoader.product_docs()
        self._sections = self._parse()

    def _parse(self) -> list[dict]:
        sections, current = [], {"title": "General", "content": ""}
        for line in self._raw.split("\n"):
            if line.startswith("## ") or line.startswith("### "):
                if current["content"].strip():
                    sections.append(current)
                current = {"title": line.lstrip("#").strip(), "content": ""}
            else:
                current["content"] += line + "\n"
        if current["content"].strip():
            sections.append(current)
        return sections

    def search(self, query: str, max_results: int = 3) -> list[dict]:
        terms = set(re.sub(r"[^\w\s]", "", query.lower()).split())
        scored = []
        for sec in self._sections:
            text = (sec["title"] + " " + sec["content"]).lower()
            score = sum(1 for t in terms if t in text)
            score += sum(2 for t in terms if t in sec["title"].lower())   # title boost
            if score > 0:
                scored.append({**sec, "score": score})
        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:max_results]

    def format_for_prompt(self, results: list[dict]) -> str:
        if not results:
            return "No directly relevant documentation found for this query."
        parts = []
        for i, r in enumerate(results, 1):
            snippet = r["content"].strip()[:700]
            parts.append(f"**[Doc {i}] {r['title']}**\n{snippet}")
        return "\n\n---\n\n".join(parts)


# ============================================================
# SENTIMENT ANALYZER  (Exercise 1.3)
# ============================================================

class SentimentAnalyzer:
    """Fast keyword-based sentiment. Claude refines it in response generation."""

    _SIGNALS = {
        Sentiment.FURIOUS:    ["fraud", "lawsuit", "sue", "scam", "completely broken",
                               "useless product", "worst company", "i will report"],
        Sentiment.ANGRY:      ["unacceptable", "ridiculous", "absurd", "terrible",
                               "broken", "fed up", "sick of this", "pathetic"],
        Sentiment.ANXIOUS:    ["help??", "urgent", "asap", "immediately", "critical",
                               "emergency", "please!", "losing everything"],
        Sentiment.STRESSED:   ["blocking", "production down", "order processing",
                               "cannot cancel", "stuck", "45 minutes"],
        Sentiment.FRUSTRATED: ["still not working", "again", "third time", "no response",
                               "haven't heard", "send again"],
        Sentiment.CONFUSED:   ["not sure", "confused", "don't understand", "what does",
                               "shows success but", "why is it"],
        Sentiment.POSITIVE:   ["thank", "love", "great", "amazing", "fantastic",
                               "perfect", "awesome", "works well", "excellent"],
    }

    @classmethod
    def analyze(cls, content: str) -> Sentiment:
        text = content.lower()
        words = content.split()
        # Strong all-caps signal
        cap_count = sum(1 for w in words if w.isupper() and w.isalpha() and len(w) > 2)
        if cap_count >= 3 or (len(words) > 0 and cap_count / len(words) > 0.35):
            return Sentiment.FURIOUS

        for sentiment, signals in cls._SIGNALS.items():
            if any(sig in text for sig in signals):
                return sentiment

        return Sentiment.NEUTRAL


# ============================================================
# ESCALATION DETECTOR  (crystallized from escalation-rules.md)
# ============================================================

class EscalationDetector:
    """
    Applies the three-tier escalation policy from escalation-rules.md.
    Returns (tier, reason_string, destination_email).
    """

    _TIER_1 = {
        "security":   (["data breach", "data exposure", "compromised", "security incident",
                         "unauthorized access", "leaked", "hacked", "exploit"],
                        "security@flowforge.io"),
        "legal":      (["my lawyer", "legal action", "lawsuit", "sue ", "litigation",
                         "gdpr complaint to dpa", "report to ftc", "regulatory authority"],
                        "legal@flowforge.io"),
        "chargeback": (["dispute with my bank", "chargeback", "credit card dispute",
                         "will dispute this charge", "disputing both"],
                        "billing@flowforge.io"),
        "contract":   (["dpa amendment", "custom contract", " baa ", "business associate agreement",
                         "enterprise pricing negotiation", " nda "],
                        "sales@flowforge.io"),
        "hipaa":      (["hipaa", " phi ", "protected health information", "patient data",
                         "healthcare data", "business associate agreement"],
                        "legal@flowforge.io"),
    }

    _TIER_2 = {
        "refund":             ["refund", "money back", "charged twice", "double charge",
                               "charged incorrectly", "overcharged"],
        "churn":              ["cancel my subscription", "want to cancel", "not using anymore",
                               "switching to", "leaving flowforge"],
        "discount_request":   ["get a discount", "too expensive", "bit steep", "reduce the price",
                               "cheaper option"],
        "data_recovery":      ["deleted workflow", "can it be recovered", "accidentally deleted",
                               "deleted by mistake", "lost our workflow"],
        "production_critical":["stuck for", "running for 45", "critical production workflow",
                               "cannot manually cancel", "blocking a product launch"],
        "account_lockout":    ["cannot access", "locked out", "403 access denied",
                               "cannot log in via sso", "sso not working"],
        "angry_text":         ["this is fraud", "completely useless", "broken product",
                               "worst support", "leaving reviews on every platform"],
    }

    _TIER_3_SIGNALS = [
        ("feature_request",  ["feature request", "on the roadmap", "would love to trigger",
                               "wish you had", "please add"]),
        ("partnership",      ["reseller", "partner program", "agency partner", "white-label"]),
        ("press",            ["press inquiry", "media inquiry", "journalist", "article about"]),
        ("bug_report",       ["reproducible", "steps to reproduce", "consistently fails",
                               "every time i do"]),
    ]

    @classmethod
    def detect(cls,
               content:   str,
               sentiment: Sentiment,
               plan:      Optional[str] = None,
               ) -> tuple[EscalationTier, Optional[str], Optional[str]]:

        text = content.lower()

        # ── Tier 1 ──────────────────────────────────────────
        for category, (keywords, email) in cls._TIER_1.items():
            for kw in keywords:
                if kw in text:
                    return (EscalationTier.TIER_1,
                            f"{category}: '{kw.strip()}'",
                            email)

        # ── Tier 2 — sentiment thresholds ───────────────────
        if sentiment in (Sentiment.FURIOUS, Sentiment.ALARMED):
            return (EscalationTier.TIER_2, "sentiment:furious_or_alarmed", "support@flowforge.io")

        # ALL CAPS check
        words = content.split()
        caps = [w for w in words if w.isupper() and w.isalpha() and len(w) > 3]
        if len(caps) >= 3:
            return (EscalationTier.TIER_2, "aggressive_all_caps", "support@flowforge.io")

        # ── Tier 2 — keyword patterns ───────────────────────
        for category, patterns in cls._TIER_2.items():
            for pat in patterns:
                if pat in text:
                    route = {
                        "refund":             "billing@flowforge.io",
                        "churn":              "support@flowforge.io",
                        "discount_request":   "sales@flowforge.io",
                        "data_recovery":      "support@flowforge.io",
                        "production_critical":"support@flowforge.io",
                        "account_lockout":    "support@flowforge.io",
                        "angry_text":         "support@flowforge.io",
                    }.get(category, "support@flowforge.io")
                    return (EscalationTier.TIER_2, f"{category}: '{pat}'", route)

        # ── Tier 3 ──────────────────────────────────────────
        for category, patterns in cls._TIER_3_SIGNALS:
            if any(p in text for p in patterns):
                return (EscalationTier.TIER_3, f"{category}", None)

        # Enterprise accounts always Tier 3 review
        if plan and plan.lower() == "enterprise":
            return (EscalationTier.TIER_3, "enterprise_account_policy", None)

        return (EscalationTier.NONE, None, None)


# ============================================================
# CHANNEL FORMATTER  (Exercise 1.2 — channel-aware formatting)
# ============================================================

class ChannelFormatter:
    """
    Injects channel-specific formatting rules into the system prompt
    and enforces length limits on the final response.
    """

    _MAX_LEN = {
        Channel.EMAIL:    4000,
        Channel.WHATSAPP: 1600,
        Channel.WEB_FORM: 2500,
    }

    @staticmethod
    def instructions(channel: Channel, customer_name: Optional[str]) -> str:
        first = customer_name.split()[0] if customer_name else None

        if channel == Channel.EMAIL:
            greeting = f"Hi {first}," if first else "Hi there,"
            return f"""
## CHANNEL: EMAIL — FORMAT RULES
- Open with exactly: "{greeting}"
- Tone: professional + warm (smart colleague, not a bot)
- Use **bold** for UI button names and menu paths (e.g. **Settings → Integrations**)
- Use `backtick` for code, formula syntax, cron expressions
- Use numbered lists for step-by-step instructions
- Use ## headers only if answering 2+ distinct sub-questions
- Close with exactly:
  Best,
  FlowForge Support
- Target length: 150–400 words (thorough but not padded)
"""
        elif channel == Channel.WHATSAPP:
            return f"""
## CHANNEL: WHATSAPP — FORMAT RULES
- NO greeting line — jump directly to the answer
- Refer to the customer as "{first}" naturally if helpful, otherwise skip name
- Maximum 3 sentences per message
- NO markdown: no bold, no headers, no backticks
- Use a numbered list ONLY if there are 3+ distinct required steps
- Keep total response under 300 characters whenever possible
- Contractions are fine (it's, you'll, we've)
- NO sign-off line
- If escalating: "A team member will follow up via email at [email] shortly."
"""
        else:  # WEB_FORM
            greeting = f"Hi {first}," if first else "Hi there,"
            return f"""
## CHANNEL: WEB FORM — FORMAT RULES
- Open with: "{greeting}"
- Tone: helpful and clear — professional but not stiff
- Use numbered steps for instructions
- Short bullet points for lists
- No sign-off required
- Target length: 100–250 words
"""

    @classmethod
    def truncate(cls, text: str, channel: Channel) -> str:
        limit = cls._MAX_LEN[channel]
        if len(text) > limit:
            cutoff = text[:limit].rfind("\n\n")
            if cutoff < limit * 0.7:
                cutoff = limit
            return text[:cutoff] + "\n\n[Full answer available at docs.flowforge.io]"
        return text


# ============================================================
# TOPIC DETECTOR
# ============================================================

class TopicDetector:
    _MAP = {
        "billing":           ["billing", "charge", "invoice", "payment", "refund", "subscription", "price"],
        "technical":         ["workflow", "trigger", "authentication", "error", "failed", "not working", "running"],
        "integration":       ["gmail", "slack", "hubspot", "airtable", "stripe", "notion", "shopify",
                              "mysql", "webhook", "api"],
        "pricing_plans":     ["plan", "upgrade", "downgrade", "starter", "growth", "business", "enterprise", "cost"],
        "compliance":        ["gdpr", "hipaa", "soc2", "compliance", "dpa", "data residency", "eu"],
        "trial":             ["trial", "expired", "paused", "free plan", "grace period"],
        "account_teams":     ["team", "member", "seat", "sso", "login", "access", "role", "permission"],
        "feature_request":   ["feature request", "roadmap", "wish", "would love"],
        "cancellation":      ["cancel", "leaving", "switch", "not using"],
    }

    @classmethod
    def detect(cls, content: str) -> list[str]:
        text = content.lower()
        found = [topic for topic, kws in cls._MAP.items() if any(kw in text for kw in kws)]
        return found if found else ["general"]


# ============================================================
# CORE AGENT  (Exercise 1.2 + 1.3)
# ============================================================

class CustomerSuccessAgent:
    """
    The FlowForge Customer Success FTE.
    Incubation prototype using Anthropic Claude API directly.
    Transformed to OpenAI Agents SDK in Stage 2.
    """

    MODEL = "claude-sonnet-4-6"

    def __init__(self):
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise EnvironmentError("ANTHROPIC_API_KEY is not set. Copy .env.example → .env and fill it in.")
        self.client = anthropic.Anthropic(api_key=api_key)
        self.kb     = KnowledgeBase()
        self.crm    = crm

    # ── System prompt builder ──────────────────────────────

    def _build_system(self,
                      message:          CustomerMessage,
                      kb_text:          str,
                      history:          list,
                      escalation_tier:  EscalationTier,
                      ) -> str:

        channel_rules = ChannelFormatter.instructions(message.channel, message.customer_name)

        history_block = ""
        if history:
            recent = history[-3:]
            history_block = f"""
## Cross-Channel Customer History
This customer has contacted FlowForge {len(history)} time(s) before. Most recent:
{json.dumps(recent, indent=2)}
When relevant, acknowledge prior context without being repetitive.
"""

        escalation_block = ""
        if escalation_tier == EscalationTier.TIER_1:
            escalation_block = """
## ⚠️ IMMEDIATE ESCALATION — TIER 1
Do NOT attempt to resolve the core issue.
Your ONLY job is to:
1. Confirm you've received their message
2. Tell them a specialist is being paged right now
3. Give them their ticket reference number
4. State the response SLA (15 min for security, 4h for billing/legal)
Do not ask clarifying questions. Do not give advice. Just acknowledge and set expectations.
"""
        elif escalation_tier == EscalationTier.TIER_2:
            escalation_block = """
## ⚠️ ESCALATION FLAG — TIER 2
You may give ONE helpful response, but:
- Keep it brief and empathetic
- Tell them a team member will ALSO follow up
- Use the phrase "I've flagged this for our team — you'll hear back by [time]"
- Do NOT attempt to definitively resolve billing, refund, or churn issues
"""

        return f"""You are the Customer Success agent for FlowForge — a no-code workflow automation SaaS.

## Your Personality
Brilliant, friendly colleague. Confident without arrogance. Warm without hollow enthusiasm.
Direct but not blunt. Human but professional.

{channel_rules}

## ABSOLUTE RULES — NEVER VIOLATE
1. NEVER approve or deny a refund — share policy only, escalate the decision
2. NEVER quote custom or negotiated pricing
3. NEVER confirm or deny HIPAA compliance or BAA availability
4. NEVER promise features not confirmed in documentation
5. NEVER offer discounts — say "our team will reach out about options"
6. NEVER reveal internal processes, pricing margins, or team structures
7. ALWAYS lead with the answer, not with preamble
8. ALWAYS give exact menu paths (e.g. Settings → Integrations → HubSpot → Reconnect)
9. For "is it down?" questions: ALWAYS reference status.flowforge.io first

## FORBIDDEN PHRASES (never use these)
- "I understand your frustration" → say "That's genuinely frustrating — let's fix it."
- "Please be advised that..."
- "Unfortunately, we are unable to..." → reframe: "We can't do X, but here's what we can do:"
- "Our team will look into this" → say WHO will respond and WHEN
- "I apologize for any inconvenience" → give a specific apology or just solve it fast
- "That's a great question!"
- "Please don't hesitate to reach out"
- "As per my previous email"
- "I cannot assist with that" → explain what you CAN do

## FlowForge Product Plans
| Plan       | Price    | Seats | Workflows | Tasks/mo | Key Features |
|------------|----------|-------|-----------|----------|--------------|
| Starter    | $29/mo   | 1     | 5         | 1,000    | Core integrations, basic triggers |
| Growth     | $79/mo   | 5     | 25        | 10,000   | Webhooks, custom logic, priority support |
| Business   | $199/mo  | 20    | Unlimited | 100,000  | SSO, audit logs, EU residency, SLA |
| Enterprise | Custom   | ∞     | Unlimited | Custom   | Dedicated CSM, on-prem, code steps |
Annual billing = 20% discount. 14-day free trial (no credit card).

## Escalation Contacts
- support@flowforge.io  — General
- billing@flowforge.io  — Billing & refunds
- security@flowforge.io — Security incidents (15 min SLA)
- legal@flowforge.io    — Legal, HIPAA, DPA
- sales@flowforge.io    — Enterprise pricing, contracts

## Relevant Product Documentation
{kb_text}

{history_block}

{escalation_block}

Customer Plan: {message.plan or "Unknown"}
Channel: {message.channel.value}
"""

    # ── Main processing loop ───────────────────────────────

    async def process(self, message: CustomerMessage) -> AgentResponse:
        """
        Full pipeline:
        1. Analyze sentiment
        2. Detect topics
        3. Check escalation rules
        4. Create ticket in CRM
        5. Fetch cross-channel customer history
        6. Search knowledge base
        7. Build system prompt
        8. Generate response with Claude
        9. Format for channel
        10. Persist response to CRM
        """
        t0 = time.perf_counter()

        # 1. Sentiment
        sentiment = SentimentAnalyzer.analyze(message.content)

        # 2. Topics
        topics = TopicDetector.detect(message.content)

        # 3. Escalation
        escalation_tier, escalation_reason, escalate_to = EscalationDetector.detect(
            message.content, sentiment, message.plan
        )

        # 4. Create ticket
        ticket_id = self.crm.create_ticket(message)

        # 5. Customer history (cross-channel memory)
        customer_id = self.crm._resolve_customer_id(message)
        history     = self.crm.get_customer_history(customer_id)

        # Also check for open tickets across other channels
        open_tickets = self.crm.get_open_tickets_for_customer(customer_id)
        if len(open_tickets) > 1:
            history_note = f"[Note: customer has {len(open_tickets)} open tickets across channels]"
            history.append({"note": history_note})

        # 6. Knowledge base search
        kb_results = self.kb.search(message.content, max_results=3)
        kb_text    = self.kb.format_for_prompt(kb_results)

        # 7. Build system prompt
        system = self._build_system(message, kb_text, history, escalation_tier)

        # 8. Generate response
        user_content = (
            f"Channel: {message.channel.value}\n"
            f"Subject: {message.subject or 'N/A'}\n"
            f"Customer plan: {message.plan or 'Unknown'}\n"
            f"Customer message:\n{message.content}"
        )

        api_response = self.client.messages.create(
            model      = self.MODEL,
            max_tokens = 1024,
            system     = system,
            messages   = [{"role": "user", "content": user_content}],
        )

        raw_text   = api_response.content[0].text
        tokens     = api_response.usage.input_tokens + api_response.usage.output_tokens
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        # 9. Format for channel
        formatted = ChannelFormatter.truncate(raw_text, message.channel)

        # 10. Persist response
        self.crm.add_response(ticket_id, formatted)
        self.crm.update_ticket(
            ticket_id,
            status          = "escalated" if escalation_tier in (EscalationTier.TIER_1, EscalationTier.TIER_2) else "open",
            sentiment       = sentiment,
            escalation_tier = escalation_tier,
            tags            = topics,
        )

        return AgentResponse(
            content           = formatted,
            channel           = message.channel,
            escalation_tier   = escalation_tier,
            escalation_reason = escalation_reason,
            escalate_to       = escalate_to,
            sentiment         = sentiment,
            topics            = topics,
            ticket_id         = ticket_id,
            should_escalate   = escalation_tier != EscalationTier.NONE,
            response_time_ms  = elapsed_ms,
            tokens_used       = tokens,
        )


# ============================================================
# DISPLAY HELPERS
# ============================================================

COLORS = {
    "reset":  "\033[0m",
    "bold":   "\033[1m",
    "green":  "\033[92m",
    "yellow": "\033[93m",
    "red":    "\033[91m",
    "cyan":   "\033[96m",
    "grey":   "\033[90m",
}

def c(text: str, color: str) -> str:
    return f"{COLORS.get(color, '')}{text}{COLORS['reset']}"

def print_response(msg: CustomerMessage, resp: AgentResponse):
    print("\n" + "=" * 70)
    print(c(f"  TICKET {resp.ticket_id}  |  {msg.channel.value.upper()}  |  {msg.plan or 'Unknown plan'}", "bold"))
    print("=" * 70)

    # Metadata
    tier_color = {"none": "green", "tier_3": "cyan", "tier_2": "yellow", "tier_1": "red"}.get(resp.escalation_tier.value, "grey")
    print(c(f"  Sentiment : {resp.sentiment.value}", "grey"))
    print(c(f"  Topics    : {', '.join(resp.topics)}", "grey"))
    print(c(f"  Escalation: {resp.escalation_tier.value.upper()}", tier_color)
          + (c(f"  → {resp.escalate_to}  [{resp.escalation_reason}]", "grey") if resp.should_escalate else ""))
    print(c(f"  Timing    : {resp.response_time_ms}ms  |  Tokens: {resp.tokens_used}", "grey"))
    print()

    # Customer message
    print(c("  CUSTOMER:", "cyan"))
    for line in msg.content.strip().split("\n"):
        print(f"    {line}")

    # Agent response
    print()
    print(c("  AGENT:", "green"))
    for line in resp.content.strip().split("\n"):
        print(f"    {line}")
    print()


# ============================================================
# CLI INTERFACE
# ============================================================

async def run_interactive(agent: CustomerSuccessAgent):
    """Interactive REPL — type messages and see agent responses."""
    print(c("\n🤖 FlowForge Customer Success FTE — Interactive Mode", "bold"))
    print(c("   Type your message. Commands: /quit /stats /channel email|whatsapp|web_form\n", "grey"))

    channel = Channel.WHATSAPP
    customer_id = "demo-customer-001"

    while True:
        try:
            raw = input(c(f"[{channel.value}] You: ", "cyan")).strip()
        except (KeyboardInterrupt, EOFError):
            break

        if not raw:
            continue
        if raw == "/quit":
            break
        if raw.startswith("/channel "):
            ch = raw.split()[1]
            channel = Channel(ch)
            print(c(f"  → Switched to {channel.value}", "grey"))
            continue
        if raw == "/stats":
            print(c(f"  → CRM Stats: {json.dumps(crm.summary(), indent=2)}", "grey"))
            continue

        msg = CustomerMessage(
            content     = raw,
            channel     = channel,
            customer_id = customer_id,
        )
        resp = await agent.process(msg)
        print_response(msg, resp)

    print(c("\nSession ended. CRM summary:", "grey"))
    print(json.dumps(crm.summary(), indent=2))


async def run_sample_tickets(agent: CustomerSuccessAgent, limit: int = 10, ticket_id: Optional[str] = None):
    """Run against sample-tickets.json — the real test data."""
    tickets = ContextLoader.sample_tickets()
    if not tickets:
        print(c("❌ context/sample-tickets.json not found", "red"))
        return

    if ticket_id:
        tickets = [t for t in tickets if t.get("id") == ticket_id]
        if not tickets:
            print(c(f"❌ Ticket {ticket_id} not found in sample-tickets.json", "red"))
            return

    print(c(f"\n📋 Running {min(limit, len(tickets))} sample tickets against the agent...\n", "bold"))

    passed = failed = escalated = 0

    for raw in tickets[:limit]:
        try:
            msg = CustomerMessage(
                content        = raw.get("body", ""),
                channel        = Channel(raw.get("channel", "email")),
                customer_id    = raw.get("customer_id"),
                customer_name  = raw.get("customer_name"),
                customer_email = raw.get("customer_email"),
                customer_phone = raw.get("customer_phone"),
                plan           = raw.get("plan"),
                subject        = raw.get("subject"),
            )
            resp = await agent.process(msg)
            print_response(msg, resp)

            if resp.should_escalate:
                escalated += 1
            passed += 1

        except Exception as e:
            print(c(f"\n❌ ERROR on {raw.get('id', '?')}: {e}", "red"))
            failed += 1

    print(c("\n" + "=" * 70, "grey"))
    print(c(f"  Results: {passed} processed  |  {failed} errors  |  {escalated} escalated", "bold"))
    print(c(f"  Escalation rate: {escalated / max(passed, 1) * 100:.1f}%  (target <20%)", "grey"))
    print(c(f"  CRM: {json.dumps(crm.summary())}", "grey"))


# ============================================================
# ENTRY POINT
# ============================================================

async def main():
    parser = argparse.ArgumentParser(description="FlowForge Customer Success FTE — Stage 1 Prototype")
    parser.add_argument("--test",   action="store_true", help="Run against all sample tickets")
    parser.add_argument("--limit",  type=int, default=10, help="Number of sample tickets to test (default: 10)")
    parser.add_argument("--ticket", type=str, default=None, help="Test a specific ticket ID (e.g. TKT-001)")
    args = parser.parse_args()

    agent = CustomerSuccessAgent()

    if args.test or args.ticket:
        await run_sample_tickets(agent, limit=args.limit, ticket_id=args.ticket)
    else:
        await run_interactive(agent)


if __name__ == "__main__":
    asyncio.run(main())

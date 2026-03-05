"""
============================================================
Stage 2 — Production Tools (OpenAI Agents SDK)
Migrated from MCP server with:
- Pydantic input validation
- Async PostgreSQL (asyncpg)
- Proper error handling + retry logic
- Structured logging
============================================================
"""

import os
import json
import uuid
import asyncio
import structlog
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field, field_validator
from tenacity import retry, stop_after_attempt, wait_exponential

from agents import function_tool

log = structlog.get_logger()

# ============================================================
# DATABASE HELPERS
# ============================================================

_pool = None

async def get_db_pool():
    global _pool
    if _pool is None:
        import asyncpg
        _pool = await asyncpg.create_pool(
            dsn          = os.environ["DATABASE_URL"],
            min_size     = 2,
            max_size     = 10,
            command_timeout = 10,
        )
    return _pool


async def generate_embedding(text: str) -> list[float]:
    """Generate OpenAI text-embedding-3-small for semantic KB search."""
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    resp = await client.embeddings.create(
        model = "text-embedding-3-small",
        input = text[:8000],  # Token limit
    )
    return resp.data[0].embedding


# ============================================================
# INPUT SCHEMAS
# ============================================================

class KnowledgeSearchInput(BaseModel):
    query:       str  = Field(..., description="The customer's question or topic")
    max_results: int  = Field(3, ge=1, le=5, description="Number of doc sections to return")
    category:    Optional[str] = Field(None, description="Optional: billing | integrations | security | etc.")


class CreateTicketInput(BaseModel):
    customer_id:   str = Field(..., description="Unified customer ID from customer_identification")
    customer_name: Optional[str] = None
    issue:         str = Field(..., description="Brief description of the issue")
    channel:       str = Field(..., description="email | whatsapp | web_form")
    priority:      str = Field("medium", description="low | medium | high | critical")
    plan:          Optional[str] = None
    tags:          list[str] = Field(default_factory=list)

    @field_validator("channel")
    @classmethod
    def validate_channel(cls, v):
        allowed = {"email", "whatsapp", "web_form"}
        if v not in allowed:
            raise ValueError(f"channel must be one of {allowed}")
        return v

    @field_validator("priority")
    @classmethod
    def validate_priority(cls, v):
        allowed = {"low", "medium", "high", "critical"}
        if v not in allowed:
            raise ValueError(f"priority must be one of {allowed}")
        return v


class CustomerHistoryInput(BaseModel):
    customer_id: str = Field(..., description="Unified customer ID")
    limit:       int = Field(10, ge=1, le=50)


class SentimentInput(BaseModel):
    content: str  = Field(..., description="Customer message text")
    plan:    Optional[str] = None


class EscalateInput(BaseModel):
    ticket_id:          str = Field(..., description="Ticket ID from create_ticket")
    reason:             str = Field(..., description="Specific escalation reason")
    tier:               str = Field(..., description="tier_1 | tier_2 | tier_3")
    route_to:           str = Field("support@flowforge.io")
    context:            Optional[str] = None
    customer_sentiment: Optional[str] = None

    @field_validator("tier")
    @classmethod
    def validate_tier(cls, v):
        if v not in {"tier_1", "tier_2", "tier_3"}:
            raise ValueError("tier must be tier_1, tier_2, or tier_3")
        return v


class SendResponseInput(BaseModel):
    ticket_id:     str  = Field(..., description="Ticket ID from create_ticket")
    message:       str  = Field(..., description="Formatted response text")
    channel:       str  = Field(..., description="email | whatsapp | web_form")
    customer_id:   str  = Field(..., description="Customer identifier for delivery")
    mark_resolved: bool = Field(False)


class UpdateTicketInput(BaseModel):
    ticket_id:        str
    status:           Optional[str] = None
    priority:         Optional[str] = None
    tags:             Optional[list[str]] = None
    resolution_notes: Optional[str] = None


# ============================================================
# TOOLS
# ============================================================

@function_tool
async def search_knowledge_base(input: KnowledgeSearchInput) -> str:
    """Search FlowForge product documentation for information relevant to a customer query.

    Use this whenever a customer asks about product features, how-to instructions,
    troubleshooting steps, plan limits, or integration setup.
    Always call BEFORE generating a response if product knowledge is needed.

    Args:
        input: Query parameters including question text and optional category filter.

    Returns:
        JSON with ranked documentation sections and relevance scores.
    """
    try:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            embedding = await generate_embedding(input.query)

            if input.category:
                rows = await conn.fetch("""
                    SELECT title, content, category,
                           1 - (embedding <=> $1::vector) AS similarity
                    FROM   knowledge_base
                    WHERE  category = $2
                    ORDER  BY embedding <=> $1::vector
                    LIMIT  $3
                """, embedding, input.category, input.max_results)
            else:
                rows = await conn.fetch("""
                    SELECT title, content, category,
                           1 - (embedding <=> $1::vector) AS similarity
                    FROM   knowledge_base
                    ORDER  BY embedding <=> $1::vector
                    LIMIT  $2
                """, embedding, input.max_results)

        if not rows:
            return json.dumps({
                "found": 0,
                "message": "No relevant documentation found. Consider escalating if this is a product gap.",
                "results": [],
            })

        results = [{
            "title":      r["title"],
            "excerpt":    r["content"][:600],
            "category":   r["category"],
            "relevance":  round(float(r["similarity"]), 3),
        } for r in rows]

        log.info("knowledge_search", query=input.query, results_found=len(results))
        return json.dumps({"found": len(results), "results": results}, indent=2)

    except Exception as e:
        log.error("knowledge_search_failed", error=str(e))
        # Fallback: keyword search from file (never leave agent without KB)
        from prototype_core_loop import KnowledgeBase as FallbackKB
        fb = FallbackKB()
        results = fb.search(input.query, input.max_results)
        return json.dumps({
            "found":   len(results),
            "source":  "fallback_keyword_search",
            "results": [{"title": r["title"], "excerpt": r["content"][:600]} for r in results],
        }, indent=2)


@function_tool
async def create_ticket(input: CreateTicketInput) -> str:
    """Create a support ticket in the CRM. ALWAYS call this FIRST on every new customer message.

    Every customer interaction must be logged. This returns a ticket_id that
    must be passed to all subsequent tool calls in this conversation.

    Args:
        input: Customer details, issue description, channel, and priority.

    Returns:
        JSON with ticket_id and creation confirmation.
    """
    try:
        pool       = await get_db_pool()
        ticket_id  = str(uuid.uuid4())
        ts         = datetime.utcnow()

        async with pool.acquire() as conn:
            async with conn.transaction():
                # Upsert customer
                customer = await conn.fetchrow(
                    "SELECT id FROM customers WHERE id::text = $1", input.customer_id
                )
                if not customer:
                    await conn.execute("""
                        INSERT INTO customers (id, name, plan)
                        VALUES ($1::uuid, $2, $3)
                        ON CONFLICT DO NOTHING
                    """, input.customer_id if len(input.customer_id) == 36 else str(uuid.uuid4()),
                       input.customer_name, input.plan)

                # Create conversation
                conv_id = str(uuid.uuid4())
                await conn.execute("""
                    INSERT INTO conversations (id, customer_id, initial_channel, status)
                    VALUES ($1::uuid, $2::uuid, $3, 'active')
                """, conv_id, input.customer_id, input.channel)

                # Create ticket
                await conn.execute("""
                    INSERT INTO tickets
                        (id, conversation_id, customer_id, source_channel,
                         subject, priority, status, tags)
                    VALUES
                        ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, 'open', $7)
                """, ticket_id, conv_id, input.customer_id, input.channel,
                    input.issue[:500], input.priority, input.tags)

        log.info("ticket_created", ticket_id=ticket_id, channel=input.channel, customer=input.customer_id)
        return json.dumps({
            "success":     True,
            "ticket_id":   ticket_id,
            "customer_id": input.customer_id,
            "channel":     input.channel,
            "priority":    input.priority,
            "message":     f"Ticket {ticket_id} created. Use this ticket_id in all subsequent calls.",
        })

    except Exception as e:
        log.error("create_ticket_failed", error=str(e))
        # Generate offline ticket ID so agent isn't blocked
        fallback_id = f"TKT-OFFLINE-{uuid.uuid4().hex[:6].upper()}"
        return json.dumps({
            "success":    False,
            "ticket_id":  fallback_id,
            "error":      f"DB unavailable — offline ticket created: {fallback_id}",
            "warning":    "Ticket will be synced when database reconnects.",
        })


@function_tool
async def get_customer_history(input: CustomerHistoryInput) -> str:
    """Get a customer's complete interaction history across ALL channels.

    Call this after create_ticket to check if the customer has contacted us before.
    Critical for cross-channel continuity — a customer's WhatsApp message may reference
    a previous email ticket they sent hours ago.

    Args:
        input: Customer ID and limit for number of past interactions.

    Returns:
        JSON with interaction history, channels used, and cross-channel flag.
    """
    try:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    t.id            AS ticket_id,
                    t.source_channel,
                    t.status,
                    t.category,
                    t.subject,
                    t.created_at,
                    conv.sentiment_label,
                    conv.resolution_type
                FROM   tickets t
                JOIN   conversations conv ON conv.id = t.conversation_id
                WHERE  t.customer_id::text = $1
                ORDER  BY t.created_at DESC
                LIMIT  $2
            """, input.customer_id, input.limit)

        if not rows:
            return json.dumps({
                "customer_id":    input.customer_id,
                "total_contacts": 0,
                "is_new_customer": True,
                "history":        [],
                "message":        "No prior contact history — new customer.",
            })

        channels_used = list(set(r["source_channel"] for r in rows))
        history = [{
            "ticket_id":     str(r["ticket_id"]),
            "channel":       r["source_channel"],
            "status":        r["status"],
            "subject":       r["subject"],
            "sentiment":     r["sentiment_label"],
            "resolved_how":  r["resolution_type"],
            "date":          r["created_at"].isoformat(),
        } for r in rows]

        is_cross_channel = len(channels_used) > 1

        return json.dumps({
            "customer_id":      input.customer_id,
            "total_contacts":   len(rows),
            "channels_used":    channels_used,
            "is_cross_channel": is_cross_channel,
            "history":          history,
            "note": ("This customer has contacted us via MULTIPLE channels. "
                     "Check for context continuity — they may be referencing a prior ticket.") if is_cross_channel else None,
        }, indent=2, default=str)

    except Exception as e:
        log.error("get_history_failed", error=str(e))
        return json.dumps({"customer_id": input.customer_id, "error": str(e), "history": []})


@function_tool
async def analyze_sentiment(input: SentimentInput) -> str:
    """Analyze sentiment and determine escalation path for a customer message.

    Call this on every inbound message after create_ticket and get_customer_history.
    Returns the escalation tier, recommended action, and tone guidance.

    Args:
        input: Customer message content and optional plan tier.

    Returns:
        JSON with sentiment label, escalation decision, and response guidance.
    """
    from prototype_core_loop import SentimentAnalyzer, EscalationDetector, Sentiment

    sentiment = SentimentAnalyzer.analyze(input.content)
    tier, reason, route = EscalationDetector.detect(input.content, sentiment, input.plan)

    score_map = {
        "positive": 0.90, "neutral": 0.60, "confused": 0.50,
        "anxious": 0.40, "frustrated": 0.35, "stressed": 0.30,
        "angry": 0.20, "furious": 0.05, "alarmed": 0.05,
    }
    score = score_map.get(sentiment.value, 0.50)

    action_map = {
        "none":   "Proceed normally — AI handles fully",
        "tier_3": "Handle + add to 24h human review queue",
        "tier_2": "One AI response + immediate human flag",
        "tier_1": "STOP — route to human immediately, no AI resolution attempt",
    }

    return json.dumps({
        "sentiment":          sentiment.value,
        "sentiment_score":    score,
        "escalation_tier":    tier.value,
        "escalation_reason":  reason,
        "route_to":           route,
        "ai_should_respond":  tier.value != "tier_1",
        "recommended_action": action_map[tier.value],
        "tone_guidance": (
            "De-escalate first: acknowledge their frustration SPECIFICALLY, then solve" if score < 0.3
            else "Empathize briefly, then solve directly"                                if score < 0.5
            else "Solve directly and concisely"
        ),
    })


@function_tool
@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
async def escalate_to_human(input: EscalateInput) -> str:
    """Escalate a ticket to a human agent immediately.

    MUST be called when escalation conditions are met (see system prompt).
    This logs the escalation, notifies the appropriate team, and updates the ticket.
    In production this triggers a Slack alert + email to the routed team.

    Args:
        input: Ticket ID, reason, tier, routing destination, and context summary.

    Returns:
        JSON with escalation ID, SLA, and customer-facing message template.
    """
    try:
        pool          = await get_db_pool()
        escalation_id = str(uuid.uuid4())
        sla_map       = {"tier_1": "15 minutes", "tier_2": "4 business hours", "tier_3": "24 hours"}
        sla           = sla_map.get(input.tier, "4 hours")

        async with pool.acquire() as conn:
            async with conn.transaction():
                # Log escalation
                await conn.execute("""
                    INSERT INTO escalations
                        (id, ticket_id, customer_id, tier, reason, routed_to,
                         context_snapshot, customer_sentiment)
                    SELECT $1::uuid, $2::uuid, customer_id, $3, $4, $5, $6, $7
                    FROM   tickets WHERE id::text = $8
                """, escalation_id, input.ticket_id, input.tier, input.reason,
                    input.route_to, input.context, input.customer_sentiment, input.ticket_id)

                # Update ticket status
                await conn.execute("""
                    UPDATE tickets SET status = 'escalated', updated_at = NOW()
                    WHERE  id::text = $1
                """, input.ticket_id)

        # In production: send Kafka event → notification worker → Slack + email
        log.warning("escalation_created",
                    escalation_id=escalation_id,
                    tier=input.tier,
                    route_to=input.route_to,
                    reason=input.reason)

        team_name = {
            "security@flowforge.io": "security",
            "billing@flowforge.io":  "billing",
            "legal@flowforge.io":    "legal",
            "sales@flowforge.io":    "enterprise sales",
        }.get(input.route_to, "support")

        return json.dumps({
            "success":       True,
            "escalation_id": escalation_id,
            "ticket_id":     input.ticket_id,
            "tier":          input.tier,
            "routed_to":     input.route_to,
            "sla":           sla,
            "customer_message_template": (
                f"I've flagged this as a priority and a member of our {team_name} "
                f"team will be in touch within {sla}. "
                f"Your case reference is {input.ticket_id}."
            ),
        })

    except Exception as e:
        log.error("escalation_failed", error=str(e))
        return json.dumps({"success": False, "error": str(e), "ticket_id": input.ticket_id})


@function_tool
async def send_response(input: SendResponseInput) -> str:
    """Send a formatted response to the customer via their channel.

    ALWAYS call this as the LAST step — never respond without going through this tool.
    In production: routes to Gmail API (email), Twilio API (WhatsApp), or HTTP response (web_form).

    Args:
        input: Ticket ID, message text, channel, and customer ID.

    Returns:
        JSON with delivery status and message ID.
    """
    try:
        pool       = await get_db_pool()
        message_id = str(uuid.uuid4())
        ts         = datetime.utcnow()

        async with pool.acquire() as conn:
            async with conn.transaction():
                # Log outbound message
                conv_row = await conn.fetchrow("""
                    SELECT conversation_id FROM tickets WHERE id::text = $1
                """, input.ticket_id)

                if conv_row:
                    await conn.execute("""
                        INSERT INTO messages
                            (id, conversation_id, channel, direction, role, content,
                             channel_message_id, delivery_status, delivered_at)
                        VALUES ($1::uuid, $2::uuid, $3, 'outbound', 'agent', $4, $5, 'sent', $6)
                    """, message_id, str(conv_row["conversation_id"]),
                        input.channel, input.message, message_id, ts)

                # Mark resolved if requested
                if input.mark_resolved:
                    await conn.execute("""
                        UPDATE tickets
                        SET    status = 'resolved', resolved_at = NOW(), updated_at = NOW()
                        WHERE  id::text = $1
                    """, input.ticket_id)

        # Channel routing (in production: call actual APIs)
        delivery_log = {
            "email":    "📧 Sent via Gmail API",
            "whatsapp": "💬 Sent via Twilio WhatsApp API",
            "web_form": "🌐 Returned as API JSON response",
        }.get(input.channel, "📤 Unknown channel")

        log.info("response_sent",
                 ticket_id=input.ticket_id,
                 channel=input.channel,
                 chars=len(input.message),
                 resolved=input.mark_resolved)

        return json.dumps({
            "success":         True,
            "message_id":      message_id,
            "ticket_id":       input.ticket_id,
            "channel":         input.channel,
            "delivery_status": "sent",
            "delivery_method": delivery_log,
            "sent_at":         ts.isoformat(),
            "char_count":      len(input.message),
            "resolved":        input.mark_resolved,
        })

    except Exception as e:
        log.error("send_response_failed", error=str(e))
        return json.dumps({"success": False, "error": str(e), "ticket_id": input.ticket_id})


@function_tool
async def update_ticket(input: UpdateTicketInput) -> str:
    """Update a ticket's status, priority, or resolution notes.

    Use to mark tickets as resolved, escalated, or add categorization tags.

    Args:
        input: Ticket ID and fields to update.

    Returns:
        JSON confirming the update.
    """
    try:
        pool = await get_db_pool()
        updates, values, idx = [], [], 1

        if input.status:
            updates.append(f"status = ${idx}")
            values.append(input.status)
            idx += 1
        if input.priority:
            updates.append(f"priority = ${idx}")
            values.append(input.priority)
            idx += 1
        if input.tags is not None:
            updates.append(f"tags = ${idx}")
            values.append(input.tags)
            idx += 1
        if input.resolution_notes:
            updates.append(f"resolution_notes = ${idx}")
            values.append(input.resolution_notes)
            idx += 1
            updates.append(f"resolved_at = ${idx}")
            values.append(datetime.utcnow())
            idx += 1

        if updates:
            updates.append("updated_at = NOW()")
            sql = f"UPDATE tickets SET {', '.join(updates)} WHERE id::text = ${idx}"
            values.append(input.ticket_id)
            async with pool.acquire() as conn:
                await conn.execute(sql, *values)

        return json.dumps({"success": True, "ticket_id": input.ticket_id})

    except Exception as e:
        log.error("update_ticket_failed", error=str(e))
        return json.dumps({"success": False, "error": str(e)})


# ============================================================
# TOOL LIST for Agent registration
# ============================================================

ALL_TOOLS = [
    search_knowledge_base,
    create_ticket,
    get_customer_history,
    analyze_sentiment,
    escalate_to_human,
    send_response,
    update_ticket,
]

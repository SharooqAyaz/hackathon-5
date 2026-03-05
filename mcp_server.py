#!/usr/bin/env python3
"""
============================================================
Stage 1 — Exercise 1.4: MCP Server
FlowForge Customer Success FTE — MCP Tool Definitions

Exposes prototype capabilities as Model Context Protocol tools.
These tool definitions are copied & upgraded to OpenAI Agents SDK
@function_tool in Stage 2 (agent/tools.py).

Run:
    python mcp_server.py
============================================================
"""

import os
import json
import uuid
import asyncio
from datetime import datetime
from typing import Optional
from enum import Enum
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    Tool, TextContent, CallToolResult,
    ListToolsResult, INVALID_PARAMS, INTERNAL_ERROR
)

# Import shared logic from prototype
from prototype_core_loop import (
    Channel, EscalationTier, Sentiment,
    InMemoryCRM, KnowledgeBase, SentimentAnalyzer,
    EscalationDetector, ContextLoader,
)

# ============================================================
# SETUP
# ============================================================

server = Server("flowforge-customer-success-fte")
kb     = KnowledgeBase()
crm    = InMemoryCRM()


# ============================================================
# TOOL DEFINITIONS
# ============================================================

@server.list_tools()
async def list_tools() -> ListToolsResult:
    return ListToolsResult(tools=[

        Tool(
            name        = "search_knowledge_base",
            description = (
                "Search FlowForge product documentation for information relevant to a customer query. "
                "Use this whenever a customer asks about product features, how-to instructions, "
                "troubleshooting steps, plan limits, or integration setup. "
                "Returns ranked documentation snippets with relevance scores."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "query":       {"type": "string",  "description": "The customer's question or topic to search for"},
                    "max_results": {"type": "integer", "description": "Maximum number of doc sections to return (1-5)", "default": 3},
                    "category":    {"type": "string",  "description": "Optional: filter by category e.g. 'billing', 'integrations', 'security'"},
                },
                "required": ["query"],
            },
        ),

        Tool(
            name        = "create_ticket",
            description = (
                "Create a support ticket in the CRM system. "
                "ALWAYS call this first before doing anything else — every customer interaction "
                "must be logged with a ticket. Returns the ticket_id to use in subsequent tool calls."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "customer_id":   {"type": "string", "description": "Unique customer identifier (email, phone, or CRM ID)"},
                    "customer_name": {"type": "string", "description": "Customer's display name"},
                    "issue":         {"type": "string", "description": "Brief description of the customer's issue or question"},
                    "channel":       {"type": "string", "enum": ["email", "whatsapp", "web_form"], "description": "Which channel this message arrived from"},
                    "priority":      {"type": "string", "enum": ["low", "medium", "high", "critical"], "description": "Ticket priority", "default": "medium"},
                    "plan":          {"type": "string", "description": "Customer's FlowForge plan tier (Starter/Growth/Business/Enterprise)"},
                    "tags":          {"type": "array",  "items": {"type": "string"}, "description": "Topic tags e.g. ['billing', 'gmail', 'authentication']"},
                },
                "required": ["customer_id", "issue", "channel"],
            },
        ),

        Tool(
            name        = "get_customer_history",
            description = (
                "Retrieve a customer's complete interaction history across ALL channels. "
                "Call this after create_ticket to check if the customer has contacted us before "
                "via email, WhatsApp, or web form. Critical for cross-channel continuity. "
                "A customer may reference a previous ticket from a different channel."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "customer_id": {"type": "string", "description": "Customer identifier (same one used in create_ticket)"},
                    "limit":       {"type": "integer", "description": "Max number of past interactions to return (default 10)", "default": 10},
                },
                "required": ["customer_id"],
            },
        ),

        Tool(
            name        = "analyze_sentiment",
            description = (
                "Analyze the sentiment of a customer message. "
                "Returns sentiment label and escalation recommendation. "
                "Use this on every inbound message before deciding how to respond."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The customer's raw message text"},
                    "plan":    {"type": "string", "description": "Customer's plan tier (affects escalation rules)"},
                },
                "required": ["content"],
            },
        ),

        Tool(
            name        = "escalate_to_human",
            description = (
                "Escalate a ticket to a human agent. "
                "MUST be called when: security incident detected, legal threats, chargeback threats, "
                "BAA/HIPAA requests, contract negotiations, persistent angry customers, refund decisions, "
                "data recovery requests, or when the AI cannot resolve after 2 search attempts. "
                "Returns escalation_id and the human team that was notified."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "ticket_id":    {"type": "string", "description": "Ticket ID from create_ticket"},
                    "reason":       {"type": "string", "description": "Specific reason for escalation (be precise — humans will read this)"},
                    "tier":         {"type": "string", "enum": ["tier_1", "tier_2", "tier_3"], "description": "Escalation tier per escalation-rules.md"},
                    "route_to":     {"type": "string", "description": "Email of team to notify e.g. security@flowforge.io"},
                    "context":      {"type": "string", "description": "Full context summary for the human agent picking this up"},
                    "customer_sentiment": {"type": "string", "description": "Current sentiment label for the human agent's awareness"},
                },
                "required": ["ticket_id", "reason", "tier"],
            },
        ),

        Tool(
            name        = "send_response",
            description = (
                "Send a formatted response to the customer via their channel. "
                "ALWAYS call this as the final step — never respond to a customer "
                "without going through this tool. Applies channel-specific formatting. "
                "Returns delivery_status."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "ticket_id":   {"type": "string", "description": "Ticket ID from create_ticket"},
                    "message":     {"type": "string", "description": "The response message text (pre-formatted for the channel)"},
                    "channel":     {"type": "string", "enum": ["email", "whatsapp", "web_form"]},
                    "customer_id": {"type": "string", "description": "Customer identifier for delivery"},
                    "mark_resolved": {"type": "boolean", "description": "Mark this ticket as resolved after sending", "default": False},
                },
                "required": ["ticket_id", "message", "channel", "customer_id"],
            },
        ),

        Tool(
            name        = "update_ticket_status",
            description = (
                "Update a ticket's status, priority, or tags. "
                "Use to mark tickets as 'resolved', 'escalated', or add tags for reporting."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "string"},
                    "status":    {"type": "string", "enum": ["open", "escalated", "resolved", "pending"]},
                    "priority":  {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "tags":      {"type": "array", "items": {"type": "string"}},
                    "resolution_notes": {"type": "string", "description": "Summary of how the issue was resolved"},
                },
                "required": ["ticket_id"],
            },
        ),

        Tool(
            name        = "get_crm_stats",
            description = (
                "Get aggregated CRM statistics: ticket counts by status, escalation rates, "
                "sentiment distribution, and channel breakdown. "
                "Used for daily reporting and performance monitoring."
            ),
            inputSchema = {
                "type": "object",
                "properties": {
                    "date_range": {"type": "string", "description": "Filter period e.g. 'today', 'last_7_days', 'this_month'"},
                },
                "required": [],
            },
        ),

    ])


# ============================================================
# TOOL IMPLEMENTATIONS
# ============================================================

@server.call_tool()
async def call_tool(name: str, arguments: dict) -> CallToolResult:
    try:
        result = await _dispatch(name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=result)])
    except ValueError as e:
        return CallToolResult(
            content   = [TextContent(type="text", text=f"Invalid input: {e}")],
            isError   = True,
        )
    except Exception as e:
        return CallToolResult(
            content   = [TextContent(type="text", text=f"Tool error: {e}")],
            isError   = True,
        )


async def _dispatch(name: str, args: dict) -> str:
    handlers = {
        "search_knowledge_base": _search_knowledge_base,
        "create_ticket":         _create_ticket,
        "get_customer_history":  _get_customer_history,
        "analyze_sentiment":     _analyze_sentiment,
        "escalate_to_human":     _escalate_to_human,
        "send_response":         _send_response,
        "update_ticket_status":  _update_ticket_status,
        "get_crm_stats":         _get_crm_stats,
    }
    if name not in handlers:
        raise ValueError(f"Unknown tool: {name}")
    return await handlers[name](args)


# ── search_knowledge_base ──────────────────────────────────

async def _search_knowledge_base(args: dict) -> str:
    query       = args["query"]
    max_results = min(int(args.get("max_results", 3)), 5)

    results = kb.search(query, max_results=max_results)

    if not results:
        return json.dumps({
            "found":   0,
            "message": "No relevant documentation found. Consider escalating if this is a product gap.",
            "results": [],
        })

    formatted = []
    for r in results:
        formatted.append({
            "title":     r["title"],
            "excerpt":   r["content"].strip()[:600],
            "relevance": r["score"],
        })

    return json.dumps({
        "found":   len(formatted),
        "query":   query,
        "results": formatted,
    }, indent=2)


# ── create_ticket ─────────────────────────────────────────

async def _create_ticket(args: dict) -> str:
    ticket_id   = f"TKT-{uuid.uuid4().hex[:6].upper()}"
    customer_id = args["customer_id"]
    channel     = Channel(args["channel"])
    ts          = datetime.utcnow().isoformat() + "Z"

    # Store in in-memory CRM
    from prototype_core_loop import Ticket, EscalationTier, Sentiment
    ticket = Ticket(
        ticket_id       = ticket_id,
        customer_id     = customer_id,
        channel         = channel,
        subject         = args.get("issue", "Support request")[:100],
        status          = "open",
        priority        = args.get("priority", "medium"),
        sentiment       = Sentiment.NEUTRAL,
        escalation_tier = EscalationTier.NONE,
        created_at      = ts,
        tags            = args.get("tags", []),
        messages        = [{
            "role":        "system",
            "content":     f"Ticket created via MCP. Issue: {args.get('issue', '')}",
            "timestamp":   ts,
            "channel":     channel.value,
        }],
    )
    crm.tickets[ticket_id] = ticket

    # Log to conversation history
    if customer_id not in crm.conversations:
        crm.conversations[customer_id] = []
    crm.conversations[customer_id].append({
        "ticket_id": ticket_id,
        "channel":   channel.value,
        "timestamp": ts,
        "preview":   args.get("issue", "")[:100],
    })

    return json.dumps({
        "success":     True,
        "ticket_id":  ticket_id,
        "customer_id": customer_id,
        "channel":     channel.value,
        "priority":    args.get("priority", "medium"),
        "created_at":  ts,
        "message":     f"Ticket {ticket_id} created. Use this ID in all subsequent tool calls.",
    })


# ── get_customer_history ──────────────────────────────────

async def _get_customer_history(args: dict) -> str:
    customer_id = args["customer_id"]
    limit       = int(args.get("limit", 10))
    history     = crm.get_customer_history(customer_id)

    if not history:
        return json.dumps({
            "customer_id":    customer_id,
            "total_contacts": 0,
            "history":        [],
            "message":        "No prior contact history found. This appears to be a new customer.",
        })

    channels_used = list(set(h.get("channel", "unknown") for h in history))
    recent        = history[-limit:]

    return json.dumps({
        "customer_id":    customer_id,
        "total_contacts": len(history),
        "channels_used":  channels_used,
        "is_cross_channel": len(channels_used) > 1,
        "recent_history": recent,
        "note": "is_cross_channel=True means this customer has contacted us via multiple channels — check for context continuity.",
    }, indent=2)


# ── analyze_sentiment ─────────────────────────────────────

async def _analyze_sentiment(args: dict) -> str:
    content   = args["content"]
    plan      = args.get("plan")
    sentiment = SentimentAnalyzer.analyze(content)
    tier, reason, route = EscalationDetector.detect(content, sentiment, plan)

    action_map = {
        EscalationTier.NONE:   "AI can handle fully — proceed with response",
        EscalationTier.TIER_3: "AI handles + flag for 24h human review",
        EscalationTier.TIER_2: "AI responds once + immediate human flag",
        EscalationTier.TIER_1: "STOP — route to human immediately, no AI resolution",
    }

    return json.dumps({
        "sentiment":         sentiment.value,
        "escalation_tier":   tier.value,
        "escalation_reason": reason,
        "route_to":          route,
        "recommended_action":action_map[tier],
        "agent_should_respond": tier != EscalationTier.TIER_1,
    })


# ── escalate_to_human ─────────────────────────────────────

async def _escalate_to_human(args: dict) -> str:
    ticket_id    = args["ticket_id"]
    reason       = args["reason"]
    tier         = args["tier"]
    route_to     = args.get("route_to", "support@flowforge.io")
    context      = args.get("context", "No additional context provided.")
    escalation_id = f"ESC-{uuid.uuid4().hex[:8].upper()}"
    ts            = datetime.utcnow().isoformat() + "Z"

    # Update ticket in CRM
    crm.update_ticket(ticket_id, status="escalated")

    # SLA by tier
    sla = {"tier_1": "15 minutes", "tier_2": "4 business hours", "tier_3": "24 hours"}.get(tier, "4 hours")

    # In production: send email/Slack notification to internal team
    print(f"\n🚨 [ESCALATION] {escalation_id} | Tier: {tier.upper()} | Route: {route_to}")
    print(f"   Ticket: {ticket_id} | Reason: {reason}")

    return json.dumps({
        "success":       True,
        "escalation_id": escalation_id,
        "ticket_id":     ticket_id,
        "tier":          tier,
        "routed_to":     route_to,
        "sla":           sla,
        "escalated_at":  ts,
        "context_logged": True,
        "customer_message_template": (
            f"I've flagged this as a priority and a member of our "
            f"{'security' if 'security' in route_to else 'billing' if 'billing' in route_to else 'support'} "
            f"team will be in touch within {sla}. Your case reference is {ticket_id}."
        ),
    })


# ── send_response ─────────────────────────────────────────

async def _send_response(args: dict) -> str:
    ticket_id    = args["ticket_id"]
    message      = args["message"]
    channel      = Channel(args["channel"])
    customer_id  = args["customer_id"]
    mark_resolved = args.get("mark_resolved", False)
    ts            = datetime.utcnow().isoformat() + "Z"

    # Log response to ticket
    crm.add_response(ticket_id, message)
    if mark_resolved:
        crm.update_ticket(ticket_id, status="resolved")

    # In production: call Gmail API / Twilio API / WebSocket
    # Here we simulate delivery
    channel_delivery = {
        Channel.EMAIL:    "📧 Queued for Gmail API send",
        Channel.WHATSAPP: "💬 Queued for Twilio WhatsApp API send",
        Channel.WEB_FORM: "🌐 Returned as API response payload",
    }

    return json.dumps({
        "success":         True,
        "ticket_id":       ticket_id,
        "channel":         channel.value,
        "customer_id":     customer_id,
        "delivery_status": "queued",
        "delivery_method": channel_delivery[channel],
        "sent_at":         ts,
        "message_length":  len(message),
        "resolved":        mark_resolved,
    })


# ── update_ticket_status ──────────────────────────────────

async def _update_ticket_status(args: dict) -> str:
    ticket_id = args["ticket_id"]
    updates   = {k: v for k, v in args.items() if k != "ticket_id"}
    crm.update_ticket(ticket_id, **updates)

    return json.dumps({
        "success":   True,
        "ticket_id": ticket_id,
        "updated":   updates,
    })


# ── get_crm_stats ─────────────────────────────────────────

async def _get_crm_stats(args: dict) -> str:
    stats = crm.summary()

    # Channel breakdown
    by_channel: dict = {}
    sentiments: dict = {}
    for t in crm.tickets.values():
        ch = t.channel.value
        by_channel[ch] = by_channel.get(ch, 0) + 1
        s = t.sentiment.value
        sentiments[s] = sentiments.get(s, 0) + 1

    escalation_count = sum(
        1 for t in crm.tickets.values()
        if t.escalation_tier != EscalationTier.NONE
    )

    return json.dumps({
        "summary": stats,
        "by_channel":       by_channel,
        "sentiment_dist":   sentiments,
        "escalations":      escalation_count,
        "escalation_rate":  f"{escalation_count / max(stats['total_tickets'], 1) * 100:.1f}%",
        "generated_at":     datetime.utcnow().isoformat() + "Z",
    }, indent=2)


# ============================================================
# ENTRY POINT
# ============================================================

async def main():
    print("🔧 FlowForge Customer Success FTE — MCP Server")
    print("   Tools: search_knowledge_base, create_ticket, get_customer_history,")
    print("           analyze_sentiment, escalate_to_human, send_response,")
    print("           update_ticket_status, get_crm_stats")
    print("   Waiting for MCP client connections via stdio...\n")
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())

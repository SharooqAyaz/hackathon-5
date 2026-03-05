"""
============================================================
Stage 2 — Production Agent (OpenAI Agents SDK)
FlowForge Customer Success FTE

Transforms the incubation prototype into a production-grade
Custom Agent using the OpenAI Agents SDK.
============================================================
"""

import os
import json
import structlog
from dataclasses import dataclass
from typing import Optional

from agents import Agent, Runner, RunConfig, ModelSettings
from agents.exceptions import MaxTurnsExceeded
from agents.items import ToolCallItem, ToolCallOutputItem

from .tools import ALL_TOOLS
from .prompts import CUSTOMER_SUCCESS_SYSTEM_PROMPT

log = structlog.get_logger()


@dataclass
class _ToolCall:
    """Compatibility shim: mimics the old result.tool_calls item format."""
    tool_name: str
    output:    str

# ============================================================
# AGENT DEFINITION
# ============================================================

customer_success_agent = Agent(
    name         = "FlowForge Customer Success FTE",
    instructions = CUSTOMER_SUCCESS_SYSTEM_PROMPT,
    tools        = ALL_TOOLS,
    model        = os.environ.get("AGENT_MODEL", "gpt-4o-mini"),
    model_settings = ModelSettings(
        temperature  = 0.3,    # Low for consistency; higher creativity not needed
        max_tokens   = 1024,
    ),
)

# ============================================================
# RUN CONFIG
# ============================================================

AGENT_RUN_CONFIG = RunConfig(
    tracing_disabled = False,
)

AGENT_MAX_TURNS = 10    # Max tool call iterations per message

# ============================================================
# CHANNEL-AWARE RUNNER
# ============================================================

async def process_customer_message(
    message_content:  str,
    channel:          str,
    customer_id:      str,
    customer_name:    Optional[str] = None,
    customer_email:   Optional[str] = None,
    customer_phone:   Optional[str] = None,
    plan:             Optional[str] = None,
    subject:          Optional[str] = None,
    conversation_history: list = None,
) -> dict:
    """
    Main entry point for processing a customer message through the agent.
    Called by channel handlers (Gmail, WhatsApp, Web Form) and Kafka workers.

    Returns a result dict with: response_text, ticket_id, escalated, tool_calls_made
    """

    # Build the user message with all context
    user_message = _build_user_message(
        content  = message_content,
        channel  = channel,
        name     = customer_name,
        email    = customer_email,
        phone    = customer_phone,
        plan     = plan,
        subject  = subject,
        cust_id  = customer_id,
    )

    # Prepare message history (for multi-turn conversations)
    messages = []
    if conversation_history:
        for turn in conversation_history[-6:]:   # Last 6 turns max
            messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": user_message})

    log.info("agent_processing",
             customer_id=customer_id,
             channel=channel,
             message_preview=message_content[:80])

    try:
        result = await Runner.run(
            starting_agent = customer_success_agent,
            input          = messages,
            max_turns      = AGENT_MAX_TURNS,
            run_config     = AGENT_RUN_CONFIG,
        )

        # Extract tool calls from new_items (openai-agents v0.8+)
        tool_calls = _extract_tool_calls(result.new_items)

        # Extract useful metadata from tool call history
        tool_calls_made = [
            {"tool": tc.tool_name, "result_preview": tc.output[:100]}
            for tc in tool_calls
        ]

        # Detect if escalation happened
        escalated = any(
            tc.tool_name == "escalate_to_human"
            for tc in tool_calls
        )

        # Extract ticket ID from create_ticket tool call
        ticket_id = _extract_ticket_id(tool_calls)

        log.info("agent_completed",
                 customer_id    = customer_id,
                 ticket_id      = ticket_id,
                 escalated      = escalated,
                 tool_count     = len(tool_calls_made),
                 output_length  = len(result.final_output or ""))

        return {
            "success":        True,
            "response_text":  result.final_output,
            "ticket_id":      ticket_id,
            "escalated":      escalated,
            "tool_calls_made": tool_calls_made,
            "raw_result":     result,
        }

    except MaxTurnsExceeded:
        log.error("agent_max_turns_exceeded", customer_id=customer_id)
        return {
            "success":       False,
            "response_text": (
                "I want to make sure I get this exactly right for you — "
                "I'm looping in a team member who will follow up shortly. "
                "Your reference is being created now."
            ),
            "ticket_id":     None,
            "escalated":     True,
            "error":         "max_turns_exceeded",
        }

    except Exception as e:
        log.error("agent_error", customer_id=customer_id, error=str(e))
        return {
            "success":       False,
            "response_text": (
                "We're experiencing a brief technical issue on our end. "
                "Your message has been logged and a team member will respond shortly. "
                "Sorry for the inconvenience."
            ),
            "ticket_id":     None,
            "escalated":     True,
            "error":         str(e),
        }


# ============================================================
# HELPERS
# ============================================================

def _build_user_message(
    content: str,
    channel: str,
    name:    Optional[str],
    email:   Optional[str],
    phone:   Optional[str],
    plan:    Optional[str],
    subject: Optional[str],
    cust_id: str,
) -> str:
    """Construct the structured user message injected into the agent."""
    parts = [
        f"CHANNEL: {channel}",
        f"CUSTOMER_ID: {cust_id}",
    ]
    if name:    parts.append(f"CUSTOMER_NAME: {name}")
    if email:   parts.append(f"CUSTOMER_EMAIL: {email}")
    if phone:   parts.append(f"CUSTOMER_PHONE: {phone}")
    if plan:    parts.append(f"CUSTOMER_PLAN: {plan}")
    if subject: parts.append(f"SUBJECT: {subject}")

    header = "\n".join(parts)
    return f"{header}\n\nMESSAGE:\n{content}"


def _extract_tool_calls(new_items: list) -> list:
    """
    Extract tool calls from result.new_items (openai-agents v0.8+).
    Builds a call_id→name map from ToolCallItems, then matches outputs.
    Returns list of _ToolCall(tool_name, output).
    """
    # Step 1: build call_id → tool_name from ToolCallItem entries
    call_id_to_name: dict[str, str] = {}
    for item in new_items:
        if isinstance(item, ToolCallItem):
            raw = item.raw_item
            cid = name = None
            if isinstance(raw, dict):
                cid  = raw.get("call_id") or raw.get("id")
                name = raw.get("name")
            else:
                cid  = getattr(raw, "call_id", None)
                name = getattr(raw, "name", None)
            if cid and name:
                call_id_to_name[cid] = name

    # Step 2: collect outputs from ToolCallOutputItem entries
    results = []
    for item in new_items:
        if isinstance(item, ToolCallOutputItem):
            raw = item.raw_item
            cid = None
            if isinstance(raw, dict):
                cid = raw.get("call_id")
            else:
                cid = getattr(raw, "call_id", None)
            tool_name = call_id_to_name.get(cid or "", "unknown")
            results.append(_ToolCall(
                tool_name = tool_name,
                output    = str(item.output) if item.output is not None else "",
            ))

    return results


def _extract_ticket_id(tool_calls: list) -> Optional[str]:
    """Parse ticket_id from create_ticket tool call output."""
    for tc in tool_calls:
        if tc.tool_name == "create_ticket":
            try:
                data = json.loads(tc.output or "{}")
                return data.get("ticket_id")
            except Exception:
                pass
    return None

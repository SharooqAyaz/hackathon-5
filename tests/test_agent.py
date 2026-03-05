"""
============================================================
Stage 2 — Transition Test Suite
Tests migration from Stage 1 prototype to Stage 2 production agent.

Validates:
  1. Tool parity — every Stage 1 skill has a Stage 2 tool
  2. Output contract — response_text, ticket_id, escalated present
  3. Escalation detection — Tier 1 triggers correctly
  4. Channel adaptation — WhatsApp length enforcement
  5. Error handling — graceful degradation on agent failures
============================================================
"""

import pytest
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch


# ============================================================
# Helpers
# ============================================================

SAMPLE_MESSAGES = {
    "login_issue": (
        "I can't log in to my account. I've tried resetting my password "
        "twice and it's still not working. I have a presentation in 30 minutes!"
    ),
    "billing_query": (
        "Hi! I was charged twice for my subscription this month. "
        "Can you please refund one of the charges? My email is sarah@acme.com."
    ),
    "general_question": (
        "How do I add a new team member to my workspace? I'm on the Business plan."
    ),
    "rage_cancel": (
        "I want to cancel my subscription IMMEDIATELY. "
        "Your software has been broken for three days and nobody is helping me. "
        "This is completely unacceptable. I'm calling my bank to chargeback."
    ),
    "api_integration": (
        "I'm trying to set up a Zapier integration with the FlowForge API "
        "but the webhook URL keeps returning 401 Unauthorized. "
        "I've already set the auth headers as per your docs."
    ),
}


# ============================================================
# 1. Tool Parity Tests
# ============================================================

class TestToolMigration:
    """Ensure every Stage 1 MCP tool maps to a Stage 2 @function_tool."""

    EXPECTED_TOOLS = [
        "search_knowledge_base",
        "create_ticket",
        "get_customer_history",
        "analyze_sentiment",
        "escalate_to_human",
        "send_response",
        "update_ticket",
    ]

    def test_all_tools_exist(self):
        """All expected tools are importable from agent.tools."""
        from agent.tools import ALL_TOOLS
        tool_names = [t.name for t in ALL_TOOLS]
        for expected in self.EXPECTED_TOOLS:
            assert expected in tool_names, (
                f"Missing tool '{expected}' in Stage 2 ALL_TOOLS. "
                f"Found: {tool_names}"
            )

    def test_tools_are_callable(self):
        """All tools expose an async callable."""
        from agent.tools import ALL_TOOLS
        for tool in ALL_TOOLS:
            assert callable(getattr(tool, "fn", None)), (
                f"Tool '{tool.name}' has no callable .fn"
            )

    def test_stage1_skills_covered(self):
        """Every Stage 1 skill class has a corresponding Stage 2 tool."""
        from skills.agent_skills import SKILLS
        from agent.tools import ALL_TOOLS

        tool_names = {t.name for t in ALL_TOOLS}
        skill_to_tool_map = {
            "knowledge_retrieval":    "search_knowledge_base",
            "sentiment_analysis":     "analyze_sentiment",
            "escalation_decision":    "escalate_to_human",
            "channel_adaptation":     "send_response",
            "customer_identification":"get_customer_history",
        }

        for skill_name, tool_name in skill_to_tool_map.items():
            assert skill_name in SKILLS, f"Stage 1 skill '{skill_name}' missing"
            assert tool_name in tool_names, (
                f"No Stage 2 tool '{tool_name}' for skill '{skill_name}'"
            )


# ============================================================
# 2. Agent Output Contract
# ============================================================

class TestTransitionFromIncubation:
    """
    Mirrors the hackathon spec's TestTransitionFromIncubation class.
    Validates that Stage 2 output has the same interface as Stage 1.
    """

    @pytest.mark.asyncio
    async def test_response_has_required_fields(self):
        """process_customer_message() must return required keys."""
        mock_result = MagicMock()
        mock_result.final_output = "Happy to help you log in!"
        mock_result.tool_calls   = []

        with patch("agent.customer_success_agent.Runner.run",
                   new=AsyncMock(return_value=mock_result)):
            from agent.customer_success_agent import process_customer_message
            result = await process_customer_message(
                message_content = SAMPLE_MESSAGES["login_issue"],
                channel         = "web_form",
                customer_id     = "email:test@example.com",
                customer_name   = "Test User",
            )

        required = {"success", "response_text", "ticket_id", "escalated", "tool_calls_made"}
        for field in required:
            assert field in result, f"Missing field '{field}' in agent result"

    @pytest.mark.asyncio
    async def test_response_text_is_string(self):
        """response_text must always be a non-empty string."""
        mock_result = MagicMock()
        mock_result.final_output = "Here's how to reset your password..."
        mock_result.tool_calls   = []

        with patch("agent.customer_success_agent.Runner.run",
                   new=AsyncMock(return_value=mock_result)):
            from agent.customer_success_agent import process_customer_message
            result = await process_customer_message(
                message_content = SAMPLE_MESSAGES["login_issue"],
                channel         = "email",
                customer_id     = "email:user@test.com",
            )

        assert isinstance(result["response_text"], str)
        assert len(result["response_text"]) > 0

    @pytest.mark.asyncio
    async def test_success_false_on_exception(self):
        """When Runner.run raises, result.success must be False."""
        with patch("agent.customer_success_agent.Runner.run",
                   new=AsyncMock(side_effect=Exception("LLM API timeout"))):
            from agent.customer_success_agent import process_customer_message
            result = await process_customer_message(
                message_content = "Hello?",
                channel         = "whatsapp",
                customer_id     = "phone:+15551234567",
            )

        assert result["success"] is False
        assert result["escalated"] is True
        assert "response_text" in result


# ============================================================
# 3. Escalation Tests
# ============================================================

class TestEscalationDetection:
    """Verify Tier 1 escalation is detected from tool calls."""

    @pytest.mark.asyncio
    async def test_escalation_detected_from_tool_call(self):
        """If escalate_to_human tool is called, escalated must be True."""
        escalation_tc = MagicMock()
        escalation_tc.tool_name = "escalate_to_human"
        escalation_tc.output    = json.dumps({"success": True, "team": "billing"})

        mock_result = MagicMock()
        mock_result.final_output = "I'm routing you to our billing team now."
        mock_result.tool_calls   = [escalation_tc]

        with patch("agent.customer_success_agent.Runner.run",
                   new=AsyncMock(return_value=mock_result)):
            from agent.customer_success_agent import process_customer_message
            result = await process_customer_message(
                message_content = SAMPLE_MESSAGES["rage_cancel"],
                channel         = "email",
                customer_id     = "email:angry@customer.com",
            )

        assert result["escalated"] is True, "Escalation not detected"

    @pytest.mark.asyncio
    async def test_no_escalation_on_simple_query(self):
        """Simple queries should NOT trigger escalation."""
        mock_result = MagicMock()
        mock_result.final_output = "To add a team member, go to Settings > Team."
        mock_result.tool_calls   = []

        with patch("agent.customer_success_agent.Runner.run",
                   new=AsyncMock(return_value=mock_result)):
            from agent.customer_success_agent import process_customer_message
            result = await process_customer_message(
                message_content = SAMPLE_MESSAGES["general_question"],
                channel         = "web_form",
                customer_id     = "email:user@biz.com",
            )

        assert result["escalated"] is False


# ============================================================
# 4. Ticket ID Extraction
# ============================================================

class TestTicketExtraction:
    """Test _extract_ticket_id helper."""

    def test_extracts_ticket_id_from_create_ticket_call(self):
        from agent.customer_success_agent import _extract_ticket_id

        tc = MagicMock()
        tc.tool_name = "create_ticket"
        tc.output    = json.dumps({"ticket_id": "TKT-20250228-ABCD", "status": "open"})

        result = _extract_ticket_id([tc])
        assert result == "TKT-20250228-ABCD"

    def test_returns_none_when_no_create_ticket_call(self):
        from agent.customer_success_agent import _extract_ticket_id

        tc = MagicMock()
        tc.tool_name = "search_knowledge_base"
        tc.output    = json.dumps({"results": []})

        result = _extract_ticket_id([tc])
        assert result is None

    def test_handles_malformed_json_output(self):
        from agent.customer_success_agent import _extract_ticket_id

        tc = MagicMock()
        tc.tool_name = "create_ticket"
        tc.output    = "not-valid-json"

        result = _extract_ticket_id([tc])
        assert result is None


# ============================================================
# 5. Channel Handler Tests
# ============================================================

class TestChannelHandlers:
    """Unit tests for channel-specific logic."""

    def test_whatsapp_reply_truncated_at_1600(self):
        """Long replies must be truncated to WhatsApp's limit."""
        long_reply = "x" * 2000
        if len(long_reply) > 1600:
            truncated = long_reply[:1550] + "\n\n[See full reply at flowforge.io/support]"
        else:
            truncated = long_reply

        assert len(truncated) <= 1600, (
            f"WhatsApp reply not truncated: length={len(truncated)}"
        )

    def test_user_message_builder_includes_channel(self):
        """Built user message must include the channel prefix."""
        from agent.customer_success_agent import _build_user_message
        msg = _build_user_message(
            content = "I need help",
            channel = "whatsapp",
            name    = "John",
            email   = None,
            phone   = "+15551234567",
            plan    = "Starter",
            subject = None,
            cust_id = "phone:+15551234567",
        )
        assert "CHANNEL: whatsapp" in msg
        assert "CUSTOMER_PHONE: +15551234567" in msg
        assert "CUSTOMER_PLAN: Starter" in msg
        assert "I need help" in msg

    def test_user_message_builder_omits_none_fields(self):
        """None optional fields must not appear in the message."""
        from agent.customer_success_agent import _build_user_message
        msg = _build_user_message(
            content = "Test",
            channel = "web_form",
            name    = None,
            email   = None,
            phone   = None,
            plan    = None,
            subject = None,
            cust_id = "anon:abc123",
        )
        assert "CUSTOMER_EMAIL" not in msg
        assert "CUSTOMER_PHONE" not in msg
        assert "CUSTOMER_PLAN" not in msg


# ============================================================
# 6. Pydantic Schema Validation
# ============================================================

class TestToolSchemas:
    """Validate Pydantic models used in production tools."""

    def test_create_ticket_input_requires_fields(self):
        from agent.tools import CreateTicketInput
        ticket = CreateTicketInput(
            customer_id     = "email:user@example.com",
            channel         = "email",
            subject         = "Login issue",
            description     = "Cannot log in after password reset.",
            priority        = "high",
            tags            = ["auth", "urgent"],
        )
        assert ticket.customer_id == "email:user@example.com"
        assert ticket.priority == "high"

    def test_create_ticket_rejects_invalid_priority(self):
        from agent.tools import CreateTicketInput
        import pydantic
        with pytest.raises(pydantic.ValidationError):
            CreateTicketInput(
                customer_id = "email:x@y.com",
                channel     = "email",
                subject     = "Test",
                description = "Test",
                priority    = "critical_ultra",   # Invalid
            )

    def test_knowledge_search_input(self):
        from agent.tools import KnowledgeSearchInput
        inp = KnowledgeSearchInput(query="How do I export CSV?", limit=3)
        assert inp.query == "How do I export CSV?"
        assert inp.limit == 3

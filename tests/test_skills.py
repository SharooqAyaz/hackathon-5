"""
Stage 1 — Skills Unit Tests
Tests for skills/agent_skills.py
"""

import pytest
from skills.agent_skills import (
    SentimentAnalysisSkill,
    EscalationDecisionSkill,
    ChannelAdaptationSkill,
    CustomerIdentificationSkill,
    KnowledgeRetrievalSkill,
    run_pipeline,
    SKILLS,
)


# ── Sentiment Analysis ────────────────────────────────────────

class TestSentimentAnalysisSkill:

    def test_positive_sentiment(self):
        result = SentimentAnalysisSkill.run(
            message="Thank you so much! This worked perfectly, really appreciate the help!"
        )
        assert result.value["sentiment"] in ("positive", "neutral")
        assert result.value["score"] >= 0.5

    def test_furious_sentiment(self):
        result = SentimentAnalysisSkill.run(
            message="THIS IS COMPLETELY UNACCEPTABLE. I HATE YOUR SOFTWARE. WORST EVER!!!"
        )
        assert result.value["sentiment"] in ("frustrated", "furious")
        assert result.value["score"] < 0.4

    def test_neutral_sentiment(self):
        result = SentimentAnalysisSkill.run(
            message="How do I add a new team member to my workspace?"
        )
        assert result.success is True
        assert "sentiment" in result.value

    def test_all_caps_flag(self):
        result = SentimentAnalysisSkill.run(message="WHY IS THIS NOT WORKING???")
        assert result.value.get("all_caps_detected") is True


# ── Escalation Decision ───────────────────────────────────────

class TestEscalationDecisionSkill:

    def test_legal_threat_triggers_tier1(self):
        result = EscalationDecisionSkill.run(
            message="I'm going to sue your company and contact my lawyer immediately."
        )
        assert result.value["tier"] in ("tier_1", "TIER_1")
        assert result.value["should_escalate"] is True

    def test_chargeback_triggers_tier1(self):
        result = EscalationDecisionSkill.run(
            message="I am calling my bank to chargeback every charge right now."
        )
        assert result.value["should_escalate"] is True

    def test_simple_query_no_escalation(self):
        result = EscalationDecisionSkill.run(
            message="Can I export my data to CSV?"
        )
        assert result.value["should_escalate"] is False

    def test_billing_dispute_may_escalate(self):
        result = EscalationDecisionSkill.run(
            message="I was charged twice and I want a refund for the duplicate charge."
        )
        assert "tier" in result.value
        assert result.success is True


# ── Channel Adaptation ────────────────────────────────────────

class TestChannelAdaptationSkill:

    def test_whatsapp_strips_markdown(self):
        text = "Here is the **bold** step and a [link](http://example.com)."
        result = ChannelAdaptationSkill.run(channel="whatsapp", response_text=text)
        adapted = result.value["adapted_text"]
        assert "**" not in adapted
        assert "[link]" not in adapted

    def test_whatsapp_enforces_length(self):
        long_text = "x" * 2000
        result    = ChannelAdaptationSkill.run(channel="whatsapp", response_text=long_text)
        assert len(result.value["adapted_text"]) <= 1600

    def test_email_keeps_formatting(self):
        text   = "Dear Customer,\n\nHere is the answer.\n\nBest regards,\nFlowForge"
        result = ChannelAdaptationSkill.run(channel="email", response_text=text)
        assert "Dear Customer" in result.value["adapted_text"]

    def test_web_form_no_drastic_changes(self):
        text   = "## How to export CSV\n\nGo to **Settings** > **Exports**."
        result = ChannelAdaptationSkill.run(channel="web_form", response_text=text)
        assert result.success is True
        assert len(result.value["adapted_text"]) > 0


# ── Customer Identification ───────────────────────────────────

class TestCustomerIdentificationSkill:

    def test_email_identification(self):
        result = CustomerIdentificationSkill.run(
            customer_id=None,
            email="sarah@acme.com",
            phone=None,
            name="Sarah Mitchell",
        )
        assert result.value["customer_id"].startswith("email:")
        assert result.value["confidence"] == "high"

    def test_phone_identification_without_email(self):
        result = CustomerIdentificationSkill.run(
            customer_id=None,
            email=None,
            phone="+15551234567",
            name="Sarah M",
        )
        assert result.value["customer_id"].startswith("phone:")

    def test_explicit_id_takes_precedence(self):
        result = CustomerIdentificationSkill.run(
            customer_id="explicit:CUST-9999",
            email="sarah@acme.com",
            phone="+15551234567",
            name="Sarah",
        )
        assert result.value["customer_id"] == "explicit:CUST-9999"
        assert result.value["confidence"] == "verified"

    def test_anonymous_fallback(self):
        result = CustomerIdentificationSkill.run(
            customer_id=None,
            email=None,
            phone=None,
            name=None,
        )
        assert result.value["customer_id"].startswith("anon:")


# ── Pipeline ──────────────────────────────────────────────────

class TestRunPipeline:

    def test_pipeline_returns_all_skill_results(self):
        result = run_pipeline(
            message     = "I can't log in to my account",
            channel     = "web_form",
            customer_id = None,
            email       = "user@test.com",
            phone       = None,
            name        = "Test User",
        )
        assert "sentiment" in result
        assert "escalation" in result
        assert "customer" in result
        assert "channel" in result

    def test_skills_registry_complete(self):
        expected = [
            "knowledge_retrieval",
            "sentiment_analysis",
            "escalation_decision",
            "channel_adaptation",
            "customer_identification",
        ]
        for skill_name in expected:
            assert skill_name in SKILLS, f"Skill '{skill_name}' missing from registry"

"""
============================================================
Stage 1 — Exercise 1.5: Agent Skills Manifest
FlowForge Customer Success FTE

Skills are reusable, composable capabilities the agent
can invoke. In Stage 2 they become @function_tool functions
in agent/tools.py (OpenAI Agents SDK).
============================================================
"""

from dataclasses import dataclass
from typing import Optional
from enum import Enum
import re


class SkillCategory(str, Enum):
    KNOWLEDGE    = "knowledge"
    SENTIMENT    = "sentiment"
    ESCALATION   = "escalation"
    FORMATTING   = "formatting"
    IDENTITY     = "identity"


@dataclass
class SkillResult:
    skill_name: str
    success:    bool
    output:     dict
    error:      Optional[str] = None


# ============================================================
# SKILL 1 — Knowledge Retrieval
# ============================================================

class KnowledgeRetrievalSkill:
    """
    When to use: Customer asks any product question.
    Inputs : query (str), customer_plan (str), max_results (int)
    Outputs: list of ranked doc sections, coverage_gap flag

    Upgrade path (Stage 2): Replace keyword scoring with
    pgvector cosine similarity on OpenAI text-embedding-3-small.
    """
    name     = "knowledge_retrieval"
    category = SkillCategory.KNOWLEDGE

    @staticmethod
    def run(query: str, customer_plan: str = "growth", max_results: int = 3) -> SkillResult:
        from prototype_core_loop import KnowledgeBase
        kb      = KnowledgeBase()
        results = kb.search(query, max_results)

        # Plan-gating: filter out sections referencing higher-tier features
        plan_order = {"starter": 0, "growth": 1, "business": 2, "enterprise": 3}
        plan_level = plan_order.get(customer_plan.lower(), 1)

        gated_markers = {
            0: [],
            1: ["business+", "enterprise only"],
            2: ["enterprise only"],
            3: [],
        }
        blocked = gated_markers.get(plan_level, [])
        filtered = []
        for r in results:
            content_lower = r["content"].lower()
            if not any(marker in content_lower for marker in blocked):
                filtered.append(r)

        return SkillResult(
            skill_name = "knowledge_retrieval",
            success    = True,
            output     = {
                "results":      filtered,
                "total_found":  len(results),
                "after_filter": len(filtered),
                "coverage_gap": len(filtered) == 0,
                "query":        query,
            },
        )


# ============================================================
# SKILL 2 — Sentiment Analysis
# ============================================================

class SentimentAnalysisSkill:
    """
    When to use: Every inbound customer message, before anything else.
    Inputs : message_content (str)
    Outputs: sentiment label, numeric score (0-1), escalation_recommended (bool)

    Upgrade path (Stage 2): Use a fine-tuned classifier or
    Claude structured output for nuanced sentiment detection.
    """
    name     = "sentiment_analysis"
    category = SkillCategory.SENTIMENT

    # Numeric score mapping
    _SCORES = {
        "positive":   0.9,
        "neutral":    0.6,
        "confused":   0.5,
        "anxious":    0.4,
        "frustrated": 0.35,
        "stressed":   0.3,
        "angry":      0.2,
        "furious":    0.05,
        "alarmed":    0.05,
    }

    @staticmethod
    def run(content: str) -> SkillResult:
        from prototype_core_loop import SentimentAnalyzer, Sentiment
        sentiment = SentimentAnalyzer.analyze(content)
        score     = SentimentAnalysisSkill._SCORES.get(sentiment.value, 0.5)
        escalate  = score < 0.3

        return SkillResult(
            skill_name = "sentiment_analysis",
            success    = True,
            output     = {
                "sentiment":              sentiment.value,
                "score":                  score,
                "escalation_recommended": escalate,
                "tone_guidance": (
                    "De-escalate first, then solve"  if score < 0.3
                    else "Acknowledge, then solve"   if score < 0.5
                    else "Solve directly"
                ),
            },
        )


# ============================================================
# SKILL 3 — Escalation Decision
# ============================================================

class EscalationDecisionSkill:
    """
    When to use: After sentiment analysis, before generating any response.
    Inputs : content, sentiment, plan, conversation_turn (int)
    Outputs: should_escalate, tier, reason, route_to, sla

    Hard rules from escalation-rules.md:
    - Tier 1: immediate route, no AI response attempt
    - Tier 2: one AI response + human flag
    - Tier 3: AI handles + 24h review queue
    """
    name     = "escalation_decision"
    category = SkillCategory.ESCALATION

    _SLA = {
        "tier_1": "15 minutes",
        "tier_2": "4 business hours",
        "tier_3": "24 hours",
        "none":   "N/A",
    }

    @staticmethod
    def run(content: str,
            sentiment_score: float,
            plan: Optional[str] = None,
            conversation_turn: int = 1,
            ) -> SkillResult:

        from prototype_core_loop import EscalationDetector, SentimentAnalyzer, Sentiment

        # Re-derive sentiment for the detector
        sentiment = SentimentAnalyzer.analyze(content)
        tier, reason, route = EscalationDetector.detect(content, sentiment, plan)

        sla = EscalationDecisionSkill._SLA.get(tier.value, "unknown")

        return SkillResult(
            skill_name = "escalation_decision",
            success    = True,
            output     = {
                "should_escalate":  tier.value != "none",
                "tier":             tier.value,
                "reason":           reason,
                "route_to":         route,
                "sla":              sla,
                "ai_should_respond": tier.value != "tier_1",
                "human_flag_now":   tier.value in ("tier_1", "tier_2"),
                "review_queue":     tier.value == "tier_3",
                "turn":             conversation_turn,
            },
        )


# ============================================================
# SKILL 4 — Channel Adaptation
# ============================================================

class ChannelAdaptationSkill:
    """
    When to use: Before sending ANY response. Takes raw response text,
                 applies channel-appropriate formatting and length limits.
    Inputs : raw_response (str), channel (str), customer_name (str)
    Outputs: formatted_response, truncated (bool), char_count (int)

    Rules (from brand-voice.md):
    - Email    : formal, bold UI paths, numbered steps, greeting + sign-off
    - WhatsApp : max 300 chars preferred, no markdown, no greeting
    - Web Form : medium, semi-formal, numbered steps
    """
    name     = "channel_adaptation"
    category = SkillCategory.FORMATTING

    _LIMITS = {"email": 3000, "whatsapp": 1600, "web_form": 2500}

    @staticmethod
    def run(raw_response: str, channel: str, customer_name: Optional[str] = None) -> SkillResult:
        first = customer_name.split()[0] if customer_name else None
        text  = raw_response.strip()
        limit = ChannelAdaptationSkill._LIMITS.get(channel, 2000)

        # Strip markdown for WhatsApp
        if channel == "whatsapp":
            text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)   # bold
            text = re.sub(r"`(.+?)`",        r"\1", text)   # code
            text = re.sub(r"^#{1,3}\s+",     "",    text, flags=re.MULTILINE)  # headers
            text = text.replace("---", "").strip()

        # Enforce greeting for email / web_form
        if channel == "email" and first and not text.lower().startswith("hi "):
            text = f"Hi {first},\n\n{text}"
        if channel == "web_form" and first and not text.lower().startswith("hi "):
            text = f"Hi {first},\n\n{text}"

        # Enforce sign-off for email
        if channel == "email" and "FlowForge Support" not in text:
            text = text + "\n\nBest,\nFlowForge Support"

        # Truncate if needed
        truncated = False
        if len(text) > limit:
            cutoff    = text[:limit].rfind("\n")
            cutoff    = cutoff if cutoff > limit * 0.7 else limit
            text      = text[:cutoff] + "\n\n[More info → docs.flowforge.io]"
            truncated = True

        return SkillResult(
            skill_name = "channel_adaptation",
            success    = True,
            output     = {
                "formatted_response": text,
                "channel":            channel,
                "char_count":         len(text),
                "truncated":          truncated,
                "within_limit":       len(text) <= limit,
            },
        )


# ============================================================
# SKILL 5 — Customer Identification (Cross-Channel)
# ============================================================

class CustomerIdentificationSkill:
    """
    When to use: First thing on every inbound message.
    Inputs : email, phone, name, explicit_customer_id
    Outputs: unified_customer_id, is_new_customer, confidence (0-1)

    This is the most critical skill for cross-channel continuity.
    CUST-4421 (Sarah) contacted us via email (TKT-001) then WhatsApp (TKT-011)
    with a different identifier — without this skill they appear as 2 different customers.

    Upgrade path (Stage 2):
    - Query PostgreSQL customer_identifiers table
    - Fuzzy match on name + domain
    - Confidence threshold: >0.85 = auto-link, 0.6–0.85 = flag for review
    """
    name     = "customer_identification"
    category = SkillCategory.IDENTITY

    @staticmethod
    def run(
        email:               Optional[str] = None,
        phone:               Optional[str] = None,
        name:                Optional[str] = None,
        explicit_customer_id:Optional[str] = None,
        existing_crm:        Optional[dict] = None,
    ) -> SkillResult:

        # Priority chain
        if explicit_customer_id:
            return SkillResult("customer_identification", True, {
                "customer_id":   explicit_customer_id,
                "method":        "explicit_id",
                "confidence":    1.0,
                "is_new":        False,
            })

        if email:
            cid = f"email:{email.lower().strip()}"
            return SkillResult("customer_identification", True, {
                "customer_id": cid,
                "method":      "email",
                "confidence":  0.99,
                "is_new":      existing_crm is None or cid not in existing_crm,
                "note":        "Email is the primary cross-channel key. Check CRM for phone link.",
            })

        if phone:
            # Normalize phone
            normalized = re.sub(r"[^\d+]", "", phone)
            cid = f"phone:{normalized}"
            return SkillResult("customer_identification", True, {
                "customer_id": cid,
                "method":      "phone",
                "confidence":  0.95,
                "is_new":      existing_crm is None or cid not in existing_crm,
                "action":      "Ask for email to fully unify cross-channel identity",
            })

        if name:
            cid = f"name:{name.lower().replace(' ', '_')}"
            return SkillResult("customer_identification", True, {
                "customer_id": cid,
                "method":      "name_only",
                "confidence":  0.40,
                "is_new":      True,
                "warning":     "Low confidence — name-only match. Request email before proceeding.",
            })

        # Truly anonymous
        import uuid
        return SkillResult("customer_identification", True, {
            "customer_id": f"anon:{uuid.uuid4().hex[:8]}",
            "method":      "anonymous",
            "confidence":  0.0,
            "is_new":      True,
            "warning":     "No identifier found. Ask customer for email or phone to create CRM record.",
        })


# ============================================================
# SKILLS REGISTRY
# ============================================================

SKILLS = {
    "knowledge_retrieval":   KnowledgeRetrievalSkill,
    "sentiment_analysis":    SentimentAnalysisSkill,
    "escalation_decision":   EscalationDecisionSkill,
    "channel_adaptation":    ChannelAdaptationSkill,
    "customer_identification": CustomerIdentificationSkill,
}


def run_skill(skill_name: str, **kwargs) -> SkillResult:
    """Invoke any skill by name."""
    if skill_name not in SKILLS:
        return SkillResult(skill_name, False, {}, f"Unknown skill: {skill_name}")
    return SKILLS[skill_name].run(**kwargs)


# ============================================================
# SKILL PIPELINE — Full message processing sequence
# ============================================================

def run_pipeline(
    content:       str,
    channel:       str,
    customer_name: Optional[str] = None,
    customer_email:Optional[str] = None,
    customer_phone:Optional[str] = None,
    customer_id:   Optional[str] = None,
    plan:          Optional[str] = None,
) -> dict:
    """
    Execute all skills in the correct order for one inbound message.
    Returns a pipeline_result dict for the agent to use when building its response.
    """
    results = {}

    # 1. Identify customer
    results["identity"] = CustomerIdentificationSkill.run(
        email                = customer_email,
        phone                = customer_phone,
        name                 = customer_name,
        explicit_customer_id = customer_id,
    ).output

    # 2. Analyze sentiment
    results["sentiment"] = SentimentAnalysisSkill.run(content).output

    # 3. Escalation decision
    results["escalation"] = EscalationDecisionSkill.run(
        content         = content,
        sentiment_score = results["sentiment"]["score"],
        plan            = plan,
    ).output

    # 4. Knowledge retrieval (only if AI will respond)
    if results["escalation"]["ai_should_respond"]:
        results["knowledge"] = KnowledgeRetrievalSkill.run(
            query         = content,
            customer_plan = plan or "growth",
        ).output
    else:
        results["knowledge"] = {"results": [], "coverage_gap": False}

    return results


# ============================================================
# DEMO
# ============================================================

if __name__ == "__main__":
    print("=" * 60)
    print("Agent Skills Demo")
    print("=" * 60)

    test_cases = [
        ("My workflow isn't triggering from Gmail", "email",    "sarah@co.io",  None, "Growth"),
        ("bro tasks ran out 😭 what do i do",        "whatsapp", None, "+91987654", "Growth"),
        ("data breach — webhook sent to wrong endpoint", "email", "sec@co.io", None, "Enterprise"),
        ("can i get a refund for last month?",       "web_form", "user@co.io",   None, "Starter"),
    ]

    import json
    for content, channel, email, phone, plan in test_cases:
        print(f"\n{'─'*60}")
        print(f"Message : {content}")
        print(f"Channel : {channel} | Plan: {plan}")
        result = run_pipeline(
            content        = content,
            channel        = channel,
            customer_email = email,
            customer_phone = phone,
            plan           = plan,
        )
        print(f"Identity   : {result['identity']['method']} | confidence={result['identity']['confidence']}")
        print(f"Sentiment  : {result['sentiment']['sentiment']} (score={result['sentiment']['score']})")
        print(f"Escalation : tier={result['escalation']['tier']} | route={result['escalation']['route_to']}")
        print(f"KB results : {result['knowledge'].get('total_found', 0)} found, gap={result['knowledge'].get('coverage_gap')}")

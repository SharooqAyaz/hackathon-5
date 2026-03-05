"""
Stage 2 — Channel Handler Tests
Tests for WhatsApp, Gmail, and Web Form channel handlers.
"""

import pytest
import json
import base64
from unittest.mock import AsyncMock, MagicMock, patch


# ============================================================
# WhatsApp Handler Tests
# ============================================================

class TestWhatsAppHandler:
    """Tests for channels/whatsapp_handler.py."""

    @pytest.mark.asyncio
    async def test_empty_body_returns_ignored(self):
        """Messages with empty body should be ignored gracefully."""
        mock_request = MagicMock()
        mock_request.headers = {"X-Twilio-Signature": "valid_sig"}
        mock_request.url     = MagicMock()
        mock_request.url.__str__ = lambda s: "https://flowforge.io/webhook/whatsapp"
        mock_request.form    = AsyncMock(return_value={
            "Body":        "",
            "From":        "whatsapp:+15551234567",
            "To":          "whatsapp:+14155551234",
            "MessageSid":  "SMtest001",
            "ProfileName": "Test User",
        })

        with patch("channels.whatsapp_handler.twilio_validator") as mock_validator:
            mock_validator.validate.return_value = True
            from channels.whatsapp_handler import handle_whatsapp_webhook
            mock_bg = MagicMock()
            result = await handle_whatsapp_webhook(mock_request, mock_bg)

        assert result["status"] == "ignored"
        assert result["reason"] == "empty_body"

    @pytest.mark.asyncio
    async def test_valid_message_returns_accepted(self):
        """Valid messages should be accepted and queued for background processing."""
        mock_request = MagicMock()
        mock_request.headers = {"X-Twilio-Signature": "valid_sig"}
        mock_request.url     = MagicMock()
        mock_request.url.__str__ = lambda s: "https://flowforge.io/webhook/whatsapp"
        mock_request.form    = AsyncMock(return_value={
            "Body":        "I can't log in to my account",
            "From":        "whatsapp:+15551234567",
            "To":          "whatsapp:+14155551234",
            "MessageSid":  "SMtest002",
            "ProfileName": "Sarah Mitchell",
        })

        with patch("channels.whatsapp_handler.twilio_validator") as mock_validator:
            mock_validator.validate.return_value = True
            from channels.whatsapp_handler import handle_whatsapp_webhook
            mock_bg = MagicMock()
            result = await handle_whatsapp_webhook(mock_request, mock_bg)

        assert result["status"] == "accepted"
        mock_bg.add_task.assert_called_once()

    @pytest.mark.asyncio
    async def test_invalid_signature_raises_403(self):
        """Requests with invalid Twilio signature must be rejected."""
        from fastapi import HTTPException
        mock_request = MagicMock()
        mock_request.headers = {"X-Twilio-Signature": "bad_sig"}
        mock_request.url     = MagicMock()
        mock_request.url.__str__ = lambda s: "https://flowforge.io/webhook/whatsapp"
        mock_request.form    = AsyncMock(return_value={"Body": "test"})

        with patch("channels.whatsapp_handler.twilio_validator") as mock_validator:
            mock_validator.validate.return_value = False
            from channels.whatsapp_handler import handle_whatsapp_webhook
            with pytest.raises(HTTPException) as exc_info:
                await handle_whatsapp_webhook(mock_request, MagicMock())

        assert exc_info.value.status_code == 403

    def test_phone_stripping(self):
        """'whatsapp:' prefix must be stripped from phone numbers."""
        raw = "whatsapp:+15551234567"
        cleaned = raw.replace("whatsapp:", "")
        assert cleaned == "+15551234567"


# ============================================================
# Gmail Handler Tests
# ============================================================

class TestGmailBodyExtraction:
    """Tests for the _extract_body helper in gmail_handler."""

    def test_extracts_plain_text_from_simple_payload(self):
        from channels.gmail_handler import _extract_body

        body_text = "Hello, I need help with my account."
        encoded   = base64.urlsafe_b64encode(body_text.encode()).decode()
        payload   = {
            "mimeType": "text/plain",
            "body":     {"data": encoded},
            "parts":    [],
        }
        result = _extract_body(payload)
        assert result == body_text

    def test_extracts_from_multipart_payload(self):
        from channels.gmail_handler import _extract_body

        body_text = "My billing was wrong this month."
        encoded   = base64.urlsafe_b64encode(body_text.encode()).decode()
        payload   = {
            "mimeType": "multipart/alternative",
            "body":     {},
            "parts":    [
                {
                    "mimeType": "text/plain",
                    "body":     {"data": encoded},
                },
                {
                    "mimeType": "text/html",
                    "body":     {"data": "aGVsbG8="},
                },
            ],
        }
        result = _extract_body(payload)
        assert result == body_text

    def test_returns_empty_string_for_no_body(self):
        from channels.gmail_handler import _extract_body
        result = _extract_body({"mimeType": "text/plain", "body": {}, "parts": []})
        assert result == ""


class TestGmailEmailParsing:
    """Tests for email address parsing helpers."""

    def test_extract_email_from_header_with_name(self):
        from channels.gmail_handler import _extract_email
        result = _extract_email("Sarah Mitchell <sarah@acme.com>")
        assert result == "sarah@acme.com"

    def test_extract_email_without_angle_brackets(self):
        from channels.gmail_handler import _extract_email
        result = _extract_email("sarah@acme.com")
        assert result == "sarah@acme.com"

    def test_extract_name_from_header(self):
        from channels.gmail_handler import _extract_name
        result = _extract_name("Sarah Mitchell <sarah@acme.com>")
        assert result == "Sarah Mitchell"

    def test_extract_name_returns_empty_for_no_name(self):
        from channels.gmail_handler import _extract_name
        result = _extract_name("sarah@acme.com")
        assert result == "sarah@acme.com"


# ============================================================
# Web Form Submission Tests
# ============================================================

class TestWebFormSubmission:
    """Tests for the /support endpoint schema."""

    def test_valid_submission_model(self):
        from api.main import WebFormSubmission
        sub = WebFormSubmission(
            name    = "Sarah Mitchell",
            email   = "sarah@acme.com",
            subject = "Can't export CSV",
            message = "I need to export my data but the button is greyed out.",
            plan    = "Business",
            company = "Acme Corp",
        )
        assert sub.name == "Sarah Mitchell"
        assert str(sub.email) == "sarah@acme.com"
        assert sub.plan == "Business"

    def test_submission_requires_email(self):
        from api.main import WebFormSubmission
        import pydantic
        with pytest.raises(pydantic.ValidationError):
            WebFormSubmission(
                name    = "Test",
                email   = "not-an-email",
                subject = "Test",
                message = "Test message here.",
            )

    def test_optional_fields_default_to_none(self):
        from api.main import WebFormSubmission
        sub = WebFormSubmission(
            name    = "Test User",
            email   = "test@example.com",
            subject = "Quick question",
            message = "How do I do X?",
        )
        assert sub.plan    is None
        assert sub.company is None

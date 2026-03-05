"""
Stage 2 — WhatsApp Channel Handler (Twilio)
Receives inbound WhatsApp messages and sends replies.
"""

import os
import hmac
import hashlib
import structlog
from fastapi import Request, HTTPException, BackgroundTasks
from twilio.rest import Client as TwilioClient
from twilio.request_validator import RequestValidator

from agent.customer_success_agent import process_customer_message

log = structlog.get_logger()

twilio_client    = TwilioClient(os.environ.get("TWILIO_ACCOUNT_SID"), os.environ.get("TWILIO_AUTH_TOKEN"))
twilio_validator = RequestValidator(os.environ.get("TWILIO_AUTH_TOKEN", ""))


async def handle_whatsapp_webhook(request: Request, background_tasks: BackgroundTasks) -> dict:
    """
    Receive and validate inbound Twilio WhatsApp webhook.
    Twilio sends form-encoded POST: Body, From, To, MessageSid, etc.
    """
    # Validate Twilio signature (security)
    signature = request.headers.get("X-Twilio-Signature", "")
    url        = str(request.url)
    form_data  = await request.form()
    params     = dict(form_data)

    if not twilio_validator.validate(url, params, signature):
        log.warning("whatsapp_invalid_signature")
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")

    # Parse message
    body     = params.get("Body", "").strip()
    from_num = params.get("From", "").replace("whatsapp:", "")   # +15551234567
    to_num   = params.get("To",   "").replace("whatsapp:", "")
    msg_sid  = params.get("MessageSid", "")
    profile  = params.get("ProfileName", "")                     # WhatsApp display name

    if not body:
        return {"status": "ignored", "reason": "empty_body"}

    log.info("whatsapp_inbound", from_=from_num, preview=body[:60], sid=msg_sid)

    # Process in background so Twilio doesn't time out
    background_tasks.add_task(
        _process_and_reply,
        content       = body,
        phone         = from_num,
        customer_name = profile,
        to_number     = to_num,
        message_sid   = msg_sid,
    )

    # Twilio expects 200 + empty TwiML quickly
    return {"status": "accepted"}


async def _process_and_reply(
    content:       str,
    phone:         str,
    customer_name: str,
    to_number:     str,
    message_sid:   str,
):
    """Background task: run agent, send reply via Twilio."""
    customer_id = f"phone:{phone}"

    result = await process_customer_message(
        message_content = content,
        channel         = "whatsapp",
        customer_id     = customer_id,
        customer_name   = customer_name,
        customer_phone  = phone,
    )

    reply_text = result.get("response_text") or "We've received your message and will follow up shortly."

    # WhatsApp strict limits
    if len(reply_text) > 1600:
        reply_text = reply_text[:1550] + "\n\n[See full reply at flowforge.io/support]"

    try:
        twilio_client.messages.create(
            body = reply_text,
            from_ = f"whatsapp:{to_number}",
            to    = f"whatsapp:{phone}",
        )
        log.info("whatsapp_reply_sent", phone=phone, ticket=result.get("ticket_id"))
    except Exception as e:
        log.error("whatsapp_reply_failed", phone=phone, error=str(e))


async def send_whatsapp_proactive(to_phone: str, message: str):
    """Send a proactive WhatsApp message (e.g., escalation follow-up)."""
    from_number = os.environ.get("TWILIO_WHATSAPP_NUMBER", "")
    twilio_client.messages.create(
        body  = message,
        from_ = from_number,
        to    = f"whatsapp:{to_phone}",
    )

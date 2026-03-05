"""
============================================================
Stage 2 — FastAPI Application
FlowForge Customer Success FTE — Main API Server

Endpoints:
  POST /webhook/whatsapp      ← Twilio WhatsApp webhook
  POST /webhook/gmail         ← Gmail Pub/Sub push (optional)
  POST /support               ← Web Form submission
  GET  /health                ← Health check
  GET  /metrics               ← CRM stats (internal)
  GET  /ticket/{ticket_id}    ← Ticket details (internal)
============================================================
"""

import os
import json
import structlog
from contextlib import asynccontextmanager
from fastapi             import FastAPI, Request, BackgroundTasks, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses   import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic            import BaseModel, EmailStr
from typing              import Optional
from pathlib             import Path

from channels.whatsapp_handler import handle_whatsapp_webhook
from agent.customer_success_agent import process_customer_message

log = structlog.get_logger()


# ============================================================
# LIFESPAN — startup / shutdown
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("startup", service="FlowForge Customer Success FTE API")
    # Pre-warm DB pool
    try:
        from agent.tools import get_db_pool
        await get_db_pool()
        log.info("db_pool_ready")
    except Exception as e:
        log.warning("db_pool_unavailable", error=str(e))
    yield
    log.info("shutdown")


# ============================================================
# APP INIT
# ============================================================

app = FastAPI(
    title       = "FlowForge Customer Success FTE",
    description = "24/7 AI Support Agent — multi-channel intake API",
    version     = "1.0.0",
    lifespan    = lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins  = os.environ.get("WEB_FORM_ALLOWED_ORIGINS", "*").split(","),
    allow_methods  = ["GET", "POST"],
    allow_headers  = ["*"],
)


# ============================================================
# HEALTH
# ============================================================

@app.get("/health")
async def health():
    return {"status": "ok", "service": "flowforge-fte", "version": "1.0.0"}


# ============================================================
# WEBHOOK — WhatsApp (Twilio)
# ============================================================

@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Twilio sends form-encoded POST when a WhatsApp message arrives.
    We validate the signature and process in the background.
    """
    result = await handle_whatsapp_webhook(request, background_tasks)
    # Twilio needs empty 200 — return TwiML-compatible blank
    return JSONResponse(content=result, status_code=200)


# ============================================================
# WEBHOOK — Gmail Pub/Sub push (optional upgrade)
# ============================================================

@app.post("/webhook/gmail")
async def gmail_pubsub_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Google Cloud Pub/Sub push subscription endpoint.
    Triggered when Gmail receives new mail (no polling needed).
    """
    body = await request.json()
    log.info("gmail_pubsub_push", data_keys=list(body.keys()))

    # Decode Pub/Sub message
    import base64
    pubsub_msg = body.get("message", {})
    data       = pubsub_msg.get("data", "")
    if data:
        decoded = json.loads(base64.b64decode(data).decode())
        log.info("gmail_notification", email_address=decoded.get("emailAddress"))
        # Trigger poll in background
        from channels.gmail_handler import GmailHandler
        background_tasks.add_task(_poll_gmail)

    return {"status": "accepted"}


async def _poll_gmail():
    from channels.gmail_handler import GmailHandler
    handler = GmailHandler()
    await handler.poll_inbox()


# ============================================================
# WEB FORM — Support form submission
# ============================================================

class WebFormSubmission(BaseModel):
    name:     str
    email:    EmailStr
    subject:  str
    message:  str
    plan:     Optional[str] = None
    company:  Optional[str] = None


@app.post("/support")
async def submit_support_form(
    submission:        WebFormSubmission,
    background_tasks:  BackgroundTasks,
):
    """
    Endpoint called by the web support form (Next.js / HTML form).
    Immediately returns a ticket reference, processes in background.
    """
    import uuid
    ticket_ref = f"TKT-WEB-{uuid.uuid4().hex[:6].upper()}"

    log.info("web_form_submission",
             email   = submission.email,
             subject = submission.subject[:60])

    background_tasks.add_task(
        _process_web_form,
        submission = submission,
        ticket_ref = ticket_ref,
    )

    return {
        "status":    "received",
        "ticket_id": ticket_ref,
        "message":   (
            f"Thanks {submission.name.split()[0]}! We've received your message "
            f"and will reply to {submission.email} shortly. "
            f"Your reference is {ticket_ref}."
        ),
    }


async def _process_web_form(submission: WebFormSubmission, ticket_ref: str):
    result = await process_customer_message(
        message_content = submission.message,
        channel         = "web_form",
        customer_id     = f"email:{submission.email.lower()}",
        customer_name   = submission.name,
        customer_email  = submission.email,
        plan            = submission.plan,
        subject         = submission.subject,
    )

    reply = result.get("response_text") or "We'll follow up shortly."

    # In production: send reply via Gmail API to submission.email
    # For now: log it
    log.info("web_form_processed",
             email     = submission.email,
             ticket_id = result.get("ticket_id", ticket_ref),
             escalated = result.get("escalated"))


# ============================================================
# INTERNAL — Metrics & ticket lookup
# ============================================================

@app.get("/metrics")
async def get_metrics():
    """Internal CRM stats — requires internal API key in production."""
    try:
        from agent.tools import get_db_pool
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM v_today_summary")
            return dict(row) if row else {"message": "No data today"}
    except Exception as e:
        return {"error": str(e), "note": "DB may be unavailable"}


@app.get("/ticket/{ticket_id}")
async def get_ticket(ticket_id: str):
    """Internal ticket lookup — requires auth in production."""
    try:
        from agent.tools import get_db_pool
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM v_open_tickets WHERE ticket_id::text = $1", ticket_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Ticket not found")
            return dict(row)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================
# WEB FORM — Serve HTML page
# ============================================================

@app.get("/form", response_class=HTMLResponse)
async def serve_form():
    """Serve the standalone support form HTML."""
    form_path = Path("web-form/index.html")
    if form_path.exists():
        return form_path.read_text()
    return "<h1>Form not found</h1>"


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "api.main:app",
        host    = os.environ.get("API_HOST", "0.0.0.0"),
        port    = int(os.environ.get("API_PORT", 8000)),
        reload  = os.environ.get("ENVIRONMENT", "development") == "development",
        workers = 1,
    )

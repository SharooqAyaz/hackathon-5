"""
Stage 2 — Gmail Channel Handler
Polls Gmail for new support emails and sends replies via Gmail API.
"""

import os
import base64
import json
import email as email_lib
import structlog
from email.mime.text        import MIMEText
from email.mime.multipart   import MIMEMultipart
from pathlib                import Path
from typing                 import Optional

from google.oauth2.credentials   import Credentials
from google.auth.transport.requests import Request as GoogleRequest
from google_auth_oauthlib.flow   import InstalledAppFlow
from googleapiclient.discovery   import build

from agent.customer_success_agent import process_customer_message

log = structlog.get_logger()

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
]


class GmailHandler:
    """Gmail integration for inbound support email processing."""

    def __init__(self):
        self.service        = self._authenticate()
        self.processed_ids  = set()   # In-memory dedup; use Redis/DB in production
        self.support_label  = "FLOWFORGE_SUPPORT"

    def _authenticate(self):
        creds = None
        token_path = Path(os.environ.get("GMAIL_TOKEN_PATH", "credentials/gmail_token.json"))
        creds_path = Path(os.environ.get("GMAIL_CREDENTIALS_PATH", "credentials/gmail_credentials.json"))

        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(GoogleRequest())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
                creds = flow.run_local_server(port=0)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(creds.to_json())

        return build("gmail", "v1", credentials=creds)

    async def poll_inbox(self):
        """
        Poll for new support emails (Growth plan = polling, Business+ = Pub/Sub push).
        In production this is called by the Kafka worker on a schedule.
        """
        try:
            result = self.service.users().messages().list(
                userId = "me",
                q      = "is:unread label:INBOX -label:sent",
                maxResults = 50,
            ).execute()

            messages = result.get("messages", [])
            log.info("gmail_poll", new_messages=len(messages))

            for msg_ref in messages:
                msg_id = msg_ref["id"]
                if msg_id in self.processed_ids:
                    continue

                raw = self.service.users().messages().get(
                    userId="me", id=msg_id, format="full"
                ).execute()

                await self._process_email(raw)
                self.processed_ids.add(msg_id)

                # Mark as read
                self.service.users().messages().modify(
                    userId="me", id=msg_id,
                    body={"removeLabelIds": ["UNREAD"]}
                ).execute()

        except Exception as e:
            log.error("gmail_poll_failed", error=str(e))

    async def _process_email(self, raw_message: dict):
        """Parse and process a single Gmail message."""
        headers = {h["name"]: h["value"] for h in raw_message["payload"].get("headers", [])}

        sender_email = _extract_email(headers.get("From", ""))
        sender_name  = _extract_name(headers.get("From", ""))
        subject      = headers.get("Subject", "No subject")
        body         = _extract_body(raw_message["payload"])

        if not body.strip():
            log.info("gmail_skipped_empty", msg_id=raw_message["id"])
            return

        log.info("gmail_processing", from_=sender_email, subject=subject[:60])

        result = await process_customer_message(
            message_content = body,
            channel         = "email",
            customer_id     = f"email:{sender_email.lower()}",
            customer_name   = sender_name,
            customer_email  = sender_email,
            subject         = subject,
        )

        reply = result.get("response_text") or "We've received your email and will follow up shortly."
        await self.send_reply(
            to          = sender_email,
            subject     = f"Re: {subject}",
            body        = reply,
            thread_id   = raw_message.get("threadId"),
        )

        log.info("gmail_replied",
                 to=sender_email,
                 ticket=result.get("ticket_id"),
                 escalated=result.get("escalated"))

    async def send_reply(self, to: str, subject: str, body: str, thread_id: Optional[str] = None):
        """Send an email reply via Gmail API."""
        support_email = os.environ.get("GMAIL_SUPPORT_EMAIL", "support@flowforge.io")

        msg = MIMEMultipart("alternative")
        msg["To"]      = to
        msg["From"]    = support_email
        msg["Subject"] = subject

        # Plain text version
        msg.attach(MIMEText(body, "plain"))

        # HTML version (basic)
        html_body = body.replace("\n", "<br>")
        msg.attach(MIMEText(f"<html><body><p>{html_body}</p></body></html>", "html"))

        raw_bytes = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        payload   = {"raw": raw_bytes}
        if thread_id:
            payload["threadId"] = thread_id

        self.service.users().messages().send(userId="me", body=payload).execute()


# ── Helpers ─────────────────────────────────────────────────

def _extract_email(from_header: str) -> str:
    import re
    match = re.search(r"<(.+?)>", from_header)
    return match.group(1) if match else from_header.strip()


def _extract_name(from_header: str) -> str:
    import re
    match = re.match(r"^([^<]+)", from_header)
    return match.group(1).strip().strip('"') if match else ""


def _extract_body(payload: dict) -> str:
    """Recursively extract plain text body from Gmail message payload."""
    body = ""
    if payload.get("body", {}).get("data"):
        body = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
    for part in payload.get("parts", []):
        if part.get("mimeType") == "text/plain":
            data = part.get("body", {}).get("data", "")
            if data:
                body = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
                break
        elif part.get("mimeType", "").startswith("multipart"):
            body = _extract_body(part) or body
    return body

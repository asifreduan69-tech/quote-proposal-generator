"""Stage 8: Send — emails ONLY the exact owner-approved proposal version (verified by status + PDF SHA-256).
Defaults to dry_run=True. Strictly prevents sending without approval or sending the same proposal twice.
"""

from __future__ import annotations

import datetime
import hashlib
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.telegram_notify import discover_chat_id, send_telegram_document


@dataclass
class SendResult:
    ok: bool
    quote_id: str
    version: Optional[int] = None
    recipient: Optional[str] = None
    dry_run: bool = True
    message: str = ""


def send_approved_proposal(
    quote_id: str,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    *,
    dry_run: bool = True,
    channel: Literal["email", "telegram"] = "email",
    telegram_chat_id: Optional[str] = None,
    telegram_doc_fn: Callable[[str, str, Path, str], dict[str, Any]] = send_telegram_document,
    sent_at_override: Optional[datetime.datetime] = None,
) -> SendResult:
    # 1. Never send the same proposal twice
    already_sent = db.get_send_record(quote_id)
    if already_sent is not None:
        msg = f"Blocked: proposal {quote_id} (v{already_sent['version']}) was already sent at {already_sent['sent_at']}."
        audit.log("send", "blocked_duplicate_send", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, dry_run=dry_run, message=msg)

    enq = db.get_enquiry(quote_id)
    latest = db.get_latest_version(quote_id)
    if enq is None or latest is None:
        msg = f"Blocked: no drafted proposal exists for {quote_id}."
        audit.log("send", "blocked_missing", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, dry_run=dry_run, message=msg)

    # 2. Strictly require explicit owner approval on the latest version
    if latest["status"] != "approved":
        msg = (
            f"Blocked: {quote_id} v{latest['version']} has status='{latest['status']}'. "
            "Owner approval of the exact latest version is required before sending."
        )
        audit.log("send", "blocked_unapproved", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, version=int(latest["version"]), dry_run=dry_run, message=msg)

    recipient = (enq.get("client_contact") or "").strip()
    if channel == "email" and (not recipient or "@" not in recipient):
        msg = f"Blocked: invalid or missing client contact email for {quote_id}."
        audit.log("send", "blocked_invalid_contact", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, version=int(latest["version"]), dry_run=dry_run, message=msg)

    # 3. Verify exact approved PDF integrity via SHA-256
    pdf_path = Path(latest["pdf_path"])
    if not pdf_path.exists():
        msg = f"Blocked: approved PDF not found at {pdf_path}."
        audit.log("send", "blocked_missing_pdf", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, version=int(latest["version"]), dry_run=dry_run, message=msg)

    actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    if actual_sha != latest["pdf_sha256"]:
        msg = f"Blocked: PDF file hash mismatch for {quote_id} v{latest['version']}; fresh approval required."
        audit.log("send", "blocked_hash_mismatch", msg, quote_id=quote_id)
        return SendResult(ok=False, quote_id=quote_id, version=int(latest["version"]), dry_run=dry_run, message=msg)

    version = int(latest["version"])

    # 4A. Telegram delivery path (approval-gated, dry-run default)
    if channel == "telegram":
        chat_id = (telegram_chat_id or config.telegram_chat_id or "").strip()
        if not chat_id and config.telegram_bot_token and not dry_run:
            chat_id = discover_chat_id(config.telegram_bot_token) or ""
        caption = (
            f"Proposal {quote_id} (v{version}) — {config.rules.agency_name}\n"
            f"Client: {enq.get('client_name') or 'Valued Client'}\n"
            f"Total: {latest['grand_total']} {latest['currency']} (Valid until {latest['expiry_date']})"
        )
        if not dry_run:
            if not config.telegram_bot_token:
                msg = "Live Telegram send failed: TELEGRAM_BOT_TOKEN is not set in .env."
                audit.log("send", "error", msg, quote_id=quote_id)
                return SendResult(ok=False, quote_id=quote_id, version=version, dry_run=False, message=msg)
            if not chat_id:
                msg = (
                    "Live Telegram send failed: TELEGRAM_CHAT_ID is not set. "
                    "Send /start to your bot in Telegram, then run `telegram-check` or set TELEGRAM_CHAT_ID in .env."
                )
                audit.log("send", "error", msg, quote_id=quote_id)
                return SendResult(ok=False, quote_id=quote_id, version=version, dry_run=False, message=msg)
            telegram_doc_fn(config.telegram_bot_token, chat_id, pdf_path, caption)

        target_label = f"telegram:{chat_id or 'dry-run'}"
        sent_at = (sent_at_override or datetime.datetime.now(datetime.timezone.utc)).replace(microsecond=0).isoformat()
        db.record_send(quote_id, version, target_label, actual_sha, dry_run=dry_run, sent_at=sent_at)
        mode = "DRY-RUN TELEGRAM" if dry_run else "LIVE TELEGRAM"
        msg = f"[{mode}] Sent approved proposal {quote_id} v{version} to {target_label} ({pdf_path.name})."
        audit.log("send", "sent_dry_run" if dry_run else "sent_live_telegram", msg, quote_id=quote_id, details={"version": version, "recipient": target_label})
        return SendResult(ok=True, quote_id=quote_id, version=version, recipient=target_label, dry_run=dry_run, message=msg)

    # 4B. Email delivery path (SMTP)
    email_msg = EmailMessage()
    email_msg["Subject"] = f"Proposal {quote_id} (v{version}) — {config.rules.agency_name}"
    email_msg["From"] = f"{config.sender_name} <{config.sender_email}>"
    email_msg["To"] = recipient
    email_msg.set_content(
        f"Hi {enq.get('client_name') or 'there'},\n\n"
        f"Please find attached our approved proposal {quote_id} (version v{version}) "
        f"for {latest['grand_total']} {latest['currency']} (valid until {latest['expiry_date']}).\n\n"
        f"Best regards,\n"
        f"{config.sender_name}\n"
        f"{config.rules.agency_name}\n"
    )
    email_msg.add_attachment(
        pdf_path.read_bytes(),
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )

    if not dry_run:
        if not config.smtp_host or not config.smtp_user or not config.smtp_password:
            msg = "Live send failed: SMTP_HOST, SMTP_USER, and SMTP_PASSWORD must be configured in .env."
            audit.log("send", "error", msg, quote_id=quote_id)
            return SendResult(ok=False, quote_id=quote_id, version=version, recipient=recipient, dry_run=False, message=msg)
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(config.smtp_user, config.smtp_password)
            smtp.send_message(email_msg)

    sent_at = (sent_at_override or datetime.datetime.now(datetime.timezone.utc)).replace(microsecond=0).isoformat()
    db.record_send(quote_id, version, recipient, actual_sha, dry_run=dry_run, sent_at=sent_at)

    mode = "DRY-RUN" if dry_run else "LIVE SMTP"
    msg = f"[{mode}] Sent approved proposal {quote_id} v{version} to {recipient} ({pdf_path.name})."
    audit.log("send", "sent_dry_run" if dry_run else "sent_live", msg, quote_id=quote_id, details={"version": version, "recipient": recipient})
    return SendResult(ok=True, quote_id=quote_id, version=version, recipient=recipient, dry_run=dry_run, message=msg)

"""Stage 9: Track — logs quote status and drafts a follow-up after 3 days without a reply.
Follow-up drafts ALSO require explicit owner approval before sending.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Optional

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB


def check_and_draft_followups(
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    *,
    now_override: Optional[datetime.datetime] = None,
) -> list[dict[str, str]]:
    """Checks all sent proposals with no reply after rules.followup_after_days (default 3)
    and creates a follow-up draft requiring owner approval.
    """
    now = now_override or datetime.datetime.now(datetime.timezone.utc)
    cutoff = datetime.timedelta(days=config.rules.followup_after_days)
    drafted: list[dict[str, str]] = []

    for enq in db.list_enquiries():
        quote_id = enq["quote_id"]
        if enq.get("replied_at"):
            continue
        send_rec = db.get_send_record(quote_id)
        if send_rec is None:
            continue
        if db.get_followup(quote_id) is not None:
            continue

        sent_at = datetime.datetime.fromisoformat(send_rec["sent_at"])
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=datetime.timezone.utc)
        if (now - sent_at) < cutoff:
            continue

        fu_dir = config.output_dir / "followups"
        fu_dir.mkdir(parents=True, exist_ok=True)
        fu_path = fu_dir / f"{quote_id}_followup.md"
        client = enq.get("client_name") or "there"
        md = (
            f"# Follow-Up Draft — {quote_id}\n\n"
            f"**Status:** pending_approval (owner approval required before sending)\n"
            f"**Recipient:** {send_rec['recipient']}\n"
            f"**Original Proposal Sent:** {send_rec['sent_at']} (v{send_rec['version']})\n\n"
            f"---\n\n"
            f"Hi {client},\n\n"
            f"Just checking in on proposal `{quote_id}` (v{send_rec['version']}) that we sent a few days ago. "
            f"Please let me know if you have any questions or would like to adjust the scope.\n\n"
            f"Best regards,\n"
            f"{config.rules.owner_name}\n"
            f"{config.rules.agency_name}\n"
        )
        fu_path.write_text(md, encoding="utf-8")
        db.upsert_followup(quote_id, str(fu_path), status="pending_approval")
        audit.log(
            "track",
            "followup_drafted",
            f"Drafted {config.rules.followup_after_days}-day follow-up for {quote_id} (pending owner approval).",
            quote_id=quote_id,
            details={"draft_path": str(fu_path)},
        )
        drafted.append({"quote_id": quote_id, "draft_path": str(fu_path), "status": "pending_approval"})

    return drafted


def mark_client_replied(quote_id: str, db: QuoteDB, audit: AuditLogger) -> None:
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    db.update_enquiry_fields(quote_id, replied_at=now, status="replied")
    audit.log("track", "replied", f"Marked {quote_id} as replied.", quote_id=quote_id)

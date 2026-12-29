"""Tests for Stage 8 (Send approval gate, dry-run default, never send twice) and Stage 9 (3-day follow-up)."""

from __future__ import annotations

import datetime
from decimal import Decimal
from pathlib import Path

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, MatchedItem, MatchResult, RequestedService
from quote_agent.stages.draft import draft_proposal
from quote_agent.stages.intake import intake_file
from quote_agent.stages.price import calculate_price
from quote_agent.stages.review import approve_latest_version
from quote_agent.stages.send import send_approved_proposal
from quote_agent.stages.track import check_and_draft_followups


def _cfg(tmp_path: Path) -> AppConfig:
    root = Path(__file__).resolve().parents[1]
    base = AppConfig.from_env(root)
    return AppConfig(**{**base.__dict__, "output_dir": tmp_path / "output", "db_path": tmp_path / "q.sqlite"})


def test_send_blocked_without_approval_and_never_sent_twice_plus_3day_followup(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")

    enq = intake_file(Path(__file__).resolve().parents[1] / "enquiries" / "01_normal_enquiry.txt", db, audit)
    extracted = ExtractedEnquiry(
        client="Horizon Dental Group",
        contact="ops@horizondental.example",
        requested_services=[RequestedService(description="AI Voice Booking Agent", quantity=Decimal("1"))],
        deadline="3 weeks",
    )
    db.update_enquiry_fields(
        enq.quote_id,
        extracted_json=extracted.model_dump_json(),
        client_name=extracted.client,
        client_contact=extracted.contact,
    )
    match_res = MatchResult(
        items=[
            MatchedItem(
                requested_description="AI Voice Booking Agent",
                item_id="RATE-VOICE-AGENT",
                quantity=Decimal("1"),
                confidence="high",
                reason="Exact",
            )
        ]
    )
    price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)
    draft_proposal(enq.quote_id, extracted, price, cfg, db, audit)

    # 1. Attempt to send WITHOUT owner approval -> BLOCKED
    r_unapproved = send_approved_proposal(enq.quote_id, cfg, db, audit, dry_run=True)
    assert r_unapproved.ok is False
    assert "approval" in r_unapproved.message.lower()

    # 2. Approve and send (dry-run default)
    approve_latest_version(enq.quote_id, db, audit)
    sent_time = datetime.datetime(2026, 12, 25, 10, 0, tzinfo=datetime.timezone.utc)
    r_sent = send_approved_proposal(enq.quote_id, cfg, db, audit, dry_run=True, sent_at_override=sent_time)
    assert r_sent.ok is True
    assert r_sent.dry_run is True

    # 3. Attempt to send the SAME proposal a second time -> BLOCKED
    r_dup = send_approved_proposal(enq.quote_id, cfg, db, audit, dry_run=True)
    assert r_dup.ok is False
    assert "already sent" in r_dup.message.lower()

    # 4. After 2 days -> no follow-up yet
    f_early = check_and_draft_followups(cfg, db, audit, now_override=sent_time + datetime.timedelta(days=2))
    assert f_early == []

    # 5. After 3 days without reply -> follow-up drafted with status='pending_approval'
    f_due = check_and_draft_followups(cfg, db, audit, now_override=sent_time + datetime.timedelta(days=3, hours=1))
    assert len(f_due) == 1
    assert f_due[0]["status"] == "pending_approval"
    assert Path(f_due[0]["draft_path"]).exists()

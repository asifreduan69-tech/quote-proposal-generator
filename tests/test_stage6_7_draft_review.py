"""Tests for Stage 6 (PDF Draft) and Stage 7 (CLI Review, Edit -> New Version Requires Fresh Approval)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, MatchedItem, MatchResult, RequestedService
from quote_agent.stages.draft import draft_proposal
from quote_agent.stages.intake import intake_file
from quote_agent.stages.price import calculate_price
from quote_agent.stages.review import approve_latest_version, edit_and_create_new_version, reject_latest_version


def _cfg(tmp_path: Path) -> AppConfig:
    root = Path(__file__).resolve().parents[1]
    base = AppConfig.from_env(root)
    return AppConfig(**{**base.__dict__, "output_dir": tmp_path / "output", "db_path": tmp_path / "q.sqlite"})


def test_draft_pdf_and_edit_creates_v2_requiring_fresh_approval(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")

    enq = intake_file(Path(__file__).resolve().parents[1] / "enquiries" / "01_normal_enquiry.txt", db, audit)
    extracted = ExtractedEnquiry(
        client="Horizon Dental Group",
        contact="ops@horizondental.example",
        requested_services=[RequestedService(description="AI Voice Booking Agent", quantity=Decimal("1"))],
        deadline="3 weeks",
        requested_discount_percent=Decimal("10"),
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
                reason="Exact match",
            )
        ]
    )
    price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)

    v1 = draft_proposal(enq.quote_id, extracted, price, cfg, db, audit)
    assert v1.version == 1
    assert v1.status == "pending_review"
    assert Path(v1.pdf_path).exists()
    assert Path(v1.md_path).exists()
    assert Path(v1.pdf_path).read_bytes().startswith(b"%PDF")

    # Approve v1
    approved = approve_latest_version(enq.quote_id, db, audit)
    assert approved["status"] == "approved"

    # Editing creates v2 and resets status to pending_review (requires fresh approval!)
    v2 = edit_and_create_new_version(enq.quote_id, "Updated scope with calendar handoff details.", cfg, db, audit)
    assert v2.version == 2
    assert v2.status == "pending_review"
    assert v2.pdf_sha256 != v1.pdf_sha256
    assert db.get_latest_version(enq.quote_id)["status"] == "pending_review"

    # Rejecting v2 works cleanly
    rej = reject_latest_version(enq.quote_id, db, audit, reason="Client paused project")
    assert rej["status"] == "rejected"

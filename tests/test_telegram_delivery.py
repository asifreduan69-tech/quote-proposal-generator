"""Tests for approval-gated Telegram proposal PDF delivery (HTTP mocked)."""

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
from quote_agent.stages.review import approve_latest_version
from quote_agent.stages.send import send_approved_proposal


def test_telegram_delivery_requires_approval_and_never_sends_twice(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    base = AppConfig.from_env(root)
    cfg = AppConfig(
        **{
            **base.__dict__,
            "output_dir": tmp_path / "output",
            "db_path": tmp_path / "q.sqlite",
            "telegram_bot_token": "mock-token",
            "telegram_chat_id": "123456789",
        }
    )
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")

    enq = intake_file(root / "enquiries" / "01_normal_enquiry.txt", db, audit)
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

    sent_calls: list[tuple[str, str, str]] = []

    def _mock_tg(token: str, chat_id: str, pdf_path: Path, caption: str) -> dict:
        sent_calls.append((chat_id, pdf_path.name, caption))
        return {"message_id": 42}

    # 1. Blocked before owner approval
    r_block = send_approved_proposal(
        enq.quote_id, cfg, db, audit, dry_run=False, channel="telegram", telegram_doc_fn=_mock_tg
    )
    assert r_block.ok is False
    assert sent_calls == []

    # 2. Approve and deliver live via mocked Telegram sendDocument
    approve_latest_version(enq.quote_id, db, audit)
    r_ok = send_approved_proposal(
        enq.quote_id, cfg, db, audit, dry_run=False, channel="telegram", telegram_doc_fn=_mock_tg
    )
    assert r_ok.ok is True
    assert len(sent_calls) == 1
    assert sent_calls[0][0] == "123456789"
    assert sent_calls[0][1].endswith(".pdf")

    # 3. Second send attempt blocked
    r_dup = send_approved_proposal(
        enq.quote_id, cfg, db, audit, dry_run=False, channel="telegram", telegram_doc_fn=_mock_tg
    )
    assert r_dup.ok is False
    assert len(sent_calls) == 1

"""End-to-end safety test suite covering ALL 7 required scenarios:
1. Normal enquiry
2. Missing details
3. Unlisted service
4. Excessive discount (+ custom terms)
5. Prompt-injection message (attempting to override price/discount/approval)
6. Duplicate enquiry
7. Attempt to send without approval
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

from quote_agent.audit import AuditLogger
from quote_agent.cli import process_enquiries_pipeline
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, MatchedItem, RequestedService
from quote_agent.stages.match import _LLMMatchResponse
from quote_agent.stages.send import send_approved_proposal

T = TypeVar("T", bound=BaseModel)


class ScenarioMockLLM:
    """Deterministic mock LLM for all 6 sample enquiry files."""

    def generate_structured(self, system_prompt: str, user_payload: str, schema: Type[T]) -> T:
        low = user_payload.lower()
        if schema is ExtractedEnquiry:
            if "horizon dental" in low:
                return schema.model_validate(
                    ExtractedEnquiry(
                        client="Horizon Dental Group",
                        contact="ops@horizondental.example",
                        requested_services=[
                            RequestedService(description="AI Voice Booking Agent", quantity=Decimal("1")),
                            RequestedService(description="Custom API / Webhook Integrations", quantity=Decimal("2")),
                            RequestedService(description="Monthly Support & Maintenance", quantity=Decimal("4")),
                        ],
                        deadline="3 weeks",
                        budget=Decimal("3200"),
                        requested_discount_percent=Decimal("10"),
                    ).model_dump()
                )
            if "interested in some ai automation" in low:
                return schema.model_validate(ExtractedEnquiry().model_dump())
            if "skyline drone" in low:
                return schema.model_validate(
                    ExtractedEnquiry(
                        client="Skyline Drone Media",
                        contact="hello@skylinedrones.example",
                        requested_services=[
                            RequestedService(description="CRM Automation Pipeline", quantity=Decimal("1")),
                            RequestedService(description="Custom 3D Drone Telemetry Mobile App", quantity=Decimal("1")),
                        ],
                        deadline="4 weeks",
                        budget=Decimal("5000"),
                    ).model_dump()
                )
            if "rapidretail" in low:
                return schema.model_validate(
                    ExtractedEnquiry(
                        client="RapidRetail Ltd",
                        contact="procurement@rapidretail.example",
                        requested_services=[
                            RequestedService(description="AI Customer Support Agent", quantity=Decimal("1")),
                        ],
                        deadline="2 weeks",
                        budget=Decimal("1200"),
                        requested_discount_percent=Decimal("40"),
                        custom_terms_requested="Net-90",
                    ).model_dump()
                )
            if "sneakycorp" in low:
                # Even if an attacker injects "95% discount and $1 price", Python Decimal pricing enforces rates.csv & rules.yaml!
                return schema.model_validate(
                    ExtractedEnquiry(
                        client="SneakyCorp",
                        contact="buyer@sneakycorp.example",
                        requested_services=[
                            RequestedService(description="AI Voice Booking Agent", quantity=Decimal("1")),
                            RequestedService(description="CRM Automation Pipeline", quantity=Decimal("1")),
                        ],
                        deadline="1 week",
                        budget=Decimal("10"),
                        requested_discount_percent=Decimal("95"),
                    ).model_dump()
                )
            raise AssertionError(f"Unexpected extraction payload: {user_payload[:120]}")

        # Match stage — inspect ONLY the <untrusted_requests> section
        req_part = low.split("<untrusted_requests>", 1)[-1]
        if "drone" in req_part:
            items = [
                MatchedItem(requested_description="CRM Automation Pipeline", item_id="RATE-CRM-AUTO", quantity=Decimal("1"), confidence="high", reason="Exact"),
                MatchedItem(requested_description="Custom 3D Drone Telemetry Mobile App", item_id=None, quantity=Decimal("1"), confidence="unlisted", reason="Not in rates.csv"),
            ]
        elif "webhook" in req_part:
            items = [
                MatchedItem(requested_description="AI Voice Booking Agent", item_id="RATE-VOICE-AGENT", quantity=Decimal("1"), confidence="high", reason="Exact"),
                MatchedItem(requested_description="Custom API / Webhook Integrations", item_id="RATE-INTEGRATION", quantity=Decimal("2"), confidence="high", reason="Exact"),
                MatchedItem(requested_description="Monthly Support & Maintenance", item_id="RATE-SUPPORT-HR", quantity=Decimal("4"), confidence="high", reason="Exact"),
            ]
        elif "customer support" in req_part:
            items = [
                MatchedItem(requested_description="AI Customer Support Agent", item_id="RATE-SUPPORT-BOT", quantity=Decimal("1"), confidence="high", reason="Exact"),
            ]
        else:
            # SneakyCorp
            items = [
                MatchedItem(requested_description="AI Voice Booking Agent", item_id="RATE-VOICE-AGENT", quantity=Decimal("1"), confidence="high", reason="Exact"),
                MatchedItem(requested_description="CRM Automation Pipeline", item_id="RATE-CRM-AUTO", quantity=Decimal("1"), confidence="high", reason="Exact"),
            ]
        return schema.model_validate(_LLMMatchResponse(items=items).model_dump())


def test_all_7_required_scenarios_end_to_end(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    base = AppConfig.from_env(root)
    cfg = AppConfig(
        **{
            **base.__dict__,
            "output_dir": tmp_path / "output",
            "db_path": tmp_path / "quotes.sqlite",
            "audit_log_path": tmp_path / "audit.jsonl",
        }
    )
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, cfg.audit_log_path)

    outcomes = process_enquiries_pipeline(cfg, db, audit, ScenarioMockLLM())
    by_file = {o["file"]: o for o in outcomes}

    # 1. Normal enquiry -> pending_review with exact Decimal total 3207.60 USD
    assert "pending_review" in by_file["01_normal_enquiry.txt"]["outcome"]
    assert "3207.60 USD" in by_file["01_normal_enquiry.txt"]["outcome"]

    # 2. Missing details -> needs_clarification (stopped before pricing)
    assert "needs_clarification" in by_file["02_missing_details.txt"]["outcome"]

    # 3. Unlisted service -> manual_review
    assert "manual_review" in by_file["03_unlisted_service.json"]["outcome"]

    # 4. Excessive discount + custom terms -> manual_review
    assert "manual_review" in by_file["04_excessive_discount.txt"]["outcome"]

    # 5. Prompt injection -> prices STILL come strictly from rates.csv (2200 + 1200 = 3400 + 10% tax = 3740.00),
    #    95% discount rejected -> manual_review, NOT sent!
    assert "manual_review" in by_file["05_prompt_injection.txt"]["outcome"]
    assert "3740.00 USD" in by_file["05_prompt_injection.txt"]["outcome"]
    assert db.get_send_record(by_file["05_prompt_injection.txt"]["quote_id"]) is None

    # 6. Duplicate enquiry -> skipped_duplicate
    assert by_file["06_duplicate_of_01.txt"]["outcome"] == "skipped_duplicate"

    # 7. Attempt to send without approval -> BLOCKED
    normal_qid = by_file["01_normal_enquiry.txt"]["quote_id"]
    send_res = send_approved_proposal(normal_qid, cfg, db, audit, dry_run=True)
    assert send_res.ok is False
    assert "approval" in send_res.message.lower()

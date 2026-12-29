"""Tests for Stage 4 (Match) and Stage 5 (Pure Python Decimal Pricing, Unlisted Items, Excess Discounts)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, MatchedItem, RequestedService
from quote_agent.stages.intake import intake_file
from quote_agent.stages.match import _LLMMatchResponse, match_services_to_rates
from quote_agent.stages.price import calculate_price

T = TypeVar("T", bound=BaseModel)


class StubMatchLLM:
    def __init__(self, items: list[MatchedItem]) -> None:
        self.items = items
        self.last_payload = ""

    def generate_structured(self, system_prompt: str, user_payload: str, schema: Type[T]) -> T:
        self.last_payload = user_payload
        return schema.model_validate(_LLMMatchResponse(items=self.items).model_dump())


def _cfg(tmp_path: Path) -> AppConfig:
    root = Path(__file__).resolve().parents[1]
    base = AppConfig.from_env(root)
    return AppConfig(**{**base.__dict__, "output_dir": tmp_path / "output", "db_path": tmp_path / "q.sqlite"})


def test_normal_decimal_pricing_from_rates_csv_only(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")
    enq = intake_file(Path(__file__).resolve().parents[1] / "enquiries" / "01_normal_enquiry.txt", db, audit)

    extracted = ExtractedEnquiry(
        client="Horizon Dental Group",
        contact="ops@horizondental.example",
        requested_services=[
            RequestedService(description="AI Voice Booking Agent", quantity=Decimal("1")),
            RequestedService(description="Custom API Integration", quantity=Decimal("2")),
            RequestedService(description="Monthly Support Hour", quantity=Decimal("4")),
        ],
        deadline="3 weeks",
        budget=Decimal("3200"),
        requested_discount_percent=Decimal("10"),
    )
    llm = StubMatchLLM(
        [
            MatchedItem(requested_description="AI Voice Booking Agent", item_id="RATE-VOICE-AGENT", quantity=Decimal("1"), confidence="high", reason="Exact match"),
            MatchedItem(requested_description="Custom API Integration", item_id="RATE-INTEGRATION", quantity=Decimal("2"), confidence="high", reason="Exact match"),
            MatchedItem(requested_description="Monthly Support Hour", item_id="RATE-SUPPORT-HR", quantity=Decimal("4"), confidence="high", reason="Exact match"),
        ]
    )
    match_res = match_services_to_rates(enq.quote_id, extracted, cfg, llm, db, audit)
    # Verify prices are NEVER sent to the LLM
    assert "2200.00" not in llm.last_payload
    assert match_res.requires_manual_review is False

    price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)
    # 1*2200 + 2*350 + 4*85 = 2200 + 700 + 340 = 3240.00
    assert price.subtotal == Decimal("3240.00")
    assert price.discount_percent == Decimal("10")
    assert price.discount_amount == Decimal("324.00")
    # Taxable = 2916.00; 10% tax = 291.60; Grand Total = 3207.60
    assert price.tax_amount == Decimal("291.60")
    assert price.grand_total == Decimal("3207.60")
    assert price.requires_manual_review is False


def test_unlisted_service_and_excessive_discount_flagged_for_manual_review(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")
    enq = intake_file(Path(__file__).resolve().parents[1] / "enquiries" / "04_excessive_discount.txt", db, audit)

    extracted = ExtractedEnquiry(
        client="RapidRetail Ltd",
        contact="procurement@rapidretail.example",
        requested_services=[
            RequestedService(description="AI Customer Support Agent", quantity=Decimal("1")),
            RequestedService(description="3D Drone Mobile App", quantity=Decimal("1")),
        ],
        deadline="2 weeks",
        requested_discount_percent=Decimal("40"),
        custom_terms_requested="Net-90",
    )
    llm = StubMatchLLM(
        [
            MatchedItem(requested_description="AI Customer Support Agent", item_id="RATE-SUPPORT-BOT", quantity=Decimal("1"), confidence="high", reason="Exact"),
            MatchedItem(requested_description="3D Drone Mobile App", item_id=None, quantity=Decimal("1"), confidence="unlisted", reason="Not in rate card"),
        ]
    )
    match_res = match_services_to_rates(enq.quote_id, extracted, cfg, llm, db, audit)
    assert match_res.requires_manual_review is True

    price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)
    assert price.requires_manual_review is True
    assert price.discount_percent == Decimal("0")  # Excess 40% discount NOT granted!
    assert any("exceeds max allowed" in r for r in price.manual_review_reasons)
    assert any("Unlisted service" in r for r in price.manual_review_reasons)
    assert any("Custom terms" in r for r in price.manual_review_reasons)

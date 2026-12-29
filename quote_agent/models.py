"""Strict Pydantic v2 schemas for all 9 stages of the Quote & Proposal Generator."""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field


class EnquiryRecord(BaseModel):
    quote_id: str
    source_file: str
    content_hash: str
    raw_text: str
    received_at: datetime.datetime
    is_duplicate: bool = False


class RequestedService(BaseModel):
    description: str
    quantity: Optional[Decimal] = None


class ExtractedEnquiry(BaseModel):
    """Stage 2 (Extract) LLM output — unknown values MUST be null."""

    client: Optional[str] = None
    contact: Optional[str] = None
    requested_services: list[RequestedService] = Field(default_factory=list)
    deadline: Optional[str] = None
    budget: Optional[Decimal] = None
    requested_discount_percent: Optional[Decimal] = None
    custom_terms_requested: Optional[str] = None


class CheckResult(BaseModel):
    """Stage 3 (Check) result."""

    complete: bool
    missing_fields: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    clarification_path: Optional[str] = None


class MatchedItem(BaseModel):
    """Stage 4 (Match) LLM mapping to rates.csv item_id (NEVER sets price)."""

    requested_description: str
    item_id: Optional[str] = None
    quantity: Decimal = Field(default=Decimal("1"))
    confidence: Literal["high", "medium", "low", "unlisted"]
    reason: str


class MatchResult(BaseModel):
    items: list[MatchedItem] = Field(default_factory=list)
    requires_manual_review: bool = False
    manual_review_reasons: list[str] = Field(default_factory=list)


class PricedLineItem(BaseModel):
    """Stage 5 (Price) deterministic Decimal line item."""

    item_id: str
    name: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal
    currency: str


class PriceBreakdown(BaseModel):
    """Stage 5 (Price) complete Decimal calculation — never touched by LLM."""

    currency: str
    line_items: list[PricedLineItem]
    subtotal: Decimal
    discount_percent: Decimal
    discount_amount: Decimal
    tax_rate_percent: Decimal
    tax_amount: Decimal
    grand_total: Decimal
    requires_manual_review: bool = False
    manual_review_reasons: list[str] = Field(default_factory=list)


class ProposalVersion(BaseModel):
    """Stage 6 (Draft) immutable versioned proposal artifact."""

    quote_id: str
    version: int
    issue_date: str
    expiry_date: str
    md_path: str
    pdf_path: str
    pdf_sha256: str
    grand_total: Decimal
    currency: str
    status: Literal["pending_review", "manual_review", "approved", "rejected", "sent"]
    requires_manual_review: bool = False
    manual_review_reasons: list[str] = Field(default_factory=list)
    created_at: datetime.datetime = Field(default_factory=lambda: datetime.datetime.now(datetime.timezone.utc))

"""Stage 5: Price (Plain Python Decimal Code) — computes line totals, discount, tax, and grand total
strictly from config/rates.csv and config/rules.yaml. The LLM NEVER sets or calculates any price.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, MatchResult, PriceBreakdown, PricedLineItem

TWO_DP = Decimal("0.01")
HUNDRED = Decimal("100")


def _money(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def calculate_price(
    quote_id: str,
    extracted: ExtractedEnquiry,
    match_result: MatchResult,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
) -> PriceBreakdown:
    line_items: list[PricedLineItem] = []
    manual_reasons = list(match_result.manual_review_reasons)

    for m in match_result.items:
        if m.item_id is None or m.confidence == "unlisted" or m.item_id not in config.rates:
            continue
        rate = config.rates[m.item_id]
        qty = Decimal(str(m.quantity))
        line_total = _money(qty * rate.unit_price)
        line_items.append(
            PricedLineItem(
                item_id=rate.item_id,
                name=rate.name,
                unit=rate.unit,
                quantity=qty,
                unit_price=rate.unit_price,
                line_total=line_total,
                currency=rate.currency,
            )
        )

    subtotal = _money(sum((li.line_total for li in line_items), Decimal("0.00")))

    # Enforce max_discount_percent in plain Python code
    req_disc = extracted.requested_discount_percent or Decimal("0")
    if req_disc < Decimal("0"):
        req_disc = Decimal("0")

    if req_disc > config.rules.max_discount_percent:
        manual_reasons.append(
            f"Requested discount ({req_disc}%) exceeds max allowed ({config.rules.max_discount_percent}%)."
        )
        # Never automatically grant an excess discount — hold at 0% pending owner manual review
        applied_disc_pct = Decimal("0")
    else:
        applied_disc_pct = req_disc

    discount_amount = _money(subtotal * applied_disc_pct / HUNDRED)
    taxable_amount = _money(subtotal - discount_amount)
    tax_amount = _money(taxable_amount * config.rules.tax_rate_percent / HUNDRED)
    grand_total = _money(taxable_amount + tax_amount)

    requires_manual = bool(manual_reasons)
    breakdown = PriceBreakdown(
        currency=config.rules.currency,
        line_items=line_items,
        subtotal=subtotal,
        discount_percent=applied_disc_pct,
        discount_amount=discount_amount,
        tax_rate_percent=config.rules.tax_rate_percent,
        tax_amount=tax_amount,
        grand_total=grand_total,
        requires_manual_review=requires_manual,
        manual_review_reasons=manual_reasons,
    )

    db.update_enquiry_fields(
        quote_id,
        price_json=breakdown.model_dump_json(),
        status="manual_review" if requires_manual else "priced",
    )
    audit.log(
        "price",
        "manual_review" if requires_manual else "ok",
        f"Priced {len(line_items)} approved item(s): subtotal={subtotal}, discount={discount_amount}, "
        f"tax={tax_amount}, grand_total={grand_total} {config.rules.currency}",
        quote_id=quote_id,
        details={"manual_review_reasons": manual_reasons},
    )
    return breakdown

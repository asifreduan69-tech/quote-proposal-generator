"""Stage 6: Draft — renders templates/proposal.md into a versioned Markdown file and clean PDF (fpdf2)
with scope, deliverables, timeline, itemised pricing, terms, expiry date, and SHA-256 hash.
"""

from __future__ import annotations

import datetime
import hashlib
from pathlib import Path
from typing import Optional

from fpdf import FPDF

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, PriceBreakdown, ProposalVersion


def _ascii_safe(text: str) -> str:
    return (
        text.replace("—", "-")
        .replace("–", "-")
        .replace("’", "'")
        .replace("“", '"')
        .replace("”", '"')
        .encode("latin-1", errors="replace")
        .decode("latin-1")
    )


def _render_pdf(
    pdf_path: Path,
    *,
    quote_id: str,
    version: int,
    agency_name: str,
    owner_name: str,
    client_name: str,
    client_contact: str,
    issue_date: str,
    expiry_date: str,
    deadline: str,
    scope_summary: str,
    price: PriceBreakdown,
    payment_terms: str,
    validity_days: int,
) -> str:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Header
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, _ascii_safe(f"{agency_name} - Project Proposal"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(
        0,
        6,
        _ascii_safe(f"Quote ID: {quote_id} (v{version})  |  Issued: {issue_date}  |  Valid Until: {expiry_date}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.cell(
        0,
        6,
        _ascii_safe(f"Prepared for: {client_name} ({client_contact})  |  Prepared by: {owner_name}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(4)

    # Scope & Timeline
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "1. Scope, Deliverables & Timeline", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(0, 5.5, _ascii_safe(scope_summary), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, _ascii_safe(f"Requested Deadline: {deadline}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Itemised Pricing Table
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, _ascii_safe(f"2. Itemised Pricing ({price.currency})"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(32, 7, "Item ID", border=1)
    pdf.cell(72, 7, "Service", border=1)
    pdf.cell(18, 7, "Qty", border=1, align="R")
    pdf.cell(32, 7, "Unit Price", border=1, align="R")
    pdf.cell(36, 7, "Line Total", border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 9)
    for li in price.line_items:
        pdf.cell(32, 7, _ascii_safe(li.item_id), border=1)
        pdf.cell(72, 7, _ascii_safe(li.name[:36]), border=1)
        pdf.cell(18, 7, _ascii_safe(str(li.quantity)), border=1, align="R")
        pdf.cell(32, 7, _ascii_safe(f"{li.unit_price:.2f}"), border=1, align="R")
        pdf.cell(36, 7, _ascii_safe(f"{li.line_total:.2f}"), border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(3)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, _ascii_safe(f"Subtotal: {price.subtotal:.2f} {price.currency}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(
        0,
        6,
        _ascii_safe(f"Discount ({price.discount_percent}%): -{price.discount_amount:.2f} {price.currency}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.cell(
        0,
        6,
        _ascii_safe(f"Tax ({price.tax_rate_percent}%): {price.tax_amount:.2f} {price.currency}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, _ascii_safe(f"Grand Total: {price.grand_total:.2f} {price.currency}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Terms
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "3. Terms & Validity", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(
        0,
        5.5,
        _ascii_safe(
            f"Payment Terms: {payment_terms}\n"
            f"Quote Validity: {validity_days} days (expires {expiry_date}).\n"
            f"All prices are derived strictly from the approved {agency_name} rate list."
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    if price.requires_manual_review:
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 6, "INTERNAL NOTE - MANUAL REVIEW FLAGS:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for reason in price.manual_review_reasons:
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(0, 5, _ascii_safe(f"- {reason}"), new_x="LMARGIN", new_y="NEXT")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(pdf_path))
    return hashlib.sha256(pdf_path.read_bytes()).hexdigest()


def draft_proposal(
    quote_id: str,
    extracted: ExtractedEnquiry,
    price: PriceBreakdown,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    *,
    scope_override: Optional[str] = None,
    issue_date: Optional[datetime.date] = None,
) -> ProposalVersion:
    version = db.next_version_number(quote_id)
    today = issue_date or datetime.datetime.now(datetime.timezone.utc).date()
    expiry = today + datetime.timedelta(days=config.rules.quote_validity_days)

    client_name = extracted.client or "Valued Client"
    client_contact = extracted.contact or "Unknown"
    deadline = extracted.deadline or "To be confirmed"

    deliverables_lines = [
        f"- **{li.name}** (`{li.item_id}`) — {li.quantity} {li.unit}(s)"
        for li in price.line_items
    ]
    scope_summary = scope_override or (
        f"Delivery of {len(price.line_items)} approved service item(s) for {client_name} "
        f"based on the verified {config.rules.agency_name} rate list."
    )

    table_lines = [
        "| Item ID | Service | Unit | Qty | Unit Price | Line Total |",
        "|---|---|---|---:|---:|---:|",
    ]
    for li in price.line_items:
        table_lines.append(
            f"| `{li.item_id}` | {li.name} | {li.unit} | {li.quantity} | {li.unit_price:.2f} | {li.line_total:.2f} |"
        )

    template_text = (config.templates_dir / "proposal.md").read_text(encoding="utf-8")
    rendered_md = (
        template_text.replace("{{quote_id}}", quote_id)
        .replace("{{version}}", str(version))
        .replace("{{agency_name}}", config.rules.agency_name)
        .replace("{{owner_name}}", config.rules.owner_name)
        .replace("{{client_name}}", client_name)
        .replace("{{client_contact}}", client_contact)
        .replace("{{issue_date}}", today.isoformat())
        .replace("{{expiry_date}}", expiry.isoformat())
        .replace("{{scope_summary}}", scope_summary)
        .replace("{{deliverables_list}}", "\n".join(deliverables_lines) or "_No matched items._")
        .replace("{{deadline}}", deadline)
        .replace("{{currency}}", price.currency)
        .replace("{{pricing_table}}", "\n".join(table_lines))
        .replace("{{subtotal}}", f"{price.subtotal:.2f}")
        .replace("{{discount_percent}}", str(price.discount_percent))
        .replace("{{discount_amount}}", f"{price.discount_amount:.2f}")
        .replace("{{tax_rate_percent}}", str(price.tax_rate_percent))
        .replace("{{tax_amount}}", f"{price.tax_amount:.2f}")
        .replace("{{grand_total}}", f"{price.grand_total:.2f}")
        .replace("{{payment_terms}}", config.rules.payment_terms)
        .replace("{{quote_validity_days}}", str(config.rules.quote_validity_days))
    )

    out_dir = config.output_dir / "proposals"
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"{quote_id}_v{version}.md"
    pdf_path = out_dir / f"{quote_id}_v{version}.pdf"
    md_path.write_text(rendered_md, encoding="utf-8")

    pdf_sha = _render_pdf(
        pdf_path,
        quote_id=quote_id,
        version=version,
        agency_name=config.rules.agency_name,
        owner_name=config.rules.owner_name,
        client_name=client_name,
        client_contact=client_contact,
        issue_date=today.isoformat(),
        expiry_date=expiry.isoformat(),
        deadline=deadline,
        scope_summary=scope_summary,
        price=price,
        payment_terms=config.rules.payment_terms,
        validity_days=config.rules.quote_validity_days,
    )

    status = "manual_review" if price.requires_manual_review else "pending_review"
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    pv = ProposalVersion(
        quote_id=quote_id,
        version=version,
        issue_date=today.isoformat(),
        expiry_date=expiry.isoformat(),
        md_path=str(md_path),
        pdf_path=str(pdf_path),
        pdf_sha256=pdf_sha,
        grand_total=price.grand_total,
        currency=price.currency,
        status=status,
        requires_manual_review=price.requires_manual_review,
        manual_review_reasons=price.manual_review_reasons,
        created_at=now,
    )

    db.insert_proposal_version(
        {
            "quote_id": pv.quote_id,
            "version": pv.version,
            "issue_date": pv.issue_date,
            "expiry_date": pv.expiry_date,
            "md_path": pv.md_path,
            "pdf_path": pv.pdf_path,
            "pdf_sha256": pv.pdf_sha256,
            "grand_total": pv.grand_total,
            "currency": pv.currency,
            "status": pv.status,
            "requires_manual_review": pv.requires_manual_review,
            "manual_review_reasons": pv.manual_review_reasons,
            "created_at": pv.created_at.isoformat(),
        }
    )
    db.update_enquiry_fields(quote_id, status=status)
    audit.log(
        "draft",
        status,
        f"Created proposal {quote_id} v{version} ({pdf_path.name}, total={price.grand_total} {price.currency})",
        quote_id=quote_id,
        details={"version": version, "pdf_sha256": pdf_sha, "pdf_path": str(pdf_path)},
    )
    return pv

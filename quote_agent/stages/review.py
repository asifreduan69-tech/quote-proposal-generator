"""Stage 7: Review — owner approves, edits (creating a new version that requires fresh approval),
or rejects a proposal from the command line.
"""

from __future__ import annotations

import json
from typing import Callable, Optional

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry, PriceBreakdown, ProposalVersion
from quote_agent.stages.draft import draft_proposal


def approve_latest_version(quote_id: str, db: QuoteDB, audit: AuditLogger) -> dict[str, object]:
    latest = db.get_latest_version(quote_id)
    if latest is None:
        raise ValueError(f"No proposal version found for {quote_id}")
    if latest["status"] == "sent":
        raise ValueError(f"Proposal {quote_id} v{latest['version']} has already been sent.")

    db.set_version_status(quote_id, int(latest["version"]), "approved")
    audit.log(
        "review",
        "approved",
        f"Owner approved {quote_id} v{latest['version']} (sha256={latest['pdf_sha256'][:12]})",
        quote_id=quote_id,
        details={"version": latest["version"]},
    )
    return db.get_latest_version(quote_id) or {}


def reject_latest_version(quote_id: str, db: QuoteDB, audit: AuditLogger, reason: str = "") -> dict[str, object]:
    latest = db.get_latest_version(quote_id)
    if latest is None:
        raise ValueError(f"No proposal version found for {quote_id}")
    db.set_version_status(quote_id, int(latest["version"]), "rejected")
    audit.log(
        "review",
        "rejected",
        f"Owner rejected {quote_id} v{latest['version']}: {reason or 'no reason given'}",
        quote_id=quote_id,
        details={"version": latest["version"], "reason": reason},
    )
    return db.get_latest_version(quote_id) or {}


def edit_and_create_new_version(
    quote_id: str,
    new_scope_summary: str,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
) -> ProposalVersion:
    """Editing ALWAYS creates a new version (vN+1) with status='pending_review' so fresh approval is required."""
    enq = db.get_enquiry(quote_id)
    if not enq or not enq.get("extracted_json") or not enq.get("price_json"):
        raise ValueError(f"Cannot edit {quote_id}: missing extracted or price data.")

    extracted = ExtractedEnquiry.model_validate_json(enq["extracted_json"])
    price = PriceBreakdown.model_validate_json(enq["price_json"])
    # Clear manual review flag only if owner explicitly edited and is creating a fresh version for approval
    new_pv = draft_proposal(
        quote_id,
        extracted,
        price,
        config,
        db,
        audit,
        scope_override=new_scope_summary,
    )
    audit.log(
        "review",
        "edited_new_version",
        f"Owner edited {quote_id} -> created v{new_pv.version}; fresh approval required before sending.",
        quote_id=quote_id,
        details={"version": new_pv.version},
    )
    return new_pv


def interactive_review_quote(
    quote_id: str,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    *,
    prompt_fn: Callable[[str], str] = input,
    echo_fn: Callable[[str], None] = print,
) -> str:
    latest = db.get_latest_version(quote_id)
    if latest is None:
        echo_fn(f"No proposal found for {quote_id}.")
        return "missing"

    reasons = json.loads(latest["manual_review_reasons_json"] or "[]")
    echo_fn(f"\nQuote {quote_id} — v{latest['version']} | Status: {latest['status']} | Total: {latest['grand_total']} {latest['currency']}")
    echo_fn(f"  PDF: {latest['pdf_path']}")
    if reasons:
        echo_fn(f"  MANUAL REVIEW FLAGS: {'; '.join(reasons)}")

    choice = prompt_fn("Decision [a=approve, e=edit (new version), r=reject, s=skip]: ").strip().lower()
    if choice in {"a", "approve"}:
        approve_latest_version(quote_id, db, audit)
        echo_fn(f"Approved {quote_id} v{latest['version']}.")
        return "approved"
    if choice in {"e", "edit"}:
        note = prompt_fn("Enter updated scope summary for new version: ").strip()
        pv = edit_and_create_new_version(quote_id, note or "Updated scope per owner review.", config, db, audit)
        echo_fn(f"Created {quote_id} v{pv.version} ({pv.status}). Fresh approval is required before sending.")
        return "edited"
    if choice in {"r", "reject"}:
        reason = prompt_fn("Rejection reason (optional): ").strip()
        reject_latest_version(quote_id, db, audit, reason=reason)
        echo_fn(f"Rejected {quote_id} v{latest['version']}.")
        return "rejected"
    return "skipped"

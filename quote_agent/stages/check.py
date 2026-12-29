"""Stage 3: Check — verifies required details exist; if missing, drafts clarification questions and stops."""

from __future__ import annotations

from pathlib import Path

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import CheckResult, ExtractedEnquiry


def check_completeness(
    quote_id: str,
    extracted: ExtractedEnquiry,
    config: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
) -> CheckResult:
    missing: list[str] = []
    questions: list[str] = []

    if not extracted.client:
        missing.append("client")
        questions.append("Could you confirm your company or client name for the formal proposal?")
    if not extracted.contact:
        missing.append("contact")
        questions.append("Which email address should we send the proposal to once it is ready?")
    if not extracted.requested_services:
        missing.append("requested_services")
        questions.append("Which specific services or workflows would you like included in this quote?")
    else:
        missing_qty = [s.description for s in extracted.requested_services if s.quantity is None]
        if missing_qty:
            missing.append("quantities")
            questions.append(
                f"Could you confirm the quantity/scope needed for: {', '.join(missing_qty)}?"
            )
    if not extracted.deadline:
        missing.append("deadline")
        questions.append("What target deadline or launch timeframe are you aiming for?")

    if not missing:
        audit.log("check", "ok", f"Enquiry {quote_id} has all required details.", quote_id=quote_id)
        return CheckResult(complete=True)

    # Draft clarification questions and STOP (never invent missing details)
    clar_dir = config.output_dir / "clarifications"
    clar_dir.mkdir(parents=True, exist_ok=True)
    clar_path = clar_dir / f"{quote_id}_clarification.md"

    client_greeting = extracted.client or "there"
    q_lines = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))
    md = (
        f"# Clarification Questions — {quote_id}\n\n"
        f"**Status:** Needs Clarification (stopped before pricing; requires owner review before sending)\n"
        f"**Missing Fields:** {', '.join(missing)}\n\n"
        f"---\n\n"
        f"Hi {client_greeting},\n\n"
        f"Thank you for reaching out to {config.rules.agency_name}. Before we prepare an accurate itemised proposal, "
        f"could you please clarify the following details?\n\n"
        f"{q_lines}\n\n"
        f"Best regards,\n"
        f"{config.rules.owner_name}\n"
        f"{config.rules.agency_name}\n"
    )
    clar_path.write_text(md, encoding="utf-8")

    db.update_enquiry_fields(quote_id, status="needs_clarification")
    audit.log(
        "check",
        "needs_clarification",
        f"Missing required details ({', '.join(missing)}); drafted clarification questions and stopped.",
        quote_id=quote_id,
        details={"missing_fields": missing, "clarification_path": str(clar_path)},
    )
    return CheckResult(
        complete=False,
        missing_fields=missing,
        clarification_questions=questions,
        clarification_path=str(clar_path),
    )

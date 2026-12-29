"""Typer CLI for Quote & Proposal Generator:
Commands: process, status, review, approve, reject, send, followup, logs
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.llm import GeminiLLMClient, LLMClientProtocol
from quote_agent.stages.check import check_completeness
from quote_agent.stages.draft import draft_proposal
from quote_agent.stages.extract import extract_enquiry
from quote_agent.stages.intake import intake_directory
from quote_agent.stages.match import match_services_to_rates
from quote_agent.stages.price import calculate_price
from quote_agent.stages.review import approve_latest_version, interactive_review_quote, reject_latest_version
from quote_agent.stages.send import send_approved_proposal
from quote_agent.stages.track import check_and_draft_followups, mark_client_replied
from quote_agent.telegram_bot import run_telegram_listener
from quote_agent.telegram_notify import discover_chat_id, get_bot_info

app = typer.Typer(
    name="quote-agent",
    help="Code-based Quote & Proposal Generator (Decimal pricing + strict owner approval).",
    no_args_is_help=True,
)


def _ctx(base_dir: Optional[Path] = None):
    cfg = AppConfig.from_env(base_dir or Path.cwd())
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, cfg.audit_log_path)
    return cfg, db, audit


def process_enquiries_pipeline(
    cfg: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    llm: LLMClientProtocol,
) -> list[dict[str, str]]:
    """Runs Stages 1 -> 6 on all new enquiries in enquiries/."""
    results: list[dict[str, str]] = []
    enquiries = intake_directory(cfg.enquiries_dir, db, audit)

    for enq in enquiries:
        if enq.is_duplicate:
            results.append({"quote_id": enq.quote_id, "file": enq.source_file, "outcome": "skipped_duplicate"})
            continue

        extracted = extract_enquiry(enq, llm, db, audit)
        chk = check_completeness(enq.quote_id, extracted, cfg, db, audit)
        if not chk.complete:
            results.append(
                {
                    "quote_id": enq.quote_id,
                    "file": enq.source_file,
                    "outcome": f"needs_clarification ({', '.join(chk.missing_fields)})",
                }
            )
            continue

        match_res = match_services_to_rates(enq.quote_id, extracted, cfg, llm, db, audit)
        price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)
        pv = draft_proposal(enq.quote_id, extracted, price, cfg, db, audit)
        results.append(
            {
                "quote_id": enq.quote_id,
                "file": enq.source_file,
                "outcome": f"{pv.status} (v{pv.version}, {pv.grand_total} {pv.currency})",
            }
        )

    return results


@app.command()
def process(base_dir: Optional[Path] = typer.Option(None, help="Project root directory")) -> None:
    """Run Stages 1-6 (Intake -> Extract -> Check -> Match -> Price -> Draft PDF) on ./enquiries."""
    cfg, db, audit = _ctx(base_dir)
    llm = GeminiLLMClient(cfg.gemini_api_key, cfg.gemini_model)
    outcomes = process_enquiries_pipeline(cfg, db, audit, llm)
    for row in outcomes:
        typer.echo(f"{row['quote_id']} | {row['file']} -> {row['outcome']}")


@app.command()
def status(base_dir: Optional[Path] = typer.Option(None, help="Project root directory")) -> None:
    """List all enquiries and their latest proposal status."""
    _, db, _ = _ctx(base_dir)
    enquiries = db.list_enquiries()
    if not enquiries:
        typer.echo("No enquiries processed yet.")
        return
    for e in enquiries:
        latest = db.get_latest_version(e["quote_id"])
        ver_str = f"v{latest['version']} ({latest['grand_total']} {latest['currency']})" if latest else "-"
        typer.echo(f"{e['quote_id']} | {e['source_file']:28s} | {e['status']:20s} | {ver_str}")


@app.command()
def review(
    quote_id: str = typer.Argument(..., help="Quote ID to review interactively"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Approve, edit (creates new version), or reject a drafted proposal."""
    cfg, db, audit = _ctx(base_dir)
    interactive_review_quote(quote_id, cfg, db, audit)


@app.command()
def approve(
    quote_id: str = typer.Argument(..., help="Quote ID to approve"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Approve the latest proposal version for sending."""
    _, db, audit = _ctx(base_dir)
    pv = approve_latest_version(quote_id, db, audit)
    typer.echo(f"Approved {quote_id} v{pv['version']}.")


@app.command()
def reject(
    quote_id: str = typer.Argument(..., help="Quote ID to reject"),
    reason: str = typer.Option("", "--reason", help="Rejection reason"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Reject the latest proposal version."""
    _, db, audit = _ctx(base_dir)
    pv = reject_latest_version(quote_id, db, audit, reason=reason)
    typer.echo(f"Rejected {quote_id} v{pv['version']}.")


@app.command()
def send(
    quote_id: str = typer.Argument(..., help="Approved Quote ID to send"),
    channel: str = typer.Option("email", "--channel", "-c", help="Delivery channel: email or telegram"),
    chat_id: Optional[str] = typer.Option(None, "--chat-id", help="Optional Telegram chat ID override"),
    live: bool = typer.Option(False, "--live", help="Send live via SMTP or Telegram (default is --dry-run)"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Send ONLY the exact approved proposal version via email or Telegram. Defaults to dry-run."""
    cfg, db, audit = _ctx(base_dir)
    norm_channel = channel.strip().lower()
    if norm_channel not in {"email", "telegram"}:
        typer.echo("Invalid --channel; expected 'email' or 'telegram'.")
        raise typer.Exit(code=1)
    res = send_approved_proposal(
        quote_id,
        cfg,
        db,
        audit,
        dry_run=not live,
        channel=norm_channel,  # type: ignore[arg-type]
        telegram_chat_id=chat_id,
    )
    typer.echo(res.message)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command("telegram-check")
def telegram_check(base_dir: Optional[Path] = typer.Option(None, help="Project root directory")) -> None:
    """Verify the configured Telegram bot and auto-detect TELEGRAM_CHAT_ID from recent messages."""
    cfg, _, _ = _ctx(base_dir)
    info = get_bot_info(cfg.telegram_bot_token)
    detected = discover_chat_id(cfg.telegram_bot_token)
    typer.echo(f"Telegram Bot connected: @{info.get('username')} (id={info.get('id')})")
    if detected:
        typer.echo(f"Detected chat_id: {detected} (set TELEGRAM_CHAT_ID={detected} in .env)")
    else:
        typer.echo(
            f"No messages received yet. Open @{info.get('username')} in Telegram and tap Start (/start), "
            "then run `telegram-check` again."
        )


@app.command("listen-telegram")
def listen_telegram(base_dir: Optional[Path] = typer.Option(None, help="Project root directory")) -> None:
    """Start the live Telegram bot listener for @proposalgenaratorbot."""
    cfg, db, audit = _ctx(base_dir)
    run_telegram_listener(cfg, db, audit)


@app.command()
def followup(
    approve_quote_id: Optional[str] = typer.Option(None, "--approve", help="Approve a pending follow-up draft"),
    mark_replied: Optional[str] = typer.Option(None, "--replied", help="Mark a quote as replied"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Draft 3-day no-reply follow-ups (requiring owner approval) or approve/mark replied."""
    cfg, db, audit = _ctx(base_dir)
    if mark_replied:
        mark_client_replied(mark_replied, db, audit)
        typer.echo(f"Marked {mark_replied} as replied.")
        return
    if approve_quote_id:
        db.approve_followup(approve_quote_id)
        audit.log("track", "followup_approved", f"Owner approved follow-up for {approve_quote_id}", quote_id=approve_quote_id)
        typer.echo(f"Approved follow-up for {approve_quote_id}.")
        return
    drafted = check_and_draft_followups(cfg, db, audit)
    if not drafted:
        typer.echo("No proposals currently due for 3-day follow-up.")
    for item in drafted:
        typer.echo(f"Drafted follow-up for {item['quote_id']} -> {item['draft_path']} ({item['status']})")


@app.command()
def logs(
    limit: int = typer.Option(25, "--limit", "-n", help="Number of recent audit entries"),
    base_dir: Optional[Path] = typer.Option(None, help="Project root directory"),
) -> None:
    """Show recent audit log entries."""
    _, db, _ = _ctx(base_dir)
    for row in db.list_audit_logs(limit=limit):
        typer.echo(f"[{row['timestamp']}] {row['quote_id'] or '-':18s} | {row['stage']:8s} | {row['status']:18s} | {row['message']}")


if __name__ == "__main__":
    app()

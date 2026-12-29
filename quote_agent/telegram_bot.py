"""Live Telegram Bot long-polling listener for Quote & Proposal Generator.
Turns incoming Telegram messages to @proposalgenaratorbot into real workflow runs:
- Plain text message -> saved as enquiry -> runs Stages 1-6 -> replies with summary / clarification / manual review flags
- /status            -> shows all quotes & statuses
- /approve <ID>      -> owner approves exact latest proposal version
- /reject <ID>       -> owner rejects latest proposal version
- /send <ID>         -> sends the exact approved PDF in Telegram (never sends unapproved or twice!)
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.llm import GeminiLLMClient
from quote_agent.stages.check import check_completeness
from quote_agent.stages.draft import draft_proposal
from quote_agent.stages.extract import extract_enquiry
from quote_agent.stages.intake import intake_file
from quote_agent.stages.match import match_services_to_rates
from quote_agent.stages.price import calculate_price
from quote_agent.stages.review import approve_latest_version, reject_latest_version
from quote_agent.stages.send import send_approved_proposal
from quote_agent.telegram_notify import send_telegram_message


def _poll_updates(token: str, offset: int, timeout: int = 20) -> list[dict[str, Any]]:
    url = f"https://api.telegram.org/bot{token}/getUpdates?timeout={timeout}&offset={offset}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout + 10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not data.get("ok"):
        return []
    return list(data.get("result", []))


def handle_telegram_text(
    chat_id: str,
    message_id: int,
    text: str,
    cfg: AppConfig,
    db: QuoteDB,
    audit: AuditLogger,
    llm: GeminiLLMClient,
) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""

    low = cleaned.lower()

    if low in {"/start", "/help"}:
        return (
            f"Welcome to {cfg.rules.agency_name} Quote & Proposal Generator!\n\n"
            "Send any client enquiry message here and I will:\n"
            "1. Extract details & check for missing info\n"
            "2. Match services to rates.csv & price in exact Decimal\n"
            "3. Generate a versioned PDF proposal (never auto-sent)\n\n"
            "Owner commands:\n"
            "/status — list all quotes\n"
            "/approve <QUOTE_ID> — approve latest version\n"
            "/reject <QUOTE_ID> — reject latest version\n"
            "/send <QUOTE_ID> — send exact approved PDF here"
        )

    if low == "/status":
        enqs = db.list_enquiries()
        if not enqs:
            return "No enquiries processed yet."
        lines = ["Current Quotes:"]
        for e in enqs[-10:]:
            latest = db.get_latest_version(e["quote_id"])
            ver = f"v{latest['version']} ({latest['grand_total']} {latest['currency']})" if latest else "-"
            lines.append(f"- {e['quote_id']} | {e['status']} | {ver}")
        return "\n".join(lines)

    if low.startswith("/approve "):
        qid = cleaned.split(maxsplit=1)[1].strip()
        try:
            pv = approve_latest_version(qid, db, audit)
            return f"Approved {qid} v{pv['version']}. Reply `/send {qid}` to deliver the PDF."
        except Exception as exc:
            return f"Could not approve {qid}: {exc}"

    if low.startswith("/reject "):
        parts = cleaned.split(maxsplit=2)
        qid = parts[1].strip()
        reason = parts[2].strip() if len(parts) > 2 else ""
        try:
            pv = reject_latest_version(qid, db, audit, reason=reason)
            return f"Rejected {qid} v{pv['version']}."
        except Exception as exc:
            return f"Could not reject {qid}: {exc}"

    if low.startswith("/send "):
        qid = cleaned.split(maxsplit=1)[1].strip()
        res = send_approved_proposal(
            qid,
            cfg,
            db,
            audit,
            dry_run=False,
            channel="telegram",
            telegram_chat_id=chat_id,
        )
        return res.message

    # Otherwise treat the message as a new client enquiry and run Stages 1 -> 6
    enq_file = cfg.enquiries_dir / f"tg_{chat_id}_{message_id}.txt"
    enq_file.parent.mkdir(parents=True, exist_ok=True)
    enq_file.write_text(cleaned, encoding="utf-8")

    enq = intake_file(enq_file, db, audit)
    if enq.is_duplicate:
        return f"Duplicate enquiry detected (matches existing {enq.quote_id}). Not reprocessed."

    extracted = extract_enquiry(enq, llm, db, audit)
    chk = check_completeness(enq.quote_id, extracted, cfg, db, audit)
    if not chk.complete:
        qs = "\n".join(f"{i}. {q}" for i, q in enumerate(chk.clarification_questions, start=1))
        return (
            f"Quote {enq.quote_id} needs clarification (missing: {', '.join(chk.missing_fields)}).\n\n"
            f"Draft clarification questions:\n{qs}"
        )

    match_res = match_services_to_rates(enq.quote_id, extracted, cfg, llm, db, audit)
    price = calculate_price(enq.quote_id, extracted, match_res, cfg, db, audit)
    pv = draft_proposal(enq.quote_id, extracted, price, cfg, db, audit)

    flags_block = ""
    if pv.requires_manual_review:
        flags_block = "\nManual Review Flags:\n" + "\n".join(f"- {r}" for r in pv.manual_review_reasons)

    return (
        f"Drafted Proposal {enq.quote_id} (v{pv.version})\n"
        f"Client: {extracted.client or 'Unknown'}\n"
        f"Total: {pv.grand_total} {pv.currency} (Valid until {pv.expiry_date})\n"
        f"Status: {pv.status}{flags_block}\n\n"
        f"Next step (owner approval required):\n"
        f"/approve {enq.quote_id}\n"
        f"/send {enq.quote_id}"
    )


def run_telegram_listener(cfg: AppConfig, db: QuoteDB, audit: AuditLogger) -> None:
    if not cfg.telegram_bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not set in .env.")

    llm = GeminiLLMClient(cfg.gemini_api_key, cfg.gemini_model)
    offset = 0
    print(f"Telegram bot listener started (model={cfg.gemini_model}). Waiting for messages...", flush=True)

    # Flush old updates on startup so we don't replay stale /start messages
    try:
        stale = _poll_updates(cfg.telegram_bot_token, offset=0, timeout=1)
        if stale:
            offset = int(stale[-1]["update_id"]) + 1
    except Exception:
        pass

    while True:
        try:
            updates = _poll_updates(cfg.telegram_bot_token, offset=offset, timeout=20)
            for upd in updates:
                offset = int(upd["update_id"]) + 1
                msg = upd.get("message") or {}
                text = msg.get("text")
                chat = msg.get("chat") or {}
                chat_id = str(chat.get("id") or "")
                msg_id = int(msg.get("message_id") or 0)
                if not text or not chat_id:
                    continue
                try:
                    reply = handle_telegram_text(chat_id, msg_id, text, cfg, db, audit, llm)
                except Exception as exc:
                    audit.log("telegram_bot", "error", f"Failed handling Telegram message: {exc}")
                    reply = f"Error processing your request: {exc}"
                if reply:
                    send_telegram_message(cfg.telegram_bot_token, chat_id, reply)
        except Exception as exc:
            print(f"[poll error] {exc}", flush=True)
            time.sleep(3)

"""Telegram Bot API delivery helper (standard-library urllib; never logs bot tokens).
Supports bot verification (getMe), chat_id discovery (getUpdates), text messages, and PDF sendDocument.
"""

from __future__ import annotations

import json
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional


def _telegram_api_json(token: str, method: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    else:
        req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_bot_info(token: str) -> dict[str, Any]:
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not set in .env.")
    data = _telegram_api_json(token, "getMe")
    if not data.get("ok"):
        raise RuntimeError(f"Telegram getMe failed: {data}")
    return data["result"]


def discover_chat_id(token: str) -> Optional[str]:
    """Returns the latest chat_id from getUpdates if the user has messaged the bot."""
    if not token:
        return None
    data = _telegram_api_json(token, "getUpdates")
    if not data.get("ok"):
        return None
    for update in reversed(data.get("result", [])):
        msg = update.get("message") or update.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if chat.get("id") is not None:
            return str(chat["id"])
    return None


def send_telegram_message(token: str, chat_id: str, text: str) -> dict[str, Any]:
    if not token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required for live Telegram delivery.")
    data = _telegram_api_json(token, "sendMessage", {"chat_id": chat_id, "text": text})
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendMessage failed: {data}")
    return data["result"]


def send_telegram_document(token: str, chat_id: str, pdf_path: Path, caption: str) -> dict[str, Any]:
    """Uploads an approved proposal PDF to Telegram via multipart/form-data sendDocument."""
    if not token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required for live Telegram delivery.")

    boundary = f"----QuoteAgentBoundary{uuid.uuid4().hex}"
    body_parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        body_parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )

    _add_field("chat_id", str(chat_id))
    _add_field("caption", caption[:1024])

    pdf_bytes = pdf_path.read_bytes()
    body_parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{pdf_path.name}"\r\n'
            f"Content-Type: application/pdf\r\n\r\n"
        ).encode("utf-8")
        + pdf_bytes
        + b"\r\n"
    )
    body_parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(body_parts)

    url = f"https://api.telegram.org/bot{token}/sendDocument"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendDocument failed: {data}")
    return data["result"]

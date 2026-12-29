"""Audit logger: writes every stage action to SQLite audit_log + logs/audit.jsonl (never logs secrets)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Optional

from quote_agent.db import QuoteDB


class AuditLogger:
    def __init__(self, db: QuoteDB, log_path: Path) -> None:
        self.db = db
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        stage: str,
        status: str,
        message: str,
        *,
        quote_id: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        record = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
            "quote_id": quote_id,
            "stage": stage,
            "status": status,
            "message": message,
            "details": details or {},
        }
        self.db.insert_audit(record)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

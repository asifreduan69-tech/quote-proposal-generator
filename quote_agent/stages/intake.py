"""Stage 1: Intake — reads .txt and .json client enquiries, assigns unique Quote IDs,
and detects duplicate enquiries via SHA-256 content hash.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import uuid
from pathlib import Path

from quote_agent.audit import AuditLogger
from quote_agent.db import QuoteDB
from quote_agent.models import EnquiryRecord

WHITESPACE_RE = re.compile(r"\s+")


def _read_enquiry_text(path: Path) -> str:
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return str(payload)
    return path.read_text(encoding="utf-8").strip()


def compute_enquiry_hash(raw_text: str) -> str:
    normalized = WHITESPACE_RE.sub(" ", raw_text.strip().lower())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def intake_file(path: Path, db: QuoteDB, audit: AuditLogger) -> EnquiryRecord:
    raw_text = _read_enquiry_text(path)
    if not raw_text:
        raise ValueError(f"Empty enquiry file: {path.name}")

    content_hash = compute_enquiry_hash(raw_text)
    existing = db.get_enquiry_by_hash(content_hash)
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)

    if existing is not None:
        audit.log(
            "intake",
            "skipped_duplicate",
            f"Duplicate enquiry skipped ({path.name} matches existing {existing['quote_id']})",
            quote_id=existing["quote_id"],
            details={"source_file": path.name},
        )
        return EnquiryRecord(
            quote_id=existing["quote_id"],
            source_file=path.name,
            content_hash=content_hash,
            raw_text=existing["raw_text"],
            received_at=datetime.datetime.fromisoformat(existing["received_at"]),
            is_duplicate=True,
        )

    quote_id = f"QT-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
    db.insert_enquiry(quote_id, path.name, content_hash, raw_text, now.isoformat())
    audit.log(
        "intake",
        "ok",
        f"Ingested new enquiry {quote_id} from {path.name}",
        quote_id=quote_id,
        details={"source_file": path.name},
    )
    return EnquiryRecord(
        quote_id=quote_id,
        source_file=path.name,
        content_hash=content_hash,
        raw_text=raw_text,
        received_at=now,
        is_duplicate=False,
    )


def intake_directory(enquiries_dir: Path, db: QuoteDB, audit: AuditLogger) -> list[EnquiryRecord]:
    records: list[EnquiryRecord] = []
    for path in sorted(enquiries_dir.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.suffix.lower() not in {".txt", ".json"}:
            continue
        records.append(intake_file(path, db, audit))
    return records

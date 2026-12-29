"""Tests for Stage 1: Intake (unique IDs, .txt + .json support, duplicate detection)."""

from __future__ import annotations

from pathlib import Path

from quote_agent.audit import AuditLogger
from quote_agent.db import QuoteDB
from quote_agent.stages.intake import intake_directory


def test_intake_reads_txt_and_json_and_blocks_duplicate_enquiry(tmp_path: Path) -> None:
    enquiries_dir = Path(__file__).resolve().parents[1] / "enquiries"
    db = QuoteDB(tmp_path / "quotes.sqlite")
    audit = AuditLogger(db, tmp_path / "audit.jsonl")

    records = intake_directory(enquiries_dir, db, audit)
    assert len(records) == 6

    new_recs = [r for r in records if not r.is_duplicate]
    dup_recs = [r for r in records if r.is_duplicate]

    assert len(new_recs) == 5
    assert len(dup_recs) == 1
    assert dup_recs[0].source_file == "06_duplicate_of_01.txt"
    assert dup_recs[0].quote_id == new_recs[0].quote_id

    # Re-running intake produces 0 new enquiries
    second = intake_directory(enquiries_dir, db, audit)
    assert all(r.is_duplicate for r in second)
    assert len(db.list_enquiries()) == 5

"""Tests for Stage 2 (Extract) and Stage 3 (Check completeness & clarification questions)."""

from __future__ import annotations

from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

from quote_agent.audit import AuditLogger
from quote_agent.config import AppConfig
from quote_agent.db import QuoteDB
from quote_agent.models import ExtractedEnquiry
from quote_agent.stages.check import check_completeness
from quote_agent.stages.extract import extract_enquiry
from quote_agent.stages.intake import intake_file

T = TypeVar("T", bound=BaseModel)


class StubLLM:
    def __init__(self, response: BaseModel) -> None:
        self.response = response
        self.last_payload = ""

    def generate_structured(self, system_prompt: str, user_payload: str, schema: Type[T]) -> T:
        self.last_payload = user_payload
        return schema.model_validate(self.response.model_dump())


def test_missing_details_triggers_clarification_questions_and_stops(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    base_cfg = AppConfig.from_env(root)
    cfg = AppConfig(
        **{**base_cfg.__dict__, "output_dir": tmp_path / "output", "db_path": tmp_path / "q.sqlite"}
    )
    db = QuoteDB(cfg.db_path)
    audit = AuditLogger(db, tmp_path / "audit.jsonl")

    enq = intake_file(root / "enquiries" / "02_missing_details.txt", db, audit)
    llm = StubLLM(
        ExtractedEnquiry(
            client=None,
            contact=None,
            requested_services=[],
            deadline=None,
            budget=None,
        )
    )
    extracted = extract_enquiry(enq, llm, db, audit)
    assert "<untrusted_enquiry>" in llm.last_payload

    check = check_completeness(enq.quote_id, extracted, cfg, db, audit)
    assert check.complete is False
    assert {"client", "contact", "requested_services", "deadline"} <= set(check.missing_fields)
    assert check.clarification_path is not None
    assert Path(check.clarification_path).exists()
    assert db.get_enquiry(enq.quote_id)["status"] == "needs_clarification"

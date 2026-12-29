"""Loads .env, config/rates.csv (Decimal unit prices), and config/rules.yaml."""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass(frozen=True)
class RateItem:
    item_id: str
    name: str
    description: str
    unit: str
    unit_price: Decimal
    currency: str


@dataclass(frozen=True)
class BusinessRules:
    agency_name: str
    owner_name: str
    currency: str
    tax_rate_percent: Decimal
    max_discount_percent: Decimal
    quote_validity_days: int
    payment_terms: str
    followup_after_days: int


@dataclass(frozen=True)
class AppConfig:
    gemini_api_key: str
    gemini_model: str
    enquiries_dir: Path
    config_dir: Path
    templates_dir: Path
    output_dir: Path
    db_path: Path
    audit_log_path: Path
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    sender_email: str
    sender_name: str
    telegram_bot_token: str
    telegram_chat_id: str
    rates: dict[str, RateItem]
    rules: BusinessRules

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> "AppConfig":
        root = (base_dir or Path.cwd()).resolve()
        env_path = root / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)

        def _p(key: str, default: str) -> Path:
            raw = os.getenv(key, default).strip() or default
            p = Path(raw)
            return p if p.is_absolute() else (root / p).resolve()

        config_dir = _p("CONFIG_DIR", "./config")
        rates_path = config_dir / "rates.csv"
        rules_path = config_dir / "rules.yaml"

        rates: dict[str, RateItem] = {}
        with rates_path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                item = RateItem(
                    item_id=row["item_id"].strip(),
                    name=row["name"].strip(),
                    description=row["description"].strip(),
                    unit=row["unit"].strip(),
                    unit_price=Decimal(row["unit_price"].strip()),
                    currency=row["currency"].strip().upper(),
                )
                rates[item.item_id] = item

        raw_rules = yaml.safe_load(rules_path.read_text(encoding="utf-8")) or {}
        rules = BusinessRules(
            agency_name=str(raw_rules.get("agency_name", "Agentic Stack")),
            owner_name=str(raw_rules.get("owner_name", "Asif Reduan")),
            currency=str(raw_rules.get("currency", "USD")).upper(),
            tax_rate_percent=Decimal(str(raw_rules.get("tax_rate_percent", "10"))),
            max_discount_percent=Decimal(str(raw_rules.get("max_discount_percent", "15"))),
            quote_validity_days=int(raw_rules.get("quote_validity_days", 14)),
            payment_terms=str(raw_rules.get("payment_terms", "50% upfront, 50% on delivery")),
            followup_after_days=int(raw_rules.get("followup_after_days", 3)),
        )

        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
            enquiries_dir=_p("ENQUIRIES_DIR", "./enquiries"),
            config_dir=config_dir,
            templates_dir=_p("TEMPLATES_DIR", "./templates"),
            output_dir=_p("OUTPUT_DIR", "./output"),
            db_path=_p("DB_PATH", "./data/quotes.sqlite"),
            audit_log_path=_p("AUDIT_LOG_PATH", "./logs/audit.jsonl"),
            smtp_host=os.getenv("SMTP_HOST", "").strip(),
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_user=os.getenv("SMTP_USER", "").strip(),
            smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
            sender_email=os.getenv("SENDER_EMAIL", "asif@agenticstack.example").strip(),
            sender_name=os.getenv("SENDER_NAME", rules.owner_name).strip(),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            rates=rates,
            rules=rules,
        )

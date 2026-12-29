# Quote & Proposal Generator (Agentic Stack)

A code-based Python agentic workflow that turns client enquiries (`./enquiries`) into accurately priced, versioned PDF proposals using **only** an approved rate list (`config/rates.csv`) and commercial rules (`config/rules.yaml`). **Nothing is ever sent without explicit owner approval.**

## 9-Stage Pipeline
1. **Intake** (`stages/intake.py`): Reads `.txt` and `.json` enquiries, assigns unique `QT-YYYYMMDD-XXXXXX` IDs, and skips duplicates via SHA-256 hash.
2. **Extract (LLM)** (`stages/extract.py`): Extracts `client`, `contact`, `requested_services`, `quantities`, `deadline`, `budget`, `requested_discount_percent`, and `custom_terms_requested` into schema-validated JSON (`null` if unknown). Wraps enquiry text in `<untrusted_enquiry>` delimiters.
3. **Check** (`stages/check.py`): If required fields are missing, drafts clarification questions in `output/clarifications/` and stops.
4. **Match (LLM)** (`stages/match.py`): Maps requests to `item_id`s in `config/rates.csv` with confidence (`high | medium | low | unlisted`). **Prices are never sent to the LLM.** Flags unlisted items, low confidence, and custom terms for manual review.
5. **Price (Plain Python `Decimal`)** (`stages/price.py`): Calculates line totals, discount (enforcing `max_discount_percent`), tax, and grand total strictly in Python `Decimal`.
6. **Draft** (`stages/draft.py`): Renders `templates/proposal.md` into versioned Markdown + PDF (`output/proposals/<quote_id>_v<N>.pdf`) with SHA-256 integrity hash.
7. **Review (CLI)** (`stages/review.py`): Owner approves, edits (creates `vN+1` requiring fresh approval), or rejects.
8. **Send** (`stages/send.py`): Verifies approval + PDF SHA-256 + `UNIQUE(quote_id)` send guard (never sends twice). Defaults to `--dry-run`.
9. **Track** (`stages/track.py`): Logs status and drafts a follow-up after 3 days without a reply (`output/followups/`), which also requires approval.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
Copy-Item .env.example .env
# Set GEMINI_API_KEY and GEMINI_MODEL in .env
```

## CLI Commands

```powershell
# Process enquiries (Stages 1-6)
.\.venv\Scripts\python.exe -m quote_agent.cli process

# Inspect quote statuses
.\.venv\Scripts\python.exe -m quote_agent.cli status

# Review interactively (approve / edit -> new version / reject)
.\.venv\Scripts\python.exe -m quote_agent.cli review <QUOTE_ID>

# Send exact approved proposal (dry-run by default; pass --live for SMTP)
.\.venv\Scripts\python.exe -m quote_agent.cli send <QUOTE_ID>
.\.venv\Scripts\python.exe -m quote_agent.cli send <QUOTE_ID> --live

# Check & draft 3-day no-reply follow-ups (requiring owner approval)
.\.venv\Scripts\python.exe -m quote_agent.cli followup
.\.venv\Scripts\python.exe -m quote_agent.cli followup --approve <QUOTE_ID>

# View audit logs
.\.venv\Scripts\python.exe -m quote_agent.cli logs
```

## Automated Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

Covers all 7 required scenarios: normal enquiry, missing details, unlisted service, excessive discount, prompt injection, duplicate enquiry, and attempt to send without approval (plus versioning after edit, double-send prevention, and 3-day follow-up drafting).

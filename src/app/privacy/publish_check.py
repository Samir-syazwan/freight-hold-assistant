"""Pre-publish check: scan every file that would go to GitHub for known personal data.

Same checks as the leak test (exact known values, person-name parts, compacted names, email / phone / NRIC
patterns) plus Telegram chat ids. Prints file, line and check type only, never the value.
Usage: PYTHONPATH=src python -m app.privacy.publish_check   (exit code 1 if anything is found)
"""
from __future__ import annotations

import csv
import re
import sys

from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal
from app.privacy.leaktest import _MARKERS, _compact, _word_regex
from app.privacy.dictionary import known_pii_values
from app.privacy.masker import EMAIL_RE, NRIC_RE, PHONE_RE
from app.privacy.vault import TOKEN_RE

DIRS = ["docs", "eval", "prompts", "src", "tests"]
ROOT_FILES = ["README.md", "PROGRESS.md", "LICENSE", ".env.example", ".gitignore",
              "docker-compose.app.yml", "requirements.txt", "pytest.ini", "system_start.bat"]
# Logs that may be published (same list as the !logs/... lines in .gitignore)
LOGS = ['run_log_masked.md', 'eval_causes.json', 'eval_paraphrase.json', 'eval_synth_docs.json', 'eval_synth_docs_before_rotation_fix.json', 'eval_messages.json', 'eval_messages_before_fixes.json', 'cost_measured.json', 'timing_measured.json', 'leak_test_report.json', 'redaction_verify_report.json', 'load_test_report.json', 'load_test_report_before_fixes.json', 'rag_comparison.json', 'analysis_selfcheck.json']
EXT = {".md", ".py", ".json", ".txt", ".yml", ".yaml", ".toml", ".ini", ".bat", ".example", ""}
# Fictional values used on purpose in tests / docs (not project data); .test is a reserved TLD
FAKE_VALUES = re.compile(r"012-345 6789|\+60 3-3168 1234|\+65 6123 4567|900101-14-5678")
# tests/test_privacy.py uses made-up names; a common first name in them can equal one part of a real name,
# so only full-name matches count there.
ALLOW = {"tests/test_privacy.py": {"PERSON_PART"}}
ALLOWED_EMAIL = re.compile(r"@([a-z0-9.-]+\.test|example\.com|example\.org|mail\.example)\b|noreply@anthropic\.com", re.I)


def files():
    for d in DIRS:
        for p in (PROJECT_ROOT / d).rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix in EXT:
                yield p
    for f in ROOT_FILES + ["logs/" + x for x in LOGS]:
        p = PROJECT_ROOT / f
        if p.exists():
            yield p


def main() -> int:
    with SessionLocal() as db:
        known = known_pii_values(db)
    parts = {w for n in known["PERSON"] for w in n.split() if len(w) >= 4 and w.lower() not in _MARKERS}
    checks = {t: _word_regex(v) for t, v in known.items()}
    checks["PERSON_PART"] = _word_regex(parts, case_sensitive_names=True)
    compact = {_compact(n) for n in known["PERSON"] if len(_compact(n)) >= 6}
    contacts = get_settings().company_files_dir / "telegram_contacts.csv" if hasattr(get_settings(), "company_files_dir") \
        else PROJECT_ROOT / "company_files" / "telegram_contacts.csv"
    chat_ids = set()
    if contacts.exists():
        with open(contacts, encoding="utf-8-sig") as fh:
            chat_ids = {r["chat_id"].strip() for r in csv.DictReader(fh) if r.get("chat_id")}
    chat_rx = re.compile(r"(?<!\d)(" + "|".join(map(re.escape, chat_ids)) + r")(?!\d)") if chat_ids else None
    hits, n = [], 0
    for p in files():
        n += 1
        rel = p.relative_to(PROJECT_ROOT).as_posix()
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            clear = FAKE_VALUES.sub(" ", TOKEN_RE.sub(" ", line))
            found = [t for t, rx in checks.items() if rx and rx.search(clear)]
            if EMAIL_RE.search(ALLOWED_EMAIL.sub(" ", clear)):
                found.append("EMAIL_PATTERN")
            if PHONE_RE.search(clear):
                found.append("PHONE_PATTERN")
            if NRIC_RE.search(clear):
                found.append("ID_PATTERN")
            if any(c in _compact(clear) for c in compact):
                found.append("PERSON_COMPACT")
            if chat_rx and chat_rx.search(clear):
                found.append("TELEGRAM_CHAT_ID")
            hits += [(rel, i, f) for f in found if f not in ALLOW.get(rel, set())]
    for rel, i, f in hits:
        print(f"{rel}:{i}  {f}")
    print(f"files scanned: {n}, findings: {len(hits)}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())

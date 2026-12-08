"""Parser for the exported .eml files (plain text)."""
from __future__ import annotations

from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from app.ingest.normalize import find_refs


def parse_email(path: Path) -> dict:
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    body_part = msg.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part else ""
    frm = getaddresses([msg.get("From", "")])
    to = getaddresses(msg.get_all("To", []) + msg.get_all("Cc", []))
    subject = str(msg.get("Subject", "") or "")
    date_hdr = msg.get("Date")
    return {
        "file_name": path.name,
        "message_id": (msg.get("Message-ID") or "").strip("<> ") or None,
        "in_reply_to": (msg.get("In-Reply-To") or "").strip("<> ") or None,
        "sent_at": parsedate_to_datetime(date_hdr) if date_hdr else None,
        "from_name": frm[0][0] if frm else None,
        "from_addr": frm[0][1].lower() if frm else None,
        "to_addrs": ", ".join(a.lower() for _, a in to if a) or None,
        "to_names": "; ".join(n for n, _ in to if n) or None,
        "subject": subject,
        "body": body.strip(),
        "refs": find_refs(subject + "\n" + body),
    }


def parse_emails(folder: Path) -> tuple[list[dict], list[dict]]:
    rows, issues = [], []
    for p in sorted(folder.glob("*.eml")):
        try:
            rows.append(parse_email(p))
        except Exception as exc:  # keep going; record the bad file
            issues.append({"source": "emails", "ref": p.name, "issue": f"parse error: {exc}"})
    return rows, issues

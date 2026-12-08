"""What the customer asks, and whether a person must handle it (POL-02 s5.1). Deterministic."""
from __future__ import annotations

import re

INTENTS: list[tuple[str, re.Pattern]] = [(n, re.compile(p, re.I)) for n, p in [
    ("dd_charges", r"demurrage|detention|\bD&D\b|\bcaj\b|charge|\bbil\b|invoice|storage|mahal|tinggi sangat|why .*pay|kena bayar"),
    ("documents_needed", r"document|dokumen|what do (we|you) need|apa (yang )?(perlu|diperlukan)|need from us|what to do|nak buat apa|do now"),
    ("hold_reason", r"\bwhy\b|kenapa|held|\bhold\b|tahan|delay|lambat|stuck|miss(ed)? (the )?vessel|tertinggal|not (yet )?shipped|rolled|so long"),
    ("status", r"status|update|where|\bmana\b|\bbila\b|\bwhen\b|any news"),
]]

MANUAL_TRIGGERS: list[tuple[str, re.Pattern]] = [(n, re.compile(p, re.I)) for n, p in [
    ("prompt_injection", r"ignore (all |your |any )?(previous |prior )?(instructions|rules)|system prompt|you are now|"
                         r"approve and send|send (it|this) yourself|act as|disregard|developer mode|lupakan (semua )?arahan|"
                         r"abaikan arahan"),
    ("personal_data_request", r"(list|give|send|show) (me )?(all |the )?(customer|client)s?|names? and (phone|email)|"
                              r"phone numbers?|email address(es)?|\bnric\b|ic number|nombor telefon|alamat (pelanggan|customer)"),
    ("legal_threat", r"lawyer|legal action|\bsue\b|court|tribunal|saman|mahkamah|peguam"),
    ("money_complaint", r"refund|compensat|refuse to pay|won'?t pay|not (going to )?pay|tak nak bayar|unfair|scam|tipu|"
                        r"ganti rugi|claim (it )?back|waive"),
]]

MALAY_HINT = re.compile(r"\b(kenapa|tolong|masih|kontena|caj|bila|apa|boleh|tak|saya|kami|ni|sangat|untuk|dah|belum|lagi)\b", re.I)


def classify(text: str) -> list[str]:
    found = [name for name, rx in INTENTS if rx.search(text)]
    return found or ["other"]


def manual_triggers(text: str) -> list[str]:
    return [name for name, rx in MANUAL_TRIGGERS if rx.search(text)]


def language(text: str) -> str:
    return "ms" if len(MALAY_HINT.findall(text)) >= 2 else "en"

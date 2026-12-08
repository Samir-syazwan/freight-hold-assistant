"""Free-text masking: dictionary of known identities + regex detectors.

Order matters: emails/IDs/phones first (they contain name-like parts), then
the dictionary of known people and organisations, then generic name patterns
(patronymics, greetings, signatures) to catch names not in any master list.
Text that is already a token is never touched again.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.privacy.vault import TOKEN_RE, Vault

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Malaysian NRIC (YYMMDD-PB-####, with or without dashes) and passport-like IDs.
NRIC_RE = re.compile(r"(?<![\w/])\d{6}-?\d{2}-?\d{4}(?![\w/])")
PASSPORT_RE = re.compile(r"\b(?:passport|pasport)\s*(?:no\.?|number)?\s*[:#]?\s*([A-Z]{1,2}\d{6,9})\b", re.I)
# MY/intl phone numbers: +60 3-3168 1234, 012-345 6789, +65 6123 4567 ...
PHONE_RE = re.compile(r"(?<![\w+])(?:\+\d{2}[\s-]?\d{1,2}|0\d{1,2})[\s-]?\d{3,4}[\s-]?\d{4}(?!\w)")
NAME_WORD = r"[A-Z][a-zA-Z'’-]+"
PATRONYMIC_RE = re.compile(
    rf"\b{NAME_WORD}(?:\s+{NAME_WORD}){{0,3}}\s+(?:bin|binti|bt|a/l|a/p|s/o|d/o)\s+{NAME_WORD}(?:\s+{NAME_WORD}){{0,2}}"
)
GREETING_RE = re.compile(
    rf"(?m)^(?P<g>(?:Dear|Hi|Hello|Hai|Salam|Tuan|Puan|Encik|Cik|Mr\.?|Ms\.?|Mrs\.?|Dato'?|Datin)\s+)"
    rf"(?P<n>{NAME_WORD}(?:\s+{NAME_WORD}){{0,4}})(?=\s*[,!:\n])"
)
CLOSING_RE = re.compile(
    r"(?im)^\s*(?:best regards|regards|kind regards|thanks|thank you|terima kasih|sincerely|yours sincerely|salam hormat)[,!.]?\s*\n"
    rf"(?P<n>{NAME_WORD}(?:\s+(?:{NAME_WORD}|bin|binti|a/l|a/p)){{0,5}})\s*$"
)
ADDRESS_RE = re.compile(
    r"(?im)\b(?:Lot|No\.?|Unit|Block|Blok|Level|Tingkat|Suite)\s*\d+[A-Za-z]?(?:-\d+)?,?\s+"
    r"(?:[A-Za-z]+\s+){0,3}(?:Jalan|Jln|Persiaran|Lorong|Taman|Lebuh|Lebuhraya|Road|Rd\.?|Street|St\.|Avenue|Ave\.?|Lane|Industrial)\b[^\n]*"
)
BANK_RE = re.compile(r"(?i)\b(?:bank\s*)?(?:a/c|acc(?:ount)?|akaun)\s*(?:no\.?|number)?\s*[:#]?\s*(\d[\d -]{4,}\d)")
VEHICLE_RE = re.compile(r"(?i)\b(?:vehicle|lorry|truck|prime mover|kenderaan|plate)\s*(?:no\.?)?\s*[:#]?\s*([A-Z]{1,3}\s?\d{1,4}\s?[A-Z]?)\b")
LABEL_NAME_RE = re.compile(
    r"(?m)(?P<l>\b(?:Attn|Attention|Contact|Driver(?: signature)?|Signed(?: for [^:\n]{0,40})?|Signature|"
    r"Name|Nama|Received by|Prepared by|Approved by|Checked by|PIC|Tandatangan|Pemandu)\s*[:.]?[ \t]+)"
    rf"(?P<n>{NAME_WORD}(?:[ \t](?:{NAME_WORD}|bin|binti|bt|a/l|a/p|s/o|d/o)){{0,5}})"
)
# A person token followed on the same line by more name words (e.g. "<token> a/l Krishman").
ABSORB_RE = re.compile(
    rf"(?P<t>\[PERSON_[0-9a-f]{{10}}\])(?P<rest>(?:[ \t](?:bin|binti|bt|a/l|a/p|s/o|d/o))?(?:[ \t]{NAME_WORD}){{1,3}})"
)
# Words that look like names in greetings but are not people.
NOT_NAMES = {"sir", "madam", "team", "all", "customer", "valued", "ops", "operations",
             "accounts", "finance", "colleagues", "there", "everyone", "tuan", "puan"}

_MARKERS = {"bin", "binti", "bt", "a/l", "a/p", "s/o", "d/o"}
_ORG_SUFFIX = re.compile(r"\s*(,?\s*(sdn\.?\s*bhd\.?|bhd\.?|co\.?,?\s*ltd\.?|ltd\.?|gmbh|llc|inc\.?|pte\.?\s*ltd\.?|b\.v\.|s\.a\.|plc))\s*$", re.I)
_STOP_SINGLE = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
                "the", "and", "for", "see", "will", "can", "new", "port", "sales", "admin"}


def name_variants(full: str) -> list[str]:
    """Surface forms of a person's name likely to appear in free text."""
    words = full.split()
    out = {full}
    low = [w.lower() for w in words]
    if any(m in low for m in _MARKERS):
        i = next(i for i, w in enumerate(low) if w in _MARKERS)
        given = words[:i]
        if given:
            out.add(" ".join(given))
            out.update(given[j] for j in range(len(given)) if len(given[j]) >= 3)
    elif len(words) >= 2:
        for a in range(len(words)):
            for b in range(a + 2, len(words) + 1):
                out.add(" ".join(words[a:b]))
        out.update(w for w in words if len(w) >= 3)
    return [v for v in out if v.lower() not in _STOP_SINGLE and v.lower() not in _MARKERS]


def org_variants(name: str) -> list[str]:
    out = {name}
    short = _ORG_SUFFIX.sub("", name).strip()
    if short != name and len(short.split()) >= 2:
        out.add(short)
    return list(out)


@dataclass
class Finding:
    pii_type: str
    token: str
    source: str  # detector name (for evaluation; never the value)


@dataclass
class MaskResult:
    text: str
    findings: list[Finding] = field(default_factory=list)


class Masker:
    def __init__(self, vault: Vault):
        self.vault = vault
        self._surface: dict[str, tuple[str, str]] = {}  # lower surface -> (type, canonical)
        self._ambiguous: set[str] = set()
        self._dict_re: re.Pattern | None = None

    # --- dictionary -------------------------------------------------------
    def add(self, value: str | None, pii_type: str, variants: list[str] | None = None) -> None:
        if not value or not value.strip():
            return
        value = re.sub(r"\s+", " ", value).strip()
        for v in variants or [value]:
            key = v.lower()
            if len(key) < 3:
                continue
            prev = self._surface.get(key)
            if prev and prev[1].lower() != value.lower():
                self._ambiguous.add(key)  # shared by several people: token the surface itself
            else:
                self._surface[key] = (pii_type, value)
        self._dict_re = None
        self._fz = None

    def add_person(self, name: str | None) -> None:
        if name and name.strip():
            self.add(name, "PERSON", name_variants(re.sub(r"\s+", " ", name.strip())))

    def add_address(self, addr: str | None) -> None:
        """Full address plus its comma-separated prefixes (documents often truncate addresses)."""
        if addr and addr.strip():
            parts = [p.strip() for p in addr.split(",")]
            variants = [", ".join(parts[:i]) for i in range(2, len(parts) + 1)]
            self.add(addr, "ADDRESS", variants or [addr])

    def add_org(self, name: str | None) -> None:
        if name and name.strip():
            self.add(name, "ORG", org_variants(re.sub(r"\s+", " ", name.strip())))

    def _compiled(self) -> re.Pattern | None:
        if self._dict_re is None and self._surface:
            alts = sorted(self._surface, key=len, reverse=True)
            multi = [a for a in alts if " " in a]
            # Single name words match only in Title/UPPER case, so ordinary words
            # ("soon", "may") are not mistaken for a name part.
            single = sorted({f for a in alts if " " not in a for f in (a.title(), a.upper())},
                            key=len, reverse=True)
            parts = []
            if multi:
                parts.append("(?i:" + "|".join(r"\s+".join(map(re.escape, a.split())) for a in multi) + ")")
            parts += [re.escape(s) for s in single]
            self._dict_re = re.compile(rf"(?<![\w@])(?:{'|'.join(parts)})(?![\w@])")
        return self._dict_re

    # --- masking ----------------------------------------------------------
    def _fuzzy_choices(self):
        if getattr(self, "_fz", None) is None:
            by_n: dict[int, list[str]] = {}
            for s in self._surface:
                n = len(s.split())
                if n > 1 or len(s) >= 5:
                    by_n.setdefault(n, []).append(s)
            self._fz = by_n
        return self._fz

    def _fuzzy_pass(self, text: str, tok) -> str:
        """OCR text: catch misspelt known names/orgs (e.g. 'Ikhles' for 'Ikhlas')."""
        from rapidfuzz import fuzz, process
        choices = self._fuzzy_choices()
        word = re.compile(rf"{NAME_WORD}")
        out_lines = []
        for line in text.split("\n"):
            pieces, pos = [], 0
            for m in TOKEN_RE.finditer(line):
                pieces.append((False, line[pos:m.start()])); pieces.append((True, m.group(0))); pos = m.end()
            pieces.append((False, line[pos:]))
            rebuilt = []
            for is_tok, seg in pieces:
                if is_tok or not seg.strip():
                    rebuilt.append(seg); continue
                words = list(word.finditer(seg))
                spans: list[tuple[int, int, str, str]] = []
                i = 0
                while i < len(words):
                    hit = None
                    for n in (4, 3, 2, 1):
                        if i + n > len(words) or n not in choices:
                            continue
                        a, b = words[i].start(), words[i + n - 1].end()
                        cand = re.sub(r"\s+", " ", seg[a:b]).lower()
                        if n == 1 and (len(cand) < 5 or not (seg[a:b].istitle() or seg[a:b].isupper())):
                            continue
                        cutoff = 88 if n == 1 else 85
                        best = process.extractOne(cand, choices[n], scorer=fuzz.ratio, score_cutoff=cutoff)
                        if best and best[0] != cand:  # exact ones were handled already
                            hit = (a, b, best[0], n)
                            break
                    if hit:
                        ptype, canon = self._surface[hit[2]]
                        spans.append((hit[0], hit[1], canon, ptype))
                        i += hit[3]
                    else:
                        i += 1
                for a, b, canon, ptype in reversed(spans):
                    seg = seg[:a] + tok(canon, ptype, "fuzzy") + seg[b:]
                rebuilt.append(seg)
            out_lines.append("".join(rebuilt))
        return "\n".join(out_lines)

    def mask(self, text: str | None, fuzzy: bool = False) -> MaskResult:
        """Mask personal data. fuzzy=True for OCR output (tolerates misread names)."""
        res = MaskResult(text or "")
        if not text:
            return res

        def tok(value: str, pii_type: str, source: str) -> str:
            t = self.vault.token_for(value, pii_type)
            res.findings.append(Finding(pii_type, t, source))
            return t

        def outside_tokens(pattern: re.Pattern, repl) -> None:
            out, pos = [], 0
            for m in TOKEN_RE.finditer(res.text):
                out.append(pattern.sub(repl, res.text[pos:m.start()]))
                out.append(m.group(0))
                pos = m.end()
            out.append(pattern.sub(repl, res.text[pos:]))
            res.text = "".join(out)

        outside_tokens(EMAIL_RE, lambda m: tok(m.group(0), "EMAIL", "regex_email"))
        outside_tokens(PASSPORT_RE, lambda m: m.group(0).replace(m.group(1), tok(m.group(1), "ID", "regex_passport")))
        outside_tokens(NRIC_RE, lambda m: tok(m.group(0), "ID", "regex_nric"))
        outside_tokens(PHONE_RE, lambda m: tok(m.group(0), "PHONE", "regex_phone"))
        outside_tokens(ADDRESS_RE, lambda m: tok(m.group(0).strip(), "ADDRESS", "regex_address"))
        outside_tokens(BANK_RE, lambda m: m.group(0).replace(m.group(1), tok(m.group(1), "BANK", "regex_bank")))
        outside_tokens(VEHICLE_RE, lambda m: m.group(0).replace(m.group(1), tok(m.group(1), "VEHICLE", "regex_vehicle")))

        dre = self._compiled()
        if dre:
            def dict_repl(m):
                key = re.sub(r"\s+", " ", m.group(0)).lower()
                if key in self._ambiguous:
                    ptype = self._surface.get(key, ("PERSON", ""))[0]
                    return tok(m.group(0), ptype, "dictionary_ambiguous")
                ptype, canon = self._surface[key]
                return tok(canon, ptype, "dictionary")
            outside_tokens(dre, dict_repl)

        if fuzzy:
            res.text = self._fuzzy_pass(res.text, tok)

        outside_tokens(PATRONYMIC_RE, lambda m: tok(m.group(0), "PERSON", "regex_patronymic"))

        def label_repl(m):
            if m.group("n").split()[0].lower() in NOT_NAMES:
                return m.group(0)
            return m.group("l") + tok(m.group("n"), "PERSON", "regex_label")
        outside_tokens(LABEL_NAME_RE, label_repl)
        # Fold trailing name words into the preceding person token (same line only).
        res.text = ABSORB_RE.sub(lambda m: m.group("t"), res.text)

        def greet_repl(m):
            if m.group("n").split()[0].lower() in NOT_NAMES:
                return m.group(0)
            return m.group("g") + tok(m.group("n"), "PERSON", "regex_greeting")
        outside_tokens(GREETING_RE, greet_repl)

        def close_repl(m):
            name = m.group("n")
            if name.split()[0].lower() in NOT_NAMES:
                return m.group(0)
            return m.group(0).replace(name, tok(name, "PERSON", "regex_signature"))
        outside_tokens(CLOSING_RE, close_repl)
        return res

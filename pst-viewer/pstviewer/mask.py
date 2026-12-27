"""Irreversible masking of ID numbers before any text is stored for Ask or sent to the AI service.

SSNs, dates of birth, passport, driver licence, ITIN, alien (A-) number, I-94 and visa or EAD numbers, bank
routing and account numbers, and card numbers are replaced with a fixed token such as "[SSN]". There is no
token map: the original value cannot be recovered.

Names, emails, phone numbers, rates and other dates are NOT masked: they are the answer. The patterns are
built so a phone number is never taken for an ID: a dashed SSN has 9 digits (a phone has 10 or more), a card
number must pass the Luhn check and use card-style grouping, every other ID needs its label just before it,
and phone-shaped values are never taken as a licence, visa or case number.
"""

from __future__ import annotations

import re

SENSITIVE = ("SSN", "DOB", "PASSPORT", "DL", "BANK", "CARD", "ITIN", "A_NUMBER", "I94", "VISA_NO")

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]{0,6}\.?"
_DATE = (r"(?:\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}"
         r"|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}"
         rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
         rf"|\d{{1,2}}(?:st|nd|rd|th)?[\s\-]+{_MONTH},?[\s\-]+\d{{2,4}}"
         r"|\d{1,2}[/.\-]\d{1,2}"                       # no year: still a birthday
         rf"|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?"
         rf"|\d{{1,2}}(?:st|nd|rd|th)?[\s\-]+{_MONTH})")

# 3-3-4 phone shapes, refused as licence, visa and case numbers.
_NOT_PHONE = r"(?!\+?1?[\s.\-]?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]\d{4}(?![A-Za-z0-9]))"


def _token(min_len: int, max_len: int, digits: int) -> str:
    """An ID-like run of letters and digits (dashes allowed inside) holding at least `digits` digits."""
    return (rf"{_NOT_PHONE}(?=(?:[A-Za-z\-]*\d){{{digits}}})"
            rf"[A-Za-z0-9][A-Za-z0-9\-]{{{min_len - 2},{max_len - 2}}}[A-Za-z0-9]")


# What may stand between a label and its value: separators, "No", "Number", "is", or a hint in brackets such
# as "(MM/DD/YYYY)". Kept tight so a nearby rate, date or phone is never taken for the ID.
# Dashes as Word and Outlook write them (en, em, minus) and non-breaking spaces count like "-" and " ".
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_SEP = rf"[\s\u00a0\u202f.\-{_DASHES}]"
# Quotes count too, so a label and its value in Python or JSON output ({'ssn': '512487730'}) are still one pair.
_GAP = (rf"(?:[\s\u00a0\u202f:#=.\-(){_DASHES}'\"`\u2018\u2019\u201c\u201d]|\b(?:no|num|number|is|details?)\b"
        r"|\([^)\n\d]{0,20}\)){0,8}")


def _labelled(label: str, value: str) -> re.Pattern:
    """`value` right after `label` (see _GAP), standing alone: no letter or digit touching it on either side."""
    return re.compile(rf"(?P<label>{label})(?P<gap>{_GAP})(?<![A-Za-z0-9])(?P<value>{value})(?![A-Za-z0-9])",
                      re.IGNORECASE)


_SSN_NUMBER = rf"(?!000|666|9\d\d)\d{{3}}{_SEP}?(?!00)\d{{2}}{_SEP}?(?!0000)\d{{4}}"
# Next to the label, partly hidden and partial SSNs are masked too ("XXX-XX-7730", "last 4: 7730").
_SSN_ONE = (rf"(?:{_SSN_NUMBER}|[Xx*]{{3}}{_SEP}?[Xx*]{{2}}{_SEP}?\d{{4}}"
            r"|last\s*(?:4|four)(?:\s*digits)?[\s:#\-)]{0,4}\d{4})")
# "SSNs: 512487730, 623591842": every number of a list after one label
_SSN_VALUE = rf"{_SSN_ONE}(?:\s*(?:,|;|/|&|\band\b)\s*{_SSN_ONE})*"
_SSN_DASHED = re.compile(rf"(?<![\d\-{_DASHES}])(?!000|666|9\d\d)\d{{3}}([\-{_DASHES}])(?!00)\d{{2}}\1(?!0000)\d{{4}}"
                         rf"(?![\d\-{_DASHES}])")

# Each labelled rule: (token, pattern). The order matters only where labels overlap (ITIN before SSN).
_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("DOB", _labelled(r"\b(?:dob|d\.o\.b\.?|date\s+of\s+birth|birth\s*date|birthday|born\s+on)", _DATE)),
    ("ITIN", _labelled(r"\bitin\b", r"9\d{2}[- ]?\d{2}[- ]?\d{4}")),
    ("SSN", _labelled(r"\b(?:ssns?|ss\s?#|ss\s?no\b|social\s+security(?:\s+(?:number|no|#))?|social)", _SSN_VALUE)),
    ("PASSPORT", _labelled(r"\bpassport\b", r"[A-Za-z]{0,2}\d{6,9}")),
    ("DL", _labelled(r"\b(?:driver'?s?\s+licen[cs]e|driving\s+licen[cs]e|dl\s*(?:#|no\b|num\b|number))",
                     _token(5, 20, 4))),
    ("A_NUMBER", _labelled(r"\b(?:a-?#|a-number|a\s+number\s*[:#]|alien\s+(?:registration\s+)?(?:#|no\b|number)"
                           r"|uscis\s*(?:#|no\b|number))", r"A?-?\d{3}-?\d{3}-?\d{1,3}")),
    ("I94", _labelled(r"\bi[\s\-]?94\b(?:\s*(?:#|no\b|number|record))?", _token(9, 11, 8))),
    ("VISA_NO", _labelled(r"\b(?:visa\s*(?:#|no\b|number|foil|control\s+number)|ead\s*(?:card\s*)?(?:#|no\b|number)"
                          r"|receipt\s*(?:#|no\b|number)|case\s*(?:#|number))", _token(7, 14, 5))),
    ("BANK", _labelled(r"\b(?:(?:routing|aba)(?:\s*(?:/|&|and)\s*(?:account|acct)(?:\s*(?:#|no\b|num\b|number))?)?"
                       r"|iban|acct|a/c|(?:bank|checking|savings)\s+account|account\s*(?:#|no\b|num\b|number))",
                       # IBAN as one run or printed in groups of 4; an account number in one run or in groups;
                       # "routing/account: 021000021/12345678" both
                       r"[A-Z]{2}\d{2}(?:[ \u00a0]?[A-Z0-9]{4}){2,7}(?:[ \u00a0]?[A-Z0-9]{1,4})?"
                       r"|[A-Z]{2}\d{2}[A-Z0-9]{10,30}"
                       r"|\d{3,6}(?:[ \u00a0\-]\d{3,6}){1,3}(?:\s*/\s*\d{4,17})?"
                       r"|\d{6,17}(?:\s*/\s*\d{4,17})?")),
)

# 13-19 digits in one run, or grouped like a card (4-4-4-x or Amex 4-6-5). Never right after "+" (a phone), nor a run
# right after a decimal point: the digits of 1.0515463917525774 are an average's, and one in ten passes the card check.
_CARD = re.compile(rf"(?<![\d+\-])(?:(?<!\d\.)\d{{13,19}}|\d{{4}}([ .\u00a0\-{_DASHES}])\d{{4}}\1\d{{4}}\1\d{{1,7}}"
                   rf"|\d{{4}}([ .\u00a0\-{_DASHES}])\d{{6}}\2\d{{4,5}})(?![\d\-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _card(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return "[CARD]" if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)


# Column names that say every value under them is an ID number ("SSN", "Date of birth", "Passport No",
# "Account number"...). Tables put the label in a header and the values on later lines, far from it, so the labelled
# rules above never see them together: a column with such a name has every value masked instead (column_token).
_COLUMN_RULES: tuple[tuple[str, re.Pattern], ...] = tuple((t, re.compile(p, re.IGNORECASE)) for t, p in (
    ("DOB", r"\b(?:dob|d\.o\.b\.?|date\s+of\s+birth|birth\s*date|birthday)\b"),
    ("ITIN", r"\bitin\b"),
    ("SSN", r"\b(?:ssns?|ss\s?#|ss\s?no|social\s+security(?:\s+(?:number|no|#))?)(?![a-z])"),
    ("PASSPORT", r"\bpassport(?![a-z])"),
    ("DL", r"\b(?:driver'?s?\s+licen[cs]e|driving\s+licen[cs]e|dl\s*(?:#|no\b|num\b|number))"),
    ("A_NUMBER", r"\b(?:a-?#|a-number|a\s+number|alien\s+(?:registration\s+)?(?:#|no\b|number)"
                 r"|uscis\s*(?:#|no\b|number))"),
    ("I94", r"\bi[\s\-]?94\b"),
    ("VISA_NO", r"\b(?:visa\s*(?:#|no\b|num\b|number|foil|control)|ead\s*(?:card\s*)?(?:#|no\b|num\b|number)"
                r"|receipt\s*(?:#|no\b|num\b|number)|case\s*(?:#|no\b|num\b|number))"),
    ("BANK", r"\b(?:routing|aba\b|iban\b|acct\b|a/c\b|(?:bank|checking|savings)\s+account"
             r"|account\s*(?:#|no\b|num\b|number))"),
))
# A column about the ID but not the ID itself ("Passport expiry", "Visa type", "Account holder") keeps its values.
_COLUMN_NOT_ID = re.compile(r"expir|issue|country|valid|status|type|holder|name|\bcount\b|total|amount|class|categor"
                            r"|place|city|state|age\b|year|month|verified|on\s+file|provided|received|missing",
                            re.IGNORECASE)
_ANY_COLUMN_LABEL = re.compile("|".join(f"(?:{p.pattern})" for _t, p in _COLUMN_RULES), re.IGNORECASE)
MAX_COLUMN_LABEL = 60


_WORDS_JOINED = re.compile(r"_+|(?<=[a-z])(?=[A-Z])")
# Words that number a shop's receipts, a law firm's cases and a clinic's accounts as well as an ID: a table's own heading decides (above), a name a
# query gave its column (case_no) does not
_NUMBERS_MUCH = re.compile(r"\b(?:receipt|case|acct|a/c|account)\s*(?:#|no\b|num\b|number)?", re.IGNORECASE)


def query_token(name) -> str | None:
    """column_token for a name written in a query, emp_ssn or passportNo, read as words; None for one that numbers other things too."""
    if not isinstance(name, str) or not name:
        return None
    words = _WORDS_JOINED.sub(" ", name)
    return column_token(words) if column_token(_NUMBERS_MUCH.sub(" ", words)) else None


def column_token(name) -> str | None:
    """The token ("SSN", "DOB" ...) when a column's name says it holds ID numbers, else None."""
    if not isinstance(name, str) or not name or len(name) > MAX_COLUMN_LABEL:
        return None
    for token, pattern in _COLUMN_RULES:
        if pattern.search(name):
            if token != "DOB" and _COLUMN_NOT_ID.search(name):
                return None
            return token
    return None


_I94 = re.compile(r"i[\s\-]?94", re.IGNORECASE)


def cell_token(cell) -> str | None:
    """column_token for a cell of a table written as text: the cell must look like a column name itself (short,
    no digits but I-94's, no "label: value" inside), so "DOB: n/a" or a sentence that names a passport is none."""
    if not isinstance(cell, str):
        return None
    c = cell.strip().strip("\"'`").strip().rstrip(":#").strip()
    if not c or len(c) > 40 or ":" in c or any(ch.isdigit() for ch in _I94.sub("", c)):
        return None
    return column_token(c)


def mask_value(token: str | None, value):
    """A value of an ID column: its token when it holds a digit (an empty or wordy cell stays)."""
    if token and isinstance(value, str) and any(c.isdigit() for c in value):
        return f"[{token}]"
    return value


# Delimiters of a table written as text, tried in this order: doctext's " | ", tabs, ";", "|", "," (outside quotes)
# and runs of two or more spaces (a printed data frame).
_DELIMS = (re.compile(r" \| "), re.compile(r"\t"), re.compile(r";"), re.compile(r"\|"),
           re.compile(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)"), re.compile(r"(?<=\S) {2,}(?=\S)"))


def _split(line: str, delim: re.Pattern) -> list[str]:
    return delim.split(line)


def _header_of(line: str) -> tuple[re.Pattern, dict[int, str], int] | None:
    """A header line: fields of a delimiter, mostly without digits, at least one naming an ID column."""
    for d in _DELIMS:
        fields = _split(line, d)
        if len(fields) < 2:
            continue
        toks = {i: t for i, f in enumerate(fields) if (t := cell_token(f))}
        if toks and sum(1 for f in fields if not any(c.isdigit() for c in f)) * 2 >= len(fields):
            return d, toks, len(fields)
        return None
    return None


def _mask_pairs(line: str, delim: re.Pattern | None) -> str:
    """A "label | value" row (a spreadsheet's "SSN | 512487730", cells side by side): a cell naming an ID column
    masks the cell right after it when that one holds a digit and is no label itself."""
    for d in ([delim] if delim is not None and delim is not _DELIMS[4] else _DELIMS[:4]):
        parts = re.split(f"({d.pattern})", line)
        fields = parts[0::2]
        if len(fields) < 2:
            continue
        for i in range(len(fields) - 1):
            tok = cell_token(fields[i])
            nxt = fields[i + 1]
            if tok and not cell_token(nxt):
                masked = mask_value(tok, nxt)
                if masked is not nxt:
                    lead = nxt[:len(nxt) - len(nxt.lstrip())]
                    fields[i + 1] = f"{lead}{masked}"
        parts[0::2] = fields
        return "".join(parts)
    return line


def _mask_tabular(text: str) -> str:
    """Values under an ID column's header in text tables (a csv, doctext's " | " rows, a printed table)."""
    if not _ANY_COLUMN_LABEL.search(text):
        return text
    lines = text.split("\n")
    active: tuple[re.Pattern, dict[int, str], int] | None = None
    changed = False
    for n, line in enumerate(lines):
        head = _header_of(line) if _ANY_COLUMN_LABEL.search(line) else None
        if head is not None:
            active = head
            masked = _mask_pairs(line, head[0])
            if masked != line:
                lines[n], changed = masked, True
            continue
        if active is None:
            if _ANY_COLUMN_LABEL.search(line):
                masked = _mask_pairs(line, None)
                if masked != line:
                    lines[n], changed = masked, True
            continue
        delim, toks, width = active
        parts = re.split(f"({delim.pattern})", line)
        fields = parts[0::2]
        if len(fields) < 2:
            if line.strip():
                active = None
            continue
        # a printed table may lead each row with an index the header has no name for: aligned from the right
        shift = len(fields) - width if delim is _DELIMS[-1] and len(fields) > width else 0
        for i, tok in ((i + shift, t) for i, t in toks.items()):
            if i < len(fields):
                masked = mask_value(tok, fields[i])
                if masked is not fields[i]:
                    lead = fields[i][:len(fields[i]) - len(fields[i].lstrip())]
                    trail = fields[i][len(fields[i].rstrip()):]
                    q = fields[i].strip()[:1] if fields[i].strip()[:1] in "\"'" else ""
                    fields[i] = f"{lead}{q}{masked}{q}{trail}"
                    changed = True
        parts[0::2] = fields
        lines[n] = "".join(parts)
    return "\n".join(lines) if changed else text


class Masker:
    """mask(text) replaces ID numbers with "[SSN]", "[DOB]" and so on. Irreversible; keeps no token map.
    Masking already-masked text changes nothing."""

    def mask(self, text: str) -> str:
        if not text or not any(c.isdigit() for c in text):
            return text
        out = _CARD.sub(_card, text)
        for token, pattern in _RULES:
            out = pattern.sub(f"\\g<label>\\g<gap>[{token}]", out)
        out = _SSN_DASHED.sub("[SSN]", out)
        return _mask_tabular(out)

    def mask_lines(self, lines: list[str]) -> list[str]:
        """Lines masked together (a header line's ID columns mask the values on the lines under it), one out per
        line in. Should masking join two lines (a list of SSNs across a line break), each is masked alone."""
        lines = [str(x or "") for x in lines]
        if not lines:
            return []
        if any("\n" in x for x in lines):
            return [self.mask(x) for x in lines]
        out = self.mask("\n".join(lines)).split("\n")
        return out if len(out) == len(lines) else [self.mask(x) for x in lines]

    def mask_row(self, columns, values) -> list:
        """One row of a table for the AI: each value masked, every value of an ID column (by its name) replaced by
        its token, and the same for JSON lists of cells next to a JSON list header (sheet_rows' cells and header),
        and for a value column beside a column naming an ID column (sheet_cells' column_name and value)."""
        return mask_row(columns, values, self.mask)


def _json_list(v) -> list | None:
    if isinstance(v, str) and v[:1] == "[" and v[-1:] == "]":
        try:
            import json
            got = json.loads(v)
        except ValueError:
            return None
        return got if isinstance(got, list) else None
    return None


_LABEL_COLUMN = re.compile(r"(?:^|_|\b)(?:column(?:_name)?|name|field|label|key|header|attribute)$", re.IGNORECASE)
_VALUE_COLUMN = re.compile(r"^(?:value|val|cell|cell_value|text)$", re.IGNORECASE)


def mask_row(columns, values, mask) -> list:
    cols = [str(c) for c in columns]
    out = list(values)
    toks = [column_token(c) for c in cols]
    for i, v in enumerate(out):
        if i < len(toks) and toks[i]:
            out[i] = mask_value(toks[i], v if isinstance(v, str) else ("" if v is None else str(v)))
    # JSON lists of cells beside a JSON list header that names ID columns
    lists = {i: _json_list(v) for i, v in enumerate(out) if isinstance(v, str) and v[:1] == "["}
    heads = {i: {k: t for k, h in enumerate(lst) if (t := column_token(h))}
             for i, lst in lists.items() if lst is not None}
    heads = {i: t for i, t in heads.items() if t}
    if heads:
        import json
        idx = next(iter(heads.values()))
        for i, lst in lists.items():
            if lst is None or i in heads:
                continue
            new = [mask_value(idx.get(k), x) if isinstance(x, str) else x for k, x in enumerate(lst)]
            if new != lst:
                out[i] = json.dumps(new, ensure_ascii=False)
    # a value column beside a column that names an ID column
    label_cols = [i for i, c in enumerate(cols) if _LABEL_COLUMN.search(c)]
    value_cols = [i for i, c in enumerate(cols) if _VALUE_COLUMN.match(c)]
    if label_cols and value_cols:
        tok = next((t for i in label_cols if i < len(out) and (t := column_token(out[i]))), None)
        if tok:
            for i in value_cols:
                if i < len(out):
                    out[i] = mask_value(tok, out[i] if isinstance(out[i], str) else str(out[i]))
    return [mask(v) if isinstance(v, str) else v for v in out]

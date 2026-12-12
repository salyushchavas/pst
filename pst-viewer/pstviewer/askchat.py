"""Reading a message typed after an answer, before any AI: a file of the answer ("give me this in Excel", "pdf
please"), the format a question wants its answer in, and a short follow-up written out as a whole question
("and in 2023?" after "emails we sent to Rhea")."""

from __future__ import annotations

import re

FORMATS = ("xlsx", "csv", "pdf", "docx")
FORMAT_NAMES = {"xlsx": "Excel", "csv": "CSV", "pdf": "PDF", "docx": "Word"}
_WANTS = (
    ("csv", re.compile(r"(?i)\bcsv\b")),
    ("pdf", re.compile(r"(?i)\bpdf\b")),
    ("docx", re.compile(r"(?i)\b(?:docx?|word\s+(?:doc(?:ument)?|file|format)|ms\s*word)\b|"
                        r"\b(?:as|in|into|to)\s+(?:a\s+|an\s+)?word\b|\bword\s*$")),
    ("xlsx", re.compile(r"(?i)\b(?:excel|xlsx|xls|spreadsheet|work\s?book|sheet)\b")),
)
_FILE_WORD = re.compile(r"(?i)^(?:excel|xlsx|xls|spreadsheet|workbook|sheet|csv|pdf|docx?|word|document|ms)$")
_FILLER = frozenset("""
give me send download export save get make put turn convert it this that these those the answer table list results
result rows row data as an a in to into file format please pls plz can could you i want need would like now also of
all them with version copy same one for us here just same thing want wanted again too and same please thanks thank
same version format formatted type print printable open let have
""".split())
# A follow-up that leans on the question before it: short, or opening with a joining word.
_LEANS = re.compile(r"(?i)^\s*(?:and|also|plus|but|what about|how about|same|now|only|just|for|in|from|since|before|"
                    r"after|except|without|instead|then|or|with|excluding|including|between|during|this time)\b")
_PRONOUN = re.compile(r"(?i)\b(?:them|those|these|this person|that person|him|her|they|their|same|it)\b")


def wants(text: str) -> str | None:
    """The file format a message asks for (xlsx, csv, pdf, docx), or None."""
    for fmt, pattern in _WANTS:
        if pattern.search(text or ""):
            return fmt
    return None


def file_only(text: str) -> str | None:
    """The format when a message asks only for a file of the last answer ("give me this in csv", "as a PDF
    please"), else None."""
    fmt = wants(text)
    if not fmt:
        return None
    words = re.findall(r"[a-z0-9@.]+", (text or "").lower())
    return fmt if all(w in _FILLER or _FILE_WORD.match(w) for w in words) else None


_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# what may be left of "and to x@y.com?" or "what about x@y.com" once its address is taken out: nothing to add.
# A set of words, not a pattern: a repeated group inside a repeat took minutes on "x@y.com ?????????? x".
_JOINING = frozenset("and also plus but what how about same for to with now then the one ones email emails mail "
                     "mails person instead please pls".split())


def leans(text: str) -> bool:
    """A message that only makes sense with the question before it ("and in 2023?", "what about them")."""
    return bool(_LEANS.match(text or "") or _PRONOUN.search(text or ""))


def with_context(text: str, before: str, *, limit: int = 1000) -> str:
    """The question to ask for a follow-up: as typed when it stands on its own; the question before with its
    address swapped when the follow-up only names another one ("and to selma@x.test?"); else the question
    before with the follow-up added ("Emails we sent to Rhea in 2024 (follow-up: and in 2023?)")."""
    text = " ".join((text or "").split())
    before = " ".join((before or "").split())
    if not before:
        return text[:limit]
    words = re.findall(r"[A-Za-z0-9@.']+", text)
    if len(words) > 6 and not leans(text):
        return text[:limit]
    new_addr, old_addr = _ADDRESS.findall(text), _ADDRESS.findall(before)
    if len(new_addr) == 1 and len(set(a.lower() for a in old_addr)) == 1 \
            and new_addr[0].lower() != old_addr[0].lower():
        swapped = re.sub(re.escape(old_addr[0]), new_addr[0], before, flags=re.I)
        rest = re.findall(r"[a-z0-9]+", _ADDRESS.sub(" ", text).lower())
        if all(w in _JOINING for w in rest):
            return swapped[:limit]
        before = swapped
    room = max(100, limit - len(text) - 20)
    return f"{before[:room]} (follow-up: {text})"[:limit]

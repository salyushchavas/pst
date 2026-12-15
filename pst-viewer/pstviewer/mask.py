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
_GAP = rf"(?:[\s\u00a0\u202f:#=.\-(){_DASHES}]|\b(?:no|num|number|is|details?)\b|\([^)\n\d]{{0,20}}\)){{0,8}}"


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

# 13-19 digits in one run, or grouped like a card (4-4-4-x or Amex 4-6-5). Never right after "+" (a phone).
_CARD = re.compile(rf"(?<![\d+\-])(?:\d{{13,19}}|\d{{4}}([ .\u00a0\-{_DASHES}])\d{{4}}\1\d{{4}}\1\d{{1,7}}"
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


class Masker:
    """mask(text) replaces ID numbers with "[SSN]", "[DOB]" and so on. Irreversible; keeps no token map.
    Masking already-masked text changes nothing."""

    def mask(self, text: str) -> str:
        if not text or not any(c.isdigit() for c in text):
            return text
        out = _CARD.sub(_card, text)
        for token, pattern in _RULES:
            out = pattern.sub(f"\\g<label>\\g<gap>[{token}]", out)
        return _SSN_DASHED.sub("[SSN]", out)

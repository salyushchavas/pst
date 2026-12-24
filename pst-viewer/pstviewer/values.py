"""Deterministic value parsing shared by the SQL tool (workspace.run_sql) and, later, the Python sandbox.

Every function here is pure: the same input always gives the same output, nothing is logged, nothing is stored,
and nothing raises for a value it cannot read (it returns None). That is what lets SQL helpers such as num() or
iso_date() run over a million rows written by people, where most cells are clean and some are not.

Conventions (told to the AI in the schema text):
- num("$1,234.50") -> 1234.5; "(1,200)" and "1,200-" are negative; "1.234,5" (comma decimal) -> 1234.5; "12%" -> 12
  (the number as written; percent() gives 0.12); "120k" -> 120000, "2.5m"/"2.5 million" -> 2500000, "1bn" -> 1e9;
  "40 hrs" -> 40. Text that is not a single number ("about 12 or 13") -> None; find_num() takes the first number in
  free text.
- A ledger's "1,200.00 CR" or "1,200.00 DR" is 1200, the amount as written: which of the two is negative is not
  written, so no sign is guessed (ledger_mark() says which one it is). "cr" is crore only beside a rupee sign or code
  ("Rs 1.2 cr"). What two readings fit is None, never a guess: "500 cr", "Rs 1,200.00 CR", "\u20ac 1.200" (1200 or 1.2).
- currency("$1,500.00 CAD") -> "CAD": a code says more than a bare "$". "J$500" is a dollar this module does not know:
  no number and no currency, never another country's dollars.
- iso_date(text, order) -> "YYYY-MM-DD". A date needs its year. Numeric dates are month first ("03/11/2024" is
  March 11) unless the first part is over 12, the separator is a dot (11.03.2024: day first), or order is "dmy".
  Excel serial numbers are read only by excel_date(): a bare number is never guessed to be a date.
- name_key("KUMAR, Ravi K.") == name_key("Ravi Kumar"): the same key for the same name written another way
  (textutil.name_key), never a fuzzy match.
- regexp(pattern, text): Python's re, searched anywhere in the whole text. Patterns that can take exponential time are
  refused early (repeats inside repeats, alternatives inside repeats, backreferences), and a RegexClock puts a hard
  time limit on every search, because a running match cannot be interrupted by the code that started it and even
  ordinary patterns are quadratic on long text. (A pure function except for that clock, which only stops it.)"""

from __future__ import annotations

import json
import logging
import math
import re
import signal
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Sequence

from . import textutil

MAX_NUMBER_TEXT = 120           # longer text is not one number (num() returns None; find_num() searches it)
MAX_DATE_TEXT = 200
MAX_PATTERN = 500               # characters of a regular expression
MAX_UNBOUNDED_REPEATS = 4       # "*", "+", "{n,}" in one pattern: more can take polynomial time on long text
MAX_VARIABLE_REPEATS = 12       # any repeat of variable length ("?", "{0,3}" too): a long run of them is exponential

# ---------------------------------------------------------------------------------------------------------
# Numbers and money

_SYMBOLS = {"$": "$", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "RS": "INR", "RS.": "INR", "₩": "KRW", "₽": "RUB",
            "₺": "TRY", "CHF": "CHF"}
_CODES = frozenset(("USD", "EUR", "GBP", "JPY", "INR", "CAD", "AUD", "NZD", "CHF", "CNY", "RMB", "HKD", "SGD", "SEK",
                    "NOK", "DKK", "ZAR", "AED", "SAR", "MXN", "BRL", "KRW", "RUB", "TRY", "PLN", "ILS", "PHP", "MYR",
                    "THB", "IDR", "PKR", "BDT", "LKR", "NGN", "KES", "EGP", "QAR", "KWD", "CZK", "HUF", "TWD"))
# a dollar sign with its country before it: "US$", "CA$", "A$" and so on, or the whole code ("CAD$", "CAD $")
_DOLLAR_OF = {"US": "USD", "C": "CAD", "CA": "CAD", "A": "AUD", "AU": "AUD", "NZ": "NZD", "S": "SGD", "SG": "SGD", "HK": "HKD", "R": "BRL",
              "MX": "MXN", "NT": "TWD", **{c: c for c in _CODES}}
_SYMBOLS.update({k + sep + "$": code for k, code in _DOLLAR_OF.items() for sep in ("", " ")})
# currencies whose countries group thousands with a dot: "1.200" with one of them is 1200 there and 1.2 elsewhere
_DOT_GROUPS = frozenset(("EUR", "BRL", "TRY", "DKK", "IDR"))
_MULT = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "mm": 1_000_000, "mn": 1_000_000, "mil": 1_000_000,
         "million": 1_000_000, "b": 1_000_000_000, "bn": 1_000_000_000, "billion": 1_000_000_000,
         "lakh": 100_000, "lakhs": 100_000, "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000}
_MINUS = "\\-\u2212\u2013\u2012"            # for a character class: the hyphen escaped
# One number as people write it: optional sign or "(", an optional currency (symbol or code), the digits with
# their separators, an optional multiplier word, an optional "/-" (rupees, no paise), an optional currency or %, an
# optional "/hr" or "per month" unit or a ledger's CR or DR mark (in the unit group, so that a key made of these parts
# tells a credit from a debit), an optional trailing minus or ")". A bare "$" with a code after the amount is left out
# of the pre group: the code names the currency. Anchored; each part is a single bounded step, so matching is linear.
_CUR = r"(?:(?<![A-Za-z])[A-Za-z]{1,3}\s?\$|(?<![A-Za-z])Rs\.?|[$€£¥₹₩₽₺]|[A-Za-z]{3}(?![A-Za-z]))"
_MULTS = r"thousand|million|billion|lakhs?|crores?|mil|mm|mn|bn|[kKmMbB](?![A-Za-z])"
_RUPEE = r"(?:₹|(?:Rs|INR)(?![A-Za-z])\.?)"
_CODE_LATER = rf"(?=[^A-Za-z]{{1,45}}(?=[A-Za-z])(?:{_MULTS})?\s?(?:{'|'.join(sorted(_CODES))})(?![A-Za-z]))"
_ONE_NUMBER = re.compile(
    rf"^(?P<open>\()?\s?(?P<sign>[+{_MINUS}])?\s?"
    rf"(?:\${_CODE_LATER}|(?P<pre>(?P<rupees>{_RUPEE})|{_CUR})(?:\s?(?P<pre2>[$€£¥₹₩₽₺]))?)?\s?(?P<sign2>[+{_MINUS}(])?\s?"
    r"(?P<num>\d[\d,.'\u00a0\u202f ]{0,40}\d|\d|\.\d{1,20})"
    r"(?P<exp>[eE][+-]?\d{1,3})?"
    rf"\s?(?P<mult>{_MULTS}|cr(?=\s?{_RUPEE})|(?(rupees)cr(?![A-Za-z])|(?!)))?(?:/[-=])?(?P<shut>\))?"
    rf"\s?(?P<post>%|{_CUR})?"
    r"\s?(?P<unit>(?:/|\bper\s|\ba\s|\ban\s)\s?[A-Za-z]{1,12}\.?|[cd]r\b\.?)?"
    rf"\s?(?P<sign3>[{_MINUS}])?\s?(?P<close>\))?$", re.I)
_FIND_NUMBER = re.compile(rf"(?P<sign>(?<![\w)\]])[{_MINUS}])?(?P<cur>{_CUR}\s?)?(?P<n>(?:(?<![\w)\]])[{_MINUS}])?(?P<digits>\d[\d,.]{{0,30}})"
                          r"(?:\s?(?:k|m|bn|thousand|million|billion|lakhs?|crores?|cr)\b)?%?)", re.I)
_MARKED = re.compile(r"(?i)\d\D{0,8}[cd]r\.?\W?$")
_HOURS = re.compile(r"(?i)^(?P<n>[\d.,]+)\s?(?:h|hrs?|hours?)\.?$")
_DIGIT = re.compile(r"\d")
_CENTS = re.compile(r"[.,]\d{2}$")


_LAKHS = re.compile(r"[1-9]\d?(?:,\d{2})*,\d{3}")


def _digits(raw: str) -> str | None:
    """"1,234.50" -> "1234.50", "1.234,5" -> "1234.5", "1 234" -> "1234", "1,20,000.50" -> "120000.50"; None when the
    separators do not read as one number ("1,2,3"). No group of thousands starts with 0: "0,125" is a decimal comma."""
    if re.search(r"[\s'\u00a0\u202f]", raw):
        if not re.fullmatch(r"[1-9]\d{0,2}(?:[\s'\u00a0\u202f]\d{3})+(?:[.,]\d+)?", raw):
            return None                                   # "12 13" is two numbers, "1 234" is one
        raw = re.sub(r"[\s'\u00a0\u202f]", "", raw)
    s = raw
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        whole, _, frac = s.rpartition(dec)
        if not frac.isdigit() or not (re.fullmatch(r"[1-9]\d{0,2}(?:" + re.escape(thou) + r"\d{3})+", whole)
                                      or thou == "," and _LAKHS.fullmatch(whole)):
            return None
        return whole.replace(thou, "") + "." + frac
    if "," in s:
        if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", s) or _LAKHS.fullmatch(s):       # 1,234 / 12,34,567
            return s.replace(",", "")
        if s.count(",") == 1:
            return s.replace(",", ".")                    # 12,5: a decimal comma
        return None
    if s.count(".") > 1:
        return s.replace(".", "") if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", s) else None
    return s


def _plain(v: float) -> int | float:
    if math.isfinite(v) and v == int(v) and abs(v) < 2 ** 63:
        return int(v)
    return v


def _code(written: str | None) -> str | None:
    """The currency a sign or a code names ("CA$" -> "CAD", "eur" -> "EUR", "$" -> "$"); None for one not known."""
    w = " ".join((written or "").split()).upper()
    return _SYMBOLS.get(w) or (w if w in _CODES else None)


def _number_parts(text: str) -> tuple[int | float, str | None, bool] | None:
    """(value, currency or None, is_percent) of one written number, or None."""
    s = " ".join(str(text).split())
    if len(s) > MAX_NUMBER_TEXT or not _DIGIT.search(s):
        return None
    m = _ONE_NUMBER.match(s)
    if not m:
        return None
    g = m.groupdict()
    if bool(g["open"]) + (g["sign2"] == "(") != bool(g["shut"]) + bool(g["close"]):
        return None
    said = [_code(part) for part in (g["pre"], g["pre2"], g["post"]) if part and part != "%"]
    if None in said:
        return None                         # three letters that are not a currency: a word, not a number
    named = {c for c in said if c != "$"}
    if len(named) > 1:
        return None                         # "US$500 CAD": which one it is in is not known
    cur = next(iter(named), said[0] if said else None)
    digits = _digits(g["num"])
    if digits is None or not _one_reading(g, cur):
        return None
    try:
        value = float(digits + (g["exp"] or ""))
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    if g["mult"]:
        value *= _MULT[g["mult"].lower()]
    negative = bool(g["open"]) or bool(g["sign"] and g["sign"] != "+") or \
        bool(g["sign2"] and g["sign2"] != "+") or bool(g["sign3"])
    if negative:
        value = -value
    # a whole number stays an int ("40.00" is 40); 12.5 stays a float
    return _plain(value), cur, g["post"] == "%"


def _one_reading(g: dict, cur: str | None) -> bool:
    """False for an amount that two readings fit, a thousand or ten million times apart: "€ 1.200", and "cr" where it
    may be a credit mark or crore. A ledger writes its credits to the cent ("1,200.00 CR"), "500 cr" may be either, and
    with rupees thousands ("Rs 1,200 CR") or hundreds to the paisa ("Rs 500.00 Cr") are either too."""
    num, mult, mark = g["num"], (g["mult"] or "").lower(), (g["unit"] or "").lower().rstrip(".")
    if cur in _DOT_GROUPS and not mult and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", num):
        return False
    if mult == "cr":
        cents = bool(_CENTS.search(num))
        return len(re.sub(r"\D", "", num)) < (5 if cents else 4) or "." in num and not cents
    if mark in ("cr", "dr") and mult:
        return False
    return mark != "cr" or bool(_CENTS.search(num))


def ledger_mark(v) -> str | None:
    """"CR" or "DR" when an amount carries that mark of a ledger ("1,200.00 CR"), else None. to_number() reads both as the
    amount written, so a column that holds both is no sum before the two are kept apart (one of them taken off)."""
    if v is None or isinstance(v, (int, float, bytes)):
        return None
    s = " ".join(str(v).split())
    if not _MARKED.search(s) or _number_parts(s) is None:
        return None
    unit = (_ONE_NUMBER.match(s).group("unit") or "").upper().rstrip(".")
    return unit if unit in ("CR", "DR") else None


def to_number(v) -> int | float | None:
    """One number written in any common way (see the module notes); a number stays itself; None otherwise."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v if not isinstance(v, float) or math.isfinite(v) else None
    if isinstance(v, bytes):
        return None
    if not _DIGIT.search(str(v)):
        return None                                            # most cells are words
    parts = _number_parts(str(v))
    if not parts and _TRAILING_PERIOD.search(str(v)):          # "$85 hourly", "4,000 monthly": the rate's word after it
        parts = _number_parts(_TRAILING_PERIOD.sub("", str(v)))
    if not parts and (m := _HOURS.match(str(v).strip())):      # "40 hrs": the one unit people write into a number's cell
        parts = _number_parts(m.group("n"))
    return parts[0] if parts else None


def percent(v) -> float | None:
    """"12%" or "12 %" -> 0.12; a plain number is a fraction already (0.12 -> 0.12)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if math.isfinite(v) else None
    parts = _number_parts(str(v)) if v is not None and not isinstance(v, bytes) else None
    if parts is None:
        return None
    return parts[0] / 100 if parts[2] else float(parts[0])


def currency(v) -> str | None:
    """The currency a written amount names: "USD", "EUR", "INR" ... or "$" when only a dollar sign says it."""
    if v is None or isinstance(v, (int, float, bytes)):
        return None
    s = " ".join(str(v).split())
    if len(s) > MAX_NUMBER_TEXT:
        return None
    parts = _number_parts(s)
    if parts is not None:
        return parts[1]
    for m in re.finditer(_CUR, s):
        code = _code(m.group(0))
        if code is None and m.group(0).endswith("$"):
            if not re.search(r"\s\$", m.group(0)):
                return None                     # "J$500": a dollar this module does not know
            code = "$"                          # "due $500": a word before the sign
        after = _AMOUNT_CODE.match(s, m.end()) if code else None
        if after and after.group(1) in _CODES and after.group(1) != code:
            return after.group(1) if code == "$" else None          # "due $1,500.00 CAD"; "US$500 CAD" is not known
        if code:
            return code
    return None


_AMOUNT_CODE = re.compile(rf"\s?\(?\d[\d,.]{{0,30}}\)?\s?(?:{_MULTS})?\s?([A-Z]{{3}})(?![A-Za-z]|\s?\d)")
_PERIODS = {"hour": ("h", "hr", "hrs", "hour", "hours", "hourly"), "day": ("d", "day", "days", "daily"),
            "week": ("w", "wk", "wks", "week", "weeks", "weekly"), "fortnight": ("fortnight", "fortnightly"),
            "month": ("m", "mo", "mos", "mth", "month", "months", "monthly"),
            "year": ("y", "yr", "yrs", "year", "years", "yearly", "annual", "annually", "annum", "a", "pa")}
_PERIOD_OF = {w: p for p, ws in _PERIODS.items() for w in ws}
_PER_RE = re.compile(r"(?i)(?:/\s*|\bper\s+|\ban?\s+|\bp\.?\s?)(" + "|".join(
    sorted({w for ws in _PERIODS.values() for w in ws if len(w) > 1 or w in "hdwmya"}, key=len, reverse=True))
    + r")\b\.?|\b(hourly|daily|weekly|fortnightly|monthly|yearly|annually|per\s+annum)\b")
_TRAILING_PERIOD = re.compile(r"(?i)\s*(?:hourly|daily|weekly|fortnightly|monthly|yearly|annually|per\s+annum)\s*$")


def per(v) -> str | None:
    """The period a written rate is per: "hour", "day", "week", "fortnight", "month" or "year" ("$90/hr" -> "hour",
    "$110K/PA" -> "year", "Rs 50,000 per month" -> "month", "$85 hourly" -> "hour"); None when the text names
    none. Rates are compared or summed only within one per() (and one currency()): $90 an hour and $120,000 a
    year are no two amounts of one kind."""
    if v is None or isinstance(v, (int, float, bytes)):
        return None
    s = " ".join(str(v).split())
    if not s or len(s) > MAX_NUMBER_TEXT:
        return None
    m = _PER_RE.search(s)
    if not m:
        return None
    word = (m.group(1) or m.group(2) or "").casefold().rstrip(".")
    if word.startswith("per") and "annum" in word:
        return "year"
    return _PERIOD_OF.get(word)


def find_number(v) -> int | float | None:
    """The first number written anywhere in the text ("Total due: $4,200 by Friday" -> 4200), with its minus ("refund
    of -$40" -> -40; a dash inside a word, "INV-001", is none). Text that is one number is read as to_number reads it, so
    "(1,200.00)" is negative; brackets inside a sentence may be only brackets."""
    if v is None or isinstance(v, bytes):
        return None
    whole = to_number(v)
    if whole is not None or isinstance(v, (int, float)) or not _DIGIT.search(str(v)):
        return whole
    for m in _FIND_NUMBER.finditer(str(v)):            # the whole text: a number past any cut would be missed
        sign = m.group("sign") or ""
        # "due 4,200": the word is not a currency, the number is; "500 cr": the digits, when its word can be two things
        for text in (m.group(0), sign + m.group("n"), sign + m.group("digits")):
            n = to_number(text.strip().rstrip(".,"))
            if n is not None:
                return n
    return None


def plain_number(x) -> str:
    """A number as the chat and the files show it: 27.189999999999998 (a sum's float noise) as "27.19", an endless
    fraction rounded once ("0.333333", "10.333333", six significant digits when it is smaller), a decimal with an end kept
    whole ("51.50735091"), a whole one without a point. Text stays itself, None is ""."""
    if x is None or isinstance(x, (str, bool, int)):
        return "" if x is None else str(x)
    if not isinstance(x, float) or not math.isfinite(x):
        return str(x)
    written = repr(x)
    if len(written) < 16 and "e" not in written and x:              # as people write them: nothing to round
        return written.removesuffix(".0")
    whole = len(str(int(abs(x))))
    shown = f"{x:.15g}"                                              # what a float holds for certain (and Excel keeps)
    if len(re.sub(r"\D", "", shown.partition("e")[0]).lstrip("0")) >= 14 and len(written) > 16:
        # still going: no float noise but an endless fraction
        shown = f"{x:.6g}" if abs(x) < 0.1 else f"{x:.{max(0, min(6, 15 - whole))}f}"
    if "e" in shown:
        shown = format(Decimal(shown), "f")
    if "." in shown:
        shown = shown.rstrip("0").rstrip(".")
    return "0" if shown == "-0" else shown


# ---------------------------------------------------------------------------------------------------------
# Rows that total the others

_TOTAL_WORDS = re.compile(r"(?i)\b(?:sub|grand)?[-\s]?tota(?:l|ls|al|le|is|les)\b|\b(?:sum|summe|suma|somme|gesamt\w*|overall|average|avg|mean)\b|итого|合计|总计|合計")
_TOTAL_HINTS = ("tota", "sum", "som", "overall", "average", "avg", "mean", "gesamt", "итого", "合计", "总计", "合計")     # any of its words holds one
_ONLY_TOTAL = re.compile(r"(?i)\W*(?:(?:sub|grand)[-\s]?)?(?:totals?|sum|overall|average|avg|mean)\W*(?:\([^()]{0,20}\))?")

_TOTAL_OF = re.compile(r"(?i)\W*(?:(?:sub|grand)[-\s]?)?totals?\s+(?:for|of|de|f[üu]r|pour|per|di)\s")


class TotalRows:
    """Which rows of a table total its other rows ("Total", "Contoso Total", "Gesamt", a row with no name), so that no sum
    adds them again and no chart draws them beside their parts. Told by arithmetic: a row's numbers are the sums of
    the rows above it, of those since the last total, or of all the others. A word ("Total") makes the sum enough; without
    one the row must be the first or the last, and its sum no chance (see _surely). A row called a total that adds up to
    nothing here is a row. add() each row in the table's order, then done(): {row number from 0: "total", or "named" (called
    a total, adds up to nothing) or "equal" (the sum of the others, which may be chance): the last two are only said}, and
    names has what each of them is called. Nothing but running sums and the rows in doubt is held."""

    def __init__(self) -> None:
        self.n = 0
        self.found: dict[int, str] = {}
        self.names: dict[int, str] = {}
        self._rows = 0
        self._since: list[list] = []                      # per number column: [sum, how many] of the rows since the last total
        self._before: list[list] = []                     # ... of the rows before it
        self._subs: list[list] = []                       # ... of the totals since a total of totals
        self._blank: dict[int, int] = {}                  # text column -> rows that leave it blank
        self._doubt: list[tuple[int, list, Sequence[str]]] = []      # rows called a total whose sum is not known yet
        self._first: tuple[int, list, Sequence[str]] | None = None
        self._last: tuple[int, list, Sequence[str]] | None = None

    def add(self, numbers: Sequence, texts: Sequence[str]) -> None:
        """One row: its numbers (None: none) and the words of its other columns ("": blank), in the table's column order."""
        at, self.n = self.n, self.n + 1
        nums = [x if isinstance(x, (int, float)) and -1e300 < x < 1e300 and x is not True and x is not False else None for x in numbers]
        if nums.count(None) == len(nums):
            return
        words = "\n".join(texts)
        low = words.lower()
        if any(h in low for h in _TOTAL_HINTS) and _TOTAL_WORDS.search(low):
            cells = [t for t in texts if len(t) <= 160 and _TOTAL_WORDS.search(t)]
            if cells:
                # "Total Logistics" after one row of its amount is a company, "Total for Contoso" is not
                least = 1 if self._only(texts) or any(_TOTAL_OF.match(t) for t in cells) else 2
                hit = next((p for p in (self._since, self._above(), self._subs) if self._sums(nums, p, least)), None)
                self.names[at] = self._name(cells)
                if hit is None:
                    self._doubt.append((at, nums, texts))
                else:
                    self._total(at, nums, hit is self._subs)
                return
        elif not words.strip() and (self._sums(nums, self._since, 2, True) or self._sums(nums, self._above(), 2, True)):
            self.names[at] = self._name(texts)
            self._total(at, nums, False)
            return
        self._put(self._since, nums)
        self._rows += 1
        if "" in texts:
            for k, t in enumerate(texts):
                if not t:
                    self._blank[k] = self._blank.get(k, 0) + 1
        self._last = (at, nums, texts)
        self._first = self._first or self._last

    def done(self) -> dict[int, str]:
        above = self._above()
        for at, nums, texts in self._doubt:
            only = self._only(texts)
            if self._sums(nums, above, 1 if only else 2):
                self.found[at] = "total"
            elif only and len(self._doubt) <= self._rows:         # else the word is a kind of row here, not a row of totals
                self.found[at] = "named"
        if "total" not in self.found.values():
            for at, nums, texts in [e for e in (self._last, self._first) if e]:
                if not any(t.strip() for t in texts) or any(to_month(t) or to_year(t) for t in texts if t):
                    continue                              # a month's amount is a record, whatever it equals
                rest = [[p[0] - (x or 0), p[1] - (x is not None)] for p, x in zip(above, nums, strict=False)]
                if self._sums(nums, rest, 2, True):
                    sure = self._surely(nums, texts, rest)
                    if sure or max(abs(x) for x in nums if x is not None) >= 10:
                        self.found[at], self.names[at] = "total" if sure else "equal", self._name(texts)
                    break
        return dict(sorted(self.found.items()))

    def _above(self) -> list[list]:
        """The sums of every row so far that is no total."""
        return [[a[0] + b[0], a[1] + b[1]] for a, b in zip(self._before, self._since, strict=True)] if self._before else self._since

    def _total(self, at: int, nums: list, of_totals: bool) -> None:
        self.found[at] = "total"
        self._before = [list(p) for p in self._above()]
        self._since = [[0.0, 0] for _ in self._before]
        if of_totals:
            self._subs = []
        self._put(self._subs, nums)

    @staticmethod
    def _only(texts: Sequence[str]) -> bool:
        return any(_ONLY_TOTAL.fullmatch(t.strip()) for t in texts if t)

    @staticmethod
    def _name(texts: Sequence[str]) -> str:
        return next((" ".join(t.split()) for t in texts if t.strip()), "(blank)")

    @staticmethod
    def _put(sums: list, nums: list) -> None:
        while len(sums) < len(nums):
            sums.append([0.0, 0])
        for p, x in zip(sums, nums, strict=False):
            if x is not None:
                p[0] += x
                p[1] += 1

    @staticmethod
    def _sums(nums: list, of: list, least: int, strict: bool = False) -> bool:
        """The row's numbers are the sums of these rows (at least `least` of them): most of its columns, or with strict every one, to the
        last digit and not only zeros. Without strict an average counts too, and a sum may be off by its rows' rounding."""
        hits = misses = 0
        for x, (total, n) in zip(nums, of, strict=False):
            if x is None:
                continue
            if n < least or strict and not x:
                misses += 1
                continue
            slack = 1e-9 * abs(total) + 1e-6
            if not strict:
                slack = max(slack, min(0.0051 * n, 1e-4 * abs(total)))
            if abs(x - total) <= slack or not strict and n > 1 and abs(x - total / n) <= 0.0051:
                hits += 1
            else:
                misses += 1
        return hits > 0 and (not misses if strict else hits >= misses)

    def _surely(self, nums: list, texts: Sequence[str], rest: list) -> bool:
        """More than chance (100 + 200 = 300, 1 + 2 = 3): a sum of three digits or more in a row that leaves blank a column of
        words the others fill, or in two columns at once; or one of four digits over three or more rows."""
        shown = [(len(plain_number(float(abs(x))).replace(".", "").strip("0")), p[1]) for x, p in zip(nums, rest, strict=False) if x is not None]
        digits, rows = max(shown)
        blank = any(self._blank.get(k, 0) - 1 <= 0.1 * (self._rows - 1) for k, t in enumerate(texts) if not t)
        return digits >= 3 and (blank or len(shown) > 1) or digits >= 4 and rows >= 3


# ---------------------------------------------------------------------------------------------------------
# Dates

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                          "dec"), 1)}       # by the first three letters, which are unique
_MON = r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|" \
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_WEEKDAY = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]{0,6}\.?,?\s)?"
_TIME = r"(?:[ T,]{1,2}(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2})(?:\.\d{1,9})?)?\s?(?P<ap>[ap]\.?m\.?)?" \
        r"(?:\s?(?:z|utc|gmt|[+-]\d{2}:?\d{2}|[a-z]{2,5}))?)?"
_DATE_FORMS = [
    re.compile(r"^(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})" + _TIME + r"$", re.I),
    re.compile(r"^(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})$"),
    re.compile(r"^" + _WEEKDAY + r"(?P<a>\d{1,2})(?P<sep>[-/.])(?P<b>\d{1,2})(?P=sep)(?P<y>\d{4}|\d{2})" + _TIME + r"$",
               re.I),
    re.compile(r"^" + _WEEKDAY + _MON + r"[\s-]?(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,\s?|[\s-])(?P<y>\d{4}|'?\d{2})" + _TIME + r"$",
               re.I),
    re.compile(r"^" + _WEEKDAY + r"(?P<d>\d{1,2})(?:st|nd|rd|th)?[\s-]?(?:of\s)?" + _MON + r",?[\s-]?(?P<y>\d{4}|'?\d{2})"
               + _TIME + r"$", re.I),
]
_MONTH_FORMS = [
    re.compile(r"^(?P<y>\d{4})[-/.](?P<m>\d{1,2})$"),
    re.compile(r"^(?P<m>\d{1,2})[-/.](?P<y>\d{4})$"),
    re.compile(r"^" + _MON + r",?[\s\-']{0,2}(?P<y>\d{4}|\d{2})$", re.I),
]


def _year(raw: str) -> int:
    y = int(raw.lstrip("'"))
    return y if y >= 100 else (2000 + y if y < 70 else 1900 + y)


def _parse_day(s: str, order: str) -> tuple[date, tuple[int, int, int] | None] | None:
    for i, rx in enumerate(_DATE_FORMS):
        m = rx.match(s)
        if not m:
            continue
        g = m.groupdict()
        if i in (0, 1):
            y, mo, d = int(g["y"]), int(g["m"]), int(g["d"])
        elif i == 2:
            a, b, y = int(g["a"]), int(g["b"]), _year(g["y"])
            day_first = order == "dmy" or (order != "mdy" and (a > 12 or (g["sep"] == "." and b <= 12)))
            if order != "dmy" and b > 12 and a <= 12:
                day_first = False
            mo, d = (b, a) if day_first else (a, b)
        else:
            y, mo, d = _year(g["y"]), _MONTHS[g["mon"].lower()[:3]], int(g["d"])
        try:
            day = date(y, mo, d)
        except ValueError:
            return None
        hms = None
        if g.get("h") is not None:
            h, mi, sec = int(g["h"]), int(g["mi"]), int(g["s"] or 0)
            ap = (g.get("ap") or "").lower().replace(".", "")
            if ap == "pm" and h < 12:
                h += 12
            elif ap == "am" and h == 12:
                h = 0
            if h > 23 or mi > 59 or sec > 59:
                return None
            hms = (h, mi, sec)
        return day, hms
    return None


def _text(v) -> str | None:
    if v is None or isinstance(v, (bytes, bool)):
        return None
    s = " ".join(str(v).split()).strip(" ,;")
    return s if s and len(s) <= MAX_DATE_TEXT else None


def to_date(v, order: str = "") -> str | None:
    """"YYYY-MM-DD" of a written day (module notes), or None. order: "" (month first unless it cannot be),
    "mdy" or "dmy"."""
    if isinstance(v, int) and not isinstance(v, bool) and 10_000_101 <= v <= 99_991_231:
        v = str(v)                                    # 20240311
    s = _text(v)
    if s is None:
        return None
    got = _parse_day(s, (order or "").lower())
    return got[0].isoformat() if got else None


def to_datetime(v, order: str = "") -> str | None:
    """"YYYY-MM-DDTHH:MM:SS" (the time as written, no zone conversion); a day without a time is at 00:00:00."""
    s = _text(v)
    if s is None:
        return None
    got = _parse_day(s, (order or "").lower())
    if not got:
        return None
    day, hms = got
    h, mi, sec = hms or (0, 0, 0)
    return datetime(day.year, day.month, day.day, h, mi, sec).isoformat()


def to_month(v, order: str = "") -> str | None:
    """"YYYY-MM" of a written day or month ("March 2024", "2024-03", "03/2024", "3/11/2024")."""
    day = to_date(v, order)
    if day:
        return day[:7]
    s = _text(v)
    if s is None:
        return None
    for rx in _MONTH_FORMS:
        m = rx.match(s)
        if m:
            g = m.groupdict()
            mo = int(g["m"]) if g.get("m") else _MONTHS[g["mon"].lower()[:3]]
            y = _year(g["y"])
            if 1 <= mo <= 12 and 1 <= y <= 9999:
                return f"{y:04d}-{mo:02d}"
    return None


def to_year(v, order: str = "") -> int | None:
    month = to_month(v, order)
    if month:
        return int(month[:4])
    if isinstance(v, int) and not isinstance(v, bool) and 1000 <= v <= 9999:
        return v
    s = _text(v)
    return int(s) if s and re.fullmatch(r"\d{4}", s) else None


def excel_date(v) -> str | None:
    """An Excel day serial (1900 system, 1 = 1900-01-01, the leap-year bug kept) as "YYYY-MM-DD"."""
    n = to_number(v)
    if n is None or not 1 <= n < 2_958_466:
        return None
    n = int(n)
    return (date(1899, 12, 31) + timedelta(days=n - (1 if n > 59 else 0))).isoformat()


def days_between(a, b) -> int | None:
    """Days from a to b (both written days; b - a)."""
    da, db = to_date(a), to_date(b)
    if not da or not db:
        return None
    return (date.fromisoformat(db) - date.fromisoformat(da)).days


# ---------------------------------------------------------------------------------------------------------
# Names, addresses, text

def name_key(v) -> str | None:
    """The same key for "Ravi Kumar", "KUMAR, RAVI" and "Ravi K. Kumar"; None when it is not a name."""
    if v is None or isinstance(v, (bytes, int, float)):
        return None
    key = textutil.name_key(str(v)[:300])
    return key or None


# ---------------------------------------------------------------------------------------------------------
# Two written values compared

ERRORS = frozenset({"#ref!", "#n/a", "#value!", "#name?", "#div/0!", "#num!", "#null!", "#getting_data", "#spill!", "#calc!"})
_DOLLARS = frozenset({"USD", "CAD", "AUD", "NZD", "SGD", "HKD"})
_WITH_UNIT = re.compile(r"^(?P<n>.*\d\)?)\s?(?P<unit>[^\W\d_][^\d]{0,24})$")
_LEGAL_FORMS = frozenset({"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "pvt", "private", "plc", "gmbh", "llp",
                         "lp", "pllc", "pte", "ag", "bv", "sa", "srl", "pty"})
_EXACT_DIGITS = 15              # more digits than a float (and Excel) holds exactly: a number that names something, compared as it is written


def _amount(s: str) -> tuple[Decimal, str | None, str | None, bool] | None:
    """(number, currency, unit, is_percent) of a written amount; None for text, and for a number that names something: one with a
    leading zero or more than 15 digits."""
    digits = re.sub(r"\D", "", s)
    if not digits or len(digits) > _EXACT_DIGITS or re.search(r"(?<![\d.,])0\d", s):
        return None
    unit, parts = per(s) or ledger_mark(s), None
    if unit in ("CR", "DR"):
        parts = _number_parts(s)
        return Decimal(repr(parts[0])) if isinstance(parts[0], float) else Decimal(parts[0]), parts[1], unit, parts[2]
    if unit:
        s_ = _PER_RE.sub(" ", s, count=1)
        parts = _number_parts(" ".join(s_.split()))
    if parts is None:
        unit, parts = None, _number_parts(s)
    if parts is None and (m := _WITH_UNIT.match(s)):
        word = " ".join(m.group("unit").casefold().rstrip(".").split())
        unit, parts = _PERIOD_OF.get(word, word), _number_parts(m.group("n"))
    if parts is None:
        return None
    return Decimal(repr(parts[0])) if isinstance(parts[0], float) else Decimal(parts[0]), parts[1], unit, parts[2]


def _said_alike(a: str | None, b: str | None) -> bool | None:
    """Two currencies or units: the same, None when only one of them is written, False when they differ."""
    if a == b:
        return True
    if a is None or b is None:
        return None
    if "$" in (a, b) and {a, b} <= _DOLLARS | {"$"}:
        return True if "USD" in (a, b) else None          # "$60" and "CAD 60": only one writing says whose dollars
    return False


def is_error(v) -> bool:
    """A cell that holds the error of a formula, not a value ("#REF!")."""
    return str(v or "").strip().casefold() in ERRORS


def compare(a, b) -> str:
    """Two written values: "same" (one value, however it is written: 60 and 60.00, 03/04/2024 and 2024-03-04), "form" (one value of
    which only one writing says all: $30 and 30, $75/hr and $75, "Kumar, Ravi" and "Ravi Kumar"), else "other". A number that names
    something is compared as written: 00123 is not 123, and two 17-digit numbers that differ in their last digit differ. A currency, a
    unit, a sign and a percent are part of the value. Never "same" for being alike: Active and Inactive are 86% the same letters."""
    x, y = (" ".join(unicodedata.normalize("NFKC", str(v if v is not None else "")).split()) for v in (a, b))
    if x.casefold() == y.casefold():
        return "same"
    if not x or not y or is_error(x) or is_error(y):
        return "other"
    p, q = _amount(x), _amount(y)
    if p and q:
        if p[3] != q[3]:                # "5%" and "0.05"; never "5%" and "5"
            pct, other = (p, q) if p[3] else (q, p)
            return "form" if pct[0] / 100 == other[0] and other[1] is None and other[2] is None else "other"
        if p[0] != q[0]:
            return "other"
        said = {_said_alike(p[1], q[1]), _said_alike(p[2], q[2])}
        return "other" if False in said else "form" if None in said else "same"
    if p or q:
        return "other"
    if re.search(r"\d", x) and re.search(r"\d", y):
        dx, dy = to_datetime(x), to_datetime(y)
        if dx and dy:
            return "same" if dx == dy else "form" if dx[:10] == dy[:10] and (dx.endswith("00:00:00") or dy.endswith("00:00:00")) else "other"
    if re.search(r"\d", x + y):
        return "other"
    # words: a comma, a dot or an apostrophe is no part of them; "+", "#", "/" and a dash at an end are ("A+", "C#")
    bare = [" ".join(re.sub(r"[.,;:'\"’`´]+", " ", t.casefold()).split()) for t in (x, y)]
    if bare[0] == bare[1] or bare[0].replace(" ", "") == bare[1].replace(" ", ""):
        return "same"
    if "," in x + y and sorted(bare[0].split()) == sorted(bare[1].split()):
        return "form"                   # "Kumar, Ravi"
    short, long = sorted((t.split() for t in bare), key=len)
    if short and long[:len(short)] == short and set(long[len(short):]) <= _LEGAL_FORMS:
        return "form"                   # "Contoso" and "Contoso Inc."; never "Contoso Inc." and "Contoso LLC"
    return "other"


def norm(v) -> str | None:
    """Casefolded, accents removed, spaces collapsed, punctuation trimmed at the ends (for grouping and joins)."""
    if v is None or isinstance(v, bytes):
        return None
    return textutil.norm(str(v))


def loose(v) -> str | None:
    """norm() without any character that is not a letter or digit ("Contoso, Inc." -> "contosoinc")."""
    if v is None or isinstance(v, bytes):
        return None
    return textutil.loose(str(v))


def email_of(v) -> str | None:
    """The first email address in the text, lowercased."""
    if v is None or isinstance(v, (bytes, int, float)):
        return None
    found = textutil.emails_in(str(v)[:100_000])
    return found[0] if found else None


def domain_of(v) -> str | None:
    """The domain of the first email address in the text ("ravi@northwind.example" -> "northwind.example")."""
    e = email_of(v)
    return e.rsplit("@", 1)[1] if e else None


def phone_key(v) -> str | None:
    """A phone number as digits with its country code ("(214) 555-0142" -> "+12145550142")."""
    if v is None or isinstance(v, bytes):
        return None
    return textutil.norm_phone(str(v)[:100])


# ---------------------------------------------------------------------------------------------------------
# Regular expressions

class PatternError(ValueError):
    """A regular expression that is refused (too long, unsafe, or not valid)."""


class RegexTimeout(Exception):
    """A RegexClock's time ran out (or its owner asked to stop) while a regular expression was searching."""

    def __init__(self, reason: str = "time"):
        super().__init__("the time limit ran out while a regular expression was searching" if reason == "time"
                         else "stopped while a regular expression was searching")
        self.reason = reason            # "time" | "stop"


try:                                   # the parser re itself uses (3.11+: re._parser; 3.10: sre_parse)
    from re import _parser as _sre_parse          # type: ignore[attr-defined]
    from re import _constants as _sre_c           # type: ignore[attr-defined]
except ImportError:                                # pragma: no cover - Python 3.10
    import sre_constants as _sre_c                 # type: ignore[no-redef]
    import sre_parse as _sre_parse                 # type: ignore[no-redef]

_REPEATS = {_sre_c.MAX_REPEAT, _sre_c.MIN_REPEAT}
_POSSESSIVE = getattr(_sre_c, "POSSESSIVE_REPEAT", None)       # 3.11+
_ATOMIC = getattr(_sre_c, "ATOMIC_GROUP", None)
_UNBOUNDED = _sre_c.MAXREPEAT


def _walk(items, inside_repeat: bool, counts: dict) -> None:
    """Refuse a pattern that can backtrack exponentially: inside any repeat that can match more than once (whatever
    its upper bound: "(\\w+\\s?){1,10}" is as bad as "(\\w+\\s?)*"), a part of variable length ("+", "*", "?",
    "{1,3}") or a choice of alternatives; and backreferences. A fixed count inside a repeat is fine ("(\\d{3},)*").
    Atomic groups and possessive repeats are walked with the same rules: they stop the pattern AROUND them from
    backtracking into them ("(?>a+)+b" is fine), but what is inside still backtracks while it is matched
    ("(?>(a+)+b)" is as exponential as "(a+)+b"). A possessive repeat is a greedy repeat inside an atomic group:
    its iterations are not retried once it has its minimum, so only a minimum over one makes its inside a repeat
    that can backtrack. This only refuses the worst patterns early, with a clear message: even a plain "\\w+@" is
    quadratic on long text, which is what RegexClock's hard deadline is for."""
    for op, av in items:
        if op in _REPEATS or (op is not None and op == _POSSESSIVE):
            lo, hi, sub = av
            if hi == _UNBOUNDED:
                counts["unbounded"] += 1
            if lo != hi:
                counts["variable"] += 1
                if inside_repeat:
                    raise PatternError("repeats inside repeats are not allowed (they can take for ever); "
                                       "use a character class or a fixed count inside the repeat")
            again = hi > 1 if op in _REPEATS else lo > 1
            _walk(sub, inside_repeat or again, counts)
        elif op is not None and op == _ATOMIC:
            _walk(av, False, counts)            # a fresh start: the repeat around it cannot backtrack into it
        elif op == _sre_c.BRANCH:
            if inside_repeat:
                raise PatternError("a choice of alternatives inside a repeat is not allowed (it can take for ever)")
            for alt in av[1]:
                _walk(alt, inside_repeat, counts)
        elif op == _sre_c.SUBPATTERN:
            _walk(av[-1], inside_repeat, counts)
        elif op in (_sre_c.GROUPREF, _sre_c.GROUPREF_EXISTS):
            raise PatternError("backreferences are not allowed")
        elif op in (_sre_c.ASSERT, _sre_c.ASSERT_NOT):
            _walk(av[1], inside_repeat, counts)


def compile_pattern(pattern: str, flags: str = "") -> re.Pattern:
    """A checked, compiled pattern (raises PatternError). flags: any of "i" (ignore case), "s" (dot matches new
    lines), "m" (^ and $ at every line)."""
    return _checked(pattern, flags)[0]


@lru_cache(maxsize=256)
def _checked(pattern: str, flags: str = "") -> tuple[re.Pattern, int]:
    """(the compiled pattern, how many parts of variable length it has: what bounds its backtracking)."""
    if not isinstance(pattern, str) or not pattern:
        raise PatternError("the pattern is empty")
    if len(pattern) > MAX_PATTERN:
        raise PatternError(f"the pattern is longer than {MAX_PATTERN} characters")
    f = 0
    for ch in (flags or "").lower():
        f |= {"i": re.I, "s": re.S, "m": re.M}.get(ch, 0)
    try:
        tree = _sre_parse.parse(pattern, f)
    except (re.error, OverflowError, RecursionError) as exc:
        raise PatternError(f"the pattern is not valid ({exc})") from None
    counts = {"unbounded": 0, "variable": 0}
    _walk(list(tree), False, counts)
    if counts["unbounded"] > MAX_UNBOUNDED_REPEATS:
        raise PatternError(f"the pattern has more than {MAX_UNBOUNDED_REPEATS} open-ended repeats")
    if counts["variable"] > MAX_VARIABLE_REPEATS:
        raise PatternError(f"the pattern has more than {MAX_VARIABLE_REPEATS} repeats or optional parts")
    try:
        return re.compile(pattern, f), counts["variable"]
    except (re.error, OverflowError, RecursionError) as exc:
        raise PatternError(f"the pattern is not valid ({exc})") from None


INLINE_WORK = 20_000_000        # a search whose worst case is below this many steps runs without the helper


def _quick(n_variable: int, length: int) -> bool:
    """True when a checked pattern cannot take long on text this long: with no part repeated inside another, its
    backtracking is at most about length ** (variable parts + 1) steps (a plain word: linear)."""
    return n_variable == 0 or (length + 1) ** (n_variable + 1) <= INLINE_WORK


def _subject(text) -> str | None:
    """The text a search looks at: all of it (a search said to look "anywhere" never stops at a cut). The time a
    search takes is bounded by the RegexClock, and in SQL a value is at most workspace.MAX_VALUE_BYTES long."""
    if text is None or isinstance(text, bytes):
        return None
    return text if type(text) is str else str(text)


def _apply(op: str, pat: re.Pattern, s: str, group):
    """One search, as regexp / regex_find / regex_count define it (the part a RegexClock bounds in time)."""
    if op == "count":
        return sum(1 for _ in pat.finditer(s))
    m = pat.search(s)
    if op == "test":
        return 1 if m else 0
    if not m:
        return None
    try:
        return m.group(int(group) if isinstance(group, (int, float)) or str(group).isdigit() else str(group))
    except (IndexError, ValueError):
        raise PatternError("the pattern has no such group") from None


_clock_local = threading.local()


def _search(op: str, pattern, text, group=0, flags: str = ""):
    s = _subject(text)
    if s is None:
        return None
    pat, n_var = _checked(str(pattern), flags)         # refused patterns fail here, fast, in every mode
    clock: RegexClock | None = getattr(_clock_local, "clock", None)
    if clock is None:
        return _apply(op, pat, s, group)
    return clock.run(op, pat, s, group, quick=_quick(n_var, len(s)))


def regexp(pattern, text, flags: str = "") -> int | None:
    """1 when the pattern is found anywhere in the text, 0 when not, None for no text."""
    return _search("test", pattern, text, 0, flags)


def regex_find(text, pattern, group=0, flags: str = "") -> str | None:
    """The first match (or its numbered/named group), or None."""
    return _search("find", pattern, text, group, flags)


def regex_count(text, pattern, flags: str = "") -> int | None:
    return _search("count", pattern, text, 0, flags)


class RegexClock:
    """A hard time limit for every regexp / regex_find / regex_count call made by this thread while it is active
    (`with RegexClock(deadline, should_stop):`). A match running in CPython's re cannot be interrupted by the code
    that started it, and even ordinary patterns are quadratic on long text, so the limit is enforced from outside:
    - on the main thread (how an ask job runs its tools: the job's own process), by SIGALRM: a repeating timer
      whose handler raises RegexTimeout only while a search is running (re checks for signals as it works), so
      the rest of the program, and SQLite, never see it;
    - on any other thread (signals reach only the main one), each search that could take long (_quick says which
      cannot) runs in a helper process that is killed when the time is up: a round trip per such call, the price
      of a real limit off the main thread. Where no helper can be started (a daemonic process), searches run
      here without a hard limit, and that is logged once.
    The deadline is time.monotonic() based. The clock raises RegexTimeout(reason "time" or "stop")."""

    TICK = 0.25                         # seconds between checks of should_stop (and of the deadline)

    def __init__(self, deadline: float, should_stop=None):
        self.deadline = float(deadline)
        self.should_stop = should_stop
        self.mode = ""                  # "signal" | "process" | "inline" (no limit could be set; logged once)
        self.reason = ""                # why it fired: "time" | "stop"
        self._busy = False
        self._armed = False
        self._prev_clock = None
        self._old_handler = None
        self._old_timer = (0.0, 0.0)
        self._armed_at = 0.0
        self._worker = None
        self._pipe = None

    # ---------------------------------------------------------------- arming
    def __enter__(self) -> "RegexClock":
        # Nothing is armed yet: the timer (or the helper) starts at the first search, so a query without one
        # never sees a signal.
        self._prev_clock = getattr(_clock_local, "clock", None)
        on_main = threading.current_thread() is threading.main_thread()
        self.mode = "signal" if on_main and hasattr(signal, "setitimer") else "process"
        self._armed = False
        _clock_local.clock = self
        return self

    def __exit__(self, *exc) -> None:
        _clock_local.clock = self._prev_clock
        if self.mode == "signal" and self._armed:
            self._disarm_signal()
        self._stop_worker()

    def _arm_signal(self) -> None:
        try:
            self._old_handler = signal.signal(signal.SIGALRM, self._on_alarm)
        except (ValueError, OSError):           # not the main interpreter's main thread after all
            self.mode = "process"
            return
        first = max(0.001, min(self.TICK, self.deadline - time.monotonic()))
        self._old_timer = signal.setitimer(signal.ITIMER_REAL, first, self.TICK)
        self._armed_at = time.monotonic()
        self._armed = True

    def _disarm_signal(self) -> None:
        signal.setitimer(signal.ITIMER_REAL, 0, 0)
        try:
            signal.signal(signal.SIGALRM, self._old_handler if self._old_handler is not None else signal.SIG_DFL)
        except (ValueError, OSError, TypeError):
            pass
        delay, interval = self._old_timer
        if delay > 0:                           # someone else's timer was running: give it back what is left
            left = delay - (time.monotonic() - self._armed_at)
            signal.setitimer(signal.ITIMER_REAL, max(0.001, left), interval)

    def _due(self) -> str:
        if time.monotonic() >= self.deadline:
            return "time"
        if self.should_stop is not None:
            try:
                if self.should_stop():
                    return "stop"
            except Exception:                   # a broken stop check never takes the search down
                return ""
        return ""

    def _on_alarm(self, signum, frame) -> None:
        if self.reason:
            return
        why = self._due()
        if why:
            self.reason = why
            if self._busy:
                raise RegexTimeout(why)

    # ---------------------------------------------------------------- searching
    def run(self, op: str, pat: re.Pattern, s: str, group, quick: bool = False):
        """One search under the limit. quick: it cannot take long (_quick), so off the main thread it runs here
        rather than paying the helper's round trip."""
        if self.mode == "signal" and not self._armed:
            self._arm_signal()
        if self.mode == "process":
            if quick:
                self._check()
                return _apply(op, pat, s, group)
            return self._run_in_worker(op, pat, s, group)
        if self.mode != "signal":
            return _apply(op, pat, s, group)
        self._busy = True
        try:
            self._check()
            return _apply(op, pat, s, group)
        finally:
            self._busy = False

    def _check(self) -> None:
        """Raise when the clock has fired or the deadline is past (cheap: should_stop is asked by the timer, and by
        the caller's own checks, not once per search)."""
        if not self.reason and time.monotonic() >= self.deadline:
            self.reason = "time"
        if self.reason:
            raise RegexTimeout(self.reason)

    def _start_worker(self) -> bool:
        import multiprocessing
        try:
            ctx = multiprocessing.get_context("spawn")
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=_regex_worker, args=(child,), name="regex-clock", daemon=True)
            proc.start()
            child.close()
        except (AssertionError, OSError, RuntimeError, ValueError):
            # a daemonic process cannot have children, or the platform refused: run inline (no hard limit)
            _note_inline()
            self.mode = "inline"
            return False
        self._worker, self._pipe = proc, parent
        return True

    def _stop_worker(self, kill: bool = False) -> None:
        proc, pipe = self._worker, self._pipe
        self._worker = self._pipe = None
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass
        if proc is not None:
            if kill or proc.is_alive():
                proc.kill()
            proc.join(5)

    def _run_in_worker(self, op: str, pat: re.Pattern, s: str, group):
        self._check()
        if self._worker is None and not self._start_worker():
            return _apply(op, pat, s, group)
        try:
            self._pipe.send((op, pat.pattern, pat.flags, s, group))
            while not self._pipe.poll(self.TICK):
                why = self._due()
                if why:
                    self.reason = why
                    self._stop_worker(kill=True)            # the only way to stop a running match
                    raise RegexTimeout(why)
            kind, value = self._pipe.recv()
        except (EOFError, OSError):                # the helper died (out of memory?): this search failed
            self._stop_worker(kill=True)
            raise PatternError("the search could not be run") from None
        if kind == "ok":
            return value
        raise PatternError(value)


_inline_noted = False


def _note_inline() -> None:
    global _inline_noted
    if not _inline_noted:
        _inline_noted = True
        logging.getLogger("pstviewer.values").warning(
            "regular expressions run without a hard time limit here (no helper process could be started)")


def _regex_worker(conn) -> None:
    """The helper process of a RegexClock off the main thread: runs one search per message until the pipe closes
    (or it is killed at the deadline)."""
    while True:
        try:
            op, pattern, flags, s, group = conn.recv()
        except (EOFError, OSError):
            return
        try:
            out = ("ok", _apply(op, re.compile(pattern, flags), s, group))
        except PatternError as exc:
            out = ("pattern", str(exc))
        except Exception as exc:               # never leave the caller waiting for an answer
            out = ("pattern", f"the search failed ({type(exc).__name__})")
        try:
            conn.send(out)
        except OSError:
            return


# ---------------------------------------------------------------------------------------------------------
# Spreadsheet rows: a cell by its column's name

MAX_CACHED_HEADER = 8_192       # characters of a header kept in the cache below (real headers are far shorter)
HEADER_CACHE = 1_024            # headers kept: at most about HEADER_CACHE * MAX_CACHED_HEADER characters in all
MAX_KEPT_ROW = 65_536           # characters of the last row cell() keeps parsed between calls


def _header_map(header_json: str) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """A header's column positions by exact, normalised and loose name. Cached only for short headers, so the
    memory the cache holds stays small (a query can hand cell() any text as a header: a 32 MB one is mapped for
    that call and not kept)."""
    if len(header_json) <= MAX_CACHED_HEADER:
        return _header_map_cached(header_json)
    return _map_header(header_json)


@lru_cache(maxsize=HEADER_CACHE)
def _header_map_cached(header_json: str) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    return _map_header(header_json)


def _map_header(header_json: str) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    try:
        names = json.loads(header_json)
    except ValueError:
        names = []
    exact: dict[str, int] = {}
    normed: dict[str, int] = {}
    loosed: dict[str, int] = {}
    for i, name in enumerate(names if isinstance(names, list) else []):
        text = str(name if name is not None else "")
        exact.setdefault(text, i)
        normed.setdefault(textutil.norm(text), i)
        loosed.setdefault(textutil.loose(text), i)
    return exact, normed, loosed


def header_index(header_json: str, name: str) -> int | None:
    """The position of a column in a header (JSON list): the exact name first, then the same name ignoring case,
    accents and spacing, then ignoring every character that is not a letter or digit."""
    if not header_json or name is None:
        return None
    exact, normed, loosed = _header_map(str(header_json))
    name = str(name)
    for table, key in ((exact, name), (normed, textutil.norm(name)), (loosed, textutil.loose(name))):
        if key in table:
            return table[key]
    return None


_last_cells: tuple[str, list] = ("", [])     # the row parsed last (cell() is called per column of one row)


def cell(cells_json, header_json, name) -> str | None:
    """The value of the named column in one spreadsheet row (cells and header are the JSON lists of the
    sheet_rows view); None when the table has no such column or the row is shorter."""
    if cells_json is None:
        return None
    i = header_index(str(header_json or ""), name)
    if i is None:
        return None
    global _last_cells
    text = str(cells_json)
    last = _last_cells                              # one tuple: read and replaced whole, so threads never mix rows
    if last[0] == text:
        cells = last[1]
    else:
        try:
            cells = json.loads(text)
        except ValueError:
            return None
        cells = cells if isinstance(cells, list) else []
        # kept for the next call (cell() is called once per column of the same row), only when small: a huge
        # row would otherwise stay in memory after the query that read it
        _last_cells = (text, cells) if len(text) <= MAX_KEPT_ROW else ("", [])
    if i >= len(cells):
        return None
    v = cells[i]
    return None if v is None else str(v)


__all__ = ["to_number", "percent", "currency", "find_number", "to_date", "to_datetime", "to_month", "to_year",
           "excel_date", "days_between", "name_key", "norm", "loose", "email_of", "domain_of", "phone_key",
           "PatternError", "compile_pattern", "regexp", "regex_find", "regex_count", "header_index", "cell",
           "MAX_PATTERN"]

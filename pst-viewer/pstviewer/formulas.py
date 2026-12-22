"""Excel formulas for the computed columns of a generated file, from a template the AI writes: "=C{row}*D{row}",
"=ROUND([Rate]*[Hours], 2)", "=IF(E{row}>1000, \"Large\", \"Small\")".

A template is parsed and checked against a whitelist before anything is written: cell references on the same row
of the same sheet only ("C{row}", a same-row range "C{row}:F{row}", or a column by name "[Rate]"), a fixed set of
functions, the usual operators, and number, TRUE/FALSE and short text literals. A fixed row ("C5"), another row
("C{row-1}"), another sheet ("Data!C{row}"), an external link, a function outside the list or anything else is
refused with a message that says what to write instead.

Text from the data is never put into a formula: a formula refers to its cells, it never copies their words in, so
a cell holding "=HYPERLINK(...)" stays that cell's text. Each formula is also evaluated here, with Excel's rules
for blanks, numbers written as text, errors and rounding, so the workbook carries the right cached value and the
CSV, PDF and Word files show the same numbers as Excel.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable

MAX_TEMPLATE = 1_000          # characters of a template; Excel's own limit is 8,192 per formula
MAX_TEXT_LITERAL = 255        # Excel's limit for a text constant in a formula
MAX_DEPTH = 64                # Excel's limit on nested levels (functions, brackets and signs counted here)
LAST_DAY = 2_958_465          # Excel's last day: December 31, 9999
MAX_COLUMNS = 16_384          # columns in a sheet (A to XFD)
_EPOCH = datetime(1899, 12, 30)


class FormulaError(ValueError):
    """A template that cannot be used, with a message written for the AI that wrote it."""


class XLError(str):
    """An Excel error value ("#DIV/0!", "#VALUE!", "#NUM!", "#N/A"), written to the workbook as an error."""
    is_error = True


DIV0, VALUE, NUM, NA = XLError("#DIV/0!"), XLError("#VALUE!"), XLError("#NUM!"), XLError("#N/A")


def col_letter(n: int) -> str:
    """0 -> "A", 25 -> "Z", 26 -> "AA"."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letters: str) -> int:
    """"A" -> 0, "AA" -> 26."""
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


# ------------------------------------------------------------------------------------------------ tokens

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"\n\r]|"")*")
  | (?P<named>\[[^\[\]\n\r]{1,200}\](?:\{\s*row\s*\})?)
  | (?P<cell>\$?[A-Za-z]{1,3}\$?\{\s*row\s*\})
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<func>[A-Za-z][A-Za-z0-9.]{0,30}(?=\s*\())
  | (?P<bool>(?i:TRUE|FALSE)\b)
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),:])
""", re.X)

# shapes refused with a message of their own (checked where the tokenizer stops)
_FIXED_ROW = re.compile(r"\$?[A-Za-z]{1,3}\$?\d+")
_OTHER_ROW = re.compile(r"\$?[A-Za-z]{1,3}\$?\{[^}]*\}")
_SHEET_REF = re.compile(r"(?:'[^']*'|[A-Za-z0-9_.]+)!")


@dataclass
class _Tok:
    kind: str
    text: str
    at: int


def _tokens(src: str) -> list[_Tok]:
    out, i = [], 0
    while i < len(src):
        m = _TOKEN.match(src, i)
        if not m or m.end() == i:
            rest = src[i:]
            if _SHEET_REF.match(rest) or rest.startswith("!"):
                raise FormulaError("A computed column may refer only to cells on its own sheet: remove the sheet "
                                   f"name before '!' (at character {i + 1}).")
            if m2 := _OTHER_ROW.match(rest):
                raise FormulaError(f"'{m2.group(0)}' refers to another row; a computed column may refer only to its "
                                   "own row: write the column letter and {row}, as C{row}.")
            if m2 := _FIXED_ROW.match(rest):
                raise FormulaError(f"'{m2.group(0)}' is a fixed cell; a computed column may refer only to cells on "
                                   f"its own row: write {re.sub(r'[$0-9]', '', m2.group(0)).upper()}{{row}}.")
            if rest[:1] == "[":
                raise FormulaError(f"A column name in brackets must be closed with ']' (at character {i + 1}).")
            if rest[:1] == '"':
                raise FormulaError("A text in quotes must be closed with '\"' and stay on one line.")
            if rest[:1] == "{":
                raise FormulaError("'{' may appear only as {row} after a column letter, as C{row}.")
            if re.match(r"[A-Za-z_][A-Za-z0-9_.]*", rest):
                word = re.match(r"[A-Za-z_][A-Za-z0-9_.]*", rest).group(0)
                raise FormulaError(f"'{word}' is not allowed here: a cell is written as a column letter and {{row}} "
                                   f"(C{{row}}), a column by name in brackets ([Rate]), and a function with "
                                   f"brackets (SUM(...)).")
            raise FormulaError(f"The character {rest[0]!r} at character {i + 1} is not allowed in a formula.")
        if m.lastgroup != "ws":
            out.append(_Tok(m.lastgroup, m.group(0), i))
        i = m.end()
    return out


# ------------------------------------------------------------------------------------------------ syntax tree

@dataclass
class Node:
    kind: str                       # num, str, bool, ref, range, func, unary, binary, percent
    value: Any = None               # a literal; a ref's column; a function's name; an operator
    args: list = field(default_factory=list)
    absolute: bool = False          # "$C{row}": the $ kept as written


class _Parser:
    """Excel's operator order, lowest first: comparisons, &, + -, * /, ^, %, then negation, then ranges."""

    def __init__(self, toks: list[_Tok], columns: list[str]):
        self.toks, self.i, self.columns, self.depth = toks, 0, columns, 0
        self.cols: dict[int, int] = {}          # a reference token's position -> its column
        self._by_name = {}
        for k, name in enumerate(columns):
            self._by_name.setdefault(" ".join(str(name).split()).casefold(), k)

    def peek(self) -> _Tok | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, text: str | None = None) -> _Tok:
        t = self.peek()
        if t is None:
            raise FormulaError("The formula ends too soon: something is missing after the last operator or "
                               "an opening bracket is not closed.")
        if text is not None and t.text != text:
            raise FormulaError(f"Expected '{text}' at character {t.at + 1}, found '{t.text}'.")
        self.i += 1
        return t

    def parse(self) -> Node:
        node = self.compare()
        if self.peek() is not None:
            t = self.peek()
            raise FormulaError(f"Unexpected '{t.text}' at character {t.at + 1}.")
        return node

    def compare(self) -> Node:
        node = self.concat()
        while (t := self.peek()) and t.kind == "op" and t.text in ("=", "<>", "<", ">", "<=", ">="):
            self.take()
            node = Node("binary", t.text, [node, self.concat()])
        return node

    def concat(self) -> Node:
        node = self.additive()
        while (t := self.peek()) and t.text == "&":
            self.take()
            node = Node("binary", "&", [node, self.additive()])
        return node

    def additive(self) -> Node:
        node = self.term()
        while (t := self.peek()) and t.kind == "op" and t.text in ("+", "-"):
            self.take()
            node = Node("binary", t.text, [node, self.term()])
        return node

    def term(self) -> Node:
        node = self.power()
        while (t := self.peek()) and t.kind == "op" and t.text in ("*", "/"):
            self.take()
            node = Node("binary", t.text, [node, self.power()])
        return node

    def power(self) -> Node:
        node = self.percent()
        while (t := self.peek()) and t.text == "^":
            self.take()
            node = Node("binary", "^", [node, self.percent()])
        return node

    def percent(self) -> Node:
        node = self.unary()
        while (t := self.peek()) and t.text == "%":
            self.take()
            node = Node("percent", None, [node])
        return node

    def _deeper(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"The formula is nested too deeply: Excel allows {MAX_DEPTH} levels of functions "
                               "and brackets. Write it with fewer levels.")

    def unary(self) -> Node:
        t = self.peek()
        if t is not None and t.kind == "op" and t.text in ("-", "+"):
            self.take()
            self._deeper()
            node = Node("unary", t.text, [self.unary()])
            self.depth -= 1
            return node
        return self.primary()

    def _cell(self, t: _Tok) -> Node:
        letters = re.match(r"\$?([A-Za-z]{1,3})", t.text).group(1)
        col = col_index(letters)
        if col >= MAX_COLUMNS:
            raise FormulaError(f"'{letters.upper()}' is not a column of a sheet.")
        self.cols[t.at] = col
        return Node("ref", col, absolute=t.text.startswith("$"))

    def _named(self, t: _Tok) -> Node:
        # [Rate] and [Rate]{row} (as a letter is written) are the same cell of this row
        inner = t.text[1:t.text.rindex("]")]
        name = " ".join(inner.split()).casefold()
        if name not in self._by_name:
            shown = ", ".join(f"[{c}]" for c in self.columns[:40])
            raise FormulaError(f"There is no column named [{inner}] in this table. Its columns: {shown}.")
        self.cols[t.at] = self._by_name[name]
        return Node("ref", self._by_name[name])

    def primary(self) -> Node:
        t = self.take()
        if t.kind == "number":
            try:
                v = float(t.text)
            except ValueError as e:
                raise FormulaError(f"'{t.text}' is not a number.") from e
            if not math.isfinite(v):
                raise FormulaError(f"'{t.text}' is too large.")
            return Node("num", int(v) if v.is_integer() and "e" not in t.text.lower() and "." not in t.text else v)
        if t.kind == "string":
            text = t.text[1:-1].replace('""', '"')
            if len(text) > MAX_TEXT_LITERAL:
                raise FormulaError(f"A text in quotes may hold at most {MAX_TEXT_LITERAL} characters.")
            return Node("str", text)
        if t.kind == "bool":
            return Node("bool", t.text.upper() == "TRUE")
        if t.kind in ("cell", "named"):
            node = self._cell(t) if t.kind == "cell" else self._named(t)
            if (n := self.peek()) and n.text == ":":
                self.take()
                end_tok = self.take()
                if end_tok.kind not in ("cell", "named"):
                    raise FormulaError("A range joins two cells of the same row, as C{row}:F{row}.")
                end = self._cell(end_tok) if end_tok.kind == "cell" else self._named(end_tok)
                lo, hi = sorted((node.value, end.value))
                return Node("range", (lo, hi), absolute=node.absolute)
            return node
        if t.kind == "func":
            name = t.text.upper()
            if name.startswith("_XL") or "." in name and name not in FUNCTIONS:
                raise FormulaError(f"The function {name} is not allowed.")
            if name not in FUNCTIONS:
                allowed = ", ".join(sorted(FUNCTIONS))
                raise FormulaError(f"The function {name} is not allowed in a computed column. Allowed: {allowed}.")
            self._deeper()
            self.take("(")
            args: list[Node] = []
            if (n := self.peek()) and n.text != ")":
                args.append(self.compare())
                while (n := self.peek()) and n.text == ",":
                    self.take()
                    args.append(self.compare())
            self.take(")")
            self.depth -= 1
            lo, hi = FUNCTIONS[name][0], FUNCTIONS[name][1]
            if not lo <= len(args) <= hi:
                want = f"{lo}" if lo == hi else f"{lo} to {hi}" if hi < 255 else f"at least {lo}"
                raise FormulaError(f"{name} takes {want} value{'s' if hi != 1 else ''}; it was given {len(args)}.")
            for a in args:
                if a.kind == "range" and name not in _RANGE_FUNCS:
                    raise FormulaError(f"{name} does not take a range; give it one cell, as C{{row}}.")
            return Node("func", name, args)
        if t.text == "(":
            self._deeper()
            node = self.compare()
            self.take(")")
            self.depth -= 1
            return node
        raise FormulaError(f"Unexpected '{t.text}' at character {t.at + 1}.")


# ------------------------------------------------------------------------------------------------ values

def serial(d: date) -> float:
    """A day or a time as Excel counts it (1900 date system)."""
    if isinstance(d, datetime):
        delta = d.replace(tzinfo=None) - _EPOCH
        return delta.days + delta.seconds / 86400
    return float((d - _EPOCH.date()).days)


def from_serial(n: float) -> date:
    """The day of an Excel serial; ValueError outside Excel's days (0 to LAST_DAY, December 31, 9999)."""
    if not 0 <= n < LAST_DAY + 1:          # also NaN
        raise ValueError(f"{n!r} is not a day Excel holds")
    return (_EPOCH + timedelta(days=int(math.floor(n)))).date()


# "(", a sign, "$", a sign, the number, "%", ")": as Excel (en-US) reads numbers written as text
_NUMBER_TEXT = re.compile(r"\s*(\()?\s*([-+])?\s*(\$)?\s*([-+])?\s*"
                          r"((?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(%)?\s*(\))?\s*")
_MONTH_NAMES = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                "november", "december")
_MONTH = r"([A-Za-z]{3,9})\.?"
_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}(?:\.\d+)?))?\s*([AaPp][Mm])?"
_DAY_TEXT = [(re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})"), "ymd"),             # 2024-06-17
             (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})"), "mdy"),            # 6/17/2024
             (re.compile(_MONTH + r"\s+(\d{1,2}),?\s+(\d{4})"), "Mdy"),            # Jun 17, 2024
             (re.compile(r"(\d{1,2})[-\s]" + _MONTH + r"[-\s](\d{4}|\d{2})"), "dMy")]  # 17-Jun-2024
_CLOCK = re.compile(r"\s*" + _TIME + r"\s*")
_WHEN = re.compile(r"\s*(.*?\d)(?:\s+(" + _TIME + r"))?\s*")


def _text_number(s: str):
    """Text Excel (en-US) reads as a number in arithmetic; None when it is not one. Numbers: "5", " 1,250.50 ",
    "1e3", "$40.00", "($40.00)" (-40), "12%" (0.12). Days and times as their serial: "2024-06-17", "6/17/2024",
    "Jun 17, 2024", "17-Jun-2024", each with an optional time ("13:45", "1:45 PM"), or a time alone."""
    m = _NUMBER_TEXT.fullmatch(s)
    if m and re.search(r"\d", m.group(5)):
        paren, sign1, _cur, sign2, num, pct, close = m.groups()
        if bool(paren) != bool(close) or (paren and (sign1 or sign2)) or (sign1 and sign2):
            return None
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            return None
        if paren or "-" in (sign1, sign2):
            v = -v
        if pct:
            v /= 100
        return v if math.isfinite(v) else None
    return _when_number(s) if s and len(s) <= 40 and re.search(r"\d", s) else None


def _when_number(s: str):
    """A day and/or time written as text, as Excel's serial; None when it is not one."""
    m = _CLOCK.fullmatch(s)
    if m:
        return _clock(*m.groups())
    m = _WHEN.fullmatch(s)
    if not m:
        return None
    day = None
    for pat, order in _DAY_TEXT:
        d = pat.fullmatch(m.group(1))
        if d:
            day = _day_parts(d.groups(), order)
            break
    if day is None:
        return None
    if not m.group(2):
        return float(day)
    t = _clock(*m.group(3, 4, 5, 6))
    return None if t is None else day + t


def _day_parts(parts: tuple, order: str):
    """A day from its year, month (a number or a name) and day as the pattern `order` gives them, as a serial."""
    if order == "ymd":
        y, mo, d = parts
    elif order == "dMy":
        d, mo, y = parts
    else:
        mo, d, y = parts
    if not mo.isdigit():
        word = mo.lower()
        mo = next((k for k, full in enumerate(_MONTH_NAMES, 1)
                   if full.startswith(word) and len(word) >= 3 or word == "sept" and k == 9), None)
        if mo is None:
            return None
    y = int(y)
    if y < 100:
        y += 2000 if y < 30 else 1900                # Excel's two-digit years: 00-29 are 2000s
    try:
        day = date(y, int(mo), int(d))
    except ValueError:
        return None
    return serial(day) if day.year >= 1900 else None


def _clock(h, mi, sec, ampm):
    h, mi, sec = int(h), int(mi), float(sec or 0)
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm.lower() == "pm" else 0)
    if h > 23 or mi > 59 or sec >= 60:
        return None
    return (h * 3600 + mi * 60 + sec) / 86400


def _num(v):
    """A value used in arithmetic: a blank is 0, TRUE is 1, a day is its serial, number text is its number; other
    text is #VALUE!."""
    if isinstance(v, XLError):
        return v
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return serial(v)
    if isinstance(v, str):
        n = _text_number(v)
        return VALUE if n is None else n
    return VALUE


def general(v) -> str:
    """A number as Excel's General format writes it: up to 15 significant digits, no trailing zeros."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        s = f"{v:.15g}"
        if "e" in s:
            mant, exp = s.split("e")
            return f"{mant}E{int(exp):+03d}"
        return s
    return str(v)


def _text(v):
    if isinstance(v, XLError):
        return v
    if v is None:
        return ""
    if isinstance(v, (date, datetime)):
        return general(serial(v))
    if isinstance(v, (int, float, bool)):
        return general(v)
    if isinstance(v, Decimal):
        return general(float(v))
    return str(v)


def _bool(v):
    if isinstance(v, XLError):
        return v
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (date, datetime)):
        return True
    if isinstance(v, str):
        if v.strip().upper() in ("TRUE", "FALSE"):
            return v.strip().upper() == "TRUE"
        return VALUE
    return VALUE


def _tidy(x: float):
    """A result as Excel keeps it: finite (else #NUM!), a whole number as an int."""
    if isinstance(x, XLError):
        return x
    if isinstance(x, bool):
        return x
    if isinstance(x, int):
        if abs(x) < 10 ** 15:
            return x
        x = float(x) if abs(x) < 1 << 1023 else math.inf        # past any float: #NUM!
    if not math.isfinite(x):
        return NUM
    if x.is_integer() and abs(x) < 1e15:
        return int(x)
    return float(f"{x:.15g}")             # Excel keeps 15 significant digits


def _dec(x) -> Decimal:
    return Decimal(f"{float(x):.15g}") if isinstance(x, float) else Decimal(x)


def _round(x, n, mode) -> Any:
    try:
        q = Decimal(1).scaleb(-int(n))
        d = _dec(x)
        if mode == "half":
            r = d.quantize(q, rounding=ROUND_HALF_UP)
        elif mode == "up":       # away from zero
            r = d.quantize(q, rounding=ROUND_CEILING if d >= 0 else ROUND_FLOOR)
        else:                    # toward zero
            r = d.quantize(q, rounding=ROUND_FLOOR if d >= 0 else ROUND_CEILING)
        return _tidy(float(r))
    except (InvalidOperation, ValueError, OverflowError):
        return NUM


def _compare(op: str, a, b):
    """Excel's comparison: numbers before text before TRUE/FALSE; text ignores case; a blank is 0 or ""."""
    for v in (a, b):
        if isinstance(v, XLError):
            return v

    def rank(v):
        if isinstance(v, bool):
            return 2
        if isinstance(v, str):
            return 1
        return 0

    if a is None:
        a = "" if isinstance(b, str) else False if isinstance(b, bool) else 0
    if b is None:
        b = "" if isinstance(a, str) else False if isinstance(a, bool) else 0
    if isinstance(a, (date, datetime)):
        a = serial(a)
    if isinstance(b, (date, datetime)):
        b = serial(b)
    ra, rb = rank(a), rank(b)
    if ra != rb:
        key_a, key_b = ra, rb
    elif ra == 1:
        key_a, key_b = a.casefold(), b.casefold()
    else:
        key_a, key_b = float(a), float(b)
    return {"=": key_a == key_b, "<>": key_a != key_b, "<": key_a < key_b, ">": key_a > key_b,
            "<=": key_a <= key_b, ">=": key_a >= key_b}[op]


# ------------------------------------------------------------------------------------------------ functions
# each takes the evaluated arguments; a range argument arrives as a _Cells list (the cells it covers)

class _Cells(list):
    """The values of a range or a single cell reference: SUM and the like skip text and blanks in them, as Excel
    does, while a value typed into the formula is used as written."""


def _numbers(args, *, count_text: bool = False):
    """The numbers of SUM-like arguments: from cells only real numbers (text, TRUE and blanks skipped); a value
    written in the formula is converted (an error is returned as is)."""
    out = []
    for a in args:
        if isinstance(a, _Cells):
            for v in a:
                if isinstance(v, XLError):
                    return v
                if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
                    out.append(float(v) if isinstance(v, Decimal) else v)
                elif isinstance(v, (date, datetime)):
                    out.append(serial(v))
        else:
            n = _num(a)
            if isinstance(n, XLError):
                return n
            out.append(n)
    return out


def _f_sum(args):
    nums = _numbers(args)
    return nums if isinstance(nums, XLError) else _tidy(math.fsum(nums))


def _f_average(args):
    nums = _numbers(args)
    if isinstance(nums, XLError):
        return nums
    return DIV0 if not nums else _tidy(math.fsum(nums) / len(nums))


def _f_min(args):
    nums = _numbers(args)
    return nums if isinstance(nums, XLError) else _tidy(min(nums) if nums else 0)


def _f_max(args):
    nums = _numbers(args)
    return nums if isinstance(nums, XLError) else _tidy(max(nums) if nums else 0)


def _f_count(args):
    n = 0
    for a in args:
        vals = a if isinstance(a, _Cells) else [a]
        for v in vals:
            if isinstance(v, (int, float, Decimal, date, datetime)) and not isinstance(v, bool):
                n += 1
            elif not isinstance(a, _Cells) and isinstance(v, str) and _text_number(v) is not None:
                n += 1
    return n


def _f_counta(args):
    n = 0
    for a in args:
        vals = a if isinstance(a, _Cells) else [a]
        n += sum(1 for v in vals if not (isinstance(a, _Cells) and (v is None or v == "")))
    return n


def _one(f: Callable) -> Callable:
    """A function of plain values: a cell argument is its value (a one-cell _Cells unwrapped)."""
    def run(args):
        vals = [a[0] if isinstance(a, _Cells) and len(a) == 1 else a for a in args]
        for v in vals:
            if isinstance(v, _Cells):
                return VALUE
        return f(*vals)
    return run


def _nums(*vals):
    out = [_num(v) for v in vals]
    err = next((v for v in out if isinstance(v, XLError)), None)
    return err, out


def _f_round(mode):
    def run(x, n=0):
        err, (a, b) = _nums(x, n)
        return err or _round(a, int(b), mode)
    return _one(run)


def _f_int(x):
    err, (a,) = _nums(x)
    return err or _tidy(float(math.floor(a)))


def _f_mod(x, y):
    err, (a, b) = _nums(x, y)
    if err:
        return err
    if b == 0:
        return DIV0
    return _tidy(a - b * math.floor(a / b))


def _f_abs(x):
    err, (a,) = _nums(x)
    return err or _tidy(abs(a))


def _f_power(x, y):
    err, (a, b) = _nums(x, y)
    return err or _pow(a, b)


def _pow(a, b):
    try:
        if a == 0 and b < 0:
            return DIV0
        if a < 0 and not float(b).is_integer():
            return NUM
        return _tidy(float(a) ** float(b))
    except (OverflowError, ZeroDivisionError):
        return NUM


def _f_sqrt(x):
    err, (a,) = _nums(x)
    if err:
        return err
    return NUM if a < 0 else _tidy(math.sqrt(a))


def _f_and(args, any_: bool = False):
    seen = []
    for a in args:
        vals = a if isinstance(a, _Cells) else [a]
        for v in vals:
            if isinstance(a, _Cells) and (v is None or isinstance(v, str)):
                continue
            b = _bool(v)
            if isinstance(b, XLError):
                return b
            seen.append(b)
    if not seen:
        return VALUE
    return any(seen) if any_ else all(seen)


def _f_not(x):
    b = _bool(x)
    return b if isinstance(b, XLError) else not b


def _f_isblank(x):
    return x is None


def _f_isnumber(x):
    return isinstance(x, (int, float, Decimal, date, datetime)) and not isinstance(x, bool)


def _f_istext(x):
    return isinstance(x, str) and not isinstance(x, XLError)


def _str_fn(f: Callable) -> Callable:
    def run(*vals):
        texts = [_text(vals[0])] + list(vals[1:])
        if isinstance(texts[0], XLError):
            return texts[0]
        return f(*texts)
    return run


def _f_left(s, n=1):
    err, (k,) = _nums(n)
    if err:
        return err
    return VALUE if k < 0 else s[:int(k)]


def _f_right(s, n=1):
    err, (k,) = _nums(n)
    if err:
        return err
    if k < 0:
        return VALUE
    return s[len(s) - int(k):] if int(k) else ""


def _f_mid(s, start, n):
    err, (a, k) = _nums(start, n)
    if err:
        return err
    if a < 1 or k < 0:
        return VALUE
    return s[int(a) - 1:int(a) - 1 + int(k)]


def _f_concatenate(args):
    out = []
    for a in args:
        v = a[0] if isinstance(a, _Cells) and len(a) == 1 else a
        t = _text(v)
        if isinstance(t, XLError):
            return t
        out.append(t)
    return "".join(out)


def _day_of(x):
    if isinstance(x, (date, datetime)):
        return x if not isinstance(x, datetime) else x.date()
    err, (n,) = _nums(x)
    if err:
        return err
    if not 0 <= n < LAST_DAY + 1:          # before Excel's first day or after its last (Excel shows #NUM!)
        return NUM
    return from_serial(n)


def _f_year(x):
    d = _day_of(x)
    return d if isinstance(d, XLError) else d.year


def _f_month(x):
    d = _day_of(x)
    return d if isinstance(d, XLError) else d.month


def _f_day(x):
    d = _day_of(x)
    return d if isinstance(d, XLError) else d.day


def _f_date(y, m, d):
    err, (a, b, c) = _nums(y, m, d)
    if err:
        return err
    a, b, c = int(a), int(b), int(c)
    if 0 <= a < 1900:
        a += 1900
    try:
        y2, m2 = a + (b - 1) // 12, (b - 1) % 12 + 1
        start = date(y2, m2, 1)
        return _tidy(serial(start) + c - 1)
    except (ValueError, OverflowError):
        return NUM


def _f_value(x):
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return x
    t = _text(x)
    if isinstance(t, XLError):
        return t
    n = _text_number(t)
    return VALUE if n is None else _tidy(n)


def _f_len(s):
    return len(s)


def _f_trim(s):
    return re.sub(r" +", " ", s).strip(" ")


# name: (least arguments, most arguments, implementation); "list" functions get every argument as given
_LIST = "list"
FUNCTIONS: dict[str, tuple[int, int, Callable, str]] = {
    "SUM": (1, 255, _f_sum, _LIST),
    "AVERAGE": (1, 255, _f_average, _LIST),
    "MIN": (1, 255, _f_min, _LIST),
    "MAX": (1, 255, _f_max, _LIST),
    "COUNT": (1, 255, _f_count, _LIST),
    "COUNTA": (1, 255, _f_counta, _LIST),
    "AND": (1, 255, lambda a: _f_and(a), _LIST),
    "OR": (1, 255, lambda a: _f_and(a, True), _LIST),
    "CONCATENATE": (1, 255, _f_concatenate, _LIST),
    "ROUND": (1, 2, _f_round("half"), _LIST),
    "ROUNDUP": (1, 2, _f_round("up"), _LIST),
    "ROUNDDOWN": (1, 2, _f_round("down"), _LIST),
    "INT": (1, 1, _one(_f_int), _LIST),
    "MOD": (2, 2, _one(_f_mod), _LIST),
    "ABS": (1, 1, _one(_f_abs), _LIST),
    "POWER": (2, 2, _one(_f_power), _LIST),
    "SQRT": (1, 1, _one(_f_sqrt), _LIST),
    "IF": (2, 3, None, "lazy"),
    "IFERROR": (2, 2, None, "lazy"),
    "NOT": (1, 1, _one(_f_not), _LIST),
    "ISBLANK": (1, 1, _one(_f_isblank), _LIST),
    "ISNUMBER": (1, 1, _one(_f_isnumber), _LIST),
    "ISTEXT": (1, 1, _one(_f_istext), _LIST),
    "LEN": (1, 1, _one(_str_fn(_f_len)), _LIST),
    "LEFT": (1, 2, _one(_str_fn(_f_left)), _LIST),
    "RIGHT": (1, 2, _one(_str_fn(_f_right)), _LIST),
    "MID": (3, 3, _one(_str_fn(_f_mid)), _LIST),
    "UPPER": (1, 1, _one(_str_fn(str.upper)), _LIST),
    "LOWER": (1, 1, _one(_str_fn(str.lower)), _LIST),
    "TRIM": (1, 1, _one(_str_fn(_f_trim)), _LIST),
    "YEAR": (1, 1, _one(_f_year), _LIST),
    "MONTH": (1, 1, _one(_f_month), _LIST),
    "DAY": (1, 1, _one(_f_day), _LIST),
    "DATE": (3, 3, _one(_f_date), _LIST),
    "VALUE": (1, 1, _one(_f_value), _LIST),
}
# the functions that take a range (Excel's CONCATENATE does not join one: it gives #VALUE! or spills)
_RANGE_FUNCS = {"SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA", "AND", "OR"}


# ------------------------------------------------------------------------------------------------ compiled

@dataclass
class Compiled:
    """A checked template: written into each row's cell as Excel text (excel(row)) and evaluated here
    (evaluate(cell)). refs: the columns it reads (0-based)."""
    template: str
    tree: Node
    refs: set[int]
    pieces: list                    # Excel text: str pieces and None where the row number goes

    def excel(self, row: int) -> str:
        """The formula of one row, without its "=", as written into the cell."""
        r = str(row)
        return "".join(r if p is None else p for p in self.pieces)

    def evaluate(self, cell: Callable[[int], Any]) -> Any:
        """The value Excel shows: cell(column) gives this row's value of a column."""
        try:
            out = _eval(self.tree, cell)
        except RecursionError:
            return NUM
        if isinstance(out, _Cells):
            out = out[0] if len(out) == 1 else VALUE
        if out is None:
            return 0
        if isinstance(out, (date, datetime)):
            return _tidy(serial(out))
        return out


def _eval(node: Node, cell: Callable[[int], Any]):
    """A node's value. Arithmetic Python cannot do (a result past a float, a day past 9999, a NaN) gives #NUM! in
    that cell, as Excel shows it, so IFERROR sees it and a cell error never fails the file."""
    try:
        k = node.kind
        if k in ("num", "str", "bool"):
            return node.value
        if k == "ref":
            return _Cells([_blank(cell(node.value))])
        if k == "range":
            lo, hi = node.value
            return _Cells([_blank(cell(c)) for c in range(lo, hi + 1)])
        if k == "unary":
            v = _num(_plain(_eval(node.args[0], cell)))
            if isinstance(v, XLError):
                return v
            return _tidy(-v if node.value == "-" else v)
        if k == "percent":
            v = _num(_plain(_eval(node.args[0], cell)))
            return v if isinstance(v, XLError) else _tidy(v / 100)
        if k == "binary":
            a = _plain(_eval(node.args[0], cell))
            b = _plain(_eval(node.args[1], cell))
            op = node.value
            if op == "&":
                ta, tb = _text(a), _text(b)
                if isinstance(ta, XLError):
                    return ta
                if isinstance(tb, XLError):
                    return tb
                return ta + tb
            if op in ("=", "<>", "<", ">", "<=", ">="):
                return _compare(op, a, b)
            na, nb = _num(a), _num(b)
            if isinstance(na, XLError):
                return na
            if isinstance(nb, XLError):
                return nb
            if op == "+":
                return _tidy(na + nb)
            if op == "-":
                return _tidy(na - nb)
            if op == "*":
                return _tidy(na * nb)
            if op == "/":
                return DIV0 if nb == 0 else _tidy(na / nb)
            if op == "^":
                return _pow(na, nb)
        if k == "func":
            name = node.value
            if name == "IF":
                c = _bool(_plain(_eval(node.args[0], cell)))
                if isinstance(c, XLError):
                    return c
                if c:
                    return _plain(_eval(node.args[1], cell))
                return _plain(_eval(node.args[2], cell)) if len(node.args) > 2 else False
            if name == "IFERROR":
                v = _plain(_eval(node.args[0], cell))
                return _plain(_eval(node.args[1], cell)) if isinstance(v, XLError) else v
            args = [_eval(a, cell) for a in node.args]
            if name not in _RANGE_FUNCS:
                for a in args:
                    v = a[0] if isinstance(a, _Cells) and len(a) == 1 else a
                    if isinstance(v, XLError):
                        return v
            return FUNCTIONS[name][2](args)
        return VALUE
    except (OverflowError, ValueError, ArithmeticError):
        return NUM


def _blank(v):
    """A cell as Excel holds it: "" is an empty cell (the writers leave such a cell empty)."""
    return None if isinstance(v, str) and v == "" and not isinstance(v, XLError) else v


def _plain(v):
    """A one-cell reference used as a value: the cell's value (a blank stays None, as Excel treats it per use)."""
    if isinstance(v, _Cells):
        return v[0] if len(v) == 1 else VALUE
    return v


def _refs(node: Node, out: set[int]) -> set[int]:
    if node.kind == "ref":
        out.add(node.value)
    elif node.kind == "range":
        out.update(range(node.value[0], node.value[1] + 1))
    for a in node.args:
        _refs(a, out)
    return out


def _token_pieces(parser: "_Parser") -> list:
    """The Excel text of a checked template, rebuilt from its tokens (so it reads as the AI wrote it, without
    spaces): each reference as its column letter with a None where the row number goes, names in capitals."""
    out: list = []
    for t in parser.toks:
        if t.kind in ("cell", "named"):
            out += [("$" if t.text.startswith("$") else "") + col_letter(parser.cols[t.at]), None]
        elif t.kind in ("func", "bool"):
            out.append(t.text.upper())
        else:
            out.append(t.text)
    return out


def compile_formula(template: str, columns: list[str], own: int | None = None) -> Compiled:
    """A computed column's template, checked: columns are the table's columns in order (A first), own the column
    the formula fills (it may not refer to itself). Raises FormulaError with a message for the AI."""
    src = str(template or "").strip()
    if not src:
        raise FormulaError("The formula is empty; write one such as =C{row}*D{row}.")
    if len(src) > MAX_TEMPLATE:
        raise FormulaError(f"The formula is {len(src):,} characters long; at most {MAX_TEMPLATE:,} are allowed.")
    if src.startswith("="):
        src = src[1:]
    if not src.strip():
        raise FormulaError("The formula is empty after '='.")
    parser = _Parser(_tokens(src), columns)
    try:
        tree = parser.parse()
        _loose_range(tree)
        refs = _refs(tree, set())
    except RecursionError:
        raise FormulaError(f"The formula is nested too deeply: Excel allows {MAX_DEPTH} levels of functions and "
                           "brackets. Write it with fewer levels.") from None
    for c in sorted(refs):
        if c >= len(columns):
            last = col_letter(len(columns) - 1) if columns else "A"
            raise FormulaError(f"Column {col_letter(c)} is outside this table: its columns run from A to {last} "
                               f"({_column_list(columns)}).")
    if own is not None and own in refs:
        raise FormulaError(f"The formula of column {col_letter(own)} refers to itself; refer only to other "
                           "columns.")
    pieces = _token_pieces(parser)
    # merge adjacent text pieces (one join per row instead of many)
    merged: list = []
    for p in pieces:
        if p is not None and merged and merged[-1] is not None:
            merged[-1] += p
        else:
            merged.append(p)
    return Compiled("=" + src, tree, refs, merged)


def _loose_range(node: Node, in_range_func: bool = False) -> None:
    """A range is a value only inside SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, AND or OR: anywhere else ("=C{row}:D{row}",
    "=C{row}:D{row}*2") Excel spills it or gives #VALUE!, so it is refused."""
    if node.kind == "range" and not in_range_func:
        raise FormulaError("A range (C{row}:F{row}) can only be given to SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, AND "
                           "or OR; to join cells' words use CONCATENATE(C{row}, \" \", D{row}).")
    for a in node.args:
        _loose_range(a, node.kind == "func" and node.value in _RANGE_FUNCS)


def _column_list(columns: list[str]) -> str:
    shown = [f"{col_letter(i)} {c}" for i, c in enumerate(columns[:30])]
    return ", ".join(shown) + (", …" if len(columns) > 30 else "")


def order(formulas: dict[int, Compiled]) -> list[int]:
    """The computed columns in an order where each comes after the computed columns it reads; a cycle raises
    FormulaError."""
    done: list[int] = []
    state: dict[int, int] = {}

    def visit(c: int, path: list[int]) -> None:
        if state.get(c) == 2:
            return
        if state.get(c) == 1:
            loop = " -> ".join(col_letter(x) for x in path + [c])
            raise FormulaError(f"The computed columns refer to each other in a loop ({loop}).")
        state[c] = 1
        for r in sorted(formulas[c].refs):
            if r in formulas:
                visit(r, path + [c])
        state[c] = 2
        done.append(c)

    for c in sorted(formulas):
        visit(c, [])
    return done

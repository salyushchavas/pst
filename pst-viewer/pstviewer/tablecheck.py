"""Checks of a table the AI saved, made before it is shown (no AI here, no business words: any mailbox, any kind of
record).

- ref_columns: the columns that hold only the app's own numbers for the row's source (an email's number, a file's
  id). People read "email_id 12" as a broken email address; the row itself opens its email in the chat, so the chat
  and the table's files leave such a column out.
- money_findings: a cell of a money column (amount, total, fee, rate, balance ...) whose number its own email shows
  only as a plain or reference number ("Invoice Number: 2207"), never as money ("$900"): the AI took the wrong
  number. A number its emails do not show at all may be worked out (a sum), so it is only counted.
- subject_key / similar / lookalikes: other emails whose subject reads like the subjects of a table's source emails
  (the same kind of message: another person's invoice reminder, a later reply) that are not in the table. The AI is
  told, so a list built from a narrow query does not leave records out unseen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

# ------------------------------------------------------------------------------------------------ id columns
# a heading naming an item's own number: "email_id", "Email ID", "id", "item no", "#", "message number"
_REF_HEAD = re.compile(r"(?i)^\s*(?:(?:e[-_ ]?mail|mail|item|message|msg|source|row)[-_ ]?)?(?:id|no\.?|num|number|#)\s*$")


def _whole(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v >= 0 else None
    if isinstance(v, float) and v.is_integer() and v >= 0:
        return int(v)
    if isinstance(v, str) and re.fullmatch(r"\s*#?\d{1,18}\s*", v):
        return int(v.strip().lstrip("#"))
    return None


def ref_columns(columns: Sequence[str], rows: Iterable[tuple[list, list[str]]], exists: Callable[[int], bool]) -> list[int]:
    """Indexes of the columns holding only the app's numbers for each row's own source: every value a whole number
    that is one of the row's own email refs ("e:N"), or a file id one of its file refs names. A row without email
    refs counts when the heading names an id ("email_id") and the number is an email of the mailbox. rows: (values,
    refs). A column is never one with fewer than 3 values unless its heading names an id; never every column."""
    cols = list(columns)
    ok = [True] * len(cols)
    seen = [0] * len(cols)
    head_ok = [bool(_REF_HEAD.fullmatch(str(c or ""))) for c in cols]
    for values, refs in rows:
        emails = {r[2:] for r in refs if isinstance(r, str) and r.startswith("e:")}
        files = {r.split(":")[1] for r in refs if isinstance(r, str) and r[:2] in ("f:", "s:") and r.count(":") >= 1}
        for k, v in enumerate(values[:len(cols)]):
            if not ok[k] or v is None or v == "":
                continue
            seen[k] += 1
            n = _whole(v)
            if n is not None and str(n) in emails:
                continue
            if isinstance(v, str) and v.strip() and v.strip() in files:
                continue
            if n is not None and not emails and head_ok[k] and exists(n):
                continue
            ok[k] = False
    out = [k for k in range(len(cols)) if ok[k] and seen[k] and (head_ok[k] or seen[k] >= 3)]
    return out if len(out) < len(cols) else []


# ------------------------------------------------------------------------------------------------ money
# heading words of a column of money (split at _ - spaces and camelCase)
_MONEY_HEAD = {"amount", "amounts", "amt", "total", "totals", "sum", "price", "prices", "cost", "costs", "fee", "fees",
               "rate", "rates", "salary", "pay", "paid", "payment", "payments", "balance", "due", "outstanding",
               "charge", "charges", "billed", "billing", "invoiced", "revenue", "income", "spend", "spent", "budget",
               "wage", "wages", "ctc", "compensation", "money", "usd", "eur", "gbp", "inr", "dollars", "value"}
# words that make it a count, a number naming something or another kind of value ("total emails", "invoice no")
_NOT_MONEY_HEAD = {"count", "counts", "email", "emails", "message", "messages", "file", "files", "item", "items", "row",
                   "rows", "number", "no", "id", "num", "qty", "quantity", "hours", "days", "percent", "pct", "share",
                   "ratio", "date", "people", "persons", "names", "times"}
_CUR_SIGN = "$€£₹¥₩₽¢"
_CUR_CODE = r"USD|EUR|GBP|INR|CAD|AUD|SGD|AED|JPY|CHF|NZD|ZAR|Rs\.?|rs\.?"
_NUMBER = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d])")
_BEFORE_CUR = re.compile(rf"(?:[{_CUR_SIGN}]|\b(?:{_CUR_CODE}))\s?$")
# a sign after the number ("900 €") is its currency only when no other number follows it ("1 $900.00": a
# quantity, then a price)
_AFTER_CUR = re.compile(rf"^\s?(?:[{_CUR_SIGN}](?!\s?\d)|(?:{_CUR_CODE}|dollars?|euros?|rupees?|pounds?)\b(?!\s?\d)|"
                        r"/\s?(?:hr|hour|h|month|mo|year|yr|day|week|wk|annum)\b|per\s+(?:hour|month|year|day|week|annum)\b)",
                        re.I)
_BEFORE_REF = re.compile(r"(?:#|\b(?:no|nos|num|number|nr|id|ref|reference|code|invoice|invoices|order|po|ticket|case|"
                         r"account|acct|phone|tel|mobile|zip|routing|ext)\b\.?)\s*[:#-]?\s*$", re.I)
_BEFORE_WORD = re.compile(r"\b(?:amount|amt|total|fee|fees|rate|price|cost|balance|salary|pay|paid|payment|due|charge|"
                          r"charges|sum|outstanding|billed|ctc|wage|value|refund)\b[^\n\d]{0,20}$", re.I)


def _words(head: str) -> set[str]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(head or ""))
    return {w for w in re.split(r"[^A-Za-z]+", spaced.lower()) if w}


def money_head(head: str) -> bool:
    words = _words(head)
    return bool(words & _MONEY_HEAD) and not (words & _NOT_MONEY_HEAD)


def _number(v) -> float | None:
    """The one number a cell holds ("900", "$900.00", "900 USD"), or None (none, or several)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    found = _NUMBER.findall(str(v))
    if len(found) != 1:
        return None
    try:
        return float(found[0].replace(",", ""))
    except ValueError:
        return None


def _money_cells(values: list) -> bool:
    """Most of a column's text cells carry a currency sign or code: a money column whatever its heading."""
    texts = [str(v) for v in values if isinstance(v, str) and v.strip()]
    if len(texts) < 2:
        return False
    marked = sum(1 for t in texts if re.search(rf"[{_CUR_SIGN}]|\b(?:{_CUR_CODE})\b", t))
    return marked * 2 > len(texts)


def occurrences(text: str, value: float) -> list[tuple[str, str]]:
    """Each place a text writes this number: (how: "money" | "ref" | "plain", the words around it)."""
    out = []
    for m in _NUMBER.finditer(text):
        try:
            n = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if abs(n - value) > 0.005:
            continue
        before = text[max(0, m.start() - 30):m.start()]
        before_line = before.split("\n")[-1]
        after = text[m.end():m.end() + 16]
        if _BEFORE_CUR.search(before_line) or _AFTER_CUR.search(after):
            how = "money"
        elif _BEFORE_REF.search(before_line):
            how = "ref"
        elif _BEFORE_WORD.search(before_line):
            how = "money"
        else:
            how = "plain"
        around = " ".join((text[max(0, m.start() - 40):m.end() + 30]).split())
        out.append((how, around))
    return out


def money_amounts(text: str, cap: int = 8) -> list[str]:
    """The amounts a text writes as money, as written ("$900.00"), each once, in order."""
    out: list[str] = []
    for m in _NUMBER.finditer(text):
        before = text[max(0, m.start() - 30):m.start()].split("\n")[-1]
        after = text[m.end():m.end() + 16]
        sign = _BEFORE_CUR.search(before)
        if sign or _AFTER_CUR.search(after):
            shown = (sign.group(0) if sign else "") + m.group(1)
            if shown not in out:
                out.append(shown)
            if len(out) >= cap:
                break
    return out


@dataclass
class MoneyFinding:
    row: int                    # the row's number (S.No)
    column: str
    value: str                  # the cell as saved
    email: int | None           # the email it was checked in
    around: str                 # the words around the number there
    amounts: list[str] = field(default_factory=list)    # what that email writes as money


@dataclass
class MoneyCheck:
    columns: list[str] = field(default_factory=list)    # the money columns checked
    checked: int = 0            # cells checked
    wrong: list[MoneyFinding] = field(default_factory=list)
    absent: int = 0             # cells whose number its emails do not write at all (worked out, or from elsewhere)
    unchecked: int = 0          # rows left unchecked: past the emails one check reads


def money_findings(columns: Sequence[str], rows: Iterable[tuple[int, list, list[int]]],
                   text_of: Callable[[int], str], *, max_rows: int = 3000, max_sources: int = 20,
                   min_digits: int = 3, max_emails: int = 400) -> MoneyCheck:
    """Check each money cell against its row's own emails. rows: (row number, values, the row's email ids);
    text_of(email id): the email's subject, body and attachments' text. A row with more sources than max_sources
    (a total over many emails) and a number of fewer than min_digits digits are not checked; the check stops once
    max_emails emails have been read (the rows after are counted in unchecked)."""
    rows = list(rows)[:max_rows]
    cols = list(columns)
    sample = [r[1] for r in rows[:200]]
    money = [k for k, c in enumerate(cols)
             if money_head(c) or _money_cells([v[k] if k < len(v) else None for v in sample])]
    out = MoneyCheck(columns=[cols[k] for k in money])
    if not money:
        return out
    read: set[int] = set()
    for n, values, emails in rows:
        if not emails or len(emails) > max_sources:
            continue
        if len(read | set(emails)) > max_emails:
            out.unchecked += 1
            continue
        read.update(emails)
        for k in money:
            v = values[k] if k < len(values) else None
            num = _number(v)
            if num is None or len(str(int(abs(num)))) < min_digits:
                continue
            out.checked += 1
            places: list[tuple[int, str, str]] = []
            for e in emails:
                places += [(e, how, around) for how, around in occurrences(text_of(e), num)]
            if not places:
                out.absent += 1
                continue
            if any(how == "money" for _, how, _ in places):
                continue
            e, _, around = next((p for p in places if p[1] == "ref"), places[0])
            out.wrong.append(MoneyFinding(row=n, column=cols[k], value=str(v), email=e, around=around,
                                          amounts=money_amounts(text_of(e))))
    return out


# ------------------------------------------------------------------------------------------------ look-alikes
_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg|tr|sv|vs|rv|antw|reg)\s*(?:\[\d+\])?\s*[:：]\s*)+", re.I)
_STOP = {"the", "a", "an", "of", "for", "to", "and", "in", "on", "at", "with", "from", "by", "is", "are", "be", "your",
         "our", "my", "this", "that", "re", "fw", "fwd", "reg", "am", "pm"}


def subject_key(subject: str) -> frozenset[str]:
    """A subject's words that say what kind of message it is: lower case, no Re:/Fw:, no numbers or marks, plurals
    as singulars ("Invoices" = "invoice"), short joining words left out."""
    s = _PREFIX.sub("", str(subject or "")).lower()
    words = re.findall(r"[^\W\d_]+", s)
    words = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in words]
    return frozenset(w for w in words if len(w) > 1 and w not in _STOP)


def similar(a: frozenset[str], b: frozenset[str]) -> bool:
    """Two subject keys read as the same kind of message: at least 3 words in common, and most of the words of
    either (Jaccard 0.6), or nearly every word of the shorter (0.85; a name or two added to the same subject)."""
    if len(a) < 3 or len(b) < 3:
        return False
    common = len(a & b)
    if common < 3:
        return False
    return common / len(a | b) >= 0.6 or common / min(len(a), len(b)) >= 0.85


def lookalikes(sources: Iterable[int], subjects: Sequence[tuple[int, str, str]], *,
               max_sources: int = 300) -> list[tuple[int, str, str]]:
    """The emails not among sources whose subject reads like one of the sources' subjects, newest first.
    subjects: (id, date, subject) of every email of the mailbox. [] when the table has no sources or too many
    (a total over the whole mailbox is not a list of look-alike records)."""
    have = set(int(x) for x in sources)
    if not have or len(have) > max_sources:
        return []
    keys = {}
    for i, _d, s in subjects:
        if i in have:
            k = subject_key(s)
            if len(k) >= 3:
                keys[k] = True
    if not keys:
        return []
    found = []
    for i, d, s in subjects:
        if i in have:
            continue
        k = subject_key(s)
        if len(k) >= 3 and any(similar(k, src) for src in keys):
            found.append((i, d or "", s or ""))
    found.sort(key=lambda x: (x[1], x[0]), reverse=True)
    return found

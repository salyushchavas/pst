"""Grades one answer against its gold, by code. The unit is the whole answer: one wrong value fails it.

grade(gold, answer) -> {"verdict": "right" | "wrong" | "unfinished" | "cut" | "look", "why": [...], and the parts: "fields" (stated right, asked),
"records" (found, wanted, extra)}. "right" only when nothing in the answer leaves a doubt; "look": a person must read it (it denies something, it
gives another number or date than the truth has, it names several records in one sentence, a question back, an either/or gold, rows the
gold does not have): never counted as right by itself. What code cannot see at all, such as two people's parts exchanged, passes: the
"right" ones are read by a person too before a number is called accuracy. "cut": the evaluation's own spending limit ended it, so it says
nothing about the app; "timeout": the evaluation's own clock did.
answer: {"text", "tables": [{"columns", "rows"}], "files": [{"name", "ext", "text"}], "finished", "cut", "timeout", "asked": the question,
"shown": what the AI was given, in this question and those before it}."""
from __future__ import annotations

import re
from calendar import monthrange

from check_tasks import MONTHS, _is_day, _is_number, folded, num, stands

_NOT_THERE = re.compile(r"\b(?:no|not|none|nothing|nobody|never|neither|cannot|can't|couldn't|could not|unable|didn't|doesn't|don't|isn't|wasn't|"
                        r"aren't|weren't|hasn't|haven't|without|missing|unreadable|damaged)\b", re.I)
# an answer that denies, corrects or doubts something is read by a person: "She does not pay 1,225" holds the right number
_DENIES = re.compile(r"\b(?:no|not|none|nothing|nobody|never|neither|nor|cannot|\w+n't|instead|rather|without|only an?|proposed|out of date|unclear|unsure)\b", re.I)
_CURRENCY = {"$": r"\$|\b(?:us|ca|au|sg|nz|hk)d\b|\bdollars?\b", "€": r"€|\beur\b|\beuros?\b", "£": r"£|\bgbp\b|\bpounds?\b", "₹": r"₹|\binr\b|\brs\b|\brupees?\b"}
_MD_ROW = re.compile(r"^\s*\|.*\|\s*$")
_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d{1,3}[.)])\s+")
_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
_MONTH = "|".join(f"{m[:3]}(?:{m[3:]})?" if m != "september" else "sept?(?:ember)?" for m in MONTHS)
_DAY_FORMS = (
    (re.compile(rf"(?<![\w.])(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({_MONTH})\b\.?(?:,? (\d{{4}})(?!\d))?", re.I), (1, 2, 3)),
    (re.compile(rf"\b({_MONTH})\b\.? (\d{{1,2}})(?:st|nd|rd|th)?(?![\d:]|\.\d)(?:,? (\d{{4}})(?!\d))?", re.I), (2, 1, 3)))


def _days(text: str) -> str:
    """Every date in one form: 2025-12-18, or "18 december" where no year stands. "18 December 2024" is no 18 December 2025."""
    text = re.sub(rf"\bend of ({_MONTH})\b\.? (\d{{4}})", lambda m: _iso(monthrange(int(m[2]), _month(m[1]))[1], m[1], m[2]), text, flags=re.I)
    text = re.sub(r"(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d|\.\d)", lambda m: _iso(m[1], int(m[2]), m[3]) if 0 < int(m[2]) < 13 else m[0], text)
    for form, (d, mo, y) in _DAY_FORMS:
        text = form.sub(lambda m: _iso(m[d], m[mo], m[y]), text)        # noqa: B023 - used at once
    return text


def _month(name) -> int:
    return name if isinstance(name, int) else next(i for i, m in enumerate(MONTHS, 1) if m.startswith(name.lower()[:3]))


def _iso(day, month, year) -> str:
    return f"{year}-{_month(month):02d}-{int(day):02d}" if year else f"{int(day)} {MONTHS[_month(month) - 1]}"


def _clean(text: str) -> str:
    text = re.sub(r"\[#?\d+(?:\s*,\s*#?\d+)*\]|\[\[[^\]]*\]\]|(?<!\w)#\d+", " ", text or "")       # the emails cited are no values
    text = text.replace("**", "").replace("\u2011", "-").replace("\u2010", "-").replace("\u2212", "-").replace("\u2019", "'")
    text = re.sub(r"[\u202f\u2009\u00a0]", " ", text)
    text = _days(text)
    text = re.sub(r"(?<![\d.,-])\d{1,3}(?:\.\d{3})+,\d\d(?!\d)", lambda m: m[0].replace(".", "").replace(",", "."), text)       # 1.225,00
    # 12 544.00: thousands with a space between them (never a count beside a number: "2 150.00" has no such look with three digits each)
    return re.sub(r"(?<![\d.,/-])\d{1,3}(?:[ ']\d{3})+(?![\d,/-])", lambda m: re.sub(r"[ ']", "", m[0]), text)


def lines_of(answer: dict) -> list[str]:
    """Every line a reader sees: the words, the rows of the tables drawn under them, the rows of the files made."""
    out = [folded(x) for x in _clean(answer.get("text") or "").splitlines() if x.strip()]
    for t in answer.get("tables") or []:
        out += _rows_of(t)
    for f in answer.get("files") or []:
        out += _file_lines(f)
    return out


def _rows_of(table: dict) -> list[str]:
    return [folded(_clean(" | ".join(str(v if v is not None else "") for v in row))) for row in table["rows"]]


def _file_lines(f: dict) -> list[str]:
    return [folded(_clean(x)) for x in (f.get("text") or "").splitlines() if x.strip()]


def _says(value: str, text: str) -> bool:
    """The value stands in the text, a small count also in words."""
    if stands(value, text):
        return True
    return bool(re.fullmatch(r"\d{1,2}", value.strip()) and int(value) < len(_WORDS) and
                re.search(rf"\b(?:{_WORDS[int(value)]}{'|twice' if int(value) == 2 else '|once' if int(value) == 1 else ''})\b", text))


def _any(values, text: str) -> bool:
    return any(_says(str(v), text) for v in values)


def _at(names, text: str) -> int:
    """Where a record's name begins in a line, -1 for nowhere."""
    from check_tasks import ways
    at = [m.start() for n in names for w in ways(str(n)) if stands(str(n), text) and (m := re.search(re.escape(w), text))]
    return min(at, default=-1)


def _records(want: dict, lines: list[str], rows: list[str]) -> dict:
    """lines: where the records are read; rows: those of them that are a list's own rows (a row no record stands in is one too many)."""
    found, wrong, missing, doubt = 0, [], [], []
    keys = [[str(k) for k in r["key"]] for r in want["rows"]]
    for r, names in zip(want["rows"], keys):
        # a row's fields are read on its own line; in running words, up to where the next record's name stands
        mine = [x for x in lines if _any(names, x)]
        if not mine:
            missing.append(names[0])
            continue
        near, loose = [], []
        for x in mine:
            starts = sorted(p for k in keys if (p := _at(k, x)) >= 0)
            at = _at(names, x)
            if len(starts) > 1:                                     # several records in one sentence: its own piece
                near.append(x[at:next((p for p in starts if p > at), len(x))])
                loose.append(x)
            else:
                near.append(x)
            i = lines.index(x)
            for y in lines[i + 1:i + 6]:                          # a list with its details on the lines under it
                if any(_any(k, y) for k in keys if k is not names):
                    break
                near.append(y)
        off = [f for f, vals in (r.get("fields") or {}).items() if not any(_any(vals, x) for x in near)]
        unsure = [f for f in off if any(_any(r["fields"][f], x) for x in loose)]
        doubt += [f"{names[0]}: {f}" for f in unsure]
        wrong += [f"{names[0]}: {f}" for f in off if f not in unsure]
        found += not off
    extra = sum(1 for x in rows if x.strip(" |-") and not any(_any(k, x) for k in keys)) if want.get("complete") else 0
    return {"wanted": len(keys), "found": found, "missing": missing, "wrong": wrong, "extra": extra, "doubt": doubt}


def _gold_values(gold: dict) -> list[str]:
    out = [str(v) for ways in gold.get("must") or [] for v in ways]
    for r in (gold.get("records") or {}).get("rows") or []:
        out += [str(k) for k in r["key"]] + [str(v) for vals in (r.get("fields") or {}).values() for v in vals]
    return out


def _others(gold: dict, said: list[str], asked: str) -> list[str]:
    """Numbers and dates in the answer's words that neither the truth nor the question has: "from 1.60 to 1.75" holds the right 1.75."""
    values, out = _gold_values(gold), []
    known = " \n ".join([folded(_clean(v)) for v in values] + [folded(_clean(asked))])
    nums = {round(num(v), 4) for v in values if _is_number(v)} | {round(float(x), 4) for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", known)}
    nums |= {len((gold.get("records") or {}).get("rows") or [])}          # "all 6 cheques"
    days = [v for v in values if _is_day(v)]
    for line in said:
        line = _BULLET.sub("", line)
        for d in re.findall(rf"\d{{4}}-\d\d-\d\d|\b\d{{1,2}} (?:{'|'.join(MONTHS)})\b", line):
            if not any(stands(v, d) for v in days) and d not in known:
                out.append(d)
        line = re.sub(rf"\d{{4}}-\d\d-\d\d|\b\d{{1,2}} (?:{'|'.join(MONTHS)})\b|\b(?:{'|'.join(MONTHS)}) \d{{4}}\b|\b\d{{1,2}}:\d\d\b", " ", line)
        out += [x for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w]|\.\d)", line) if round(float(x), 4) not in nums]
        out += [w for w in re.findall(rf"\b(?:{'|'.join(_WORDS[2:])})\b", line) if _WORDS.index(w) not in nums and w not in known]
    return list(dict.fromkeys(out))


def grade(gold: dict, answer: dict) -> dict:
    out = {"verdict": "right", "why": [], "fields": [0, 0], "records": None}
    lines = lines_of(answer)
    whole = " \n ".join(lines)
    text = _clean(answer.get("text") or "")
    own = [folded(x) for x in text.splitlines() if x.strip()]
    said = " \n ".join(own)
    for k, why in (("cut", "ended by the evaluation's spending limit"), ("timeout", "ended by the evaluation's clock")):
        if answer.get(k):
            return {**out, "verdict": k, "why": [why]}
    if not answer.get("finished") or not whole.strip():
        return {**out, "verdict": "unfinished", "why": ["no finished answer"]}
    bad: list[str] = []
    look: list[str] = []
    for ways in gold.get("must") or []:
        ok = _any(ways, whole)
        out["fields"][0] += ok
        out["fields"][1] += 1
        if not ok:
            bad.append(f"not said: {ways[0]}")
    for value, why in gold.get("must_not") or []:
        if stands(str(value), whole):                               # what a right answer has no reason to say
            bad.append(f"says {value} ({why})")
    if answer.get("shown") is not None:
        given = answer["shown"].lower()
        bad += [f"a currency nothing shown gives: {s}" for s in dict.fromkeys(re.findall(r"(?<![\w$])([$€£₹])\s?\d", text)) if not re.search(_CURRENCY[s], given)]
    if "wrong as the answer" in (gold.get("note") or "").lower():   # a trap a good answer may name on the way: read it
        look.append(gold["note"])
    file = gold.get("file")
    kind = str((file.get("kind") if isinstance(file, dict) else file) or "").lower()
    kind = {"excel": "xlsx", "word": "docx", "powerpoint": "pptx"}.get(kind, kind)
    made = [f for f in answer.get("files") or [] if f["ext"] == kind]
    if kind == "chart":
        if not answer.get("charts"):
            bad.append("no chart was made")
        look.append("a chart: what it draws is for a person")
    elif kind:
        if not made:
            bad.append(f"no {kind} was made (made: {', '.join(f['ext'] for f in answer.get('files') or []) or 'nothing'})")
        elif not any((f.get("text") or "").strip() for f in made):
            look.append(f"what stands in the {kind} could not be read by code")
        for c in (file.get("columns") or []) if isinstance(file, dict) and made and kind in ("csv", "xlsx") else []:
            if not any(folded(str(c)) in x for f in made for x in _file_lines(f)[:4]):
                look.append(f"no column named {c} in the file")
    if want := gold.get("records"):
        in_file = [x for f in made for x in _file_lines(f)] if kind in ("csv", "xlsx") and made else []
        rows = [x for t in answer.get("tables") or [] for x in _rows_of(t)]
        if in_file:                                                 # a file was asked for: it is what the user keeps
            got = _records(want, in_file, in_file[1:])
        else:
            md = [x for x in own if _MD_ROW.match(x) and x.strip(" |-:")]
            got = _records(want, lines, [*rows, *md[1:], *(x for x in own if _BULLET.match(x) and re.search(r"\d", _BULLET.sub("", x)))])
        out["records"] = got
        out["fields"][0] += got["found"]
        out["fields"][1] += got["wanted"]
        bad += [f"missing: {', '.join(got['missing'][:6])}"] if got["missing"] else []
        bad += [f"wrong or not said: {x}" for x in got["wrong"][:6]]
        look += [f"not clear whose it is: {x}" for x in got["doubt"][:6]]
        if got["extra"]:
            look.append(f"{got['extra']} rows the truth does not have")
        if want.get("complete") and (names := [n for n in dict.fromkeys(re.findall(r"\b[A-Z][a-z]+ [A-Z][a-z]+\b", text)) if not any(
                w in " ".join(folded(v) for v in [*_gold_values(gold), answer.get("asked") or ""]) for w in folded(n).split())]):
            look.append(f"names the truth does not have: {', '.join(names[:4])}")
    if gold.get("absent"):
        if not _NOT_THERE.search(said):
            bad.append("does not say that it is not there")
        look.append("says it is not there: no value may be given as if it were")
    else:
        if gold.get("must") or gold.get("records"):
            if others := _others(gold, own, answer.get("asked") or ""):
                look.append(f"also gives {', '.join(others[:6])}")
        asked = set(folded(answer.get("asked") or "").split())      # "without the float" is the question's own
        if m := next((m for m in _DENIES.finditer(said) if m[0] not in asked), None):
            look.append(f"denies or doubts something: {said[max(0, m.start() - 40):m.end() + 40]}")
    if gold.get("either"):
        look.append(f"either: {gold['either']}")
    if bad and not (answer.get("tables") or answer.get("files")) and "?" in text and len(text.split()) < 80 and not any(x.startswith("says ") for x in bad):
        look, bad = ["asks back instead of answering", *bad, *look], []
    out["why"] = bad + look
    out["verdict"] = "wrong" if bad else "look" if look else "right"
    return out

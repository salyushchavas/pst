"""Grades one answer against its gold, by code. The unit is the whole answer: one wrong value fails it.

grade(gold, answer) -> {"verdict": "right" | "wrong" | "unfinished" | "look", "why": [...], and the parts: "fields" (stated right, asked),
"records" (found, wanted, extra)}. "look": a person must read it (a question back, an either/or gold, a table with rows the gold does
not have): never counted as right by itself. answer: {"text", "tables": [{"columns", "rows"}], "files": [{"name", "ext", "text"}], "finished"}."""
from __future__ import annotations

import re

from check_tasks import folded, stands

_NOT_THERE = re.compile(r"\b(?:no|not|none|nothing|nobody|never|neither|cannot|can't|couldn't|could not|unable|didn't|doesn't|don't|isn't|wasn't|"
                        r"aren't|weren't|hasn't|haven't|without|missing|unreadable|damaged)\b", re.I)
_MD_ROW = re.compile(r"^\s*\|.*\|\s*$")


def _clean(text: str) -> str:
    text = re.sub(r"\[#?\d+(?:\s*,\s*#?\d+)*\]|\[\[[^\]]*\]\]", " ", text or "")       # the emails cited are no values
    return text.replace("**", "").replace("\u202f", " ").replace("\u00a0", " ").replace("\u2011", "-").replace("\u2010", "-").replace("\u2212", "-") \
        .replace("\u2019", "'")


def lines_of(answer: dict) -> list[str]:
    """Every line a reader sees: the words, the rows of the tables drawn under them, the rows of the files made."""
    out = [folded(x) for x in _clean(answer.get("text") or "").splitlines() if x.strip()]
    for t in answer.get("tables") or []:
        out += [folded(_clean(" | ".join(str(v if v is not None else "") for v in row))) for row in t["rows"]]
    for f in answer.get("files") or []:
        out += [folded(_clean(x)) for x in (f.get("text") or "").splitlines() if x.strip()]
    return out


def _any(values, text: str) -> bool:
    return any(stands(str(v), text) for v in values)


def _records(want: dict, answer: dict, lines: list[str]) -> dict:
    found, wrong, missing = 0, [], []
    whole = "\n".join(lines)
    keys = [[str(k) for k in r["key"]] for r in want["rows"]]
    for r, names in zip(want["rows"], keys):
        # a row's fields are read on its own line; in running words, up to where the next record's name stands
        mine = [x for x in lines if _any(names, x)]
        if not mine:
            missing.append(names[0])
            continue
        near = list(mine)
        for x in mine:
            at = lines.index(x)
            for y in lines[at + 1:at + 6]:                          # a list with its details on the lines under it
                if any(_any(k, y) for k in keys if k is not names):
                    break
                near.append(y)
        off = [f"{names[0]}: {f}" for f, vals in (r.get("fields") or {}).items() if not any(_any(vals, x) for x in near)]
        wrong += off
        found += not off
    extra = 0
    rows = [folded(_clean(" | ".join(str(v if v is not None else "") for v in row))) for t in answer.get("tables") or [] for row in t["rows"]]
    rows += [x for x in lines if _MD_ROW.match(x)][2:] if not rows else []
    if want.get("complete"):
        extra = sum(1 for x in rows if x.strip(" |-") and not any(_any(k, x) for k in keys) and not re.search(r"\btotal\b", x))
    return {"wanted": len(keys), "found": found, "missing": missing, "wrong": wrong, "extra": extra, "seen": bool(whole)}


def grade(gold: dict, answer: dict) -> dict:
    out = {"verdict": "right", "why": [], "fields": [0, 0], "records": None}
    lines = lines_of(answer)
    whole = " \n ".join(lines)
    said = folded(_clean(answer.get("text") or ""))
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
    if "wrong as the answer" in (gold.get("note") or "").lower():   # a trap a good answer may name on the way: read it
        look.append(gold["note"])
    if want := gold.get("records"):
        got = out["records"] = _records(want, answer, lines)
        out["fields"][0] += got["found"]
        out["fields"][1] += got["wanted"]
        bad += [f"missing: {', '.join(got['missing'][:6])}"] if got["missing"] else []
        bad += [f"wrong or not said: {x}" for x in got["wrong"][:6]]
        if got["extra"]:
            look.append(f"{got['extra']} rows the truth does not have")
    if gold.get("absent"):
        if not _NOT_THERE.search(said):
            bad.append("does not say that it is not there")
        look.append("says it is not there: no value may be given as if it were")
    if gold.get("either"):
        look.append(f"either: {gold['either']}")
    if want := gold.get("file"):
        kind = str(want.get("format") if isinstance(want, dict) else want).lower()
        made = [f["ext"] for f in answer.get("files") or []] + (["chart"] if answer.get("charts") else [])
        if kind not in made and not (kind == "excel" and "xlsx" in made):
            bad.append(f"no {kind} was made (made: {', '.join(made) or 'nothing'})")
    out["why"] = bad + look
    out["verdict"] = "wrong" if bad else "look" if look else "right"
    return out

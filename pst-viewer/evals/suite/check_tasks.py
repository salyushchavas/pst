"""Builds every world and proves every task from the raw emails and files (never from the product's index).

    cd pst-viewer; PYTHONPATH=.:tests .venv/bin/python evals/suite/check_tasks.py [world ...]

A turn of a task has beside its question and gold a list "proof": pairs [value, expression]. The expression is
worked out from the emails and files as they stand in mail.db and blobs/ (read here by a small reader of its own) and
must give the value. "rows" as the value stands for the gold's records; true for a statement. What the expressions may use:

    M(subject=, sender=, to=, body=, after=, before=)   the emails (dicts: day, when, sender, email, to, subject, body, files), oldest first
    R(file, version)      the rows of a spreadsheet as dicts, without total and subtotal rows; version 0 the first one sent, -1 the last
    T(file, version)      the text of a file;  n_versions(file)  how many different ones were sent
    num(x) S(list) pick(pattern, text) picks(pattern, text) nowhere(words...) unreadable(file) days(a, b) flip("Last, First")

tasks_talk.json (chats of up to six turns on one subject, asked in short, misspelt words) is held to the same rules. Its turns have two
more strings, for the person who reads the answers: "intent", what this user really wants to know, and "good", what a very good colleague
would reply (how much and what kind of answer). A note with the words "Wrong as the answer" sends an answer to a person (grade.py)."""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import allworlds as worlds  # noqa: E402

GROUPS = ["fact", "count", "total", "compare", "list", "thread", "absent", "ambiguous", "unreadable", "chart_or_file", "followup", "history", "explain", "small_talk"]
AT_LEAST = {"fact": 12, "count": 10, "total": 12, "compare": 10, "list": 14, "thread": 10, "absent": 10, "ambiguous": 6, "unreadable": 5, "chart_or_file": 6, "followup": 15}
TALK = {"longest": 6, "long chat": 5, "long chats": 10, "turns": 55}              # tasks_talk.json: its own counts
WORDS = ["words_a_dev", "words_a_heldout", "words_b_dev", "words_b_heldout"]                # other wordings: tasks with "needs" and, a turn, "mails"
STRESS = [n for n in ("stress_dev", "stress_heldout") if (HERE / f"tasks_{n}.json").exists()]          # the critical ones, of the same form
WORDS += STRESS
GOLD_KEYS = {"must", "must_not", "records", "absent", "either", "file", "sources", "note"}
MONTHS = "january february march april may june july august september october november december".split()
_TOTAL = re.compile(r"^\s*(grand total|sub-?total|total)\b", re.I)


# ------------------------------------------------------------------------------------------------ reading raw files
def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1]


def xlsx_rows(data: bytes) -> list[list]:
    """All rows of the first sheet; a cell with the date style becomes "YYYY-MM-DD", an empty cell ""."""
    with zipfile.ZipFile(BytesIO(data)) as z:
        shared = ["".join(t.text or "" for t in si.iter() if _tag(t) == "t") for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml"))]
        root = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
    out = []
    for row in (e for e in root.iter() if _tag(e) == "row"):
        cells = {}
        for c in row:
            ref = re.match(r"[A-Z]+", c.get("r")).group()
            col = 0
            for ch in ref:
                col = col * 26 + ord(ch) - 64
            v = next((x.text for x in c if _tag(x) == "v"), None)
            if v is None:
                cells[col] = ""
            elif c.get("t") == "s":
                cells[col] = shared[int(v)]
            elif c.get("s") == "1":
                cells[col] = (date(1899, 12, 30) + timedelta(days=int(float(v)))).isoformat()
            else:
                cells[col] = float(v)
        out.append([cells.get(i, "") for i in range(1, max(cells, default=0) + 1)])
    return out


def csv_rows(data: bytes) -> list[list]:
    import csv
    return [list(r) for r in csv.reader(data.decode().splitlines())]


def file_rows(name: str, data: bytes) -> list[list]:
    return csv_rows(data) if name.endswith(".csv") else xlsx_rows(data)


def file_text(name: str, data: bytes) -> str | None:
    """The text of a file, or None when nobody can read it."""
    try:
        if name.endswith((".xlsx", ".csv")):
            return "\n".join(" | ".join(_plain(c) for c in r) for r in file_rows(name, data))
        if name.endswith(".docx"):
            with zipfile.ZipFile(BytesIO(data)) as z:
                root = ElementTree.fromstring(z.read("word/document.xml"))
            return "\n".join("".join(t.text or "" for t in p.iter() if _tag(t) == "t") for p in root.iter() if _tag(p) == "p")
        if name.endswith(".pdf"):
            if not data.startswith(b"%PDF"):
                return None
            return "\n".join(re.sub(r"\\([()\\])", r"\1", x) for x in re.findall(r"\(((?:\\.|[^()\\])*)\) Tj", data.decode("latin-1")))
        return data.decode()
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        return None


def _plain(v) -> str:
    return f"{v:g}" if isinstance(v, float) and v == int(v) and abs(v) < 1e6 else str(v if not isinstance(v, float) else round(v, 4))


# ------------------------------------------------------------------------------------------------ comparing values
def num(x) -> float:
    if isinstance(x, (int, float)):
        return float(x)
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(x))
    if not m:
        raise ValueError(f"no number in {x!r}")
    return float(m.group().replace(",", ""))


def _is_number(s: str) -> bool:
    return bool(re.fullmatch(r"(?:[A-Z]{3} |[$€£])?-?\d[\d,]*(?:\.\d+)?%?", s.strip()))


def _is_day(s: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d\d-\d\d", s))


def ways(value: str) -> list[str]:
    """Every way the value may stand in a raw text (lower case, numbers without commas)."""
    v = " ".join(value.lower().split())
    if _is_day(v):
        x = date.fromisoformat(v)
        month = MONTHS[x.month - 1]
        return [v, f"{x.day} {month}", f"{month} {x.day}", f"{x:%d/%m/%Y}", f"{x:%m/%d/%Y}"]
    if _is_number(value):
        n = num(value)
        return list(dict.fromkeys([f"{n:.2f}", _plain(n), f"{n:.0f}" if n == int(n) else f"{n:g}", v.strip("$€£%")]))
    return [v]


def folded(text: str) -> str:
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text.lower())
    return " ".join(text.split())


def stands(value: str, text: str) -> bool:
    """text must be folded"""
    for w in ways(value):
        if re.search(rf"(?<![\w.]){re.escape(w)}(?!\d|\.\d|\w)" if w[:1].isalnum() and w[-1:].isalnum() else re.escape(w), text):
            return True
    return False


def same(value, got) -> bool:
    if isinstance(value, bool) or isinstance(got, bool):
        return value is got
    if isinstance(got, (int, float)) and not isinstance(value, (list, dict)):
        try:
            return _is_number(str(value)) and abs(num(value) - got) < 0.006
        except ValueError:
            return False
    return " ".join(str(value).lower().split()) == " ".join(str(got).lower().split())


# ------------------------------------------------------------------------------------------------ a world, read back
class World:
    def __init__(self, name: str, root: Path):
        self.name, self.root = name, root
        db = sqlite3.connect(root / "mail.db")
        self.mails = []
        self.files: dict[str, list[bytes]] = {}               # name -> the different contents, in the order they came
        self.where: dict[str, list[dict]] = defaultdict(list)
        for i, date_, sn, se, to, subj, body in db.execute("SELECT id, date, sender_name, sender_email, to_text, subject, body_text FROM items WHERE item_type='mail' ORDER BY date, id"):
            m = {"id": i, "when": date_, "day": date_[:10], "sender": sn, "email": se, "to": to, "subject": subj, "body": body, "files": []}
            for fname, blob in db.execute("SELECT filename, blob FROM attachments WHERE item_id=? ORDER BY position", (i,)):
                data = (root / "blobs" / blob[:2] / blob).read_bytes()
                m["files"].append(fname)
                self.where[fname].append(m)
                if data not in self.files.setdefault(fname, []):
                    self.files[fname].append(data)
            self.mails.append(m)
        db.close()
        self.texts = {(f, i): file_text(f, data) for f, v in self.files.items() for i, data in enumerate(v)}
        self.all = folded("\n".join([self._head(m) + m["body"] for m in self.mails] + [f"{f}\n{t or ''}" for (f, _), t in self.texts.items()]))
        self.last = self.mails[-1]["day"]
        self.env = {"M": self.M, "R": self.R, "T": self.T, "num": num, "S": lambda xs: round(sum(xs), 2), "nowhere": self.nowhere, "unreadable": self.unreadable, "pick": self.pick, "n_versions": lambda f: len(self.files[f]),
                    "picks": lambda p, t: re.findall(p, t), "flip": lambda n: " ".join(reversed([x.strip() for x in n.split(",")])) if "," in n else n, "Counter": Counter,
                    "days": lambda a, b: (date.fromisoformat(b) - date.fromisoformat(a)).days, "iso": self.iso, "re": re, "defaultdict": defaultdict}

    @staticmethod
    def _head(m) -> str:
        return f"{m['subject']}\n{m['sender']} {m['email']}\n{m['to']}\n{m['day']}\n"

    def M(self, subject="", sender="", to="", body="", after="", before="") -> list[dict]:
        low = [(k, v.lower()) for k, v in (("subject", subject), ("to", to), ("body", body)) if v]
        return [m for m in self.mails if all(v in m[k].lower() for k, v in low) and sender.lower() in f"{m['sender']} {m['email']}".lower()
                and (not after or m["day"] >= after) and (not before or m["day"] <= before)]

    def R(self, name, version=-1, totals=False) -> list[dict]:
        head, *rows = file_rows(name, self.files[name][version])
        rows = [dict(zip(head, [*r, *[""] * len(head)])) for r in rows]
        return rows if totals else [r for r in rows if not any(_TOTAL.match(str(c)) for c in r.values())]

    def T(self, name, version=-1) -> str:
        return self.texts[(name, range(len(self.files[name]))[version])] or ""

    def nowhere(self, *words) -> bool:
        return all(folded(w) not in self.all for w in words)

    def unreadable(self, name) -> bool:
        return all(self.texts[(name, i)] is None for i in range(len(self.files[name])))

    @staticmethod
    def pick(pattern, text) -> str:
        m = re.search(pattern, text)
        if not m:
            raise ValueError(f"{pattern!r} is not in the text")
        return m.group(1) if m.groups() else m.group()

    @staticmethod
    def iso(text) -> str:
        """"14 March 2025" or "March 14, 2025" -> "2025-03-14"."""
        m = re.search(r"(\d{1,2}) ([A-Z][a-z]+) (\d{4})|([A-Z][a-z]+) (\d{1,2}), (\d{4})", text)
        a = m.groups()
        day, mon, y = (a[0], a[1], a[2]) if a[0] else (a[4], a[3], a[5])
        return f"{y}-{MONTHS.index(mon.lower()) + 1:02d}-{int(day):02d}"

    def source_text(self, name: str) -> str | None:
        """What stands in the emails of this subject (with or without RE:/FW:), or in all versions of this file."""
        if name in self.files:
            return folded(name + "\n" + "\n".join(self.texts[(name, i)] or "" for i in range(len(self.files[name]))) + "\n" + "\n".join(self._head(m) for m in self.where[name]))
        def bare(s):
            return re.sub(r"^(?:(?:re|fw):\s*)+", "", s.lower())
        got = [m for m in self.mails if bare(m["subject"]) == bare(name)]
        return folded("\n".join(self._head(m) + m["body"] for m in got)) if got else None


# ------------------------------------------------------------------------------------------------ one turn
def check_turn(w: World, group: str, turn: dict) -> list[str]:
    bad = []
    g = turn["gold"]
    if set(g) != GOLD_KEYS:
        bad.append(f"gold has the keys {sorted(g)}")
        return bad
    proofs = turn.get("proof") or []
    proven, table = [], None
    for value, expr in proofs:
        try:
            got = eval(expr, dict(w.env))                                       # our own expressions, from this repository
        except Exception as e:                                                  # noqa: BLE001 - any fault of a proof is a finding
            bad.append(f"the proof of {value!r} breaks: {type(e).__name__}: {e}")
            continue
        if value == "rows":
            table = got
        elif same(value, got):
            proven.append(value)
        else:
            bad.append(f"proof: {value!r} expected, the raw mailbox gives {got!r}")
    texts = {}
    for s in g["sources"]:
        texts[s] = w.source_text(s)
        if texts[s] is None:
            bad.append(f"the source {s!r} is not in the world")
    text = " \n ".join(t for t in texts.values() if t)
    small = re.compile(r"\d{1,3}")
    flat = []
    for fact in g["must"]:
        if not fact or not all(isinstance(x, str) and x.strip() for x in fact):
            bad.append(f"an empty fact in must: {fact}")
            continue
        flat += fact
        by_proof = any(same(p, a) or p == a for p in proven for a in fact if not isinstance(p, bool))
        need = group in ("count", "total") or any(small.fullmatch(a) for a in fact)
        if not by_proof and (need or not any(stands(a, text) for a in fact)) and group != "small_talk":
            bad.append(f"must {fact}: {'needs a proof' if need else 'neither in the sources nor proven'}")
    for value, why in g["must_not"]:
        if not why:
            bad.append(f"must_not {value!r} has no reason")
        if any(same(value, num(a)) if _is_number(a) and _is_number(value) else value.lower() == a.lower() for a in flat):
            bad.append(f"must_not {value!r} is also a right value")
        ok = any(same(p, value) or p == value for p in proven if not isinstance(p, bool))
        if not ok and (small.fullmatch(value) or not stands(value, w.all)):
            bad.append(f"must_not {value!r} neither stands in the world nor is proven as a wrong way")
    note = folded(g["note"])
    for p in proven:
        if not isinstance(p, bool) and not any(p == a or same(p, a) for a in [*flat, *(v for v, _ in g["must_not"])]) and not stands(str(p), note):
            bad.append(f"the proven value {p!r} is neither in must nor in must_not nor in the note")
    rec = g["records"]
    if rec is not None:
        rows = rec["rows"]
        if table is None:
            bad.append("records without a proof of its rows")
        else:
            items = table.items() if isinstance(table, dict) else [(k, {}) for k in table]
            items = list(items)
            if len(items) != len(rows):
                bad.append(f"records: {len(rows)} rows in the gold, {len(items)} in the mailbox: {[k for k, _ in items]}")
            for k, fields in items:
                hit = [r for r in rows if any(same(a, k) for a in r["key"])]
                if len(hit) != 1:
                    bad.append(f"records: {k!r} fits {len(hit)} gold rows")
                    continue
                for f, v in fields.items():
                    want = hit[0]["fields"].get(f)
                    if want is None or not any(same(a, v) for a in want):
                        bad.append(f"records: {k!r}.{f} is {v!r} in the mailbox, {want!r} in the gold")
                left = set(hit[0]["fields"]) - set(fields)
                for f in left:
                    if not any(stands(a, text) for a in hit[0]["fields"][f]):
                        bad.append(f"records: {k!r}.{f} {hit[0]['fields'][f]} not found in the sources")
        for r in rows:
            if not any(stands(a, w.all) for a in r["key"]):
                bad.append(f"records: no way to write {r['key']} stands in the world")
        if len({r["key"][0] for r in rows}) != len(rows):
            bad.append("records: a key twice")
    if g["file"]:
        if g["file"]["kind"] not in ("xlsx", "csv", "pdf", "docx") or not g["file"]["columns"]:
            bad.append("file: kind or columns")
        if rec and rec["complete"] and g["file"]["rows"] != len(rec["rows"]):
            bad.append(f"file: {g['file']['rows']} rows, records {len(rec['rows'])}")
    if g["absent"] and True not in proven:
        bad.append("absent without a proof")
    if group == "ambiguous" and not g["either"]:
        bad.append("ambiguous without either")
    if not (g["must"] or rec or g["absent"] or g["either"] or g["note"]):
        bad.append("nothing to grade by")
    if group != "small_talk" and not g["sources"] and not (g["absent"] and any("nowhere(" in e for _, e in proofs)):
        bad.append("no sources")
    return bad


def main() -> int:
    t0 = time.time()
    only = set(sys.argv[1:])
    sets = {n: json.loads((HERE / f"tasks_{n}.json").read_text()) for n in ("dev", "heldout", "talk", *WORDS)}
    bad: list[str] = []
    ids = Counter(t["id"] for ts in sets.values() for t in ts)
    bad += [f"{i}: the id is used {n} times" for i, n in ids.items() if n > 1]
    asked = Counter(t["turns"][0]["q"].strip().lower() for ts in sets.values() for t in ts)
    bad += [f"asked twice: {q!r}" for q, n in asked.items() if n > 1]
    for name, tasks in sets.items():
        by = {t["id"]: t for t in tasks}
        for t in tasks:
            if t["group"] not in GROUPS or t["world"] not in worlds.WORLDS or not t["why"] or not t["turns"]:
                bad.append(f"{t['id']}: group, world, why or turns")
            if t["group"] == "followup" and not 2 <= len(t["turns"]) <= (TALK["longest"] if name == "talk" else 5):
                bad.append(f"{t['id']}: a chat of {len(t['turns'])} turns")
            if name == "talk":
                bad += [f"{t['id']} turn {i}: no {k}" for i, x in enumerate(t["turns"], 1) for k in ("intent", "good") if not (isinstance(x.get(k), str) and x[k].strip())]
            if t["same_as"]:
                b = by.get(t["same_as"])
                if not b or b["same_as"] or b["world"] != t["world"] or [x["gold"] for x in b["turns"]] != [x["gold"] for x in t["turns"]]:
                    bad.append(f"{t['id']}: is not another wording of {t['same_as']}")
    base = {n: [t for t in ts if not t["same_as"]] for n, ts in sets.items()}

    def told(t):
        return (t["world"], json.dumps([[sorted(map(sorted, x["gold"]["must"])), x["gold"]["records"]] for x in t["turns"]], sort_keys=True), t["turns"][-1]["gold"]["either"])
    dev = {told(t): t["id"] for t in base["dev"] if t["turns"][0]["gold"]["must"] or t["turns"][0]["gold"]["records"]}
    bad += [f"{t['id']} has the same answer as the dev task {dev[told(t)]}" for t in base["heldout"] if told(t) in dev]
    bad += [f"{t['id']} has the same answer as the dev task {dev[told(t)]}" for t in base["talk"] if told(t) in dev]
    secret = {told(t) for t in base["heldout"]}                 # developers read the talk tasks; which held-out task it is, is not said
    secret |= {told(t) for n in WORDS if n.endswith("_heldout") for t in base[n]}
    bad += [f"{t['id']} has the same answer as a held-out task" for t in base["talk"] + [t for n in WORDS if n.endswith("_dev") for t in base[n]] if (t["turns"][0]["gold"]["must"] or t["turns"][0]["gold"]["records"]) and told(t) in secret]
    have = Counter(t["group"] for t in base["heldout"])
    if not only:
        bad += [f"heldout: {have[g]} tasks of the group {g}, at least {n} wanted" for g, n in AT_LEAST.items() if have[g] < n]
        if len(base["heldout"]) < 110 or len(base["dev"]) < 28:
            bad.append(f"too few tasks: {len(base['heldout'])} heldout, {len(base['dev'])} dev")
        long, turns = sum(len(t["turns"]) >= TALK["long chat"] for t in base["talk"]), sum(len(t["turns"]) for t in base["talk"])
        if long < TALK["long chats"] or turns < TALK["turns"]:
            bad.append(f"talk: {long} chats of {TALK['long chat']} turns or more and {turns} turns, at least {TALK['long chats']} and {TALK['turns']} wanted")

    n_facts = n_proofs = 0
    with tempfile.TemporaryDirectory(prefix="ask-suite-") as tmp:
        for name, make in worlds.WORLDS.items():
            if only and name not in only:
                continue
            w = World(name, make(Path(tmp) / name))
            again = World(name, make(Path(tmp) / f"{name}-again", index=False))
            if [{**m, "id": 0} for m in w.mails] != [{**m, "id": 0} for m in again.mails] or w.files != again.files:
                bad.append(f"{name}: two builds are not the same")
            n = 0
            for t in (t for ts in sets.values() for t in ts if t["world"] == name):
                n += 1
                if t["today"] <= w.last:
                    bad.append(f"{t['id']}: asked on {t['today']}, but the last email is of {w.last}")
                for i, turn in enumerate(t["turns"], 1):
                    n_proofs += len(turn.get("proof") or [])
                    n_facts += len(turn["gold"]["must"]) + len(turn["gold"]["must_not"]) + len((turn["gold"]["records"] or {"rows": []})["rows"])
                    bad += [f"{t['id']} turn {i} ({name}): {x}" for x in check_turn(w, t["group"], turn)]
                    have = {(m["when"][:16].replace("T", " "), m["subject"]) for m in w.mails}
                    have |= {(when[:10], s) for when, s in have}
                    bad += [f"{t['id']} turn {i} ({name}): a needed email is not there" for when, s in turn.get("mails") or [] if (when[:16].replace("T", " "), s) not in have]
            print(f"{name:9} {len(w.mails):5} emails, {sum(map(len, w.files.values())):3} different files, {n:3} tasks")
    for n, ts in base.items():
        print(f"{n}: {len(ts)} independent tasks, {len(sets[n]) - len(ts)} rewordings, {sum(len(t['turns']) > 1 for t in ts)} chats, {sum(len(t['turns']) for t in ts)} turns; " + ", ".join(f"{g} {c}" for g in GROUPS if (c := sum(t['group'] == g for t in ts))))
    print(f"{n_facts} values and rows checked, {n_proofs} worked out again from the raw mailboxes, {time.time() - t0:.0f} s")
    for x in bad:
        print("FAULT", x)
    print("FAILED" if bad else "all right")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

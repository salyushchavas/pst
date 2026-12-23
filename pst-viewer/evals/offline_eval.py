"""Offline evaluation of Ask's data engine: made-up worlds of several kinds of business, questions with known answers,
and the plan a careful AI would run for each (its collect spec and the filter over what collect returns). No real AI
and no network: the scripted AI of the tests (tests/collect_mailbox.FakeAI) reads tables by their column names and
finds each record's values where they are written, like a careful reader.

What this measures: whether the engine (reading sheets and emails, joining records, keeping events apart, telling
people apart, statuses, dates, units, blanks and their reasons) returns the right answer when it is asked the right
thing. What it does not measure: whether the real AI asks the right thing, describes a table rightly, or writes its
answer from the results without error. Those need the paid runs proposed in docs/architecture-assessment.md.

    PYTHONPATH=. .venv/bin/python evals/offline_eval.py                 # this tree
    .venv/bin/python evals/offline_eval.py --tree /path/to/other/tree   # another checkout (e.g. HEAD in a worktree)
    ... --json out.json                                                  # every case's outcome, for comparing runs

A case whose plan needs a spec key or a helper the tree under test does not have runs with the closest plan that
tree allows (the key left out, or a written-out stand-in for the helper), and is marked so; a case that needs the
newer table description (status columns) is reported apart, never scored for a tree that cannot be told it.
Every name and business here is made up."""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable


def _load(tree: Path):
    """The tree's own engine and its own scripted AI (each tree's AI answers the table description its engine asks
    for)."""
    for p in (str(tree / "tests"), str(tree)):
        if p not in sys.path:
            sys.path.insert(0, p)
    from pstviewer import collect, values, workspace  # noqa: E402
    import collect_mailbox  # noqa: E402
    return collect, values, workspace, collect_mailbox


@dataclass
class Case:
    id: str
    world: str
    industry: str
    kinds: list[str]                     # simple, compound, negative, temporal, numeric, contradiction, missing ...
    question: str
    spec: dict
    answer: Callable                     # (rows of the result, rows of the events set, outcome, env) -> answer
    expected: Any
    check: Callable | None = None        # (outcome, rows, env) -> "" or what is wrong besides the answer
    ai: Callable | None = None           # the scripted AI for this case (default FakeAI())
    needs_status_map: bool = False       # needs MAP's status column (the newer table description)


@dataclass
class Env:
    collect: Any
    values: Any
    workspace: Any
    cm: Any
    adapted: list[str] = field(default_factory=list)

    def per(self, text) -> str | None:
        """The period a rate is per: the tree's per() when it has one, else the test an AI would write without it
        (the words hr, hour, /h; year, yr, annum, PA)."""
        fn = getattr(self.values, "per", None)
        if fn is not None:
            return fn(text)
        self.adapted.append("per() written out")
        t = str(text or "").lower()
        if re.search(r"/\s*h(?:r|our)?\b|\bper\s+h(?:r|our)\b|hourly|an hour", t):
            return "hour"
        if re.search(r"/\s*(?:yr|year|pa|annum)\b|per\s+(?:year|annum)|annual|yearly", t):
            return "year"
        return None

    def num(self, text):
        return self.values.to_number(text)

    def day(self, text):
        return self.values.to_date(text)


# ---------------------------------------------------------------------------------------------------- worlds
def world_staffing(cm, root: Path) -> Path:
    """Consultants with several projects each: the facts of one project must never be joined with another's."""
    mb = cm.Mailbox(root)
    head = ["Name", "Project", "Skill", "Lead", "Rate", "Start"]
    mb.mail("Project tracker 2022", "attached", date="2022-04-01T10:00:00Z", files=[("t22.xlsx", "xlsx", cm.xlsx(
        cm.sheet("2022", [head, ["Ravi Kumar", "Atlas", "Java", "Dana Whitfield", "$70/hr", "2022-03-01"]])))])
    mb.mail("Project tracker 2023", "attached", date="2023-04-01T10:00:00Z", files=[("t23.xlsx", "xlsx", cm.xlsx(
        cm.sheet("2023", [head, ["Lena Moreau", "Beacon", "Java", "Dana Whitfield", "$95/hr", "2023-02-13"]])))])
    mb.mail("Project tracker 2024", "attached", date="2024-04-01T10:00:00Z", files=[("t24.xlsx", "xlsx", cm.xlsx(
        cm.sheet("2024", [head,
                          ["Ravi Kumar", "Harbour", "Python", "Priya Nair", "$90/hr", "2024-02-05"],
                          ["Rhea Castellan", "Cobalt", "Java", "Dana Whitfield", "$120,000/yr", "2024-01-15"],
                          ["Omar Haddad", "Delta", "Java", "Dana Whitfield", "$85 hourly", "2024-03-04"],
                          ["Kenji Sato", "Ember", "Java", "Priya Nair", "$75/hr", "2024-03-18"]])))])
    return mb.build()


def world_staffing_blank(cm, root: Path) -> Path:
    """Ravi's newest project has no lead written: a row joined per person must not fill it from his old project."""
    mb = cm.Mailbox(root)
    head = ["Name", "Project", "Skill", "Lead", "Rate", "Start"]
    mb.mail("Tracker 2022", "attached", date="2022-04-01T10:00:00Z", files=[("a.xlsx", "xlsx", cm.xlsx(
        cm.sheet("2022", [head, ["Ravi Kumar", "Atlas", "Java", "Dana Whitfield", "$70/hr", "2022-03-01"]])))])
    mb.mail("Tracker 2024", "attached", date="2024-04-01T10:00:00Z", files=[("b.xlsx", "xlsx", cm.xlsx(
        cm.sheet("2024", [head, ["Ravi Kumar", "Harbour", "Python", "", "$90/hr", "2024-02-05"],
                          ["Lena Moreau", "Beacon", "Python", "Priya Nair", "$95/hr", "2024-01-10"]])))])
    return mb.build()


def world_people(cm, root: Path) -> Path:
    """Two people of one name with other addresses; one person written two ways."""
    mb = cm.Mailbox(root)
    head = ["Name", "Email", "City"]
    mb.mail("Contacts A", "attached", date="2024-01-10T10:00:00Z", files=[("a.xlsx", "xlsx", cm.xlsx(cm.sheet("A", [
        head, ["Arjun Mehta", "arjun.mehta@northwind.test", "Austin"],
        ["Kavya Raghunathan", "kavya@bluepeak.test", "Denver"]])))])
    mb.mail("Contacts B", "attached", date="2024-02-10T10:00:00Z", files=[("b.xlsx", "xlsx", cm.xlsx(cm.sheet("B", [
        head, ["Arjun Mehta", "amehta@contoso.test", "Boston"],
        ["Raghunathan Kavya", "kavya@bluepeak.test", "Denver"]])))])
    return mb.build()


def world_construction(cm, root: Path) -> Path:
    """Contracts whose status and value change between two sheets."""
    mb = cm.Mailbox(root)
    head = ["Site", "Contractor", "Value", "Status"]
    mb.mail("Contracts January", "attached", date="2024-01-20T10:00:00Z", files=[("j.xlsx", "xlsx", cm.xlsx(
        cm.sheet("Jan", [head, ["Pier 4", "Bluepeak Builders", "120,000", "Quoted"],
                         ["Dock 9", "Fabrikam Works", "60,000", "Signed"],
                         ["Yard 2", "Contoso Civil", "45,000", "Signed"]])))])
    mb.mail("Contracts March", "attached", date="2024-03-20T10:00:00Z", files=[("m.xlsx", "xlsx", cm.xlsx(
        cm.sheet("Mar", [head, ["Pier 4", "Bluepeak Builders", "120,000", "Signed"],
                         ["Dock 9", "Fabrikam Works", "64,000", "Signed"]])))])
    return mb.build()


def world_accounting(cm, root: Path) -> Path:
    mb = cm.Mailbox(root)
    head = ["Invoice", "Customer", "Amount", "Status"]
    mb.mail("Invoices Q1", "attached", date="2024-04-02T10:00:00Z", files=[("q1.xlsx", "xlsx", cm.xlsx(cm.sheet("Q1", [
        head, ["INV-1", "Northwind", "5,000.00", "Paid"], ["INV-2", "Northwind", "2,500.00", "Open"],
        ["INV-3", "Bluepeak", "7,200.00", "Overdue"], ["INV-4", "Bluepeak", "1,100.00", "Paid"],
        ["INV-5", "Contoso", "900.00", "Void"], ["CN-1", "Northwind", "(500.00)", "Credit"]])))])
    return mb.build()


def world_legal(cm, root: Path) -> Path:
    mb = cm.Mailbox(root)
    head = ["Matter", "Client", "Next hearing"]
    mb.mail("Docket", "attached", date="2024-05-02T10:00:00Z", files=[("d.xlsx", "xlsx", cm.xlsx(cm.sheet("D", [
        head, ["M-101", "Northwind", "2024-07-15"], ["M-102", "Bluepeak", "Mar 5, 2024"],
        ["M-103", "Contoso", ""], ["M-104", "Fabrikam", "2025-01-09"]])))])
    return mb.build()


def world_logistics(cm, root: Path) -> Path:
    mb = cm.Mailbox(root)
    head = ["Shipment", "Customer", "Status"]
    mb.mail("Shipments", "attached", date="2024-06-02T10:00:00Z", files=[("s.xlsx", "xlsx", cm.xlsx(cm.sheet("S", [
        head, ["S-1", "Contoso", "Delivered"], ["S-2", "Contoso", "Cancelled"], ["S-3", "Contoso", "Held at depot"],
        ["S-4", "Fabrikam", "Delivered"]])))])
    mb.mail("Shipments (late)", "attached", date="2024-06-09T10:00:00Z",
            files=[("late.xlsx", "xlsx", b"PK\x03\x04 this is not a whole workbook")])
    return mb.build()


def world_household(cm, root: Path) -> Path:
    """Rent receipts by email, one month missing; no spreadsheet."""
    mb = cm.Mailbox(root)
    for month, day_, amount in (("January", "2024-01-03", "$1,200"), ("March", "2024-03-02", "$1,200"),
                                ("April", "2024-04-04", "$1,250")):
        mb.mail(f"Rent receipt {month}", f"Rent paid for {month} 2024: {amount}. Thank you.",
                date=f"{day_}T09:00:00Z", sender=("Mina Okafor", "mina@harbourlets.test"))
    return mb.build()


WORLDS = {"staffing": world_staffing, "staffing_blank": world_staffing_blank, "people": world_people, "construction": world_construction,
          "accounting": world_accounting, "legal": world_legal, "logistics": world_logistics,
          "household": world_household}

RENT = [{"Month": m, "Amount": a} for m, a in (("January", "$1,200"), ("March", "$1,200"), ("April", "$1,250"))]
STAFF6 = ["Name", "Project", "Skill", "Lead", "Rate", "Start"]


def _status_ai(cm, column: str, means: dict, fact: str):
    """A scripted AI that reads the condition the question sets (fact), and says which column is a status and what
    each value means (a careful reader)."""
    class StatusAI(cm.FakeAI):
        def _map(self, req):
            out = super()._map(req)
            data = json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])
            for t, ans in zip(data["tables"], out["tables"]):
                names = {v: int(k) for k, v in t["columns"].items()}
                if column in names:
                    ans["status_column"] = names[column]
                    ans["status_values"] = [{"value": v, "means": m, "note": ""} for v, m in means.items()]
            return out
    ai = StatusAI()
    ai.fact = fact
    return ai


def _words(name) -> str:
    return " ".join(sorted(str(name or "").casefold().split()))


def _vals(rows, *cols) -> list[tuple]:
    return [tuple(r.get(c, "") for c in cols) for r in rows]


# ---------------------------------------------------------------------------------------------------- cases
def cases(cm) -> list[Case]:
    out: list[Case] = []
    add = out.append

    # --- staffing: event-level conditions (the facts of one project, never two)
    def java_dana_80(rows, ev, o, env):
        pool = ev if ev else rows          # the events set when there is one, else the records
        return sorted({r["Name"] for r in pool if r["Skill"] == "Java" and r["Lead"] == "Dana Whitfield"
                       and env.per(r["Rate"]) == "hour" and (env.num(r["Rate"]) or 0) > 80})
    add(Case("staff-1", "staffing", "staffing", ["compound", "cross-event", "units"],
             "Who worked on Java under Dana Whitfield at more than $80 an hour?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name", "event_on": ["Project"]}, java_dana_80, ["Lena Moreau", "Omar Haddad"]))

    def avg_2024_hourly(rows, ev, o, env):
        pool = ev if ev else rows
        r = [env.num(x["Rate"]) for x in pool if str(x["Start"]).startswith("2024") and env.per(x["Rate"]) == "hour"]
        r = [v for v in r if v is not None]          # as SQL's AVG: a rate it cannot read is left out
        return round(sum(r) / len(r), 2) if r else None
    add(Case("staff-2", "staffing", "staffing", ["numeric", "units"],
             "What is the average hourly rate of the projects that started in 2024?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name", "event_on": ["Project"]}, avg_2024_hourly, round((90 + 85 + 75) / 3, 2)))

    def never_dana(rows, ev, o, env):
        pool = ev if ev else rows
        names = {r["Name"] for r in pool}
        dana = {r["Name"] for r in pool if r["Lead"] == "Dana Whitfield"}
        return sorted(names - dana)
    add(Case("staff-3", "staffing", "staffing", ["negative", "cross-event"],
             "Who has never worked under Dana Whitfield?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name", "event_on": ["Project"]}, never_dana, ["Kenji Sato"]))

    def started_2024(rows, ev, o, env):
        pool = ev if ev else rows
        return sorted({r["Name"] for r in pool if str(r["Start"]).startswith("2024")})
    add(Case("staff-4", "staffing", "staffing", ["temporal", "cross-event"],
             "Who started a project in 2024?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name", "event_on": ["Project"]}, started_2024,
             ["Kenji Sato", "Omar Haddad", "Ravi Kumar", "Rhea Castellan"]))

    def ravi_now(rows, ev, o, env):
        r = next((x for x in rows if x["Name"] == "Ravi Kumar"), None)
        return None if r is None else [r["Project"], r["Skill"], r["Lead"], r["Rate"]]

    def ravi_whole(o, rows, env):
        r = next((x for x in rows if x["Name"] == "Ravi Kumar"), None)
        return "" if r is None else ("" if r["Lead"] != "Dana Whitfield" else "Ravi's row mixes his 2022 lead in")
    add(Case("staff-5", "staffing", "staffing", ["simple", "no-mixing"],
             "What is Ravi Kumar's current project, skill, lead and rate?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name", "event_on": ["Project"]}, ravi_now, ["Harbour", "Python", "Priya Nair", "$90/hr"],
             check=ravi_whole))

    # a less careful plan: one row per person, no event_on; the row's marks say which values are another event's
    def python_dana(rows, ev, o, env):
        def own(r, f):                        # a value from another event of the record is not this row's
            c = (r.get("_cells") or {}).get(f) or {}
            return "" if c.get("other_event") or c.get("flag") == "missing" and c.get("also") else r[f]
        return sorted(r["Name"] for r in rows if own(r, "Skill") == "Python" and own(r, "Lead") == "Dana Whitfield")
    add(Case("staff-6", "staffing_blank", "staffing", ["compound", "no-mixing", "missing"],
             "Who worked on Python under Dana Whitfield?",
             {"what": "a person who worked on a project", "fields": STAFF6, "query": "", "match_on": ["Name"],
              "one_per": "Name"}, python_dana, []))

    # --- people: identity
    add(Case("people-1", "people", "general", ["identity", "same-name"],
             "List everyone with their email.",
             {"what": "a person", "fields": ["Name", "Email", "City"], "query": "", "match_on": ["Name"],
              "contact": {"name": "Name", "email": "Email"}},
             # a person's name in either order is the same person (as the frozen benchmark's matcher reads it)
             lambda rows, ev, o, env: sorted((_words(r["Name"]), r["Email"]) for r in rows),
             [("arjun mehta", "amehta@contoso.test"), ("arjun mehta", "arjun.mehta@northwind.test"),
              ("kavya raghunathan", "kavya@bluepeak.test")]))

    # --- construction: a later status updates a record; a changed value is the newest, the older one said
    def signed_over_50k(rows, ev, o, env):
        return sorted(r["Site"] for r in rows if r["Status"] == "Signed" and (env.num(r["Value"]) or 0) > 50_000)
    c4 = ["Site", "Contractor", "Value", "Status"]
    add(Case("build-1", "construction", "construction", ["compound", "status-update"],
             "Which signed contracts are worth more than $50,000?",
             {"what": "a construction contract", "fields": c4, "query": "", "match_on": ["Site"]},
             signed_over_50k, ["Dock 9", "Pier 4"]))

    def dock9(rows, ev, o, env):
        r = next((x for x in rows if x["Site"] == "Dock 9"), None)
        return None if r is None else r["Value"]

    def dock9_said(o, rows, env):
        r = next((x for x in rows if x["Site"] == "Dock 9"), None)
        note = json.dumps((r or {}).get("_cells", {}).get("Value", {}))
        return "" if "60,000" in note else "the older value 60,000 is not said anywhere in the row"
    add(Case("build-2", "construction", "construction", ["contradiction"],
             "What is the value of the Dock 9 contract?",
             {"what": "a construction contract", "fields": c4, "query": "", "match_on": ["Site"]},
             dock9, "64,000", check=dock9_said))

    add(Case("build-3", "construction", "construction", ["numeric", "status-update"],
             "What is the total value of all signed contracts?",
             {"what": "a construction contract", "fields": c4, "query": "", "match_on": ["Site"]},
             lambda rows, ev, o, env: sum(env.num(r["Value"]) or 0 for r in rows if r["Status"] == "Signed"),
             229_000))

    # --- accounting
    inv = ["Invoice", "Customer", "Amount", "Status"]
    add(Case("acct-1", "accounting", "accounting", ["negative", "compound"],
             "Which Bluepeak invoices are not paid?",
             {"what": "an invoice", "fields": inv, "query": "", "match_on": ["Invoice"]},
             lambda rows, ev, o, env: sorted(r["Invoice"] for r in rows if r["Customer"] == "Bluepeak"
                                             and r["Status"] not in ("Paid", "Void")), ["INV-3"]))
    add(Case("acct-2", "accounting", "accounting", ["numeric"],
             "How much is outstanding (open or overdue)?",
             {"what": "an invoice", "fields": inv, "query": "", "match_on": ["Invoice"]},
             lambda rows, ev, o, env: sum(env.num(r["Amount"]) or 0 for r in rows
                                          if r["Status"] in ("Open", "Overdue")), 9_700))
    add(Case("acct-3", "accounting", "accounting", ["exclusion"],
             "How many invoices were issued, not counting void ones?",
             {"what": "an invoice", "fields": inv, "query": "", "match_on": ["Invoice"]},
             lambda rows, ev, o, env: len([r for r in rows if r["Status"] not in ("Void", "Credit")]), 4))

    add(Case("acct-4", "accounting", "accounting", ["numeric", "negative-amounts"],
             "What is Northwind's net billed amount, after credit notes?",
             {"what": "an invoice or credit note", "fields": inv, "query": "", "match_on": ["Invoice"]},
             lambda rows, ev, o, env: sum(env.num(r["Amount"]) or 0 for r in rows if r["Customer"] == "Northwind"),
             7_000))

    # --- legal: dates in two formats, one blank
    lg = ["Matter", "Client", "Next hearing"]
    add(Case("legal-1", "legal", "legal", ["temporal", "date-formats"],
             "Which matters have a hearing after 1 June 2024?",
             {"what": "a legal matter", "fields": lg, "query": "", "match_on": ["Matter"]},
             lambda rows, ev, o, env: sorted(r["Matter"] for r in rows
                                             if (env.day(r["Next hearing"]) or "") > "2024-06-01"),
             ["M-101", "M-104"]))

    def blank_said(o, rows, env):
        r = next((x for x in rows if x["Matter"] == "M-103"), None)
        if r is None:
            return "M-103 is missing"
        cell = (r.get("_cells") or {}).get("Next hearing") or {}
        return "" if cell.get("note") or cell.get("flag") else "the blank hearing date has no reason"
    add(Case("legal-2", "legal", "legal", ["missing"],
             "When is the next hearing of M-103?",
             {"what": "a legal matter", "fields": lg, "query": "", "match_on": ["Matter"]},
             lambda rows, ev, o, env: next((r["Next hearing"] for r in rows if r["Matter"] == "M-103"), None), "",
             check=blank_said))

    # --- logistics: a status value nobody sorted is kept apart, never counted either way
    sh = ["Shipment", "Customer", "Status"]

    def held_apart(o, rows, env):
        return "" if (o.look_records or 0) >= 1 else "the held shipment is not kept apart to look at"
    add(Case("ship-1", "logistics", "logistics", ["status", "uncertain"],
             "Which Contoso shipments were delivered?",
             {"what": "a shipment that was delivered", "fields": sh, "query": "", "match_on": ["Shipment"]},
             lambda rows, ev, o, env: sorted(r["Shipment"] for r in rows if r["Customer"] == "Contoso"),
             ["S-1"], check=held_apart,
             ai=lambda: _status_ai(cm, "Status", {"Delivered": "yes", "Cancelled": "no"}, "was delivered"),
             needs_status_map=True))

    def unread_said(o, rows, env):
        t = o.result_text.lower()
        return "" if ("not read" in t or "could not be read" in t or "unreadable" in t) and "late.xlsx" in o.result_text \
            else "the workbook that could not be read is not named in the answer's notes"
    add(Case("ship-2", "logistics", "logistics", ["coverage", "unreadable"],
             "How many shipments are there?",
             {"what": "a shipment", "fields": sh, "query": "", "match_on": ["Shipment"]},
             lambda rows, ev, o, env: len(rows), 4, check=unread_said))

    # --- household: emails only, a month with no receipt
    def missing_months(rows, ev, o, env):
        # the month as written, with or without its year ("April" and "April 2024" are both April)
        paid = {w.capitalize() for r in rows for w in re.findall(r"[A-Za-z]+", str(r["Month"]))}
        return [m for m in ("January", "February", "March", "April") if m not in paid]
    add(Case("home-1", "household", "household", ["missing", "emails"],
             "Which months from January to April 2024 have no rent receipt?",
             {"what": "a rent payment", "fields": ["Month", "Amount"], "query": "rent", "match_on": ["Month"]},
             missing_months, ["February"], ai=lambda: cm.FakeAI(RENT)))
    return out


# ---------------------------------------------------------------------------------------------------- running
def _rows(workspace, root: Path, name: str | None, chat: str, fields: list[str]) -> list[dict]:
    if not name:
        return []
    ws = workspace.Workspace.open(root, chat, create=False)
    try:
        out = []
        for r in ws.iter_rows(name):
            d = {f: (r.values[i] if i < len(r.values) else "") for i, f in enumerate(fields)}
            d["_cells"] = getattr(r, "cells", {}) or {}
            out.append(d)
        return out
    finally:
        ws.close()


def run_case(c: Case, env: Env, roots: dict, n: int) -> dict:
    collect = env.collect
    env.adapted = []
    spec = dict(c.spec)
    fields_known = set(getattr(collect.Spec, "__dataclass_fields__", {}))
    for key in list(spec):
        if key not in ("what", "fields", "query", "contact") and fields_known and key not in fields_known:
            env.adapted.append(f"spec key {key} left out (this tree has none)")
            spec.pop(key)
    chat = f"chat{n:04d}"
    ai = c.ai() if c.ai else env.cm.FakeAI()
    t0 = time.time()
    try:
        o = collect.run(spec, collect.Ctx(session_dir=roots[c.world], chat=chat, call=ai, today=date(2026, 12, 1)))
        rows = _rows(env.workspace, roots[c.world], o.result, chat, spec["fields"])
        ev = _rows(env.workspace, roots[c.world], getattr(o, "events_result", None), chat, spec["fields"])
        got = c.answer(rows, ev, o, env)
        problem = c.check(o, rows, env) if c.check else ""
        ok = got == c.expected and not problem
        return {"id": c.id, "industry": c.industry, "kinds": c.kinds, "question": c.question, "ok": ok,
                "got": got, "expected": c.expected, "problem": problem, "adapted": sorted(set(env.adapted)),
                "ai_requests": len(ai.requests), "seconds": round(time.time() - t0, 2),
                "needs_status_map": c.needs_status_map}
    except Exception as e:  # noqa: BLE001 - every failure is a scored outcome, said with its reason
        return {"id": c.id, "industry": c.industry, "kinds": c.kinds, "question": c.question, "ok": False,
                "got": None, "expected": c.expected, "problem": f"error: {type(e).__name__}: {e}",
                "trace": traceback.format_exc(limit=3), "adapted": sorted(set(env.adapted)),
                "needs_status_map": c.needs_status_map}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--json", default="")
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    tree = Path(a.tree).resolve()
    collect, values, workspace, cm = _load(tree)
    env = Env(collect, values, workspace, cm)
    todo = [c for c in cases(cm) if not a.only or re.search(a.only, c.id)]
    results = []
    with tempfile.TemporaryDirectory(prefix="pstv-eval-") as tmp:
        roots = {}
        for w in sorted({c.world for c in todo}):
            roots[w] = WORLDS[w](cm, Path(tmp) / w)
        for n, c in enumerate(todo, 1):
            results.append(run_case(c, env, roots, n))
    # a tree whose table description has no status column cannot be told one: those cases are said apart
    can_status = hasattr(collect, "status_rows")
    for r in results:
        r["not_comparable"] = bool(r["needs_status_map"] and not can_status)
    scored = [r for r in results if not r["not_comparable"]]
    passed = sum(r["ok"] for r in scored)
    print(f"tree: {tree}")
    for r in results:
        mark = "N/A " if r["not_comparable"] else "PASS" if r["ok"] else "FAIL"
        extra = f"  [{'; '.join(r['adapted'])}]" if r["adapted"] else ""
        print(f"{mark}  {r['id']:<9} {','.join(r['kinds']):<34} {r['question']}{extra}")
        if not r["ok"] and not r["not_comparable"]:
            print(f"        got {r['got']!r}, expected {r['expected']!r}" + (f"; {r['problem']}" if r["problem"] else ""))
    by_kind: dict[str, list[bool]] = {}
    for r in scored:
        for k in r["kinds"]:
            by_kind.setdefault(k, []).append(r["ok"])
    print(f"\n{passed} of {len(scored)} cases right" + (f" ({len(results) - len(scored)} not comparable on this tree)"
                                                       if len(scored) < len(results) else ""))
    print("by kind: " + ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in sorted(by_kind.items())))
    if a.json:
        Path(a.json).write_text(json.dumps({"tree": str(tree), "results": results, "scored": len(scored)},
                                           indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Candidate contacts and columns the live hard question lost (made-up mailboxes only):

- a question naming no skill ("for every candidate: name, email, phone, ...") left every email and phone
  "Not stated": only resume links (found by a skill) and the header of the row's own email gave them. The app
  now copies each candidate's own address and phone from the mailbox itself, with no AI;
- an address shown with no name ("To: ravi.k81@freemail.test") was never read from a header at all;
- a question asking for 15 columns got the first 10, and "the date of the latest email" had no field.
"""
import json
import sqlite3

import pytest

import synth
from conftest import run_ask
from fake_ai import OracleProvider, fallback_plan
from pstviewer import askjob, askplan, askread, indexdb, prompts, refine, table, textutil, verify
from pstviewer.askstore import AskStore, Task

Q = "For every candidate placed give me the email and phone"


class NamesOnly(OracleProvider):
    """A reader that names the candidates and their events but never copies an email or phone (what the live
    run showed), for a plan with no skill."""

    def _plan(self, req):
        p = fallback_plan("placements")
        p["skills"] = []
        p["columns"] += [{"label": "Email", "field": "candidate_email"},
                         {"label": "Phone", "field": "candidate_phone"},
                         {"label": "Latest email", "field": "last_email"}]
        return p

    def _extract(self, req):
        data = super()._extract(req)
        for r in data["rows"]:
            r["facts"] = [f for f in r["facts"] if f["field"] not in ("candidate_email", "candidate_phone")]
        return data


def _rows(ask_dir):
    with AskStore(ask_dir) as st:
        return table.materialize(st, st.current_v(), "answer", limit=200)["rows"]


def _truth_contacts(truth) -> dict[str, tuple[set, set]]:
    out: dict[str, tuple[set, set]] = {}
    for c in truth.get("candidates", {}).values():
        e, p = out.setdefault(textutil.name_key(c["name"]), (set(), set()))
        e.update(x.lower() for x in c.get("emails") or [])
        p.update(textutil.norm_phone(x) for x in c.get("phones") or [] if textutil.norm_phone(x))
    return out


@pytest.fixture(scope="module")
def runs(indexed_small, tmp_path_factory):
    root = tmp_path_factory.mktemp("contacts")
    out = {}
    for label, on in (("with", True), ("without", False)):
        mp = pytest.MonkeyPatch()
        mp.setattr(verify, "_header_facts", lambda *a, **k: [])    # the row's email names nobody in its header
        if not on:
            mp.setattr(askjob._Job, "mailbox_contacts", lambda self: None)
        try:
            code, d = run_ask(indexed_small, Q, NamesOnly(indexed_small.truth), ask_root=root / label / "asks",
                              ledger=root / label / "l.json")
        finally:
            mp.undo()
        assert code == 0
        out[label] = _rows(d)
    return out


def test_without_the_mailbox_step_every_contact_was_missing(runs):
    rows = runs["without"]
    assert rows and all(r["cells"]["candidate_email"]["flag"] == "missing" for r in rows)


def test_mailbox_fills_each_candidates_own_email_and_phone(runs, indexed_small):
    truth = _truth_contacts(indexed_small.truth)
    filled = 0
    for r in runs["with"]:
        c = r["cells"]
        key = textutil.name_key(c["candidate_name"]["v"])
        emails, phones = truth.get(key, (set(), set()))
        if c["candidate_email"]["flag"] != "missing":
            filled += 1
            got = {x.strip().lower() for x in c["candidate_email"]["v"].split(";")}
            assert got <= emails, (key, got, emails)        # never another person's address
        if c["candidate_phone"]["flag"] != "missing":
            got = {textutil.norm_phone(x) for x in c["candidate_phone"]["v"].split(";")}
            assert got <= phones, (key, got, phones)
            assert all(x.strip().startswith("(") for x in c["candidate_phone"]["v"].split(";"))   # (908) 555-…
    assert filled >= 20


def test_two_people_with_one_name_get_no_guessed_address(runs):
    sharma = [r for r in runs["with"] if r["cells"]["candidate_name"]["v"] == "Priya Sharma"]
    assert sharma and all(r["cells"]["candidate_email"]["flag"] == "missing" for r in sharma)


def test_latest_email_column_is_the_rows_newest_email_date(runs):
    rows = runs["with"]
    dated = [r for r in rows if r["cells"]["last_email"]["flag"] != "missing"]
    assert len(dated) == len(rows)
    for r in dated:
        v = r["cells"]["last_email"]["v"]
        assert len(v) == 10 and v[4] == "-" and v[7] == "-"


# ------------------------------------------------------------------------------------------------ headers
def test_header_reads_an_address_shown_with_no_name():
    text = ('Date: x | From: dana@acmetalent.test | To: kavyar81@freemail.test, "Doe, Jane" <jane@y.test>, '
            'bob@z.test | Subject: s')
    assert set(verify._header_people(text, "To")) == {("Doe, Jane", "jane@y.test"), ("", "kavyar81@freemail.test"),
                                                     ("", "bob@z.test")}
    assert verify._header_people("From: Dana W <dana@acmetalent.test>", "From") == [("Dana W", "dana@acmetalent.test")]


@pytest.mark.parametrize("addr,name,fits", [
    ("kavyar81@freemail.test", "Kavya Raghunathan", True),       # first name
    ("adhavi.d@freemail.test", "Madhavi Desai", True),           # most of a long first name
    ("harianand@freemail.test", "Nikhil Hari Anand", True),        # two of the names
    ("jay.iyer@freemail.test", "Jay Prakash Iyer", True),          # a 3-letter first name at the start
    ("kumar.ravi@freemail.test", "Ravi Kumar", True),
    ("desai.m@freemail.test", "Madhavi Desai", False),           # a surname alone: shared by many
    ("ajay22@freemail.test", "Jay Prakash Iyer", False),
    ("harianand@freemail.test", "Ravi Hari Kumar", False),
    ("hr@x.test", "Jay Prakash", False),
    ("kavyar81@freemail.test", "Kavya", False),                  # one word is never enough
    ("varun.b@freemail.test", "Anil Varun Bhat", True),       # the second given name many go by
    ("suresh.k81@freemail.test", "Ravi Suresh Kumar", True),
    ("x.varun@freemail.test", "Anil Varun Bhat", False),      # ... only at the start of the address
    ("bhatia@freemail.test", "Anil Varun Bhat", False),
])
def test_address_fits(addr, name, fits):
    assert verify.address_fits(addr, name) is fits


# ------------------------------------------------------------------------------------------------ index
def _mini(tmp_path, people, items):
    """A mail.db with items and an attached ix holding people, person_items and item_flags."""
    ix = tmp_path / "ix.db"
    c = sqlite3.connect(ix)
    c.executescript(indexdb.SCHEMA)
    for pid, email, name, kind, phones in people:
        names = json.dumps([name] if name else [])
        c.execute("INSERT INTO people(pid,email,name,names,name_key,domain,kind,phones) VALUES(?,?,?,?,?,?,?,?)",
                  (pid, email, name, names, textutil.name_key(name), email.split("@")[1], kind, json.dumps(phones)))
    for item_id, conv, roles in items:
        c.execute("INSERT INTO item_flags(item_id, mass, conv) VALUES(?,0,?)", (item_id, conv))
        for pid, role in roles:
            c.execute("INSERT INTO person_items(pid,item_id,role) VALUES(?,?,?)", (pid, item_id, role))
    c.commit()
    c.close()
    m = sqlite3.connect(":memory:")
    m.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, date TEXT, item_type TEXT, dup_of INTEGER)")
    for item_id, _, _ in items:
        m.execute("INSERT INTO items VALUES(?,?,?,NULL)", (item_id, f"2026-11-{item_id:02d}T10:00:00", "mail"))
    m.execute("ATTACH ? AS ix", (str(ix),))
    return m


PEOPLE = [(1, "dana@acmetalent.test", "Dana Whitfield", "owner", []),
          (2, "kavyar81@freemail.test", "", "freemail", ["(732) 555-0136"]),
          (3, "jo@vendorco.test", "Jo Park", "external", []),
          (4, "desai.m@freemail.test", "", "freemail", []),
          (5, "nikhil.a@freemail.test", "Nikhil Hari Anand", "freemail", ["201-555-0101"])]
ITEMS = [(1, "c1", [(1, "from"), (2, "to"), (3, "cc")]),
         (2, "c1", [(2, "from"), (1, "to")]),
         (3, "c2", [(1, "from"), (4, "to")]),
         (4, "c3", [(5, "from"), (1, "to")])]


def test_conversation_gives_the_one_address_that_spells_the_name(tmp_path):
    conn = _mini(tmp_path, PEOPLE, ITEMS)
    facts = verify.conversation_facts(conn, {"kavya raghunathan": ("Kavya Raghunathan", {1})},
                                      {"kavya raghunathan"}, 1)
    got = {(f.field, f.value, f.item_id) for f in facts}
    assert got == {("candidate_email", "kavyar81@freemail.test", 2), ("candidate_phone", "(732) 555-0136", 2)}
    assert all(f.origin == "mailbox" and f.verdict == "ok" for f in facts)


def test_conversation_never_gives_the_vendor_or_a_surname_match(tmp_path):
    conn = _mini(tmp_path, PEOPLE, ITEMS)
    assert verify.conversation_facts(conn, {"park sam": ("Sam Park", {1})}, {"park sam"}, 1) == []
    assert verify.conversation_facts(conn, {"madhavi desai": ("Madhavi Desai", {3})}, {"madhavi desai"}, 1) == []


def test_mailbox_directory_needs_one_outside_person_with_the_name(tmp_path):
    conn = _mini(tmp_path, PEOPLE + [(6, "jo.park@freemail.test", "Jo Park", "freemail", [])], ITEMS)
    d = verify.mailbox_directory(conn)
    facts = verify.mailbox_facts(conn, d, {textutil.name_key("Nikhil Hari Anand"): "Nikhil Hari Anand",
                                           textutil.name_key("Jo Park"): "Jo Park",
                                           textutil.name_key("Dana Whitfield"): "Dana Whitfield"}, 1)
    got = {(f.about, f.field, f.value) for f in facts}
    # Jo Park is two people (a vendor and a personal address); Dana is the mailbox owner: neither is guessed.
    assert got == {("Nikhil Hari Anand", "candidate_email", "nikhil.a@freemail.test"),
                   ("Nikhil Hari Anand", "candidate_phone", "(201) 555-0101")}


# ------------------------------------------------------------------------------------------------ columns
def test_every_asked_column_is_kept():
    wanted = [(f, f) for f in ("candidate_name", "candidate_email", "candidate_phone", "technology", "job_title",
                               "vendor", "prime_vendor", "implementation_partner", "end_client", "rate",
                               "rate_terms", "work_authorization", "location", "start_date", "last_email")]
    cols = askplan.build_columns("candidate", wanted)
    assert [c["field"] for c in cols if not c["hidden"]] == [f for f, _ in wanted]
    assert "3 to 10 things" not in prompts.PLAN_SYSTEM


def test_latest_email_is_never_asked_of_the_ai():
    plan = askplan._empty_plan("table", "candidate", "", [
        {"key": "last_email", "label": "Latest email", "field": "last_email", "hidden": False},
        {"key": "rate_terms", "label": "Terms", "field": "rate_terms", "hidden": False}], source="rules")
    task = Task(task_id=1, kind="extract", unit_ids=[], fields=[], payload={}, priority=0, status="pending",
                attempts=0, round=1, note=None)
    fields = askread.fields_for(plan, task)
    assert "last_email" not in fields and "rate_terms" in fields
    ops = [{"op": "add_column", "field": "last_email", "label": "Latest email"},
           {"op": "add_field", "field": "last_email", "label": "Latest email"}]
    assert refine.followup(ops, plan, {}) == []
    assert refine._field_for("latest email") == "last_email"
    assert refine._field_for("last contact") == "last_email"


def test_phone_shown_as_people_write_it():
    assert textutil.phone_shown("+12145550142") == "(214) 555-0142"
    assert textutil.phone_shown("214.555.0142") == "(214) 555-0142"
    assert textutil.phone_shown("+44 20 7946 0958") == "+44 20 7946 0958"


def test_bare_addresses_are_read_fast_in_a_huge_header():
    import time
    text = "To: " + ", ".join(f"p{i}@freemail.test" for i in range(3000)) + " " * 20000 + "| Subject: s"
    t = time.perf_counter()
    got = verify._header_people(text, "To")
    assert len(got) == 3000 and time.perf_counter() - t < 1.0

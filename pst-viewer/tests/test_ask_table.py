"""table (spec 4.4.3): rows from verified facts (identity, winning group, also seen, changed values), filters,
local ops with versions and undo, sources, and the performance budgets. Facts are inserted by hand."""
import time
from datetime import date

import pytest

from conftest import make_plan
from pstviewer import askstore, table, verify
from pstviewer.askstore import AskStore, Block, Fact, ItemMeta, Row, Unit
from pstviewer.textutil import name_key

REFERENCE = 0.019     # seconds the little loop of _slower takes on the machine the limits were set on
PLACED = ["offer_accepted", "placed", "start"]


class Builder:
    """Units, item metadata and verified facts for hand-made table tests."""

    def __init__(self, store: AskStore):
        self.store = store
        self.n_unit = 0
        self.n_grp = 0
        self.items: dict[int, str] = {}           # item_id -> conv

    def conv(self, conv: str, items: list[tuple[int, str]]) -> str:
        """A unit for one conversation; items = [(item_id, "YYYY-MM-DD"), ...]."""
        self.n_unit += 1
        uid = f"U{self.n_unit}"
        unit = Unit(unit_id=uid, conv=conv, part=1, rank=self.n_unit, item_ids=[i for i, _ in items], blobs=[],
                    est_tokens=500, multi_candidate=False, cids=[], match="", title=conv,
                    first_date=items[0][1], last_date=items[-1][1], text_sha=uid, status="read")
        blocks = [Block(f"E{i}.B0", uid, i, None, "header", k, f"{d} 10:00 | From: V <v@vendor.test> | To: D "
                        f"<dana@acmetalent.test> | Subject: {conv}") for k, (i, d) in enumerate(items)]
        metas = [ItemMeta(item_id=i, date=f"{d}T10:00:00Z", sender="Rhea Castellan <rhea@bluepeak.test>",
                          recipients="Dana Whitfield <dana@acmetalent.test>", subject=f"Subject of {i}",
                          folder="Inbox", att_names="") for i, d in items]
        self.store.add_units([unit], blocks, metas)
        for i, _ in items:
            self.items[i] = uid
        return uid

    def group(self, item_id: int, about: str, **fields) -> str:
        """One AI row (all facts verified ok) cited in item `item_id`. fields: event, event_date, vendor, ..."""
        self.n_grp += 1
        grp = f"{self.n_grp}:0"
        meta = self.store.items_meta([item_id])[item_id]
        ref = date.fromisoformat(meta.date[:10])
        facts = []
        for field, value in [("candidate_name", about), *fields.items()]:
            values = value if isinstance(value, list) else [value]
            for v in values:
                facts.append(Fact(fact_id=None, task_id=self.n_grp, unit_id=self.items[item_id], grp=grp,
                                  row_key=name_key(about), about=about, field=field, value=v,
                                  value_norm=verify.value_norm(field, v, ref), cite=f"E{item_id}.B1",
                                  block_id=f"E{item_id}.B0", item_id=item_id, blob=None, quote=f"... {v} ...",
                                  q_start=4, q_end=4 + len(v), verdict="ok", origin="ai", round=1))
        self.store.add_facts(facts)
        return grp

    def unverified(self, item_id: int, about: str, field: str, value: str, verdict: str,
                   grp: str | None = None) -> None:
        """An unchecked value; with `grp`, one more value of that AI row (as the model returns them)."""
        if grp is None:
            self.n_grp += 1
            grp = f"{self.n_grp}:0"
        ref = date.fromisoformat(self.store.items_meta([item_id])[item_id].date[:10])
        f = Fact(fact_id=None, task_id=99, unit_id=self.items[item_id], grp=grp, row_key=name_key(about),
                 about=about, field=field, value=value, value_norm=verify.value_norm(field, value, ref),
                 cite=f"E{item_id}.B1",
                 block_id=f"E{item_id}.B0", item_id=item_id, blob=None, quote="", q_start=0, q_end=0,
                 verdict=verdict, origin="ai", round=1)
        self.store.add_facts([f])

    def code(self, about: str, field: str, value: str, origin: str, item_id: int) -> None:
        self.store.add_facts([Fact(fact_id=None, task_id=0, unit_id=None, grp=f"code:{name_key(about)}",
                                   row_key=name_key(about), about=about, field=field, value=value,
                                   value_norm=verify.value_norm(field, value, None) if field != "technology" else value,
                                   cite="", block_id=None, item_id=item_id, blob=None, quote=f"Submission - {value}",
                                   q_start=0, q_end=len(value), verdict="ok", origin=origin, round=1)])


@pytest.fixture()
def ask(new_ask):
    def make(**plan_kw):
        plan_kw.setdefault("skills", ["java"])
        plan_kw.setdefault("events", PLACED)
        plan_kw.setdefault("event_filter_required", True)
        _, store = new_ask("Java placements in 2024 with client and rate")
        store.save_plan(make_plan(**plan_kw))
        return store, Builder(store)
    return make


def page(store, tab="answer", v=None):
    table.rebuild(store)
    return table.materialize(store, v or store.current_v(), tab, limit=200)


def cell(r, key):
    return r["cells"][key]


def by_name(rows):
    out = {}
    for r in rows:
        out.setdefault(cell(r, "candidate_name")["v"], []).append(r)
    return out


def p01(store, b, *, conv="t:submission - nikhil varmaan - java#1"):
    b.conv(conv, [(1, "2024-02-02"), (2, "2024-02-20"), (3, "2024-03-08")])
    b.group(1, "Nikhil Varmaan", event="submitted", technology="Java", end_client="Northwind Bank", rate="$68/hr",
            candidate_email="nikhil.varmaan@freemail.test")
    b.group(2, "Nikhil Varmaan", event="interview", event_date="02/22/2024")
    b.group(3, "Nikhil Varmaan", event="start", event_date="03/11/2024", end_client="Northwind Bank",
            vendor="Bluepeak Systems", rate="$68/hr")


# ---------------------------------------------------------------------------------------------- rebuild and compose
def test_event_chain_gives_one_row_and_no_review(ask):
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31")
    p01(store, b)
    m = page(store)
    assert m["total"] == 1
    r = m["rows"][0]
    assert cell(r, "candidate_name")["v"] == "Nikhil Varmaan"
    assert cell(r, "event")["norm"] == "start" and cell(r, "event_date")["v"] == "2024-03-11"
    assert cell(r, "vendor")["v"] == "Bluepeak Systems" and cell(r, "rate")["v"] == "$68/hr"
    assert cell(r, "technology")["v"] == "Java"
    assert page(store, "review")["total"] == 0
    assert table.counts(store, store.current_v()) == {"answer": 1, "review": 0, "outside": 0, "unread": 0}


def test_v02_vendor_and_also_seen(ask):
    store, b = ask()
    b.conv("t:submission - omar haddadin - java#1", [(46, "2024-01-10")])
    b.group(46, "Omar Haddadin", event="submitted", technology="Java", vendor="Larkspur Tech")
    b.conv("t:submission - omar haddadin - java developer#1", [(48, "2024-01-15"), (50, "2024-02-09")])
    b.group(48, "Omar Haddadin", event="submitted", technology="Java", vendor="Quillon Partners")
    b.group(50, "Omar Haddadin", event="start", event_date="02/12/2024", vendor="Quillon Partners",
            end_client="Contoso Health")
    r = page(store)["rows"][0]
    v = cell(r, "vendor")
    assert v["v"] == "Quillon Partners"
    also = [x if isinstance(x, (int, str)) else x for x in v["also"]]
    assert also, "Larkspur Tech must be listed as also seen"
    srcs = table.sources(store, [{"fact_id": f} if isinstance(f, int) else f for f in v["also"]], limit=None)
    assert any("Larkspur" in (s.get("quote") or "") for s in srcs) or "Larkspur Tech" in str(also)


def test_p11_winning_group_by_date(ask):
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31")
    b.conv("t:submission - harish pemberton - java#1", [(37, "2023-11-01"), (39, "2023-12-01")])
    b.group(37, "Harish Pemberton", event="submitted", technology="Java")
    b.group(39, "Harish Pemberton", event="start", event_date="12/04/2023", end_client="Contoso Health")
    b.conv("t:submission - harish pemberton - java#2", [(40, "2024-03-20"), (42, "2024-04-19")])
    b.group(40, "Harish Pemberton", event="submitted", technology="Java")
    b.group(42, "Harish Pemberton", event="start", event_date="04/22/2024", end_client="Northwind Bank")
    m = page(store)
    assert m["total"] == 1
    r = m["rows"][0]
    assert cell(r, "event_date")["v"] == "2024-04-22" and cell(r, "end_client")["v"] == "Northwind Bank"
    assert cell(r, "end_client")["also"]          # Contoso Health from the 2023 placement


def test_n01_two_people_same_name(ask):
    store, b = ask()
    b.conv("t:a#1", [(51, "2024-01-05"), (53, "2024-02-16")])
    b.group(51, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma@freemail.test")
    b.group(53, "Priya Sharma", event="start", event_date="02/19/2024", end_client="Northwind Bank")
    b.conv("t:b#1", [(54, "2024-04-01"), (56, "2024-05-10")])
    b.group(54, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma.dev@freemail.test")
    b.group(56, "Priya Sharma", event="start", event_date="05/13/2024", end_client="Fabrikam Insurance")
    b.conv("t:c#1", [(57, "2024-03-01")])
    b.group(57, "Priya Sharma", event="interview", technology="Java")        # name only, another conversation
    rows = by_name(page(store)["rows"])["Priya Sharma"]
    assert sorted(cell(r, "end_client")["v"] for r in rows) == ["Fabrikam Insurance", "Northwind Bank"]
    review = page(store, "review")["rows"]
    assert any("Possibly 2 people named Priya Sharma" in (r.get("why") or "") for r in review)


def test_identity_merge_by_email_and_phone(ask):
    store, b = ask()
    b.conv("t:x#1", [(1, "2024-02-01"), (2, "2024-03-01")])
    b.group(1, "Nikhil Varmaan", event="submitted", technology="Java", candidate_email="nikhil.varmaan@freemail.test")
    b.conv("t:y#1", [(3, "2024-03-10")])
    b.group(3, "Nikhil K Varmaan Jr", event="start", event_date="03/11/2024", technology="Java",
            candidate_email="Nikhil.Varmaan@freemail.test")
    b.conv("t:z#1", [(4, "2024-04-01"), (5, "2024-04-10")])
    b.group(4, "Ravi Kumar", event="submitted", technology="Java", candidate_phone="(732) 555-0177")
    b.group(5, "Ravi S Kumarasamy", event="start", event_date="04/15/2024", technology="Java",
            candidate_phone="732.555.0177")
    rows = page(store)["rows"]
    assert len(rows) == 2                     # one per person, not one per spelling
    assert page(store, "outside")["total"] == 0


def test_changed_start_date_gives_review(ask):
    store, b = ask()
    b.conv("t:x#1", [(1, "2024-02-02"), (2, "2024-03-05")])
    b.group(1, "Nikhil Varmaan", event="start", event_date="03/11/2024", technology="Java")
    b.group(2, "Nikhil Varmaan", event="start", event_date="03/18/2024")
    r = page(store)["rows"][0]
    review = page(store, "review")["rows"]
    assert any("changed" in (x.get("why") or "").lower() for x in review)
    c = cell(r, "event_date")
    assert c["v"] == "2024-03-18" and c["flag"] == "changed"


def test_event_date_never_comes_from_another_event(ask):
    """A submission that states no date must not show the interview's date as its own (spec 4.4.3: event and
    event_date come from the winning group); it shows its own email's date instead."""
    store, b = ask(events=["submitted"], row_kind="event")
    b.conv("t:sf#1", [(1, "2023-04-15"), (2, "2023-04-20")])
    b.group(1, "Hanna Northcott", event="submitted", technology="Java", end_client="Fabrikam Insurance")
    b.group(2, "Hanna Northcott", event="interview", event_date="04/27/2023")
    r = page(store)["rows"][0]
    assert cell(r, "event")["v"] == "Submitted"
    c = cell(r, "event_date")
    assert c["v"] == "2023-04-15" and c["flag"] == "from_email" and not c.get("also")


def test_unstated_submission_date_is_the_email_date(ask):
    """F4 (P09): "Please find attached resume of ..." states no date; the submission email itself is the
    submission, so the Event date shows the date it was sent, marked as taken from the email, and it is the same
    date the date filter judged (spec 4.4.3)."""
    store, b = ask(skills=["dotnet"], events=["submitted"], row_kind="event",
                   date_from="2024-01-01", date_to="2024-01-31")
    b.conv("t:submission - wei lindqvist - .net#1", [(31, "2024-01-08"), (32, "2024-01-22"), (33, "2024-02-27")])
    b.group(31, "Wei Lindqvist", event="submitted", technology="C#", job_title="C# .NET Core Developer",
            end_client="Contoso Health", rate="$78/hr")
    b.group(32, "Wei Lindqvist", event="interview", event_date="01/25/2024", end_client="Contoso Health")
    b.group(33, "Wei Lindqvist", event="start", event_date="02/26/2024", start_date="02/26/2024",
            vendor="Quillon Partners")
    rows = page(store)["rows"]
    assert len(rows) == 1
    c = cell(rows[0], "event_date")
    assert (c["v"], c["norm"], c["flag"]) == ("2024-01-08", "2024-01-08", "from_email")
    assert c["src"] == [{"item_id": 31, "email_date": True}]
    src = table.sources(store, c["src"])
    assert src[0]["item_id"] == 31 and src[0]["value"] == "2024-01-08"
    assert src[0]["check"] == table.CHECK_LABELS["header"]
    # the same rule moves the row Outside when the email's date is outside the dates
    v = table.apply_local(store, 1, [{"op": "set_filters", "events": None, "event_filter_required": None,
                                      "skills": None, "skill_meaning": None, "date_from": "2024-02-01",
                                      "date_to": "2024-12-31", "date_meaning": None, "company": None}])
    assert page(store, v=v)["total"] == 0
    assert "date taken from the email" in page(store, "outside", v=v)["rows"][0]["reason"]


def test_an_undated_event_shows_its_email_date_marked(ask):
    """Review round H: the date filter judged an undated start or interview by its email's date while the cell
    said Not stated. The cell now shows the date the filter uses: the email's sent date, marked from_email (the
    day the email speaks of, "has joined today", or at least the day staff learned of it). A requirement is the
    email itself: its date is the email's too."""
    store, b = ask(event_filter_required=False, row_kind="event")
    b.conv("t:start confirmed#1", [(5, "2024-06-03")])
    b.group(5, "Arjun Castellano", event="start", technology="Java", end_client="Northwind Bank")
    b.conv("t:interview#1", [(6, "2024-03-06")])
    b.group(6, "Sanjay Brightwater", event="interview", technology="Java")
    rows = {cell(r, "candidate_name")["v"]: r for r in page(store)["rows"]}
    for name, day, item in (("Arjun Castellano", "2024-06-03", 5), ("Sanjay Brightwater", "2024-03-06", 6)):
        c = cell(rows[name], "event_date")
        assert (c["v"], c["flag"], c["src"]) == (day, "from_email", [{"item_id": item, "email_date": True}]), name
    store, b = ask(skills=[], events=["requirement"], row_kind="requirement",
                   columns=[("job_title", "Job"), ("event_date", "Date"), ("end_client", "Client")])
    b.conv("t:req - java developer#1", [(7, "2024-04-02")])
    b.group(7, "Java Developer", event="requirement", job_title="Java Developer", end_client="Northwind Bank")
    r = page(store)["rows"][0]
    assert (cell(r, "event_date")["v"], cell(r, "event_date")["flag"]) == ("2024-04-02", "from_email")


def test_start_date_is_the_date_of_a_start(ask):
    """I02 in the Groq S1 run: "John Fakeley has started at Northwind Bank on 3/4" came back as start_date only,
    so the Placement Date cell said Not stated although the date filter used that date. A start's event date is
    its verified start date. An offer accepted (or a PO) that states no date of its own shows the job's start
    date, marked start_date: the date the filter judges it by (review round H)."""
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31", skills=[])
    b.conv("t:quick update#1", [(122, "2024-03-06")])
    b.group(122, "John Fakeley", event="start", start_date="3/4", end_client="Northwind Bank", rate="$99/hr")
    b.conv("t:offer accepted - felix arkwright#1", [(87, "2024-04-10")])
    b.group(87, "Felix Arkwright", event="offer_accepted", start_date="05/06/2024", end_client="Northwind Bank")
    rows = by_name(page(store)["rows"])
    c = cell(rows["John Fakeley"][0], "event_date")
    start = next(f for f in store.facts() if f.about == "John Fakeley" and f.field == "start_date")
    assert c["v"] == "2024-03-04" and c["flag"] == "ok" and c["src"] == [{"fact_id": start.fact_id}]
    felix = cell(rows["Felix Arkwright"][0], "event_date")
    start = next(f for f in store.facts() if f.about == "Felix Arkwright" and f.field == "start_date")
    assert (felix["v"], felix["flag"], felix["src"]) == ("2024-05-06", "start_date", [{"fact_id": start.fact_id}])


def _person_ask(new_ask, email="nikhil.varmaan@freemail.test", name="Nikhil Varmaan"):
    _, store = new_ask(f"What do we know about {email}")
    store.save_plan(make_plan(route="person", row_kind="person_event", person=email, source="quick",
                              columns=[("event_date", "Date"), ("event", "Event"), ("vendor", "Vendor"),
                                       ("end_client", "End client"), ("rate", "Rate"), ("technology", "Technology"),
                                       ("candidate_email", "Email")]))
    store.put("person", {"cid": 1, "name": name, "email": email, "n_items": 5})
    return store, Builder(store)


def test_person_event_one_row_per_event_across_conversations(new_ask):
    """Person view: the start told in its thread and again in a weekly tracker (another conversation) is one row,
    and the summary tells that placement once; two submissions on the same day to two clients stay two rows; the
    Email cell of an event row shows the address stated in its conversation, and a row whose own thread states
    none shows the person's verified address from their other conversations, with that source."""
    from pstviewer import people
    store, b = _person_ask(new_ask)
    b.conv("t:submission - nikhil varmaan - java#1", [(1, "2024-02-02"), (3, "2024-03-12")])
    b.conv("t:submission - nikhil varmaan - java - contoso#1", [(5, "2024-02-02")])
    b.conv("t:weekly placement tracker#1", [(113, "2024-06-07")])
    b.group(1, "Nikhil Varmaan", event="submitted", event_date="02/02/2024", end_client="Northwind Bank",
            vendor="Bluepeak Systems", candidate_email="nikhil.varmaan@freemail.test")
    b.group(5, "Nikhil Varmaan", event="submitted", event_date="02/02/2024", end_client="Contoso Health",
            vendor="Larkspur Tech")
    b.group(3, "Nikhil Varmaan", event="start", event_date="03/11/2024", end_client="Northwind Bank",
            vendor="Bluepeak Systems", rate="$68/hr")
    b.group(113, "Nikhil Varmaan", event="start", event_date="2024-03-11", end_client="Northwind Bank",
            vendor="Bluepeak Systems", rate="$68/hr", technology="Java")
    rows = page(store)["rows"]
    got = sorted((cell(r, "event")["v"], cell(r, "event_date")["v"], cell(r, "end_client")["v"]) for r in rows)
    assert got == [("Started", "2024-03-11", "Northwind Bank"), ("Submitted", "2024-02-02", "Contoso Health"),
                   ("Submitted", "2024-02-02", "Northwind Bank")]
    started = next(r for r in rows if cell(r, "event")["v"] == "Started")
    assert cell(started, "technology")["v"] == "Java"                 # the tracker's telling joined the row
    assert cell(started, "candidate_email")["v"] == "nikhil.varmaan@freemail.test"
    assert cell(started, "candidate_email")["src"]
    contoso = next(r for r in rows if cell(r, "end_client")["v"] == "Contoso Health")
    other = cell(contoso, "candidate_email")      # the same person: their address, from the thread that states it
    assert other["v"] == "nikhil.varmaan@freemail.test" and other["src"] == cell(started, "candidate_email")["src"]
    texts = [s["text"] for s in people.template_summary(rows, [], {"n_items": 5})]
    assert sum(t.startswith("Placed") for t in texts) == 1
    assert any(t.startswith("Submitted 2 times") for t in texts)
    ids = sorted(r["id"] for r in rows)
    assert sorted(r["id"] for r in page(store)["rows"]) == ids       # row ids stay stable across rebuilds


def test_person_event_keeps_row_id_when_a_same_day_event_arrives(new_ask):
    """A later wave finds a second interview on the same date with another client, in another conversation: it
    becomes its own row, and the row already shown keeps its id (so edits made to it stay)."""
    store, b = _person_ask(new_ask)
    b.conv("t:interview - nikhil varmaan#1", [(1, "2024-02-02")])
    b.group(1, "Nikhil Varmaan", event="interview", event_date="02/05/2024", end_client="Northwind Bank",
            vendor="Bluepeak Systems", candidate_email="nikhil.varmaan@freemail.test")
    old = page(store)["rows"]
    assert len(old) == 1
    b.conv("t:interview - nikhil varmaan - contoso#1", [(5, "2024-02-03")])
    b.group(5, "Nikhil Varmaan", event="interview", event_date="02/05/2024", end_client="Contoso Health",
            vendor="Larkspur Tech", candidate_email="nikhil.varmaan@freemail.test")
    rows = {cell(r, "end_client")["v"]: r["id"] for r in page(store)["rows"]}
    assert set(rows) == {"Northwind Bank", "Contoso Health"}
    assert rows["Northwind Bank"] == old[0]["id"]


def sent_date(b: Builder, grp: str, item_id: int, about: str) -> None:
    """The date the email was sent, as the real model cites it for event_date: the time its header starts with
    (verify keeps it verified and marks it, see test_ask_verify)."""
    stamp = b.store.items_meta([item_id])[item_id].date[:16].replace("T", " ")
    b.store.add_facts([Fact(fact_id=None, task_id=int(grp.split(":")[0]), unit_id=b.items[item_id], grp=grp,
                            row_key=name_key(about), about=about, field="event_date", value=stamp,
                            value_norm=stamp[:10], cite=f"E{item_id}.B0", block_id=f"E{item_id}.B0",
                            item_id=item_id, blob=None, quote=f"{stamp} | From: V <v@vendor.test>", q_start=0,
                            q_end=len(stamp), verdict="ok", origin="ai", round=1, note=verify.SENT_DATE)])


def test_sent_date_never_beats_the_stated_start(ask):
    """G1 (real model): event_date = the header of the start email, sent the day after the start; start_date =
    "has joined Northwind Bank on 03/11/2024". The start's date is 03/11, for the cell and the date filter."""
    store, b = ask(date_from="2024-01-01", date_to="2024-03-11")
    b.conv("t:submission - nikhil varmaan - java#1", [(1, "2024-02-02"), (3, "2024-03-12")])
    sent_date(b, b.group(1, "Nikhil Varmaan", event="submitted", technology="Java", end_client="Northwind Bank"),
              1, "Nikhil Varmaan")
    sent_date(b, b.group(3, "Nikhil Varmaan", event="start", start_date="03/11/2024", end_client="Northwind Bank",
                         vendor="Bluepeak Systems", rate="$68/hr"), 3, "Nikhil Varmaan")
    m = page(store)
    assert m["total"] == 1
    c = cell(m["rows"][0], "event_date")
    assert (c["v"], c["flag"]) == ("2024-03-11", "ok")
    src = table.sources(store, c["src"])
    assert src[0]["value"] == "03/11/2024" and src[0]["check"] == table.CHECK_LABELS["ok"]
    assert page(store, "review")["total"] == 0


def test_start_emails_sent_on_different_days_are_not_a_change(ask):
    """IN1: "DOJ 11-Mar" (sent Mar 4) and "onboarded on 03/11/2024" (sent Mar 12) are one start on 03/11, not
    "Started date changed: Mar 4 -> Mar 12"."""
    store, b = ask()
    b.conv("t:submission - sneha venkatram - java#1", [(111, "2024-03-04"), (112, "2024-03-12")])
    sent_date(b, b.group(111, "Sneha Venkatram", event="start", start_date="11-Mar", technology="Java",
                         end_client="Northwind Bank"), 111, "Sneha Venkatram")
    sent_date(b, b.group(112, "Sneha Venkatram", event="start", start_date="03/11/2024"), 112, "Sneha Venkatram")
    c = cell(page(store)["rows"][0], "event_date")
    assert (c["v"], c["flag"]) == ("2024-03-11", "ok")
    assert not [e for e in page(store, "review")["rows"] if "changed" in str(e)]


def test_start_moved_in_one_conversation_is_one_review_entry(ask):
    """A start date that really moved (03/04 in the email of Feb 26, 03/11 in the email of Mar 1), each start dated
    by its own start date: the cell shows 03/11 marked changed, and Needs review says it once ("Start date
    changed"), not a second time as "Started date changed"."""
    store, b = ask()
    b.conv("t:start - kai lindgren#1", [(41, "2024-02-26"), (42, "2024-03-01")])
    sent_date(b, b.group(41, "Kai Lindgren", event="start", start_date="03/04/2024", technology="Java",
                         end_client="Northwind Bank"), 41, "Kai Lindgren")
    sent_date(b, b.group(42, "Kai Lindgren", event="start", start_date="03/11/2024"), 42, "Kai Lindgren")
    c = cell(page(store)["rows"][0], "event_date")
    assert (c["v"], c["flag"]) == ("2024-03-11", "changed")
    changed = [e["why"] for e in page(store, "review")["rows"] if e["verdict"] == "changed"]
    assert changed == ["Start date changed: 03/04/2024 (email of Feb 26, 2024) → 03/11/2024 (email of Mar 1, 2024)"]


def test_sent_date_alone_is_like_no_date(ask):
    """An event whose only date is the email's sent date shows what an event with no date shows (the email-date
    rule of spec 4.4.3), for a start, an interview and a submission alike; an end states its own date."""
    shown = {}
    for with_sent in (False, True):
        store, b = ask(event_filter_required=False, skills=[], row_kind="event")
        for item, (name, event, d) in enumerate([("Arjun Castellano", "start", "2024-06-03"),
                                                 ("Sanjay Brightwater", "interview", "2024-04-22"),
                                                 ("Wei Lindqvist", "submitted", "2024-01-08")], start=5):
            b.conv(f"t:{name}#1", [(item, d)])
            grp = b.group(item, name, event=event, technology="Java")
            if with_sent:
                sent_date(b, grp, item, name)
        b.conv("t:last day#1", [(9, "2024-05-20")])
        b.group(9, "Tobias Wren", event="end", end_date="05/31/2024")
        shown[with_sent] = {cell(r, "candidate_name")["v"]: (cell(r, "event_date")["v"], cell(r, "event_date")["flag"])
                            for r in page(store)["rows"]}
    assert shown[True] == shown[False]
    assert shown[True]["Arjun Castellano"] == ("2024-06-03", "from_email")
    assert shown[True]["Tobias Wren"] == ("2024-05-31", "ok")


def test_unverified_facts_go_to_review(ask):
    store, b = ask()
    p01(store, b)
    b.unverified(3, "Nikhil Varmaan", "rate", "$1", "far")
    b.unverified(3, "CEO", "rate", "$250/hr", "not_found")
    m = page(store)
    assert all(cell(r, "rate")["v"] != "$1" for r in m["rows"])
    review = page(store, "review")["rows"]
    assert {r["value"] for r in review} >= {"$1", "$250/hr"}


def test_review_lists_only_what_a_person_must_check(ask):
    """Groq's pattern in the real S1/S2 runs: our own company and the vendor's signature given as vendor on
    every email, the same job title re-cited on later emails. Not listed: a value the row already shows
    verified (a date: for the same event), our own company when the row has the real vendor, the same value
    with the same reason again. Still listed: a different value (a real conflict; the interview's date given
    as the start's is one), our own company on a row with no vendor."""
    store, b = ask()
    p01(store, b)                       # groups 1:0, 2:0, 3:0; vendor Bluepeak Systems verified in 3:0
    b.unverified(1, "Nikhil Varmaan", "vendor", "Acme Talent LLC", "bad_value", grp="1:0")
    b.unverified(2, "Nikhil Varmaan", "vendor", "Bluepeak Systems", "weak", grp="2:0")
    b.unverified(2, "Nikhil Varmaan", "end_client", "Northwind Bank", "not_found", grp="2:0")
    b.unverified(2, "Nikhil Varmaan", "rate", "$1", "far", grp="2:0")
    b.unverified(2, "Nikhil Varmaan", "job_title", "Java Lead", "not_found", grp="2:0")
    b.unverified(3, "Nikhil Varmaan", "job_title", "Java Lead", "not_found", grp="3:0")
    b.unverified(3, "Nikhil Varmaan", "event_date", "02/22/2024", "far", grp="3:0")   # the interview's date
    b.unverified(3, "Nikhil Varmaan", "event_date", "03/11/2024", "not_found", grp="3:0")
    b.conv("t:submission - meera joshitha - java#1", [(14, "2024-05-07")])
    meera = b.group(14, "Meera Joshitha", event="start", event_date="05/06/2024", technology="Java")
    b.unverified(14, "Meera Joshitha", "vendor", "Acme Talent LLC", "bad_value", grp=meera)
    review = page(store, "review")["rows"]
    assert sorted((r["about"], r["field"], r["value"]) for r in review) == [
        ("Meera Joshitha", "vendor", "Acme Talent LLC"), ("Nikhil Varmaan", "event_date", "02/22/2024"),
        ("Nikhil Varmaan", "job_title", "Java Lead"), ("Nikhil Varmaan", "rate", "$1")]
    assert next(r for r in review if r["about"] == "Meera Joshitha")["why"] == "your own company"
    assert table.counts(store, store.current_v())["review"] == 4
    assert len([f for f in store.facts() if f.verdict not in verify.VERIFIED]) == 9      # every fact kept


def test_outside_reasons(ask):
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31", company="Northwind Bank")
    p01(store, b)                                                                     # in
    b.conv("t:old#1", [(10, "2023-10-01")])
    b.group(10, "Daniel Ostrander", event="start", event_date="09/18/2023", technology="Java",
            end_client="Northwind Bank")                                               # dates
    b.conv("t:ch#1", [(11, "2024-02-01")])
    b.group(11, "Priya Kandaswamy", event="start", event_date="02/05/2024", technology="Java",
            end_client="Contoso Health")                                               # client
    b.conv("t:sub#1", [(12, "2024-02-01")])
    b.group(12, "Aditi Ramaswamy", event="submitted", technology="Java", end_client="Northwind Bank")   # event
    b.conv("t:qa#1", [(13, "2024-03-01")])
    b.group(13, "Ines Valcourt", event="start", event_date="03/04/2024", technology="QA Automation",
            end_client="Northwind Bank")                                               # technology
    b.conv("t:res#1", [(14, "2024-03-01")])
    b.group(14, "Arjun Castellano", event="start", event_date="03/04/2024", end_client="Northwind Bank")
    b.code("Arjun Castellano", "technology", "Java", "resume", 14)                    # resume only
    m = page(store)
    assert [cell(r, "candidate_name")["v"] for r in m["rows"]] == ["Nikhil Varmaan"]
    outside = {cell(r, "candidate_name")["v"]: r["reason"] for r in page(store, "outside")["rows"]}
    assert "outside the dates" in outside["Daniel Ostrander"]
    assert outside["Daniel Ostrander"] == "outside the dates (Sep 18, 2023)"      # the date as staff write it, not ISO
    assert outside["Priya Kandaswamy"] == "Northwind Bank not named (client Contoso Health)"
    assert "no placement found" in outside["Aditi Ramaswamy"] or "no " in outside["Aditi Ramaswamy"]
    assert "different technology" in outside["Ines Valcourt"]
    assert "resume only" in outside["Arjun Castellano"]


def test_subject_code_fact_passes_job_skill(ask):
    """P07: the placement thread never names Java; the submission subject does (another conversation)."""
    store, b = ask()
    b.conv("t:onb#1", [(27, "2024-03-15")])
    b.group(27, "Rohan Talwarkar", event="start", event_date="03/18/2024", end_client="Northwind Bank")
    b.code("Rohan Talwarkar", "technology", "Java", "subject", 25)
    rows = page(store)["rows"]
    assert [cell(r, "candidate_name")["v"] for r in rows] == ["Rohan Talwarkar"]
    assert cell(rows[0], "technology")["v"] == "Java"


def test_missing_values(ask):
    store, b = ask()
    b.conv("t:x#1", [(1, "2024-03-01")])
    b.group(1, "John Fakeley", event="start", event_date="3/4/2024", technology="Java", end_client="Northwind Bank")
    r = page(store)["rows"][0]
    assert cell(r, "vendor")["v"] == "Not stated" and cell(r, "vendor")["flag"] == "missing"


def test_stable_row_ids_across_rebuilds(ask):
    store, b = ask()
    p01(store, b)
    b.conv("t:k#1", [(20, "2024-05-01")])
    b.group(20, "Kavya Raghunathan", event="start", event_date="06/03/2024", technology="Java")
    first = {cell(r, "candidate_name")["v"]: r["id"] for r in page(store)["rows"]}
    b.conv("t:s#1", [(30, "2024-05-15")])
    b.group(30, "Sanjay Brightwater", event="start", event_date="05/20/2024", technology="Java")
    b.group(3, "Nikhil Varmaan", rate="$68/hr C2C")
    second = {cell(r, "candidate_name")["v"]: r["id"] for r in page(store)["rows"]}
    for name, rid in first.items():
        assert second[name] == rid
    assert len(set(second.values())) == 3


def test_sources_resolve_facts_and_items(ask):
    store, b = ask()
    p01(store, b)
    r = page(store)["rows"][0]
    src = table.sources(store, cell(r, "vendor")["src"])
    assert src and src[0]["item_id"] == 3
    s = src[0]
    for key in ("item_id", "block", "quote", "check", "date", "sender", "recipients", "subject", "folder",
                "attachment", "origin"):
        assert key in s
    assert s["sender"] == "Rhea Castellan <rhea@bluepeak.test>" and s["folder"] == "Inbox"
    by_item = table.sources(store, [{"item_id": 2}])
    assert by_item and by_item[0]["item_id"] == 2


# ---------------------------------------------------------------------------------------------- ops and versions
@pytest.fixture()
def five(ask):
    store, b = ask()
    people = [("Nikhil Varmaan", "03/11/2024", "$68/hr", "Bluepeak Systems"),
              ("Kavya Raghunathan", "06/03/2024", "$66/hr", "Quillon Partners"),
              ("Sanjay Brightwater", "05/20/2024", "$69/hr", "Larkspur Tech"),
              ("Tomas Reyler", "04/15/2024", "$65/hr C2C", "Quillon Partners"),
              ("Meera Joshitha", "05/06/2024", "$70/hr", "Bluepeak Systems")]
    for k, (name, d, rate, vendor) in enumerate(people, start=1):
        b.conv(f"t:{k}#1", [(k * 10, "2024-0" + d[1] + "-01")])
        b.group(k * 10, name, event="start", event_date=d, technology="Java", rate=rate, vendor=vendor,
                end_client="Northwind Bank", candidate_email=name.lower().replace(" ", ".") + "@freemail.test")
    table.rebuild(store)
    return store, b


def names(store, v, tab="answer"):
    return [cell(r, "candidate_name")["v"] for r in table.materialize(store, v, tab, limit=200)["rows"]]


def test_default_sort_newest_first(five):
    store, _ = five
    assert names(store, 1) == ["Kavya Raghunathan", "Sanjay Brightwater", "Meera Joshitha", "Tomas Reyler",
                               "Nikhil Varmaan"]


def test_each_local_op(five):
    store, _ = five
    ids = {cell(r, "candidate_name")["v"]: r["id"] for r in table.materialize(store, 1, "answer")["rows"]}
    cols = table.materialize(store, 1, "answer")["columns"]
    ops = [
        ([{"op": "filter_rows", "column": "rate", "match": "contains", "value": "C2C"}], ["Tomas Reyler"]),
        ([{"op": "filter_rows", "column": "event_date", "match": "before", "value": "2024-05-01"}],
         ["Tomas Reyler", "Nikhil Varmaan"]),
        ([{"op": "sort", "column": "event_date", "order": "asc"}],
         ["Nikhil Varmaan", "Tomas Reyler", "Meera Joshitha", "Sanjay Brightwater", "Kavya Raghunathan"]),
        ([{"op": "delete_rows", "rows": [ids["Nikhil Varmaan"]]}],
         ["Kavya Raghunathan", "Sanjay Brightwater", "Meera Joshitha", "Tomas Reyler"]),
        ([{"op": "exclude_rows", "rows": [ids["Kavya Raghunathan"]]}],
         ["Sanjay Brightwater", "Meera Joshitha", "Tomas Reyler", "Nikhil Varmaan"]),
    ]
    for op, want in ops:
        v = table.apply_local(store, 1, table.validate_ops(op, cols))
        assert names(store, v) == want, op
    v = table.apply_local(store, 1, [{"op": "exclude_rows", "rows": [ids["Kavya Raghunathan"]]}])
    out = table.materialize(store, v, "outside")["rows"]
    assert out[0]["reason"] == "marked not a match by you"

    v = table.apply_local(store, 1, [{"op": "hide_column", "column": "rate"}])
    assert next(c for c in table.materialize(store, v, "answer")["columns"] if c["key"] == "rate")["hidden"]
    v2 = table.apply_local(store, v, [{"op": "show_column", "column": "rate"}])
    assert not next(c for c in table.materialize(store, v2, "answer")["columns"] if c["key"] == "rate")["hidden"]
    v = table.apply_local(store, 1, [{"op": "rename_column", "column": "rate", "label": "Bill rate"}])
    assert next(c for c in table.materialize(store, v, "answer")["columns"] if c["key"] == "rate")["label"] == "Bill rate"

    v = table.apply_local(store, 1, [{"op": "edit_cell", "row": ids["Tomas Reyler"], "column": "rate",
                                      "value": "$70/hr"}])
    tomas = next(r for r in table.materialize(store, v, "answer")["rows"] if r["id"] == ids["Tomas Reyler"])
    assert cell(tomas, "rate")["v"] == "$70/hr" and cell(tomas, "rate")["flag"] == "edited"

    v = table.apply_local(store, 1, [{"op": "add_column", "field": "candidate_email", "label": "Email"}])
    col = next(c for c in table.materialize(store, v, "answer")["columns"] if c["field"] == "candidate_email")
    assert not col["hidden"]


def test_include_rows_moves_outside_row_in(five):
    store, b = five
    b.conv("t:sub#1", [(90, "2024-02-01")])
    b.group(90, "Aditi Ramaswamy", event="submitted", technology="Java")
    table.rebuild(store)
    out = table.materialize(store, 1, "outside")["rows"]
    rid = next(r["id"] for r in out if cell(r, "candidate_name")["v"] == "Aditi Ramaswamy")
    v = table.apply_local(store, 1, [{"op": "include_rows", "rows": [rid]}])
    row = next(r for r in table.materialize(store, v, "answer")["rows"] if r["id"] == rid)
    assert cell(row, "candidate_name")["v"] == "Aditi Ramaswamy"


def test_set_filters_refiles_without_ai_and_undo_restores(five):
    store, _ = five
    v = table.apply_local(store, 1, [{"op": "set_filters", "events": None, "event_filter_required": None,
                                      "skills": None, "skill_meaning": None, "date_from": "2024-05-01",
                                      "date_to": "2024-12-31", "date_meaning": None, "company": None}])
    assert store.current_v() == v
    assert names(store, v) == ["Kavya Raghunathan", "Sanjay Brightwater", "Meera Joshitha"]
    assert len(names(store, v, "outside")) == 2
    f = table.effective_filters(store, v)
    assert (f.date_from, f.date_to) == ("2024-05-01", "2024-12-31") and f.skills == ["java"]
    assert store.pending_count() == 0                       # no AI task was queued
    assert table.undo(store) == 1 and store.current_v() == 1
    assert len(names(store, 1)) == 5
    assert table.undo(store) == 1                           # no-op at version 1


def test_dedupe_and_merge_keep_every_source(ask):
    store, b = ask()
    b.conv("t:a#1", [(1, "2024-03-01")])
    b.group(1, "Priya Sharma", event="start", event_date="02/19/2024", technology="Java",
            candidate_email="priya.sharma@freemail.test", end_client="Northwind Bank")
    b.conv("t:b#1", [(2, "2024-05-01")])
    b.group(2, "Priya Sharma", event="start", event_date="05/13/2024", technology="Java",
            candidate_email="priya.sharma.dev@freemail.test", vendor="Larkspur Tech")
    table.rebuild(store)
    rows = table.materialize(store, 1, "answer")["rows"]
    assert len(rows) == 2
    v = table.apply_local(store, 1, [{"op": "dedupe", "column": None}])
    merged = table.materialize(store, v, "answer")["rows"]
    assert len(merged) == 1
    m = merged[0]
    srcs = {s.get("fact_id") for k in ("candidate_name", "event_date") for s in cell(m, k)["src"]} | \
        {x for k in ("event_date",) for x in cell(m, k)["also"] if isinstance(x, int)}
    assert len(srcs - {None}) >= 2
    assert cell(m, "vendor")["v"] == "Larkspur Tech" and cell(m, "end_client")["v"] == "Northwind Bank"
    v2 = table.apply_local(store, 1, [{"op": "merge_rows", "rows": [r["id"] for r in rows]}])
    assert len(table.materialize(store, v2, "answer")["rows"]) == 1


def test_replay_skips_missing_rows(five):
    store, _ = five
    v = table.apply_local(store, 1, [{"op": "delete_rows", "rows": [987654]}])
    m = table.materialize(store, v, "answer")
    assert m["total"] == 5 and m.get("skipped") == 1


def test_validate_and_split_ops(five):
    store, _ = five
    cols = table.materialize(store, 1, "answer")["columns"]
    with pytest.raises(table.OpError):
        table.validate_ops([{"op": "drop_table"}], cols)
    with pytest.raises(table.OpError):
        table.validate_ops([{"op": "hide_column", "column": "no_such_column"}], cols)
    with pytest.raises(table.OpError):
        table.validate_ops([{"op": "filter_rows", "column": "rate", "match": "regex", "value": ".*"}], cols)
    with pytest.raises(table.OpError):
        table.validate_ops([{"op": "hide_column", "column": "rate"}] * 21, cols)
    local, ai = table.split_ops([{"op": "hide_column", "column": "rate"},
                                 {"op": "add_field", "field": "col_1", "label": "Visa status"},
                                 {"op": "read_more", "n": 50}])
    assert [o["op"] for o in local][0] == "hide_column"
    assert set(o["op"] for o in local) <= {"hide_column", "add_column"}      # add_field may also show the column
    assert [o["op"] for o in ai] == ["add_field", "read_more"]
    text = table.describe([{"op": "hide_column", "column": "rate"}, {"op": "sort", "column": "event_date",
                                                                     "order": "desc"}], cols)
    assert "Rate" in text and "Date" in text


def test_unread_tab(ask):
    store, b = ask()
    from pstviewer.askstore import Ranked
    store.save_ranked([Ranked(conv="t:q#1", rank=1, score=1.0, match="m", item_ids=[1], cids=[], title="Queued one",
                              first_date="2024-01-01", last_date="2024-01-02", status="queued"),
                       Ranked(conv="t:o#1", rank=2, score=1.0, match="m", item_ids=[2], cids=[], title="Over cap",
                              first_date="2024-01-01", last_date="2024-01-02", status="over_cap")])
    store.put("cap", 1)
    rows = table.materialize(store, 1, "unread", limit=50)["rows"]
    reasons = {r["title"]: r["reason"] for r in rows}
    assert reasons["Queued one"] == "waiting to be read"
    assert "beyond the" in reasons["Over cap"] and "read more" in reasons["Over cap"]


# ---------------------------------------------------------------------------------------------- performance
def _bulk(store, b, n):
    import random
    rng = random.Random(3)
    units, metas, facts = [], [], []
    for i in range(1, n + 1):
        d = f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        uid = f"U{i}"
        units.append(Unit(unit_id=uid, conv=f"t:{i}#1", part=1, rank=i, item_ids=[i], blobs=[], est_tokens=100,
                          multi_candidate=False, cids=[], match="", title="t", first_date=d, last_date=d,
                          text_sha=uid, status="read"))
        metas.append(ItemMeta(i, f"{d}T10:00:00Z", "V <v@x.test>", "D <d@x.test>", f"s{i}", "Inbox", ""))
        name = f"Person{i:05d} Candidate{i % 97:03d}"
        for field, value in (("candidate_name", name), ("event", "start"), ("event_date", d), ("technology", "Java"),
                             ("end_client", "Northwind Bank"), ("vendor", "Bluepeak Systems"), ("rate", f"${50 + i % 40}/hr")):
            facts.append(Fact(None, i, uid, f"{i}:0", name_key(name), name, field, value,
                              verify.value_norm(field, value, None), f"E{i}.B1", f"E{i}.B1", i, None, value, 0,
                              len(value), "ok", "ai", 1))
    store.add_units(units, [], metas)
    store.add_facts(facts)


def _twenty_ops(cols, ids):
    ops = [{"op": "sort", "column": "rate", "order": "asc"}, {"op": "hide_column", "column": "vendor"},
           {"op": "rename_column", "column": "rate", "label": "Bill rate"},
           {"op": "filter_rows", "column": "end_client", "match": "contains", "value": "Northwind"},
           {"op": "show_column", "column": "vendor"}]
    ops += [{"op": "edit_cell", "row": ids[k], "column": "rate", "value": "$1/hr"} for k in range(5)]
    ops += [{"op": "delete_rows", "rows": [ids[k]]} for k in range(5, 10)]
    ops += [{"op": "exclude_rows", "rows": [ids[k]]} for k in range(10, 14)]
    ops += [{"op": "sort", "column": "event_date", "order": "desc"}]
    return table.validate_ops(ops, cols)



def _cold_cpu_seconds(fn, runs: int = 3):
    """(fn's result, the CPU seconds of its cheapest of `runs` cold runs), materialize's cache emptied before
    each run so every run does the whole work. CPU time, not wall time: these bounds are about the work
    materialize does, and a machine busy with other programs must not fail them (a load average of 70 on 8
    cores once made a 0.19 s run take 1.0 s of wall time, at HEAD as after it). The best of three takes out
    a run slowed by a collection or a cache flush; the bounds themselves are unchanged."""
    best, out = None, None
    for _ in range(runs):
        with table._CACHE_LOCK:
            table._CACHE.clear()
        t = time.process_time()
        out = fn()
        took = time.process_time() - t
        best = took if best is None else min(best, took)
    return out, best


def _slower() -> float:
    """How many times slower than the machine the limits were set on this one is (GitHub's are), never less than 1."""
    def once():
        t, d = time.process_time(), {}
        for i in range(300_000):
            d[i % 5000] = str(i)
        return time.process_time() - t
    return max(1.0, min(once() for _ in range(3)) / REFERENCE)


def test_two_thousand_rows_and_twenty_ops_under_300ms(ask):
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31")
    _bulk(store, b, 2000)
    table.rebuild(store)
    first = table.materialize(store, 1, "answer", limit=100)
    assert first["total"] == 2000
    ids = [r["id"] for r in first["rows"]]
    v = table.apply_local(store, 1, _twenty_ops(first["columns"], ids))
    m, elapsed = _cold_cpu_seconds(lambda: table.materialize(store, v, "answer", limit=100))
    assert m["total"] == 2000 - 5 - 4
    assert elapsed < 0.3 * _slower(), elapsed


def test_twenty_thousand_directory_rows_under_1500ms(new_ask):
    from pstviewer import askplan, people
    _, store = new_ask("Everyone in this mailbox", "directory")
    plan = askplan.directory_plan("Everyone in this mailbox")
    store.save_plan(plan)
    rows = []
    keys = [[f"p:{i}"] for i in range(20_000)]
    ids = store.row_ids_for(keys)
    for i, rid in enumerate(ids):
        cells = {"company": {"v": f"company{i % 300}.test", "flag": "ok", "src": [], "also": []},
                 "person": {"v": f"Person {i:05d}", "flag": "ok", "src": [], "also": []},
                 "emails": {"v": f"p{i}@company{i % 300}.test", "flag": "ok", "src": [], "also": []},
                 "emails_exchanged": {"v": str(i % 50), "flag": "ok", "src": [], "also": []}}
        rows.append(Row(row_id=rid, row_key=f"p:{i}", anchored=True, info={"kind": "directory", "cells": cells}))
    store.replace_rows(rows, [])
    store.put("columns", plan.columns)
    cols = table.materialize(store, 1, "answer", limit=10)["columns"]
    keys_ = [c["key"] for c in cols]
    ops = [{"op": "sort", "column": "person", "order": "desc"}] + \
          [{"op": "delete_rows", "rows": [ids[k]]} for k in range(10)] + \
          [{"op": "filter_rows", "column": "company", "match": "not_contains", "value": "company7."}] + \
          [{"op": "hide_column", "column": keys_[k % len(keys_)]} for k in range(4)] + \
          [{"op": "show_column", "column": keys_[k % len(keys_)]} for k in range(4)]
    v = table.apply_local(store, 1, table.validate_ops(ops, cols))
    m, elapsed = _cold_cpu_seconds(lambda: table.materialize(store, v, "answer", limit=100))
    assert m["total"] < 20_000
    assert elapsed < 1.5, elapsed
    assert people.DIRECTORY_COLUMNS[0] == "company"


# ---------------------------------------------------------------------------------------------- review findings
def test_a_shared_contact_does_not_merge_two_different_people(ask):
    """A vendor's address given as two candidates' email (a model slip): two rows, and a review entry."""
    store, b = ask()
    b.conv("t:x#1", [(1, "2024-03-01")])
    b.group(1, "Nikhil Varmaan", event="start", event_date="03/11/2024", technology="Java",
            candidate_email="rhea@bluepeak.test")
    b.conv("t:y#1", [(2, "2024-04-01")])
    b.group(2, "Kavya Raghunathan", event="start", event_date="04/15/2024", technology="Java",
            candidate_email="rhea@bluepeak.test")
    assert sorted(by_name(page(store)["rows"])) == ["Kavya Raghunathan", "Nikhil Varmaan"]
    shared = [e for e in store.review() if e.verdict == "shared_contact"]
    assert shared and "kept as 2 rows" in shared[0].reason


def test_a_value_from_another_conversation_never_fills_a_row(ask):
    """Backstop for verify: a fact cited from a block of another conversation than the row's own is shown for
    review, not in the row."""
    store, b = ask()
    b.conv("t:x#1", [(1, "2024-03-01")])
    grp = b.group(1, "Nikhil Varmaan", event="start", event_date="03/11/2024", technology="Java")
    b.conv("t:evil#1", [(2, "2024-03-02")])
    stray = Fact(fact_id=None, task_id=1, unit_id=b.items[2], grp=grp, row_key=name_key("Nikhil Varmaan"),
                 about="Nikhil Varmaan", field="end_client", value="EvilCorp Holdings",
                 value_norm="evilcorp holdings", cite="E2.B1", block_id="E2.B0", item_id=2, blob=None,
                 quote="EvilCorp Holdings", q_start=0, q_end=17, verdict="ok", origin="ai", round=1)
    store.add_facts([stray])
    rows = by_name(page(store)["rows"])["Nikhil Varmaan"]
    assert cell(rows[0], "end_client")["v"] != "EvilCorp Holdings"


def test_the_chain_of_changes_is_bounded(five, monkeypatch):
    store, _ = five
    monkeypatch.setattr(table, "MAX_VERSIONS", 3)
    v = 1
    for _ in range(2):
        v = table.apply_local(store, v, [{"op": "sort", "column": "rate", "order": "asc"}])
    with pytest.raises(table.ChainFull):
        table.apply_local(store, v, [{"op": "sort", "column": "rate", "order": "desc"}])
    monkeypatch.setattr(table, "MAX_VERSIONS", 200)
    monkeypatch.setattr(table, "MAX_CHAIN_OPS", 4)
    with pytest.raises(table.ChainFull):
        table.apply_local(store, v, [{"op": "hide_column", "column": "vendor"}] * 3)


def test_a_stale_change_is_refused_when_asked_to_be_current(five):
    store, _ = five
    v2 = table.apply_local(store, 1, [{"op": "hide_column", "column": "vendor"}])
    with pytest.raises(askstore.VersionConflict):
        table.apply_local(store, 1, [{"op": "hide_column", "column": "rate"}], expect_current=True)
    assert store.current_v() == v2


def test_row_ops_with_many_unknown_ids_stay_fast(ask):
    """Replay cost does not grow with rows x ids: 500 ids that match nothing on 2,000 rows."""
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31")
    _bulk(store, b, 2000)
    table.rebuild(store)
    bogus = list(range(10_000_000, 10_000_500))
    v = table.apply_local(store, 1, [{"op": "delete_rows", "rows": bogus}, {"op": "exclude_rows", "rows": bogus}])
    m, elapsed = _cold_cpu_seconds(lambda: table.materialize(store, v, "answer", limit=100))
    assert elapsed < 0.3 * _slower(), elapsed
    assert m["total"] == 2000 and m.get("skipped") == 1000


def test_nodejs_placement_is_a_javascript_placement(ask):
    """D02: "JavaScript placements" takes a Node.js job; a Java question still puts it Outside."""
    for fams, tab in ((["javascript"], "answer"), (["java"], "outside")):
        store, b = ask(skills=fams)
        b.conv("t:submission - marco bellweather - node js#1", [(60, "2024-03-02"), (61, "2024-04-02")])
        b.group(60, "Marco Bellweather", event="submitted", technology="Node.js", end_client="Contoso Health")
        b.group(61, "Marco Bellweather", event="start", event_date="04/01/2024", end_client="Contoso Health")
        rows = page(store, tab)["rows"]
        assert [cell(r, "candidate_name")["v"] for r in rows] == ["Marco Bellweather"], fams
        if tab == "answer":
            assert cell(rows[0], "technology")["v"] == "Node.js"
            assert page(store, "outside")["total"] == 0
        else:
            assert "different technology (Node.js)" in rows[0]["reason"]
            assert page(store)["total"] == 0


def _l01_po(b, about="Varmaan, Nikhil"):
    """L01: a PO/SOW in its own conversation names the candidate "Last, First"."""
    b.conv("c:po issued - northwind bank", [(78, "2024-03-13")])
    b.group(78, about, event="placed", event_date="03/11/2024", end_client="Northwind Bank")


def test_last_first_po_joins_the_candidate_row(ask):
    """L01 with one row per candidate: the PO written "Varmaan, Nikhil" is the same placement, not a new row."""
    store, b = ask(date_from="2024-01-01", date_to="2024-12-31")
    p01(store, b)
    _l01_po(b)
    m = page(store)
    assert m["total"] == 1
    r = m["rows"][0]
    assert cell(r, "candidate_name")["v"] == "Nikhil Varmaan"
    assert cell(r, "event")["norm"] == "start" and cell(r, "event_date")["v"] == "2024-03-11"


def test_event_rows_show_the_usual_spelling_of_a_name(ask):
    """Event rows hold one conversation each: "Varmaan, Nikhil" in the PO shows as "Nikhil Varmaan" (sources
    from that spelling, the PO's spelling in also), so one person reads the same in every row. Two different
    people whose names only look swapped (different emails) stay apart and keep their own spelling."""
    store, b = ask(row_kind="event", skills=[], date_from="2024-01-01", date_to="2024-12-31")
    p01(store, b)
    _l01_po(b)
    b.conv("t:submission - thomas james - java#1", [(90, "2024-04-01"), (91, "2024-04-20")])
    b.group(90, "Thomas James", event="submitted", technology="Java", candidate_email="thomas.james@freemail.test")
    b.group(91, "Thomas James", event="start", event_date="04/22/2024", end_client="Northwind Bank")
    b.conv("t:submission - james thomas - java#1", [(92, "2024-05-01"), (93, "2024-05-20")])
    b.group(92, "James, Thomas", event="submitted", technology="Java", candidate_email="jthomas@freemail.test")
    b.group(93, "James, Thomas", event="start", event_date="05/27/2024", end_client="Contoso Health")
    rows = page(store)["rows"]
    names = sorted(cell(r, "candidate_name")["v"] for r in rows)
    assert "Varmaan, Nikhil" not in names
    assert names.count("Nikhil Varmaan") == 2           # the thread and the PO: one conversation each
    po = next(r for r in rows if cell(r, "event")["norm"] == "placed")
    assert po["cells"]["candidate_name"]["also"]          # the PO's own spelling stays one click away
    assert {"Thomas James", "James, Thomas"} <= set(names)    # different emails: never merged or renamed


def test_person_rows_placement_told_twice_on_one_date_is_one_row(ask):
    """Person view: "started 03/11" in the thread and "placed 03/11" in the PO are one placement row; a start on
    another date is another row."""
    store, b = ask(route="person", row_kind="person_event", skills=[], events=[], event_filter_required=False)
    p01(store, b)
    _l01_po(b)
    b.conv("t:second placement#1", [(95, "2024-06-01")])
    b.group(95, "Nikhil Varmaan", event="start", event_date="06/03/2024", end_client="Contoso Health",
            candidate_email="nikhil.varmaan@freemail.test")
    rows = page(store)["rows"]
    placements = [r for r in rows if cell(r, "event")["norm"] in PLACED]
    assert sorted(cell(r, "event_date")["v"] for r in placements) == ["2024-03-11", "2024-06-03"]
    march = next(r for r in placements if cell(r, "event_date")["v"] == "2024-03-11")
    assert cell(march, "event")["norm"] == "start" and cell(march, "candidate_name")["v"] == "Nikhil Varmaan"


def test_namesake_mentions_by_name_only_stay_apart_from_the_one_person_shown(ask):
    """Extra round G #5: the mailbox holds two people named Priya Sharma (pre-index `ambiguous`), but only one of
    them gives an email in this answer. A mention by name only in another conversation is not folded into her:
    it may be the other one. A mention by name only in her own conversation still joins her."""
    store, b = ask(skills=[])
    store.put("namesakes", [name_key("Priya Sharma")])
    b.conv("t:b#1", [(54, "2024-04-01"), (56, "2024-05-10")])
    b.group(54, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma.dev@freemail.test")
    b.group(56, "Priya Sharma", event="start", event_date="05/13/2024", end_client="Fabrikam Insurance")
    b.conv("t:a#1", [(53, "2024-02-16")])
    b.group(53, "Priya Sharma", event="start", event_date="02/19/2024", end_client="Northwind Bank")
    rows = by_name(page(store)["rows"])["Priya Sharma"]
    assert sorted(cell(r, "end_client")["v"] for r in rows) == ["Fabrikam Insurance", "Northwind Bank"]
    review = page(store, "review")["rows"]
    assert any("Possibly 2 people named Priya Sharma" in (r.get("why") or "") for r in review)


def test_unshared_name_still_joins_mentions_by_name_only(ask):
    """Without a namesake in the mailbox, a mention by name only joins the one person by that name (as before)."""
    store, b = ask(skills=[])
    b.conv("t:x#1", [(1, "2024-04-01")])
    b.group(1, "Hugo Brandt", event="submitted", technology="Java", candidate_email="hugo.b@freemail.test")
    b.conv("t:y#1", [(2, "2024-05-10")])
    b.group(2, "Hugo Brandt", event="start", event_date="05/13/2024", end_client="Fabrikam Insurance")
    rows = by_name(page(store)["rows"])["Hugo Brandt"]
    assert len(rows) == 1 and cell(rows[0], "end_client")["v"] == "Fabrikam Insurance"
    assert not any("Possibly 2 people" in (r.get("why") or "") for r in page(store, "review")["rows"])


def test_person_view_leaves_out_a_namesakes_rows(new_ask):
    """Extra round G #5 (N8): "everything about Priya Sharma" resolves to one of two Priya Sharmas. Rows that give
    the other one's email are about another person; rows that name her only, outside her own conversations, go
    to Outside as possibly the other one; her own rows stay."""
    store, b = _person_ask(new_ask, email="priya.sharma.dev@freemail.test", name="Priya Sharma")
    store.put("also_found", [{"cid": 8, "name": "Priya Sharma", "email": "priya.sharma@freemail.test", "n_items": 6}])
    b.conv("t:b#1", [(54, "2024-04-01"), (56, "2024-05-10")])
    b.group(54, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma.dev@freemail.test")
    b.group(56, "Priya Sharma", event="start", event_date="05/13/2024", end_client="Fabrikam Insurance")
    b.conv("t:a#1", [(51, "2024-01-05"), (53, "2024-02-16")])
    b.group(51, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma@freemail.test")
    b.conv("t:c#1", [(57, "2024-02-05")])
    b.group(57, "Priya Sharma", event="interview", event_date="02/09/2024", end_client="Northwind Bank")
    rows = page(store)["rows"]
    assert sorted((cell(r, "event")["v"], cell(r, "end_client")["v"]) for r in rows) == [
        ("Started", "Fabrikam Insurance"), ("Submitted", "Not stated")]
    outside = page(store, "outside")["rows"]
    reasons = sorted(r.get("why") or r.get("reason") or "" for r in outside)
    assert any(x.startswith("about another person") for x in reasons)
    assert any(x.startswith("possibly another person named Priya Sharma") for x in reasons)


def test_person_view_keeps_name_only_rows_when_the_name_is_not_shared(new_ask):
    """The same rows with no namesake: a mention by name only is about the person (as before)."""
    store, b = _person_ask(new_ask, email="priya.sharma.dev@freemail.test", name="Priya Sharma")
    b.conv("t:b#1", [(54, "2024-04-01")])
    b.group(54, "Priya Sharma", event="submitted", technology="Java", candidate_email="priya.sharma.dev@freemail.test")
    b.conv("t:c#1", [(57, "2024-02-05")])
    b.group(57, "Priya Sharma", event="interview", event_date="02/09/2024", end_client="Northwind Bank")
    assert len(page(store)["rows"]) == 2


def test_submission_is_dated_by_its_email_not_by_the_start_date_it_mentions(ask):
    """Extra round G #7: a submission that states no event date shows its email's sent date in the Event date
    cell; the date filter judges it by that same date, not by the start date the submission mentions."""
    store, b = ask(skills=[], events=["submitted"], date_from="2023-12-01", date_to="2023-12-31")
    b.conv("t:submission - lena ortiz#1", [(1, "2023-12-15")])
    b.group(1, "Lena Ortiz", event="submitted", start_date="01/08/2024", end_client="Northwind Bank")
    rows = page(store)["rows"]
    assert len(rows) == 1
    c = cell(rows[0], "event_date")
    assert c["v"] == "2023-12-15" and c["flag"] == "from_email"
    store2, b2 = ask(skills=[], events=["submitted"], date_from="2024-01-01", date_to="2024-12-31")
    b2.conv("t:submission - lena ortiz#1", [(1, "2023-12-15")])
    b2.group(1, "Lena Ortiz", event="submitted", start_date="01/08/2024", end_client="Northwind Bank")
    assert page(store2)["total"] == 0
    out = page(store2, "outside")["rows"]
    assert len(out) == 1 and "date taken from the email" in out[0]["reason"]


def test_placement_with_only_a_start_date_is_judged_by_it_and_says_so(ask):
    """A PO email ("placed") that states only the start date is judged by the start date; outside the dates, the
    reason says which date it was."""
    store, b = ask(skills=[], date_from="2024-01-01", date_to="2024-12-31")
    b.conv("t:po - lena ortiz#1", [(1, "2024-01-03")])
    b.group(1, "Lena Ortiz", event="placed", start_date="12/18/2023", end_client="Northwind Bank")
    assert page(store)["total"] == 0
    out = page(store, "outside")["rows"]
    assert len(out) == 1 and out[0]["reason"] == "outside the dates (Dec 18, 2023, the start date)"


def test_vendor_filter_takes_the_vendor_from_the_submission_of_the_same_job(ask):
    """Extra round G #4: the start email names only the client; the vendor is in the same person's submission for
    that client (another conversation). A vendor filter lets the placement through."""
    store, b = ask(skills=[], company="Larkspur Tech")
    b.conv("t:submission - ana lopes#1", [(1, "2024-02-01")])
    b.group(1, "Ana Lopes", event="submitted", vendor="Larkspur Tech", end_client="Northwind Bank",
            candidate_email="ana.lopes@freemail.test")
    b.conv("t:ana lopes has joined#1", [(2, "2024-03-12")])
    b.group(2, "Ana Lopes", event="start", event_date="03/11/2024", end_client="Northwind Bank")
    rows = page(store)["rows"]
    assert [(cell(r, "candidate_name")["v"], cell(r, "event")["v"]) for r in rows] == [("Ana Lopes", "Started")]


def test_vendor_filter_never_takes_another_candidates_vendor(ask):
    """Extra round G #4: values stay with their person. Another candidate's vendor, in the same tracker email or in
    a submission for the same client, never lets a row through; nor does the person's own submission when the
    start email gives another vendor."""
    store, b = ask(skills=[], company="Larkspur Tech")
    b.conv("t:weekly tracker#1", [(5, "2024-03-15")])
    b.group(5, "Ana Lopes", event="start", event_date="03/11/2024", vendor="Larkspur Tech",
            end_client="Northwind Bank")
    b.group(5, "Ben Okafor", event="start", event_date="03/12/2024", vendor="Bluepeak Systems",
            end_client="Northwind Bank")
    b.conv("t:submission - cara#1", [(6, "2024-02-01")])
    b.group(6, "Ana Lopes", event="submitted", vendor="Larkspur Tech", end_client="Contoso Health")
    b.conv("t:cara has joined#1", [(7, "2024-03-20")])
    b.group(7, "Cara Mendes", event="start", event_date="03/18/2024", end_client="Contoso Health")
    b.conv("t:submission - ben#1", [(8, "2024-02-02")])
    b.group(8, "Ben Okafor", event="submitted", vendor="Larkspur Tech", end_client="Northwind Bank")
    assert [cell(r, "candidate_name")["v"] for r in page(store)["rows"]] == ["Ana Lopes"]
    outside = {cell(r, "candidate_name")["v"] for r in page(store, "outside")["rows"]}
    assert {"Ben Okafor", "Cara Mendes"} <= outside

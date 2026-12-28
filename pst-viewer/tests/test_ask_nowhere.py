"""What made real answers wrong or slow on 2026-12-24, each on a made-up mailbox (no AI, no cost): a person nothing names was
looked for in 22 requests; "rte" and "strt" did not find the columns Rate and Start; a reply was counted as one more request;
our own name under an email was read as the vendor it speaks of; one link stood twice."""
from __future__ import annotations

import re

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, closest, indexdb, rowfind

pytestmark = pytest.mark.agent

RAVI, OMAR, DANA = ("Ravi Kumar", "ravi@northwind.test"), ("Omar Haddad", "omar@contoso.test"), ("Dana Whitfield", "dana@northwind.test")
SIGNED = "\n\nThanks\nNorthwind Traders LLC\nContact#: 555-0100\nwww.northwind.test"


def _box(conn, said=""):
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    box.said = said
    return box


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("nowhere") / "mb")
    for n in range(4):
        mb.mail(f"Salary run {n}", f"The vendor cuts 4 percent from the salary, run {n}." + SIGNED, sender=RAVI, date=f"2024-03-0{n + 1}T10:00:00Z")
    mb.mail("Rate sheet", "Attached.", sender=DANA, date="2024-02-02T10:00:00Z", files=[("people.xlsx", "xlsx", xlsx(
        sheet("People", [["Name", "Partner", "PO Rate", "Start Date"], ["PriyaNair", "Contoso", "75", "2024-02-05"]])))])
    mb.mail("Margins", "Attached.", sender=DANA, date="2024-06-02T10:00:00Z", files=[("margins.xlsx", "xlsx", xlsx(
        sheet("Margins", [["Name", "Partner", "PO Rate", "Margin"], ["PriyaNair", "Contoso", "9", "9"]])))])
    c = indexdb.open_mail(mb.build(owner="dana@northwind.test") if "owner" in Mailbox.build.__code__.co_varnames else mb.build())
    yield c
    c.close()


def test_a_word_is_nowhere_only_when_no_email_file_or_row_holds_it(conn):
    gone = closest.nowhere(conn, ["Moreau", "Salary", "vend", "nair", "people", "salry", "42", "555"], True)
    assert gone == ["moreau", "salry"]          # "nair" stands inside a longer word of a sheet, "people" in a file's name
    assert closest.nowhere(conn, [], True) == []


@pytest.mark.parametrize("act", [{"step": "search"}, {"step": "count"}, {"step": "files"}, {"step": "list_emails"}])
def test_a_name_the_mailbox_does_not_hold_is_said_once_and_for_all(conn, act):
    box = _box(conn, "lena moreau salry")
    box.run(askagent._normal({**act, "query": "lena moreau salry"}))
    out = " ".join(box.app)
    assert "written nowhere: lena; moreau; salry (nearest spelling here: salary)" in out and "give no value" in out
    assert "Nothing holds all of those words" not in out
    # words that stand somewhere, only never together: said as before
    other = _box(conn)
    other.run(askagent._normal({**act, "query": "margins vendor attached"}))
    assert "nowhere" not in " ".join(other.app)
    free = askagent.Mailbox(conn, askagent.sizes(False, 8_000, 1_500))
    free.run(askagent._normal({"step": "search", "query": "lena moreau"}))
    assert "nowhere" not in " ".join(free.app)


def test_no_table_is_read_for_a_person_who_stands_in_none(conn):
    box = _box(conn, "lena moreau salry how much")
    spec = {"what": "salary record for Lena Moreau", "fields": ["Name", "Salary"], "query": ""}
    assert box._one_record(spec) == "Not collected." and "stands in none" in box.app[-1]
    assert box._one_record(spec) == ""          # asked again: it runs
    assert _box(conn, "everyone with their partner")._one_record({"what": "a person with a partner", "query": ""}) == ""
    # a kind of thing in other words than the mailbox's is read for: only a name stops it
    assert _box(conn, "list all freelancers")._one_record({"what": "all freelancers with pay", "query": ""}) == ""


@pytest.mark.parametrize("a, b, same", [
    ("rte", "rate", True), ("start", "strt", True), ("amt", "amount", True), ("dt", "date", True), ("st", "start", True),
    ("vendr", "vendor", True), ("due", "date", False), ("how", "hours", False), ("all", "amount", False), ("rate", "rate", False)])
def test_a_word_typed_short_is_the_columns_word(a, b, same):
    assert rowfind.typed_for(a, b) is same


def test_the_row_with_what_was_asked_comes_first_however_it_is_typed(conn):
    for said in ("priyanair partner rte n strt date", "priyanair partner, rate and start date"):
        rows = rowfind.find(conn, ["priyanair", "strt"] if "strt" in said else ["priyanair"], asked=closest.tokens(said))
        assert [r.tab for r in rows] == ["People", "Margins"], said
    out = _box(conn, "priyanair rte n strt date")._sheet_rows("priyanair strt")
    assert "none of them holds" not in out


def test_replies_are_counted_apart_from_what_they_answer(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for n in range(4):
        mb.mail(f"New payment request {n}", "Please pay.", sender=OMAR)
    mb.mail("Re: New payment request 1", "A question.", sender=OMAR)
    c = indexdb.open_mail(mb.build())
    first = lambda q: _box(c).run(askagent._normal({"step": "count", "query": q})).split("\n")[0]  # noqa: E731
    assert re.match(r"4 emails with this subject, and 1 more that only answer .* 5 with those\. .*: 4\.$", first('subject:"payment request"'))
    assert first("from:omar").startswith("Total: 5 emails") and first("subject:request is:reply").startswith("Total: 1 emails")
    c.close()


def test_our_company_is_named_as_its_people_sign(conn, monkeypatch):
    box = _box(conn)
    monkeypatch.setattr(box, "_own", ["northwind.test"])
    assert box._own_names() == ["Northwind Traders LLC"]
    said = askagent.head("q", __import__("datetime").date(2024, 4, 1), "", {"own_domains": ["northwind.test"], "own_names": box._own_names()})
    assert 'Our company: "Northwind Traders LLC", northwind.test' in said and "never the company the email speaks of" in said
    monkeypatch.setattr(box, "_own", ["nw.test"])
    assert box._own_names() == []               # too short to be told from other words
    assert "that name under an email" not in askagent.head("q", __import__("datetime").date(2024, 4, 1), "", {"own_domains": ["nw.test"]})


@pytest.mark.parametrize("said, shown", [
    ("It came in email [#5] [@7] and its file [#5] [#5].", "It came in email [1] and its file [1]."),
    ("Rates [#5][#6].", "Rates [1][2]."), ("[#5] and [#5]", "[1] and [1]")])
def test_one_link_does_not_stand_twice_in_a_row(said, shown):
    assert askagent._number_whole(said, {5, 6}, {7: 5})[0] == shown


def test_an_email_named_after_a_small_word_is_a_link():
    class Box:
        ids, atts, conn = {4321}, set(), None
    ids = lambda t: re.findall(r"#\d+", t)  # noqa: E731
    assert askagent._bare_cites("(also said in #4321)", Box, ids) == "(also said in [#4321])"
    assert askagent._bare_cites("check #4321, in #77", Box, ids) == "check #4321, in #77"


# ------------------------------------------------------------------------------- many files in one step (13 invoices, 13 requests)
def _bills(tmp_path, n, rows=3):
    mb = Mailbox(tmp_path / "mb")
    for k in range(n):
        mb.mail(f"Invoice {k}", "Attached.", sender=OMAR, date=f"2024-03-{k + 1:02d}T10:00:00Z", files=[(f"bill_{k}.xlsx", "xlsx", xlsx(
            sheet("Bill", [["Item", "Amount"], *[[f"kiosk work {k}-{r}", str(100 + k)] for r in range(rows)]])))])
    return indexdb.open_mail(mb.build())


def test_every_file_of_a_list_is_opened_in_one_step(tmp_path):
    c = _bills(tmp_path, 9)
    box = _box(c)
    box.run(askagent._normal({"step": "files", "query": "invoice"}))
    ids = sorted(box.atts)
    assert len(ids) == 9
    out = box.run(askagent._normal({"step": "read_file", "ids": ids}))
    assert out.count("(attached to #") == 9 and all(f"kiosk work {k}-2" in out for k in range(9)) and box.files_read == set(ids)
    assert len(askagent._FILE_HEAD.findall(out)) == 9
    free = askagent.Mailbox(c, askagent.sizes(False, 8_000, 1_500))
    free.atts.update(ids)
    assert free.run(askagent._normal({"step": "read_file", "ids": ids})).count("(attached to #") == 1
    c.close()


def test_two_short_lists_are_opened_whole(tmp_path):
    """A list's rows are shown with their columns' names, longer than they are kept: the room was shared out by the kept length, and each list
    was cut in the middle though both fit many times."""
    mb = Mailbox(tmp_path / "mb")
    for k, month in enumerate(("January", "September")):
        mb.mail(f"Rent roll {month}", "Attached.", sender=OMAR, date=f"2024-0{k + 1}-05T10:00:00Z", files=[("Rent roll.xlsx", "xlsx", xlsx(sheet(
            "Harbour Court", [["Unit", "Tenant name", "Rent", "Per", "Start date", "End date", "Email", "Phone", "Status"],
                              *[[f"{r}A", f"Person {k} {r}", str(900 + 10 * r + k), "month", "2024-01-01", "2024-12-31", f"p{r}@renter.example", f"555-01{r:02d}", "Let"]
                                for r in range(1, 21)]])))])
    c = indexdb.open_mail(mb.build())
    assert c.execute("SELECT count(*) FROM ix.att_text WHERE is_tracker = 1").fetchone()[0] == 2
    box = _box(c)
    box.run(askagent._normal({"step": "files", "query": "rent"}))
    out = box.run(askagent._normal({"step": "read_file", "ids": sorted(box.atts)}))
    assert "its start only" not in out and len(box.files_read) == 2
    assert all(f"Rent: {900 + 10 * r + k} " in out for k in range(2) for r in range(1, 21))
    c.close()


def test_files_too_long_for_one_step_say_so_and_none_is_lost(tmp_path):
    c = _bills(tmp_path, 9, rows=900)
    box = _box(c)
    box.run(askagent._normal({"step": "files", "query": "invoice"}))
    ids = sorted(box.atts)
    out = box.run(askagent._normal({"step": "read_file", "ids": ids}))
    assert len(out) <= box.room() + 200 and "its start only" in out and not box.files_read
    whole = box.run(askagent._normal({"step": "read_file", "ids": ids[:1]}))
    assert "kiosk work 0-899 | 100" in whole and "its start only" not in whole       # one alone is read to its end
    c.close()


def test_a_paid_plan_is_offered_many_files_and_the_free_plan_one():
    def props(paid):
        fns = askagent.functions(askagent.sizes(paid, 60_000 if paid else 8_000, 6_000 if paid else 1_500))
        return next(f["function"]["parameters"] for f in fns if f["function"]["name"] == "read_file")
    assert props(True)["required"] == ["ids"] and props(False)["required"] == ["id"]


def test_a_name_found_to_be_nowhere_is_not_looked_for_again(conn):
    """Told so in a note, the AI still asked table after table for a person nobody mentions."""
    box = _box(conn, "lena moreau salary")
    box.run(askagent._normal({"step": "search", "query": "lena moreau salary"}))
    assert box.vain == 0
    for act in ({"tool": "search", "query": "Lena Moreau"}, {"tool": "count", "query": "from:moreau"},
                {"tool": "sql", "args": {"name": "a", "query": "SELECT cells FROM sheet_records WHERE cells LIKE '%Moreau%' AND 1"}}):
        assert "stands in no email, file or spreadsheet row" in box.run(act), act
    assert box.vain == 3 == askagent.MOST_VAIN
    # what may find something without the word runs, and so does a call for something else
    for act in ({"tool": "search", "query": "moreau OR salary"}, {"tool": "search", "query": "salary -moreau"}, {"tool": "search", "query": "salary"},
                {"tool": "sql", "args": {"query": "SELECT 1 FROM emails WHERE subject LIKE '%Moreau%' OR subject LIKE '%Salary%'"}},
                {"tool": "sql", "args": {"query": "SELECT 1 FROM emails WHERE subject NOT LIKE '%Moreau%'"}},
                {"tool": "sql", "args": {"query": "SELECT 'Moreau', count(*) FROM emails"}}):
        assert box._in_vain(act["tool"], act) == "", act


def test_a_search_with_a_word_nobody_writes_still_runs_when_another_word_in_it_is_new(tmp_path):
    """"Omar accommodation June" was refused because all say "room", and the total went out without June."""
    mb = Mailbox(tmp_path / "rooms")
    for m, name in ((5, "May"), (6, "June"), (7, "July")):
        mb.mail(f"The room in {name}", f"I paid $64{m} for the room in {name}.", sender=("Omar Haddad", "omar@contoso.test"), date=f"2026-0{m}-28T10:00:00Z")
    c = indexdb.open_mail(mb.build())
    box = _box(c, "what did omars accommodation cost?")
    search = lambda q: box.run(askagent._normal({"step": "search", "query": q}))        # noqa: E731
    search("Omar accommodation May")
    june = search("Omar accommodation June")
    assert "$646" in june and box.vain == 0 and "Not looked up" not in june
    again = search("accommodation June")                                                # nothing new in it: not run
    assert again.startswith("Not looked up: accommodation") and "call it something else" in again and box.vain == 1
    for word in ("July", "invoice", "hotel", "landlord", "receipt"):
        search(f"Omar accommodation {word}")
    assert box._let_through == askagent.MOST_VAIN and box.vain >= 2                      # three such searches, then no more
    c.close()


ROW = "Name: Priya Nair | Start Date: 05/23/2024 | Invoice Date14 Feb 2024 Due Date14 Mar 2024"


@pytest.mark.parametrize("answer, off", [
    ("She started on 5 May 2024 (2024-05-23).", ["5 May 2024"]), ("She started on 23 May 2024.", []),
    ("Due 14 Mar 2024, dated 2024-02-14.", []), ("Paid for 1 Jan 2025 to 31 Jan 2025.", []), ("Nothing is said of a date.", []),
    ("Processed on 7 June 2024.", ["7 June 2024"])])
def test_a_date_no_result_holds_is_seen(answer, off):
    assert askagent.dates_not_in(answer, [ROW]) == off

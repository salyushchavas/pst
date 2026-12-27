"""An answer is never given from nothing: one with no lookup behind it, or that names no email it is from, goes back once
(askagent._look_first_or_again). The three searches are functions of their own (search, by_date, list_emails); a list
shows every subject of its whole result; what stands around an opened email is named. And read_all sends a quoted
passage once. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

import re

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, askreadall, indexdb, rowfind, workspace

pytestmark = pytest.mark.agent

RAVI, PRIYA, OMAR = (("Ravi Kumar", "ravi@northwind.test"), ("Priya Nair", "priya@bluepeak.test"),
                     ("Omar Haddad", "omar@contoso.test"))
QUOTE = ("\n\n-----Original Message-----\nFrom: Priya Nair\nSent: Monday, March 4, 2024 10:00 AM\nTo: Ravi Kumar\n"
         "Subject: Kiosk lease\n\nThe kiosk lease costs 4,200 a month and runs until the end of June.\n"
         "Please tell me by Friday whether you will take it.\nThanks")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("first") / "mb")
    ids = {
        "ask": mb.mail("Kiosk lease", QUOTE.split("Kiosk lease\n\n")[1], sender=PRIYA, thread="lease",
                       date="2024-03-04T10:00:00Z"),
        "no": mb.mail("RE: Kiosk lease", "We will not take the kiosk." + QUOTE, sender=RAVI, thread="lease",
                      date="2024-03-05T10:00:00Z"),
        "yes": mb.mail("RE: Kiosk lease", "We changed our mind and take the kiosk." + QUOTE, sender=RAVI, thread="lease",
                       date="2024-03-08T10:00:00Z"),
    }
    for n in range(70):
        who = ("Lena Moreau", "Kenji Sato", "Dana Whitfield")[n % 3]
        mb.mail(("RE: ", "", "RE2:- ", "[EXTERNAL EMAIL] Fwd: ")[n % 4] + f"Unpaid fee of {who}", f"Reminder {n} on the fee.",
                sender=OMAR, date=f"2024-04-{n % 28 + 1:02d}T10:00:00Z")
    return mb.build(), ids


@pytest.fixture()
def box(built):
    conn = indexdb.open_mail(built[0])
    yield askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    conn.close()


def _run(box, **step):
    return box.run(askagent._normal(step))


# ------------------------------------------------------------------------------------------------ the three searches
def test_each_search_is_a_function_of_its_own_and_runs_as_the_one_search():
    n = askagent._normal
    assert n({"step": "search", "query": "x"})["order"] in (None, "best")
    d = n({"step": "by_date", "query": "x", "first": "oldest"})
    assert (d["tool"], d["order"]) == ("search", "oldest")
    assert n({"step": "by_date", "query": "x"})["order"] == "newest"
    e = n({"step": "list_emails", "query": "x"})
    assert (e["tool"], bool(e["brief"])) == ("search", True)


def test_a_list_shows_every_subject_of_the_whole_result_once(box):
    out = _run(box, step="list_emails", query="subject:unpaid")
    part = out[out.index("Every subject of all 70 emails (3 different"):]
    assert all(part.count(f"Unpaid fee of {who} (") == 1 for who in ("Lena Moreau", "Kenji Sato", "Dana Whitfield"))
    assert "whole result" in " ".join(box.app)


def test_the_same_words_in_the_next_rows_are_said_once():
    long = "“" + "a reminder of the same old fee " * 4 + "”"
    assert askagent._said_once([long, "“short”", long, "“short”"], [7, 8, 9, 10], ["a", "b", "a", "b"]) == \
        [long, "“short”", "(the same words as #7)", "“short”"]
    assert askagent._said_once([long, long], [7, 8], ["…the balance is 40", "…the balance is 0"]) == [long, long]      # it ends otherwise


# ------------------------------------------------------------------------------------------------ around an opened email
def test_the_rest_of_an_opened_emails_conversation_is_named(box, built):
    ids = built[1]
    _run(box, step="search", query="mind kiosk")
    out = _run(box, step="read", ids=[ids["no"]])
    assert f"#{ids['yes']}" in out[out.index("Same conversation"):] and "Before answering" in " ".join(box.app)
    _run(box, step="read", ids=[ids["yes"], ids["ask"]])
    assert "Before answering" not in " ".join(box.app)


# ------------------------------------------------------------------------------------------------ the answer goes back once
def _again(box, answer, steps, seen=True, said="who will take the kiosk lease?"):
    return askagent._look_first_or_again(steps, box, answer, seen, said)


def test_an_answer_with_nothing_looked_up_goes_back_and_a_greeting_does_not(box):
    assert "Nothing was looked up" in _again(box, "No email mentions a kiosk.", [], seen=False)
    assert _again(box, "Hello!", [], seen=False, said="hi there") == ""


def test_an_answer_that_names_no_email_goes_back_with_the_unopened_ones(box, built):
    ids = built[1]
    action = askagent._normal({"step": "search", "query": "kiosk lease"})
    steps = [{"action": action, "result": box.run(action)}]
    got = _again(box, "It is not said who takes it.", steps)
    assert "names no email" in got and f"#{ids['yes']}" in got
    assert _again(box, f"Ravi takes it [#{ids['yes']}].", steps) == ""


def test_a_count_needs_no_email_named(box):
    action = askagent._normal({"step": "count", "query": "subject:unpaid"})
    assert _again(box, "70 emails.", [{"action": action, "result": box.run(action)}]) == ""


# ------------------------------------------------------------------------------------------------ what a search shows
def test_one_conversation_does_not_fill_the_page_and_the_newest_are_always_shown(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    many = [mb.mail("RE: Tower lease", "tower lease terms " * 6, thread="tower", sender=RAVI,
                    date=f"2024-02-{n % 28 + 1:02d}T10:00:00Z") for n in range(40)]
    others = [mb.mail(f"Note {n}", f"One more word on the tower, and of its lease, number {n}.", sender=PRIYA,
                      date=f"2023-01-{n + 1:02d}T10:00:00Z") for n in range(12)]
    last = mb.mail("Last", "The tower has a new lease, signed.", sender=OMAR, date="2024-09-01T10:00:00Z")
    conn = indexdb.open_mail(mb.build())
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    out = _run(box, step="search", query="tower lease")
    page = [int(x) for x in askagent._SHOWN_ID.findall(out.split("The newest of them")[0])]
    assert set(others) <= set(page) and str(last) in out and "list_emails" in " ".join(box.app)
    second = _run(box, step="search", query="tower lease", page=2)
    third = _run(box, step="search", query="tower lease", page=3)
    seen = page + [int(x) for t in (second, third) for x in askagent._SHOWN_ID.findall(t)]
    assert sorted(seen) == sorted([*many, *others, last])       # every email once over the pages
    conn.close()


# ------------------------------------------------------------------------- a question about one record of the sheets
def _staff(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Partner", "Rate"]
    rows = [["Ravi Kumar", "Northwind", "61"], ["Lena Moreau", "Northwind", "58"], ["Kenji Sato", "Northwind", "64"],
            ["Priya Nair", "Northwind", "70"], ["Omar Haddad", "Bluepeak", "55"]]
    mb.mail("Rates", "Attached.", files=[("rates.xlsx", "xlsx", xlsx(sheet("Rates", [head, *rows])))])
    for n in range(30):
        mb.mail(f"Note {n}", "We need more people for the rate list, what is the rate of each?")
    return indexdb.open_mail(mb.build())


def _named(conn, said):
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    box.said = said
    return box


@pytest.mark.parametrize("scan", [rowfind.SCAN_ROWS, 0])        # 0: as a mailbox of very many rows is looked through
def test_one_persons_facts_are_looked_up_first_and_never_start_a_collection(tmp_path, monkeypatch, scan):
    monkeypatch.setattr(rowfind, "SCAN_ROWS", scan)
    conn = _staff(tmp_path)
    box = _named(conn, "what is the rate of ravi kumar, we need it")
    assert box.first_look() == "ravi kumar"
    told = box._one_record({"what": "a rate"})
    assert "Rate: 61" in told and "collect was not run" in " ".join(box.app)
    assert box._one_record({"what": "a rate"}) == ""            # asked again: it runs
    conn.close()


@pytest.mark.parametrize("said", ["list the rate of everyone", "everyone at northwind and their rate", "hello"])
def test_a_list_and_a_companys_people_are_collected(tmp_path, said):
    conn = _staff(tmp_path)
    assert _named(conn, said)._one_record({"what": "a rate"}) == ""
    conn.close()


def test_a_row_says_how_many_more_of_its_table_hold_the_same(tmp_path):
    conn = _staff(tmp_path)
    got = rowfind.lines(rowfind.find(conn, ["northwind"]), lambda s: s, lambda d: d)
    assert len(got) == 1 and "3 more rows of this table" in got[0]
    conn.close()


# ------------------------------------------------------------------------------------------------ read_all
@pytest.mark.parametrize("exact", [400, 0])         # 0: as a read of very many emails is measured, on their plain text
def test_a_quoted_passage_is_read_once_and_every_new_word_is_read(box, built, monkeypatch, exact):
    monkeypatch.setattr(askreadall, "EXACT_EMAILS", exact)
    where, args, _ = box._where("kiosk")
    sc = askreadall.scope(box.conn, where, args, attachments=True, cpt=4, room_tokens=8_000)
    sent = "\n".join(askreadall._email_text(box.conn, u, lambda s: s) for u in sc.units)
    assert len(sc.units) == 3 and sent.count("4,200 a month") == 1 and sent.count(askreadall.SAID) == 2
    assert "We will not take the kiosk." in sent and "We changed our mind" in sent


def test_a_quote_whose_original_is_not_in_the_read_is_kept(box):
    where, args, _ = box._where("mind kiosk")
    sc = askreadall.scope(box.conn, where, args, attachments=True, cpt=4, room_tokens=8_000)
    assert "4,200 a month" in askreadall._email_text(box.conn, sc.units[0], lambda s: s)


def test_a_senders_own_words_are_never_left_out_even_when_read_before():
    seen: set = set()
    text = "The kiosk lease costs 4,200 a month and runs until June."
    assert askreadall._said_before(text, seen) == () and askreadall._said_before(text, seen) == ()


def test_a_sum_over_every_cell_of_the_sheets_is_warned_about(box):
    said = workspace._repeat_warning(box.conn, "SELECT sum(num(value)) FROM sheet_cells WHERE sheet = 'July'")
    assert "too high" in said and workspace._repeat_warning(box.conn, "SELECT value FROM sheet_cells") == ""


# --------------------------------------------------------------------------------- what the rows and the files do not say
def test_a_value_the_sheets_do_not_agree_on_is_said_with_each_place(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Placements", "Attached.", date="2024-01-02T10:00:00Z", files=[("people.xlsx", "xlsx", xlsx(sheet(
        "People", [["Name", "Partner", "Bill Rate", "City"], ["Ravi Kumar", "Northwind", "60", "Austin"],
                   ["Lena Moreau", "Bluepeak", "55", "Boston"]])))])
    mb.mail("Shares", "Attached.", date="2024-06-02T10:00:00Z", files=[("shares.xlsx", "xlsx", xlsx(sheet(
        "Shares", [["No", "Name", "Bill Rate", "Partner"], ["1", "Ravi Kumar", "9", "Northwind Inc"],
                   ["2", "Omar Haddad", "7", "Contoso"]])))])
    conn = indexdb.open_mail(mb.build())
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    out = _run(box, step="search", query="ravi kumar")
    said = out.split("What is not the same in every row:")[1]
    assert "Bill Rate: " in said and "60 (@" in said and "9 (@" in said
    assert "Partner" not in said                                # "Northwind" and "Northwind Inc" are one
    assert "say the other and where it stands" in " ".join(box.app)
    conn.close()


@pytest.mark.parametrize("a, b, same", [("61.5", "$61.50/hr", True), ("Ravi Kumar", "Kumar, Ravi", True), ("60", "9", False),
                                        ("Acive", "Active", True), ("Java", "Java Developer", False),
                                        ("2024-07-01", "2024-11-17", False), ("Austin", "Boston", False)])
def test_one_value_written_two_ways_is_no_difference(a, b, same):
    assert rowfind._same(a, b) is same


def test_a_table_printed_in_two_halves_is_told(tmp_path):
    rows = [["Date", "Hours", "Worker Name:Ravi Kumar", "", "Date", "Hours"]]
    rows += [[str(d), "8", "", "", str(d + 15), "7"] for d in range(1, 16)] + [["Total", "120", "", "", "Total", "105"]]
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Hours", "Attached.", files=[("hours.xlsx", "xlsx", xlsx(sheet("Hours", rows)))])
    conn = indexdb.open_mail(mb.build())
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    att = conn.execute("SELECT id FROM attachments").fetchone()[0]
    box.atts.add(att)
    box.app = []
    box.read_file([att])
    assert any('"date", "hours" stand more than once side by side' in a for a in box.app)
    blob = conn.execute("SELECT blob FROM attachments").fetchone()[0]
    q = "SELECT sum(num(cell(cells, header, 'Hours'))) FROM sheet_records"
    assert "more than once" in workspace._repeat_warning(conn, f"{q} WHERE file_id = '{blob}'")
    assert workspace._repeat_warning(conn, q) == ""
    assert "more than once" in workspace._repeat_warning(conn, f"{q} WHERE file_name LIKE '%hours%' AND 1")
    assert workspace._repeat_warning(conn, f"{q} WHERE file_name = 'other.xlsx'") == ""
    conn.close()


@pytest.mark.parametrize("text", ["Name | City | Rate | Start\nRavi | Austin | 60 | May\nLena | Boston | 55 | June\nOmar | Austin | 50 | July",
                                  "Yes | No | Yes | No\nYes | No | Yes | No\nYes | No | No | No\nNo | No | Yes | No", "", "a | b"])
def test_an_ordinary_table_is_not(text):
    assert askagent._side_by_side(text) == ""


def test_the_newest_that_say_it_themselves_are_shown_under_newer_ones_that_only_quote_it(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("RE: Open invoices of Ravi Kumar", "We confirm the deposit came on Friday.", sender=PRIYA, thread="a",
            date="2024-03-01T10:00:00Z")
    said = mb.mail("RE: Open invoices of Ravi Kumar", "The last invoice is still open.", sender=RAVI, thread="a",
                   date="2024-03-05T10:00:00Z")
    old = "\n\nFrom: Priya\nSent: Friday, March 1, 2024 10:00 AM\nTo: Omar\nSubject: Open invoices of Ravi Kumar\n\nWe confirm."
    for n in range(80):                     # more than the page holds (50)
        mb.mail("RE: Open invoices of Lena", f"Reminder {n}, please pay." + old, sender=OMAR, thread="a",
                date=f"2024-0{5 + n // 28}-{n % 28 + 1:02d}T10:00:00Z")
    conn = indexdb.open_mail(mb.build())
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    out = _run(box, step="search", query="ravi kumar", order="newest")
    own = out.split("The newest that say it themselves")[1].split("The most relevant")[0]
    assert f"#{said} |" in own and "still open" in own and "older text they quote" in " ".join(box.app)
    conn.close()


def test_a_files_number_works_in_sql_as_results_write_it(tmp_path):
    conn = _staff(tmp_path)
    root = tmp_path / "mb"
    att, blob = conn.execute("SELECT id, blob FROM attachments").fetchone()
    ws = type("W", (), {"session_dir": next(p.parent for p in root.rglob("mail.db"))})()
    for q in (f"SELECT 1 FROM sheet_records WHERE file_id = {att}", f"SELECT 1 FROM t WHERE x = 5 AND file_id='@{att}'",
              f"SELECT 1 FROM t WHERE file_id IN ({att}, 99999)", f"SELECT 1 FROM t WHERE file_id NOT IN (@{att})"):
        got = workspace._file_numbers(ws, q)
        assert f"'{blob}'" in got and str(att) not in re.sub(r"'[^']*'", "", got).replace("x = 5", "").replace("SELECT 1", ""), got
    for q in ("SELECT file_id FROM files WHERE chars > 5", f"SELECT 1 FROM t WHERE file_id = '{blob}'",
              "SELECT 1 FROM t WHERE file_id = 99999"):
        assert workspace._file_numbers(ws, q) == q
    conn.close()


def test_a_file_sent_again_is_listed_as_the_same_file(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    one = xlsx(sheet("Hours", [["Day", "Hours"], ["Monday", "8"]]))
    for n in range(3):
        mb.mail(f"Reminder {n}", "Attached.", date=f"2024-03-0{n + 1}T10:00:00Z", files=[("hours.xlsx", "xlsx", one)])
    conn = indexdb.open_mail(mb.build())
    out = _run(askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000)), step="files", query="", kind="excel")
    assert "only 1 different file:" in out and out.count("(the same file as @") == 2
    small = _run(askagent.Mailbox(conn, askagent.sizes(False, 8_000, 1_500)), step="files", query="", kind="excel")
    assert "different" not in small
    conn.close()


# ------------------------------------------------------------------------------------- the ways the AI cites, all as links
class _Box:
    ids, atts = {52, 40, 4410, 700}, {816, 39, 7}
    conn = type("C", (), {"execute": lambda self, q, a: type("R", (), {"fetchone": lambda s: ("2024-05-06T10:00:00Z",)})()})()
    _when = staticmethod(lambda d: d.replace("T", " ")[:16])


@pytest.mark.parametrize("said, link", [
    ("the total [\u200b#52 \u2192 @816]", "the total [#52, @816]"), ("due May 6 [#816]", "due May 6 [@816]"),
    ("see email #52 for it", "see email [#52] for it"), ("emails #52, #40 and #700", "emails [#52, #40, #700]"),
    ("| #52, #40 |", "| [#52, #40] |"), ("75 from #52 (2024-05-06)", "75 from [#52] (2024-05-06)"),
    ("in the sheet @816 (row 3)", "in the sheet [@816] (row 3)"), ("84 hours[#4].", "84 hours."), ("found none [#4], [#5].", "found none."),
    ("[#52, #40, #700, #1]", "[#52, #40, #700]"), ("(e.g., #52 dated 2024-05-06)", "(e.g., [#52] dated 2024-05-06)"),
    ("in email **#52**", "in email **[#52]**"),
    ("(see the bill attached to #52 /@7)", "(see the bill attached to [#52] /[@7])"), ("| 378.0 | #52 (file @7) |", "| 378.0 | [#52] (file [@7]) |"),
    ("the bank's notice #40)", "the bank's notice [#40])"), ("the files of #52 2024-05-06", "the files of [#52] 2024-05-06"),
    ("open @7 pm, #52 of 80, ticket #52", "open @7 pm, #52 of 80, ticket #52"), ("ends @7:30", "ends @7:30"),
    # what is no cite stays as it was written
    ("Check #4410 came", "Check #4410 came"), ("Invoice #52", "Invoice #52"), ("[#12, 13]", "[#12, 13]"), ("[#52]", "[#52]"),
    ("write to dana@39.test", "write to dana@39.test"), ("[1] and [2024]", "[1] and [2024]"),
    ("#52 (2023-01-01)", "#52 (2023-01-01)"), ("[see #52](https://x.test)", "[see #52](https://x.test)")])
def test_every_way_the_model_cites_an_email_becomes_a_link(said, link):
    assert askagent._loose_cites(said, _Box) == link


def test_an_answer_that_names_its_file_and_cites_nothing_links_the_files_email(tmp_path):
    conn = _staff(tmp_path)
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    _run(box, step="search", query="ravi kumar")
    item = conn.execute("SELECT item_id FROM attachments").fetchone()[0]
    assert askagent._cite_files("61, from **rates.xlsx** (row 2)", box) == f"61, from **rates.xlsx** [#{item}] (row 2)"
    assert askagent._cite_files("61, from another.xlsx", box) == "61, from another.xlsx"
    conn.close()


# ------------------------------------------------------------------------- what made real answers wrong (2026-12-24)
def test_a_reminder_does_not_pass_for_the_latest_invoice(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    first = mb.mail("New invoice", "See attached.", sender=RAVI, date="2024-03-01T10:00:00Z", files=[("Invoice_1041.pdf", "pdf", b"one")])
    mb.mail("New invoice", "See attached.", sender=RAVI, date="2024-04-01T10:00:00Z", files=[("Invoice_1042.pdf", "pdf", b"%PDF-1.4 two")])
    mb.mail("Reminder: invoice", "Please pay.", sender=RAVI, date="2024-04-20T10:00:00Z", files=[("Invoice_1041.pdf", "pdf", b"one")])
    mb.mail("Reminder: scan", "Please pay.", sender=RAVI, date="2024-04-19T10:00:00Z", files=[("Invoice_1042.pdf", "pdf", b"%PDF-1.4 two, scanned again")])
    mb.mail("Rates", "New.", sender=RAVI, date="2024-03-02T10:00:00Z", files=[("Rates 2024.xlsx", "xlsx", b"a")])
    mb.mail("Rates", "Newer.", sender=RAVI, date="2024-04-21T10:00:00Z", files=[("Rates 2024.xlsx", "xlsx", b"b")])
    conn = indexdb.open_mail(mb.build())
    lines = _run(askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000)), step="search", query="from:ravi").split("\n")
    marked = [ln for ln in lines if "not new" in ln]
    named = [ln for ln in lines if "a file of this name first came 2024-04-01" in ln]         # no text to compare: only what is known is said
    assert len(named) == 1 and "2024-04-19" in named[0]
    assert len(marked) == 1 and "2024-04-20" in marked[0] and f"it first came 2024-03-01 in #{first}" in marked[0]
    small = _run(askagent.Mailbox(conn, askagent.sizes(False, 8_000, 1_500)), step="search", query="from:ravi")
    assert "not new" not in small
    conn.close()


def test_a_count_says_how_many_are_replies_and_how_many_are_ours(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for n in range(4):
        mb.mail(f"New payment request {n}", "Please pay.", sender=RAVI)
    mb.mail("Re: New payment request 1", "A question.", sender=RAVI)
    conn = indexdb.open_mail(mb.build())
    count = lambda q: _run(askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000)), step="count", query=q)  # noqa: E731
    said = count('subject:"payment request"')
    assert "Of these 5: 1 are replies or forwards (Re:, Fw:); of the other 4, " in said and "4  New payment request" in said
    assert "Of these 5: 1 are replies" in count("subject:request")
    assert "replies" not in count("subject:request 3")
    assert "counts replies and forwards" in workspace._repeat_warning(conn, "SELECT count(*) FROM emails WHERE lower(subject) LIKE '%request%'")
    assert workspace._repeat_warning(conn, "SELECT count(*) FROM emails WHERE sender_email = 'x'") == ""
    conn.close()


@pytest.mark.parametrize("text, said", [
    ("Total | 84 |  | Total | 88.5", "84 + 88.5 = 172.5"), ("Total | 1,250 |  | Total | $750.50", ""), ("Total | $1,250 |  | Total | $750.50", "= 2,000.5"),
    ("Total | 84 | 1,200 | Total | 80 | 900", ""), ("Total | 40/hr |  | Total | 900/day", ""), ("Total | 84", ""), ("Total | due | Total | 4", ""), ("", "")])
def test_the_totals_of_a_tables_parts_are_added_up(text, said):
    got = askagent._part_totals(text)
    assert said in got and bool(got) is bool(said)


def test_the_row_with_the_most_of_what_was_asked_comes_first(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    full = [["Name", "Partner", "Bill Rate", "Start Date"], ["Ravi Kumar", "Northwind", "75", "2024-02-05"], ["Omar Haddad", "Contoso", "70", ""]]
    thin = [["No", "Name", "Bill Rate"], ["1", "Ravi Kumar", "12"], ["2", "Lena Moreau", "11"]]
    mb.mail("Placements", "Attached.", date="2024-02-02T10:00:00Z", files=[("people.xlsx", "xlsx", xlsx(sheet("People", full)))])
    mb.mail("Shares", "Attached.", date="2024-06-02T10:00:00Z", files=[("shares.xlsx", "xlsx", xlsx(sheet("Shares", thin)))])
    conn = indexdb.open_mail(mb.build())
    assert [r.file for r in rowfind.find(conn, ["ravi", "kumar"])][0] == "shares.xlsx"          # the newest, when nothing is asked
    assert rowfind.find(conn, ["ravi", "kumar"], asked=["partner", "started", "ravi"])[0].file == "people.xlsx"
    conn.close()


def test_what_an_answer_cites_but_never_opened_is_named_for_the_app_to_open(tmp_path):
    conn = _staff(tmp_path)
    box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    out = _run(box, step="search", query="subject:note")
    ids = [int(x) for x in askagent._SHOWN_ID.findall(out)]
    steps = [{"action": {"tool": "search", "query": "note"}, "result": out}]
    named = lambda said, st=steps: askagent._never_opened(st, box, said)  # noqa: E731
    assert named(f"Lena does [#{ids[0]}].") == ids[:1]
    assert named("Many do " + "".join(f"[#{i}]" for i in ids[:5])) == [] and named("Lena does.") == []
    assert named(f"4 of them [#{ids[0]}]", [*steps, {"action": {"tool": "count"}, "result": "Total: 4"}]) == []
    box.opened.append(ids[0])
    assert named(f"Lena does [#{ids[0]}].") == []
    conn.close()


# ------------------------------------------------------------------------------------------------ the same, in other forms
def test_a_list_names_the_subjects_that_say_it_in_another_form(tmp_path):
    """The list of "Overdue invoices of" missed whoever stands under "Overdue Invoice of"."""
    mb = Mailbox(tmp_path / "mb")
    for n, (how, who) in enumerate((("Overdue invoices of", "Ravi Kumar"), ("RE: Overdue invoices of", "Ravi Kumar"),
                                    ("Overdue Invoice of", "Priya Nair"), ("FW: Overdue Invoice of", "Priya Nair"),
                                    ("Overdue fee, invoice for", "Kenji Sato"), ("Overdue work by", "Lena Moreau"),
                                    ("Invoice received from", "Dana Whitfield"))):
        mb.mail(f"{how} {who}", "Please see below.", sender=OMAR, date=f"2024-05-{n + 1:02d}T10:00:00Z")
    conn = indexdb.open_mail(mb.build())
    try:
        box = askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
        got = _run(box, step="list_emails", query='"Overdue invoices of"')
        here, more = got.split("Not in this list")
        assert "Ravi Kumar" in here and "Priya Nair" not in here
        assert "3 emails, 2 different subjects" in more and "Overdue Invoice of Priya Nair (2, newest #" in more
        assert "Kenji Sato" in more and "Lena Moreau" not in more and "Dana" not in more and "Ravi" not in more
        assert any("another form" in a for a in box.app)
        # nothing to add: nothing is said; one word, a name or a filter alone asks for no such list
        for q in ('overdue invoice', 'from:"omar haddad"', "invoice", "-overdue -invoice"):
            assert "Not in this list" not in _run(box, step="list_emails", query=q), q
        assert "Not in this list" in _run(box, step="list_emails", query='subject:"lunch menu" OR "overdue invoices"')
    finally:
        conn.close()

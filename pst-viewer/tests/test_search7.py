"""The search box (and the Ask's search tool) put the emails a person means first, read dates as the office's own
days, show counts that equal the rows they list, and the people list holds the Outlook address book.

  4: "ben" lists Ben's emails before Bench and Benhamou (which ben* also finds), "sam" Sam Patel before "sample",
     a phrase or a full name first; the emails found and their count never change.
  8: dates and counts on the user's days (the browser's time zone, daylight saving read per date): an email sent
     at 9 PM in New York on May 31 is May 31; each count beside a filter equals the rows that filter lists.
  5: Outlook contact cards (and contact group members) feed the directory with their names, phones and
     addresses; a name written only inside an email's text is not a correspondent and is not listed.

Made-up names and addresses only."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from pstviewer import askagent, export, indexdb, people, search, store

NY = {"tzname": "America/New_York", "tz": "-240"}          # a New York browser in summer
DANA = ("Dana Whitfield", "dana@acmetalent.test")


def _mail_db(tmp: Path, rows: list[dict], *, folders=((1, "Inbox"),), recipients=()) -> Path:
    """A mail.db with these items (dicts of items columns; sender_text, recipients_text filled in)."""
    tmp.mkdir(parents=True, exist_ok=True)
    db = store.create(tmp / "mail.db")
    for fid, name in folders:
        db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(?,NULL,?,?,1,'mail',?)",
                   (fid, name, name, fid))
    for r in rows:
        r = {"folder_id": 1, "item_type": "mail", "recipients_text": f"{DANA[0]} {DANA[1]}", **r}
        r.setdefault("sender_text", f"{r.get('sender_name', '')} {r.get('sender_email', '')}".strip())
        if r.get("sender_email") and "sender_domain" not in r:
            r["sender_domain"] = r["sender_email"].split("@")[1]
        cols = ",".join(r)
        db.execute(f"INSERT INTO items({cols}) VALUES({','.join('?' * len(r))})", list(r.values()))
    for item_id, kind, name, email in recipients:
        db.execute("INSERT INTO recipients(item_id,kind,name,email) VALUES(?,?,?,?)", (item_id, kind, name, email))
    db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    db.commit()
    db.close()
    return tmp / "mail.db"


def _people_ix(conn: sqlite3.Connection, tmp: Path, names: list[tuple[str, str]]) -> None:
    """Attach a small question index ("ix") whose people are these (name, email)."""
    from pstviewer.textutil import name_key
    path = tmp / "ix.db"
    ix = sqlite3.connect(path)
    ix.executescript(indexdb.SCHEMA)
    for pid, (name, email) in enumerate(names, 1):
        ix.execute("INSERT INTO people(pid,email,name,names,name_key,domain,kind,phones,n_from,n_to) "
                   "VALUES(?,?,?,?,?,?,'external','[]',1,0)",
                   (pid, email, name, json.dumps([name]), name_key(name), email.split("@")[1]))
    ix.commit()
    ix.close()
    conn.execute("ATTACH DATABASE ? AS ix", (f"file:{path}?mode=ro",))


def _ids(res: dict) -> list[int]:
    return [it["id"] for it in res["items"]]


# ================================================================================================ 4: ranking
RANK_ROWS = [
    dict(id=1, subject="Timesheet for week 12", sender_name="Sam Patel", sender_email="sam.patel@bluepeak.test",
         body_text="Hi Dana, attached my timesheet. Thanks, Sam", date="2024-03-20T10:00:00Z"),
    dict(id=2, subject="Sample resume format - same as last time", sender_name="HR Desk", sender_email="hr@vendor.test",
         body_text="Please use the sample format; same fields as before. Samples attached.", date="2024-03-21T10:00:00Z"),
    dict(id=3, subject="Samsung project kickoff", sender_name="PM Office", sender_email="pm@client.test",
         body_text="Samsung team meets Monday.", date="2024-03-22T10:00:00Z"),
    dict(id=4, subject="Q2 marketing plan", sender_name="Marketing Team", sender_email="news@acmetalent.test",
         body_text="The marketing team will review the market and marketing budget.", date="2024-03-23T10:00:00Z"),
    dict(id=5, subject="Re: rate confirmation", sender_name="Mark Ellis", sender_email="mark.ellis@bluepeak.test",
         body_text="Dana, confirming the rate of $65/hr. Mark", date="2024-03-01T10:00:00Z"),
    dict(id=6, subject="Special offer: subscribe to our letters", sender_name="Promo", sender_email="promo@shop.test",
         body_text="Special offer on letters and newsletters this week, offer ends soon.", date="2024-03-24T10:00:00Z"),
    dict(id=7, subject="Documents for Kavya", sender_name="Ravi Kumar", sender_email="ravi.kumar@bluepeak.test",
         body_text="Hi Dana, I have attached the signed offer letter for Kavya. Regards, Ravi Kumar",
         date="2024-03-02T10:00:00Z"),
    dict(id=8, subject="Submission - Ravindra Kumaraswamy - Java", sender_name="Owen Partridge",
         sender_email="owen@bluepeak.test", body_text="Please find the profile of Ravindra Kumaraswamy. Rate $68/hr.",
         date="2024-03-25T10:00:00Z"),
    dict(id=9, subject="Hotlist: Ravikiran, Kumaran, Ravishankar, Benedict available",
         sender_name="Kestrel Bench Sales", sender_email="bench@kestrel.test",
         body_text="Ravikiran - Java\nKumaran - .NET\nRavishankar - QA\nBenedict - SAP\nBench list for the week.",
         date="2024-03-26T10:00:00Z"),
    dict(id=10, subject="Rajesh timesheet", sender_name="Rajesh Nair", sender_email="rajesh@vendor.test",
         body_text="Timesheet attached. Rajesh", date="2024-03-03T10:00:00Z"),
    dict(id=11, subject="Raj - interview feedback", sender_name="Selma Brightman", sender_email="selma@client.test",
         body_text="Raj did well in the interview, we want a second round.", date="2024-03-04T10:00:00Z"),
    dict(id=12, subject="Rajiv, Rajendra, Rajani - updated profiles", sender_name="Kestrel Bench Sales",
         sender_email="bench@kestrel.test", body_text="Rajiv Rajendra Rajani profiles attached",
         date="2024-03-27T10:00:00Z"),
    dict(id=13, subject="Invoice question", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
         body_text="Hi Dana, could you resend the February invoice? Thanks", date="2024-02-10T10:00:00Z"),
    dict(id=14, subject="Bench sales hotlist - Benhamou team", sender_name="Tariq Benhamou",
         sender_email="tariq@quillon.test", body_text="Bench consultants available: benchmark list attached.",
         date="2024-03-28T10:00:00Z"),
]


@pytest.fixture()
def rank_conn(tmp_path):
    _mail_db(tmp_path, RANK_ROWS)
    conn = store.connect(tmp_path / "mail.db", readonly=True)
    yield conn
    conn.close()


def _order(conn, q: str) -> tuple[int, list[int]]:
    res = search.list_items(conn, {"q": q}, limit=500)
    assert res["sort"] == "relevance"
    newest = search.list_items(conn, {"q": q, "sort": "newest"}, limit=500)
    # the emails found and their count are the same whichever the order
    assert res["total"] == newest["total"] == len(res["items"]) and sorted(_ids(res)) == sorted(_ids(newest))
    return res["total"], _ids(res)


@pytest.mark.parametrize("q, first, total", [
    ("sam", 1, 3),            # Sam Patel, then "Sample ... same" and "Samsung"
    ("mark", 5, 2),           # Mark Ellis, then "marketing"
    ("raj", 11, 3),           # "Raj - interview feedback", then Rajesh and Rajiv/Rajendra/Rajani
    ("ben", 13, 4),           # Ben Ortiz, then Kestrel Bench (Benedict) twice and Tariq Benhamou
    ("offer letter", 7, 2),   # the signed offer letter, then "offer ... letters"
    ("Ravi Kumar", 7, 3),     # Ravi Kumar himself, then Ravikiran/Kumaran and Ravindra Kumaraswamy
])
def test_whole_words_and_phrases_rank_first(rank_conn, q, first, total):
    got_total, ids = _order(rank_conn, q)
    assert got_total == total
    assert ids[0] == first, (q, ids)


def test_a_full_name_before_names_that_start_the_same(tmp_path):
    """"Ravi Kumar": his own email before a hotlist of Ravikiran, Kumaran, Ravishankar and before Ravindra
    Kumaraswamy (each word starts theirs, and the hotlist has them in its subject)."""
    rows = [dict(id=1, subject="Re: joining date", sender_name="Ravi Kumar", sender_email="ravi.kumar@bluepeak.test",
                 body_text="Hi Dana, my joining date is confirmed for April 8. Thanks, Ravi Kumar",
                 date="2024-03-02T10:00:00Z"),
            dict(id=2, subject="Submission - Ravindra Kumaraswamy - Java", sender_name="Owen Partridge",
                 sender_email="owen@bluepeak.test", body_text="Please find the profile of Ravindra Kumaraswamy.",
                 date="2024-03-20T10:00:00Z"),
            dict(id=3, subject="Hotlist: Ravikiran, Kumaran, Ravishankar available", sender_name="Kestrel Bench Sales",
                 sender_email="bench@kestrel.test",
                 body_text="Ravikiran - Java - 9 yrs\nKumaran - .NET - 7 yrs\nRavishankar - QA - 6 yrs",
                 date="2024-03-25T10:00:00Z")]
    _mail_db(tmp_path, rows)
    conn = store.connect(tmp_path / "mail.db", readonly=True)
    try:
        res = search.list_items(conn, {"q": "Ravi Kumar"})
        assert res["total"] == 3 and _ids(res)[0] == 1
    finally:
        conn.close()


def test_from_field_ranks_the_whole_name_first(rank_conn):
    total, ids = _order(rank_conn, "from:ben")
    assert total == 4 and ids[0] == 13          # Ben Ortiz before Kestrel Bench Sales and Tariq Benhamou


def test_or_groups_negatives_and_phrases_still_read(rank_conn):
    total, ids = _order(rank_conn, "sam OR mark")
    assert total == 5 and set(ids[:2]) == {1, 5}
    total, ids = _order(rank_conn, "ben -bench")
    assert total == 1 and ids == [13]
    total, ids = _order(rank_conn, '"offer letter"')
    assert total == 1 and ids == [7]
    total, ids = _order(rank_conn, "subject:raj OR from:ben")
    assert ids[:2] == [11, 13] or ids[:2] == [13, 11]


def test_rank_terms_match_no_more_than_the_query(rank_conn):
    """The ranking's expressions are whole-word versions of the query's own terms: every row they mark is a row
    the query found (so the count can never change)."""
    for q in ("sam", "ravi kumar", "from:ben", "raj OR mark", "offer letter -promo"):
        parsed = search.Query()
        search.parse_search(q, parsed)
        found = {r[0] for r in rank_conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (parsed.match,))}
        for expr in parsed.rank_words:
            marked = {r[0] for r in rank_conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (expr,))}
            assert marked <= found, (q, expr)


def test_a_known_persons_name_ranks_their_own_emails_first(tmp_path):
    """"sam": Sam Patel's own email before one that only names a Sam in its subject (the index knows Sam Patel)."""
    rows = [dict(id=1, subject="Status", sender_name="Sam Patel", sender_email="sam.patel@bluepeak.test",
                 body_text="Weekly status attached.", date="2024-03-20T10:00:00Z"),
            dict(id=2, subject="Sam Sam - Sam", sender_name="Office Desk", sender_email="desk@vendor.test",
                 body_text="Sam sam sam.", date="2024-03-21T10:00:00Z")]
    _mail_db(tmp_path, rows)
    conn = store.connect(tmp_path / "mail.db", readonly=True)
    assert _ids(search.list_items(conn, {"q": "sam"}))[0] == 2      # no index: the subject weighs most
    _people_ix(conn, tmp_path, [("Sam Patel", "sam.patel@bluepeak.test")])
    assert indexdb.has_index(conn)
    res = search.list_items(conn, {"q": "sam"})
    assert _ids(res) == [1, 2] and res["total"] == 2
    conn.close()


def test_ben_in_the_synthetic_mailbox_box_and_ask_search_tool(indexed_small):
    """The search box and the Ask's search tool (order best): Ben Achterberg's emails before the Kestrel Bench
    hotlists; the count is the same as before (49 in the box, 47 emails for the Ask)."""
    conn = indexdb.open_mail(indexed_small.dir)
    try:
        res = search.list_items(conn, {"q": "ben"}, limit=500)
        assert res["total"] == 49
        senders = [it["sender_name"] for it in res["items"]]
        n_ben = sum(1 for s in senders if s == "Ben Achterberg")
        assert n_ben >= 8 and all(s == "Ben Achterberg" for s in senders[:n_ben]), senders[:n_ben + 2]
        box = askagent.Mailbox(conn, askagent.sizes(False, 6500, 1800), today=date(2024, 7, 1))
        out = box.search("ben", order="best")
        lines = [ln for ln in out.splitlines() if re.match(r"#\d+ \|", ln)]
        assert out.startswith("47 emails match") and len(lines) == 8
        assert all("From: Ben Achterberg" in ln for ln in lines), lines
    finally:
        conn.close()


def test_ranking_stays_fast_on_a_big_mailbox(indexed_large):
    import time
    conn = indexdb.open_mail(indexed_large.dir)
    try:
        for q in ("ben", "java developer", "from:owen timesheet", "submission OR offer"):
            search.list_items(conn, {"q": q})
            t = time.perf_counter()
            search.list_items(conn, {"q": q})
            assert time.perf_counter() - t < 1.0, q
    finally:
        conn.close()


# ================================================================================================ 8: days and counts
DAY_ROWS = [
    # an email sent at 7:30 PM and one at 9:30 PM on Mar 31 in New York (EDT): both are March 31
    dict(id=1, subject="Timesheet March", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
         date="2024-03-31T23:30:00Z", body_text="body"),
    dict(id=2, subject="Invoice March", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
         date="2024-04-01T01:30:00Z", body_text="body"),
    # 9 PM on Feb 29 in New York (EST): February, not March 1
    dict(id=3, subject="Late note", sender_name="Kestrel Bench Sales", sender_email="bench@kestrel.test",
         date="2024-03-01T02:00:00Z", body_text="body"),
    # 10 PM on Dec 31 2023 in New York: 2023, unread
    dict(id=4, subject="Happy new year", sender_name="Tariq Benhamou", sender_email="tariq@vendor.test",
         date="2024-01-01T03:00:00Z", is_read=0, body_text="body"),
    dict(id=5, subject="Submission - Kavya Rao", sender_name="Dana Whitfield", sender_email="dana@acmetalent.test",
         date="2024-03-15T15:00:00Z", body_text="body"),
    # an unread calendar item: not a message the Unread count counts
    dict(id=6, subject="Interview slot", sender_name="Dana Whitfield", sender_email="dana@acmetalent.test",
         item_type="appointment", date="2024-03-18T15:00:00Z", is_read=0, body_text="body"),
    # an all-day event on Apr 1 (stored as midnight UTC of its day): April 1 wherever the reader is
    dict(id=7, subject="Office closed", sender_name="Dana Whitfield", sender_email="dana@acmetalent.test",
         item_type="appointment", date="2024-04-01T00:00:00Z", start_at="2024-04-01T00:00:00Z",
         end_at="2024-04-02T00:00:00Z", all_day=1, body_text="body"),
    # a duplicate copy of #5, and an email attached to #5
    dict(id=8, subject="Submission - Kavya Rao", sender_name="Dana Whitfield", sender_email="dana@acmetalent.test",
         date="2024-03-15T15:00:00Z", dup_of=5, body_text="body"),
    dict(id=9, subject="Fwd: resume", sender_name="Hugo Brandt", sender_email="hugo@vendor.test",
         date="2024-03-10T15:00:00Z", parent_item_id=5, body_text="body"),
    # 9 PM Eastern on May 31 (01:00 UTC on June 1): May 31
    dict(id=10, subject="Month end report", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
         date="2024-06-01T01:00:00Z", body_text="body"),
    # 0:30 AM on July 1 in New York (EDT; 4:30 UTC): July 1 for a New York reader in any season
    dict(id=11, subject="Early start", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
         date="2024-07-01T04:30:00Z", body_text="body"),
]


@pytest.fixture()
def day_conn(tmp_path):
    _mail_db(tmp_path, DAY_ROWS)
    conn = store.connect(tmp_path / "mail.db", readonly=True)
    yield conn
    conn.close()


def _listed(conn, params) -> tuple[int, set[int]]:
    res = search.list_items(conn, params, limit=500)
    assert res["total"] == len(res["items"])
    return res["total"], set(_ids(res))


def test_sidebar_dates_are_the_users_days(day_conn):
    march = {"after": "2024-03-01", "before": "2024-04-01"}
    # as stored (no time zone sent): UTC days, as before
    assert _listed(day_conn, march)[1] == {1, 3, 5, 6, 8}
    total, ids = _listed(day_conn, {**march, **NY})
    assert ids == {1, 2, 5, 6, 8} and total == 5               # both Mar 31 evenings; not the Feb 29 note
    assert _listed(day_conn, {"month": "2024-03", **NY})[1] == ids
    # typed in the box, the same days
    assert _listed(day_conn, {"q": "after:2024-03-01 before:2024-04-01", **NY})[1] == ids
    assert _listed(day_conn, {"q": "after:2024-03 before:2024-04", **NY})[1] == ids


def test_nine_pm_eastern_on_may_31_is_may_31(day_conn):
    assert 10 in _listed(day_conn, {"month": "2024-05", **NY})[1]
    assert 10 not in _listed(day_conn, {"month": "2024-06", **NY})[1]
    assert _listed(day_conn, {"after": "2024-05-31", "before": "2024-06-01", **NY})[1] == {10}
    # the Ask's count reads the same day (it has the user's offset); the box agrees with it on emails
    box = askagent.Mailbox(day_conn, askagent.sizes(False, 6500, 1800), tz_min=-240, today=date(2024, 7, 2))
    out = box.run({"tool": "count", "query": "after:2024-05-31 before:2024-06-01", "order": None,
                   "group_by": None, "ids": [], "answer": None, "columns": [], "rows": [], "emails_query": None,
                   "file": "none"})
    assert out.startswith("Total: 1 email"), out


def test_daylight_saving_is_read_per_date(day_conn):
    """A New York browser in winter (offset -300 now): with the zone's name, a summer email at 0:30 AM EDT on
    July 1 is July 1, as the list shows it; with the offset alone (no zone data) it would be June 30."""
    winter = {"tzname": "America/New_York", "tz": "-300"}
    assert 11 in _listed(day_conn, {"month": "2024-07", **winter})[1]
    assert 11 in _listed(day_conn, {"month": "2024-06", "tz": "-300"})[1]      # the offset alone, as the Ask
    # an unknown zone name falls back to the offset
    assert search.zone_of({"tzname": "Mars/Olympus", "tz": "-300"}) == "-300"
    assert search.zone_of({"tzname": "UTC", "tz": "0"}) is None
    assert search.zone_of({"tzname": "../../etc/passwd", "tz": "60"}) == "+60"
    assert search.zone_of({}) is None


def test_offset_alone_reads_the_same_days(day_conn):
    march = {"after": "2024-03-01", "before": "2024-04-01"}
    assert _listed(day_conn, {**march, "tz": "-240"})[1] == {1, 2, 5, 6, 8}


def test_all_day_items_stay_on_their_day(day_conn):
    april1 = {"after": "2024-04-01", "before": "2024-04-02"}
    assert 7 in _listed(day_conn, {**april1, **NY})[1]
    assert 7 not in _listed(day_conn, {"month": "2024-03", **NY})[1]
    tokyo = {"tzname": "Asia/Tokyo", "tz": "540"}
    assert 7 in _listed(day_conn, {**april1, **tokyo})[1]


def test_year_counts_equal_the_rows_each_year_lists(day_conn):
    fac = search.facets(day_conn, NY)
    years = dict(fac["years"])
    assert years == {"2024": 9, "2023": 1}                  # "Happy new year" is Dec 31 2023 in New York
    for y, n in years.items():
        total, ids = _listed(day_conn, {"year": y, **NY})
        assert total == n, y
    assert _listed(day_conn, {"year": "2023", **NY})[1] == {4}
    assert _listed(day_conn, {"q": "year:2023", **NY})[1] == {4}
    # as stored, without a zone: UTC years
    assert dict(search.facets(day_conn, {})["years"]) == {"2024": 10}


def test_filters_typed_in_the_box_list_what_the_sidebar_lists(day_conn):
    """year:2024 typed and the 2024 year chosen are the same rows (no attached email in either); a word search
    still finds an attached email."""
    assert _listed(day_conn, {"q": "year:2024", **NY}) == _listed(day_conn, {"year": "2024", **NY})
    assert 9 not in _listed(day_conn, {"q": "-zzz"})[1]
    assert 9 in _listed(day_conn, {"q": "hugo"})[1]


def test_unread_count_equals_the_unread_rows(day_conn):
    fac = search.facets(day_conn, {})
    total, ids = _listed(day_conn, {"unread": "1"})
    assert fac["flags"]["unread"] == total == 1 and ids == {4}


def test_duplicates_count_while_they_are_hidden(day_conn):
    shown = search.facets(day_conn, {})
    hidden = search.facets(day_conn, {"hide_dups": "1"})
    assert shown["flags"]["duplicates"] == hidden["flags"]["duplicates"] == 1
    assert _listed(day_conn, {})[0] - _listed(day_conn, {"hide_dups": "1"})[0] == 1


def test_a_total_says_what_it_is_made_of(day_conn):
    """The list's total reads beside the Ask's "N emails": the kinds it holds add up to it (the facets of the same
    filters), and the browser shows the emails and the duplicate copies in it once those counts are in."""
    for params in ({}, {"year": "2024", **NY}, {"q": "ben"}, {"hide_dups": "1"}):
        fac = search.facets(day_conn, params)
        assert sum(fac["types"].values()) == fac["total"] == _listed(day_conn, params)[0], params
    from pstviewer import app as web
    js = (Path(web.__file__).parent / "static" / "app.js").read_text()
    kinds = js[js.index("    totalKinds(n) {"):][:1400]
    assert "this.facetSeq === this.seq" in kinds and "f.total !== n" in kinds     # only counts of these filters
    assert '"duplicate copy", "duplicate copies"' in kinds
    assert "const [kinds, whole] = this.totalKinds(n);" in js


def test_overview_months_are_the_users(day_conn):
    months = dict(search.overview(day_conn, NY)["by_month"])
    assert months["2024-03"] == 4 and months["2024-05"] == 1 and months.get("2024-02") == 1
    months_utc = dict(search.overview(day_conn)["by_month"])
    assert months_utc["2024-04"] == 1 and "2024-02" not in months_utc


def test_an_overview_bar_counts_what_its_click_lists(tmp_path):
    """A month's bar counts the emails clicking it lists (that month, type email, the user's days); a meeting
    request is a calendar item there, as in the "emails" total above the chart."""
    rows = [dict(id=1, subject="a", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
                 date="2024-04-01T01:30:00Z", body_text="x"),
            dict(id=2, subject="b", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
                 date="2024-03-10T12:00:00Z", body_text="x"),
            dict(id=3, subject="Interview", sender_name="Ben Ortiz", sender_email="ben.ortiz@bluepeak.test",
                 item_type="meeting", date="2024-03-11T12:00:00Z", body_text="x")]
    _mail_db(tmp_path, rows)
    conn = store.connect(tmp_path / "mail.db", readonly=True)
    try:
        bars = dict(search.overview(conn, NY)["by_month"])
        listed = search.list_items(conn, {"month": "2024-03", "type": "mail", **NY})
        assert bars == {"2024-03": 2} and listed["total"] == 2
    finally:
        conn.close()
    from pstviewer import app as web
    js = (Path(web.__file__).parent / "static" / "app.js").read_text()
    # the bar's own month was wiped by its "leave the month as it is" (undefined), so a click listed every email
    assert "else if (ev !== undefined) this.params[ek] = ev;" in js
    bar = js[js.index("// the bar's emails: that month"):][:400]
    assert 'type: "mail", folder: null, thread: null' in bar


def test_save_a_copy_of_what_is_shown_uses_the_same_days(day_conn):
    ids = export._item_ids(day_conn, {"after": "2024-03-01", "before": "2024-04-01", **NY})
    assert set(ids) == {1, 2, 5, 6, 8}


def test_the_site_reads_the_browsers_time_zone(tmp_path, monkeypatch):
    """/items, /facets and /overview take tz and tzname; the browser sends them with every list, count, overview
    and copy (never in the address)."""
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    from pstviewer import app as web
    from pstviewer import config
    from pstviewer.sessions import Session, manager
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(config, "MODE", "server")
    monkeypatch.setattr(config, "LOCAL_FILES", False)
    monkeypatch.setattr(config, "BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "ALLOWED_HOSTS", frozenset({"localhost", "127.0.0.1", "::1"}))
    web._fails_by_ip.clear()
    web._fails_all.clear()
    with TestClient(web.app, base_url="http://127.0.0.1", client=("203.0.113.5", 50000)) as c:
        c.get("/static/icon.svg")
        sid = secrets.token_urlsafe(18)
        dest = manager.root / sid
        _mail_db(dest, DAY_ROWS)
        s = Session(id=sid, owner=hashlib.sha256(c.cookies.get("pstv_owner").encode()).hexdigest(),
                    filename="made-up.pst", length=(dest / "mail.db").stat().st_size, dir=dest, state="ready")
        with manager.lock:
            manager.sessions[sid] = s
        try:
            r = c.get(f"/api/sessions/{sid}/items", params={"month": "2024-03", **NY})
            assert r.status_code == 200, r.text
            assert {it["id"] for it in r.json()["items"]} == {1, 2, 5, 6, 8}
            f = c.get(f"/api/sessions/{sid}/facets", params=NY).json()
            assert dict(f["years"]) == {"2024": 9, "2023": 1}
            o = c.get(f"/api/sessions/{sid}/overview", params=NY).json()
            assert dict(o["by_month"])["2024-05"] == 1
        finally:
            with manager.lock:
                manager.sessions.pop(sid, None)
    js = (Path(web.__file__).parent / "static" / "app.js").read_text()
    query = js[js.index("    query(extra) {"):][:400]
    assert "zoneParams()" in query
    assert "/overview?${new URLSearchParams(zoneParams())}" in js
    assert "Object.assign(params, zoneParams())" in js
    assert "resolvedOptions().timeZone" in js


# ================================================================================================ 5: address book
def _add_items(session_dir: Path, rows: list[dict], recipients=()) -> None:
    db = sqlite3.connect(session_dir / "mail.db")
    for r in rows:
        r = {"folder_id": 4, **r}
        if isinstance(r.get("details"), dict):
            r["details"] = json.dumps(r["details"])
        db.execute(f"INSERT INTO items({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))
    for item_id, kind, name, email in recipients:
        db.execute("INSERT INTO recipients(item_id,kind,name,email) VALUES(?,?,?,?)", (item_id, kind, name, email))
    db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    db.commit()
    db.close()


def _cells(rows) -> list[dict]:
    return [{k: c["v"] for k, c in r.info["cells"].items()} for r in rows]


def _card(iid: int, name: str, emails: list[str], phones: dict, **more) -> dict:
    return {"id": iid, "item_type": "contact", "message_class": "IPM.Contact", "subject": name, "sender_name": name,
            "sender_email": emails[0] if emails else "", "date": "2024-02-01T00:00:00Z",
            "details": {"name": name, "emails": emails, "phones": phones, **more}}


def test_outlook_contacts_feed_the_people_list(indexed_small, session_copy):
    s = session_copy(indexed_small)
    conn = indexdb.open_mail(s.dir)
    before, _ = people.directory_rows(conn)
    top = conn.execute("SELECT MAX(id) FROM items").fetchone()[0]
    conn.close()
    n = top + 1
    _add_items(s.dir, [
        # never emailed: a row of their own, with the card's phone and address
        _card(n, "Quinn Halverson", ["quinn.halverson@tailspinretail.test"], {"Mobile": "(312) 555-0147"},
              company="Tailspin Retail", job_title="IT Director"),
        # Ben Achterberg (emails in the mailbox): his row gets the card's mobile, no second row
        _card(n + 1, "Ben Achterberg", ["ben@contosohealth.test"], {"Mobile": "(201) 555-0999"}),
        # the same person twice (Contacts and a second card): one row
        _card(n + 2, "Odessa Quill", ["odessa.quill@freemail.test"], {"Home": "(415) 555-0177"}),
        _card(n + 3, "Odessa Quill", ["odessa.quill@freemail.test"], {"Business": "(415) 555-0178"}),
        # a phone only
        _card(n + 4, "Marisol Venn", [], {"Mobile": "(646) 555-0190"}, company="Fernhill Builders"),
        # the owner's own card and a shared mailbox's: left out
        _card(n + 5, "Dana Whitfield", ["dana@acmetalent.test"], {"Mobile": "(201) 555-0100"}),
        _card(n + 6, "Acme Jobs", ["jobs@acmetalent.test"], {}),
        # a duplicate copy of Quinn's card, and a card attached to an email: not the address book
        {**_card(n + 7, "Quinn Halverson", ["quinn.h@tailspinretail.test"], {}), "dup_of": n},
        {**_card(n + 8, "Pell Arden", ["pell.arden@vendor.test"], {}), "parent_item_id": 1},
        # a contact group: its members with an address
        {"id": n + 9, "item_type": "distlist", "message_class": "IPM.DistList", "subject": "Payroll partners",
         "sender_name": "Payroll partners", "date": "2024-02-01T00:00:00Z", "details": {"list_name": "Payroll partners"}},
    ], recipients=[(n + 9, "member", "Tobin Ashgrove", "tobin.ashgrove@ledgerline.test"),
                   (n + 9, "member", "Quinn Halverson", "quinn.halverson@tailspinretail.test"),
                   (n + 9, "member", "No Address", "")])
    conn = indexdb.open_mail(s.dir)
    rows, metas = people.directory_rows(conn)
    conn.close()
    cells = _cells(rows)
    assert len(rows) == len(before) + 4                     # Quinn, Odessa, Marisol, Tobin
    quinn = [c for c in cells if c["person"] == "Quinn Halverson"]
    assert len(quinn) == 1
    q = quinn[0]
    assert q["emails"] == "quinn.halverson@tailspinretail.test" and q["company"] == "tailspinretail.test"
    assert re.sub(r"\D", "", q["phone"]).endswith("3125550147")
    assert q["emails_exchanged"] == people.IN_CONTACTS
    ben = [c for c in cells if c["person"] == "Ben Achterberg"]
    assert len(ben) == 1 and "2015550999" in re.sub(r"\D", "", ben[0]["phone"])
    assert ben[0]["emails_exchanged"] != people.IN_CONTACTS and int(ben[0]["emails_exchanged"]) > 0
    odessa = [c for c in cells if c["person"] == "Odessa Quill"]
    assert len(odessa) == 1 and odessa[0]["company"] == people.PERSONAL
    assert {re.sub(r"\D", "", p)[-10:] for p in odessa[0]["phone"].split(";")} == {"4155550177", "4155550178"}
    marisol = next(c for c in cells if c["person"] == "Marisol Venn")
    assert marisol["company"] == "Fernhill Builders" and "6465550190" in re.sub(r"\D", "", marisol["phone"])
    tobin = next(c for c in cells if c["person"] == "Tobin Ashgrove")
    assert tobin["emails_exchanged"] == people.IN_GROUP and tobin["company"] == "ledgerline.test"
    everyone = " ".join(c["emails"] for c in cells)
    for gone in ("dana@acmetalent.test", "jobs@acmetalent.test", "quinn.h@tailspinretail.test",
                 "pell.arden@vendor.test"):
        assert gone not in everyone
    # each card row cites its card, which the table can open
    row = next(r for r in rows if r.info["cells"]["person"]["v"] == "Quinn Halverson")
    assert {"item_id": n} in row.info["cells"]["person"]["src"] and n in {m.item_id for m in metas}
    assert row.row_key == f"dir:k{n}"


def test_a_name_only_written_in_an_email_is_not_a_correspondent(indexed_small, session_copy):
    """Decided: people named only inside email text (a hotlist, a forwarded chain, "Candidate Name:") are not
    listed; the list is who exchanged email, the candidates the index found, and the address book."""
    s = session_copy(indexed_small)
    conn = indexdb.open_mail(s.dir)
    before, _ = people.directory_rows(conn)
    top = conn.execute("SELECT MAX(id) FROM items").fetchone()[0]
    conn.close()
    _add_items(s.dir, [{"id": top + 1, "folder_id": 1, "item_type": "mail", "subject": "Referral",
                        "sender_name": "Ben Achterberg", "sender_email": "ben@contosohealth.test",
                        "sender_text": "Ben Achterberg ben@contosohealth.test", "date": "2024-05-01T10:00:00Z",
                        "body_text": "Please call Lorcan Whitby, jordan.pike@northwindbank.test, 201-555-0199."}])
    conn = indexdb.open_mail(s.dir)
    rows, _ = people.directory_rows(conn)
    conn.close()
    text = json.dumps(_cells(rows))
    assert len(rows) == len(before)
    assert "Lorcan" not in text and "jordan.pike" not in text


# ================================================================================================ negated filters
def test_a_minus_leaves_out_what_a_year_date_type_or_category_filter_finds(tmp_path):
    """The owner's problem list #8: "-year:2025" gave the same rows as "year:2025". A minus now leaves them out, for
    year, before/after, type and category alike; type:email reads as type:mail (the Help names emails)."""
    rows = [{"id": 1, "subject": "alpha", "date": "2024-05-01T10:00:00Z"},
            {"id": 2, "subject": "alpha", "date": "2025-05-01T10:00:00Z"},
            {"id": 3, "subject": "alpha", "date": "2025-08-01T10:00:00Z", "item_type": "appointment"},
            {"id": 4, "subject": "alpha", "date": "2026-01-02T10:00:00Z", "categories": '["Red"]'}]
    conn = store.connect(_mail_db(tmp_path / "neg", rows), readonly=True)
    try:
        ids = lambda q: sorted(_ids(search.list_items(conn, {"q": q}, limit=50)))  # noqa: E731
        assert ids("alpha year:2025") == [2, 3]
        assert ids("alpha -year:2025") == [1, 4]
        assert ids("alpha -after:2025-01-01") == [1]
        assert ids("alpha -before:2025-01-01") == [2, 3, 4]
        assert ids("alpha -type:calendar") == [1, 2, 4]
        assert ids("alpha type:email") == ids("alpha type:mail") == [1, 2, 4]
        assert ids("alpha -category:red") == [1, 2, 3]
        assert ids("alpha year:2025 -type:calendar") == [2]
    finally:
        conn.close()


# ---------------------------------------------------------------- the filter counts read the mailbox once (29 December, load test)
@pytest.mark.parametrize("params", [{}, {"q": "march"}, {"type": "mail"}, {"hide_dups": "1"}, {"q": "march", "tzname": "America/New_York"}])
def test_the_filter_counts_read_the_mailbox_once_and_write_nothing_to_it(day_conn, params):
    """Twenty people searching at once waited over a second for the counts: each search was run ten times over."""
    said: list[str] = []
    day_conn.set_trace_callback(said.append)
    try:
        got = search.facets(day_conn, params)
    finally:
        day_conn.set_trace_callback(None)
    whole = [s for s in said if "FROM items i" in s and "IS NOT NULL" not in s.split("WHERE")[-1]]
    assert len(whole) == 1, whole
    assert not [s for s in said if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert got["total"] == search.list_items(day_conn, params)["total"] == sum(got["types"].values())
    assert search.facets(day_conn, params) == got                # the next count starts anew

"""Lists of emails, round three: an address typed is that address only; two different people with the same name
are both listed and said so; a name no one has is never shown as someone found, and a likely typo is offered,
never answered for; emails to the owner are the ones we received; one person's several addresses are all named;
a start date the question did not ask is never shown; the status line follows the table after a change; and a
long list reads only the newest rows. Synthetic mailbox only (owner dana@acmetalent.test); the AI is
OracleProvider, never Groq."""
import time
from datetime import date

import pytest

pytest.importorskip("httpx")

from pstviewer import askplan, indexdb, mails  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import FINAL_STATES, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

TODAY = date(2026, 12, 12)
RHEA, RHEA2 = "rhea@bluepeak.test", "r.castellan@bluepeak.test"
OWEN, OWEN2 = "owen@bluepeak.test", "opartridge@larkspurtech.test"


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def _list(conn, text: str) -> tuple[dict, object, str]:
    plan = mails.plan_for(text, conn, TODAY)
    assert plan is not None, text
    info = mails.mail_rows(conn, plan)
    return info, plan, mails.headline(info, plan)


def _from_column(info) -> set[str]:
    return {r.info["cells"]["from"]["v"] for r in info["rows"]}


def _answer(s, text) -> tuple[dict, object, list[str]]:
    before = len(s.provider.requests)
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        plan = st.plan()
        chips = st.get("understood")
    a["_chips"] = chips
    return a, plan, [r.purpose for r in s.provider.requests[before:]]


# ---------------------------------------------------------------------------------------------- 1: an address
def test_an_address_typed_lists_that_address_only(conn):
    info, plan, said = _list(conn, f"emails from {RHEA2}")
    assert info["count"] == 2 == len(info["rows"]), said
    assert all(RHEA2 in v for v in _from_column(info)), _from_column(info)
    assert said.startswith(f"2 emails we received from Rhea Castellan <{RHEA2}>"), said
    assert RHEA not in said


def test_the_other_address_of_the_same_person_is_its_own_too(conn):
    info, _plan, said = _list(conn, f"emails from {RHEA}")
    assert info["count"] == 19 and RHEA2 not in said, said


def test_an_address_typed_is_kept_for_the_changes_after_it(site):
    s = site()
    a, plan, ai = _answer(s, f"emails from {RHEA2}")
    assert a["state"] == "done" and a["answer"]["count"] == 2 and ai == [], a["answer"]
    assert plan.person == f"Rhea Castellan <{RHEA2}>"                # read back as that address only
    # a follow-up naming the address
    aid = s.ask("emails from rhea").json()["id"]
    assert s.wait(aid)["state"] == "done"
    r = s.post(aid, "/refine", {"text": f"only the ones from {RHEA2}", "base_v": s.get(aid)["current_v"],
                                "open": True})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["kind"] == "new", j
    body = {"request": j["question"], "shown": f"only the ones from {RHEA2}", "from": {"ask": aid, "n": j["n"]}}
    new = s.c.post(s.url("/asks"), json=body, headers=H)
    b = s.wait(new.json()["id"])
    assert b["state"] == "done" and b["answer"]["count"] == 2, b["answer"]
    assert RHEA2 in b["answer"]["text"] and f"{RHEA}," not in b["answer"]["text"]


# ---------------------------------------------------------------------------------------------- 2: two Owens
def test_two_people_with_the_same_name_are_both_listed_and_said_so(conn):
    info, _plan, said = _list(conn, "emails from owen")
    assert info["count"] == 13 == len(info["rows"]), said
    froms = " ".join(_from_column(info))
    assert OWEN in froms and OWEN2 in froms
    assert "2 people are called Owen Partridge" in said, said
    assert f"7 emails from {OWEN}" in said and f"6 from {OWEN2}" in said, said
    assert "From column" in said
    assert not [o for o in info["also_found"] if o.get("email") == OWEN2]     # listed, not "also found"


def test_two_people_with_the_same_name_emails_to_them(conn):
    info, _plan, said = _list(conn, "emails to owen")
    assert info["count"] == 7, said
    assert "2 people are called Owen Partridge" in said and f"5 emails to {OWEN}" in said, said
    assert f"2 to {OWEN2}" in said and "To column" in said, said


def test_two_people_with_the_same_name_stay_listed_after_a_change(site, conn):
    s = site()
    a, plan, ai = _answer(s, "emails from owen")
    assert a["answer"]["count"] == 13 and ai == [], a["answer"]
    assert plan.person == "Owen Partridge"
    plan.date_from, plan.date_to = "2020-01-01", "2030-12-31"        # "and in ..." keeps the person as saved
    assert mails.mail_rows(conn, plan)["count"] == 13


# ---------------------------------------------------------------------------------------------- 3: nobody found
def test_nobody_found_is_never_shown_as_someone(site):
    s = site()
    a, plan, ai = _answer(s, "any emails from priya sharma")
    said = a["answer"]["text"]
    assert said.startswith("No one called priya sharma"), said
    assert "<" not in (plan.person or "") and "@" not in (plan.person or ""), plan.person
    assert not [c for c in a["_chips"] if c["k"] == "With"], a["_chips"]
    assert any(c["k"] == "Words" and "priya sharma" in c["v"] for c in a["_chips"]), a["_chips"]


# ---------------------------------------------------------------------------------------------- 4: the owner
def test_emails_to_the_owner_are_the_ones_we_received(conn):
    info, plan, said = _list(conn, "emails to dana")
    received, _p, _s = _list(conn, "all received emails")
    # of the 138 we received, one was sent only to jobs@acmetalent.test: never counted as sent to Dana (bounty h1)
    assert received["count"] == 138 and info["count"] == 137, said
    assert said.startswith("137 emails sent to Dana Whitfield"), said
    assert "that have dana@acmetalent.test among the recipients" in said, said
    assert "owns this mailbox" in said and "I found no" not in said
    assert plan.direction == "received" and not plan.person


# ---------------------------------------------------------------------------------------------- 5: addresses
def test_one_person_with_two_addresses_names_both(conn):
    info, _plan, said = _list(conn, "emails from rhea")
    assert info["count"] == 21, said
    assert said.startswith(f"21 emails we received from Rhea Castellan ({RHEA}, {RHEA2})"), said


def test_one_person_with_two_addresses_stays_whole_after_a_change(site, conn):
    s = site()
    a, plan, ai = _answer(s, "emails from rhea")
    assert a["answer"]["count"] == 21 and ai == [] and plan.person == "Rhea Castellan", plan.person
    aid = a["id"]
    j = s.post(aid, "/refine", {"text": "same but for 2024", "base_v": a["current_v"], "open": True}).json()
    assert j["kind"] == "new" and j["question"].startswith("List all emails we received from Rhea Castellan "), j
    body = {"request": j["question"], "shown": "same but for 2024", "from": {"ask": aid, "n": j["n"]}}
    b = s.wait(s.c.post(s.url("/asks"), json=body, headers=H).json()["id"])
    both, _p, _s = _list(conn, "emails from rhea in 2024")
    assert b["answer"]["count"] == both["count"], (b["answer"], both["count"])
    assert ai == [] and s.provider.requests == []


def test_a_name_with_its_address_is_that_address_only(conn):
    plan = askplan.mails_plan(f"Rhea Castellan <{RHEA2}>", direction="received")
    assert mails.mail_rows(conn, plan)["count"] == 2


def test_one_address_counted_names_only_that_one(conn):
    _info, _plan, said = _list(conn, "emails to rhea")
    assert RHEA2 not in said and RHEA in said, said      # r.castellan@ got none of ours


# ---------------------------------------------------------------------------------------------- 6: dates
def test_a_year_is_said_as_the_year(conn):
    info, plan, said = _list(conn, "emails from ben in 2022")
    assert plan.date_from == "2022-01-09"           # the mailbox's reach: one year before its first email
    assert " in 2022" in said and "2022-01-09" not in said, said


def test_a_start_the_question_asked_is_kept():
    plan = askplan.mails_plan("ben", direction="received", date_from="2022-03-05", date_to="2022-12-31")
    assert mails._when(plan, "2023-01-09") == " from 2022-03-05 to 2022-12-31"
    plan = askplan.mails_plan("ben", direction="received", date_from="2022-01-09", date_to="2023-03-31")
    assert mails._when(plan, "2023-01-09") == " until 2023-03-31"


def test_the_dates_chip_has_no_start_the_question_did_not_ask(site):
    s = site()
    a, _plan, _ai = _answer(s, "emails from ben in 2022")
    dates = [c["v"] for c in a["_chips"] if c["k"] == "Dates"]
    assert dates and "Jan 9" not in dates[0], dates


# ---------------------------------------------------------------------------------------------- 7: the label
def _settled(s, aid, timeout: float = 30) -> dict:
    end = time.monotonic() + timeout
    while True:
        a = s.get(aid)
        if a["state"] in FINAL_STATES and not manager.ask_active(s.sid, aid) and \
                all(e["state"] != "working" for e in a["chat"]):
            return a
        assert time.monotonic() < end, a
        time.sleep(0.05)


def test_the_status_line_follows_the_table_after_a_change(site):
    """"only the ones with attachments" (made with no AI): the label counts the rows shown now."""
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    a = s.wait(aid)
    n = a["answer"]["count"]
    assert a["label"] == f"Listed {n} emails.", a["label"]
    r = s.post(aid, "/refine", {"text": "only the ones with attachments", "base_v": a["current_v"], "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "local", r.text
    a = _settled(s, aid)
    left = s.table(aid, tab="answer", offset=0, limit=1)["total"]
    assert 0 < left < n and a["label"] == f"Showing {left} of the {n} emails listed.", a["label"]
    # undo: the whole list again, with its own label
    r = s.post(aid, "/refine", {"text": "undo", "base_v": a["current_v"], "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "undo", r.text
    a = _settled(s, aid)
    assert a["label"] == f"Listed {n} emails.", a["label"]


def test_the_status_line_after_a_change_the_ai_made_that_leaves_nothing(site):
    s = site()
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    a = s.wait(aid)
    n = a["answer"]["count"]
    text = "the ones that look urgent"
    s.provider.refine_ops[text] = [{"op": "filter_rows", "column": "subject", "match": "contains",
                                    "value": "zz-no-such-subject"}]
    r = s.post(aid, "/refine", {"text": text, "base_v": a["current_v"], "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "queued", r.text
    a = _settled(s, aid)
    assert s.table(aid, tab="answer", offset=0, limit=1)["total"] == 0, a
    assert a["label"] == f"None of the {n} emails listed are left.", a["label"]


# ---------------------------------------------------------------------------------------------- 8: a typo
def test_a_likely_typo_is_answered_for_the_closest_name_never_suggested(conn):
    # the owner's rule (2026-12-15): nothing is ever suggested; the request is read and answered from the mailbox
    info, _plan, said = _list(conn, "emails from tarq")
    assert info["typo_of"] == "tarq" and info["count"] > 0
    assert "Tariq Benhamou" in said and "closest name" in said, said
    assert "Did you mean" not in said, said


def test_no_close_name_offers_nothing(conn):
    info, _plan, said = _list(conn, "emails from zebulon")
    assert "Did you mean" not in said and not info.get("typo_of"), said


# ---------------------------------------------------------------------------------------------- 9, 10: memory
def test_a_list_over_the_cap_counts_all_and_keeps_only_the_newest(conn, monkeypatch):
    whole, _plan, _said = _list(conn, "all received emails")
    monkeypatch.setattr(mails, "MAX_MAILS", 5)
    info, _plan, said = _list(conn, "all received emails")
    assert info["count"] == whole["count"] == 138 and len(info["rows"]) == 5 and info["cut"], said
    assert [r.row_key for r in info["rows"]] == [r.row_key for r in whole["rows"][:5]]
    assert "The newest 5 are listed." in said


def test_dates_are_read_in_sql_as_the_users_days(conn):
    plan = mails.plan_for("emails from rhea in march 2024", conn, TODAY)
    for tz in (0, -300, 330):
        info = mails.mail_rows(conn, plan, tz_min=tz)
        days = [r.info["cells"]["date"]["v"] for r in info["rows"]]
        assert info["count"] == len(days) and all("2024-03-01" <= d <= "2024-03-31" for d in days), (tz, days)


def test_rows_for_items_keeps_the_newest_not_the_lowest_ids(conn, monkeypatch):
    ids = [r[0] for r in conn.execute("SELECT id FROM items WHERE parent_item_id IS NULL AND dup_of IS NULL "
                                      "AND item_type = 'mail' AND date <> '' ORDER BY date DESC, id DESC")]
    monkeypatch.setattr(mails, "MAX_MAILS", 3)
    rows, _metas = mails.rows_for_items(conn, sorted(ids))
    assert [r.row_key for r in rows] == [f"mail:{i}" for i in ids[:3]]

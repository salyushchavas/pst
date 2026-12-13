"""How a message typed after an answer is routed: a change to the list shown, a follow-up written out with the
question before it, or a question of its own; and a question for everyone that says which of them. Nothing is
answered by the no-AI rules unless they understand all of it. Synthetic mailbox only (owner dana@acmetalent.test);
the AI is OracleProvider, never Groq."""
import time

import pytest

pytest.importorskip("httpx")

from pstviewer import askchat, askplan  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

RHEA = "rhea@bluepeak.test"
NOTHING_TO_UNDO = "Nothing to undo: this is the answer as it was found."


def _v(s, aid) -> int:
    return s.get(aid)["current_v"]


def _people(s) -> str:
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _mail_list(s) -> str:
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _plan(s, aid):
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        return st.plan()


def _follow(s, aid, text) -> tuple[dict, dict | None]:
    """Type text in aid's chat as the page does; when it is another question, ask it and wait for its answer."""
    r = s.post(aid, "/refine", {"text": text, "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200, r.text
    j = r.json()
    if j.get("kind") != "new":
        return j, None
    body = {"request": j["question"], "shown": text, "from": {"ask": aid, "n": j["n"]}}
    new = s.c.post(s.url("/asks"), json=body, headers=H)
    assert new.status_code == 201, new.text
    return j, s.wait(new.json()["id"])


# ------------------------------------------------------------------- a whole question is asked on its own (15)
@pytest.mark.parametrize("text,direction,who", [
    ("and emails to selma?", "sent", "selma@larkspurtech.test"),
    ("now emails from ben", "received", "ben@contosohealth.test"),
])
def test_a_question_of_its_own_after_a_list_of_people_is_asked_as_typed(site, text, direction, who):
    s = site()
    aid = _people(s)
    j, a = _follow(s, aid, text)
    assert j["question"] == text and not askchat.glued(j["question"])
    assert a["state"] == "done" and a["route"] == "mails" and not a.get("note"), a
    plan = _plan(s, a["id"])
    assert plan.direction == direction and who in (plan.person or "").casefold()
    assert not s.provider.requests                  # needed no AI, and no change was sent to it


def test_everyone_typed_after_a_list_of_emails_is_everyone(site):
    s = site()
    aid = _mail_list(s)
    j, a = _follow(s, aid, "now everyone in this mailbox")
    assert j["question"] == "now everyone in this mailbox"
    assert a["route"] == "directory" and not a.get("note"), a
    assert s.table(a["id"], tab="answer", offset=0, limit=1)["total"] == 103
    assert not s.provider.requests


def test_a_follow_up_written_out_with_the_question_before_is_read_by_the_ai(site):
    s = site()
    aid = s.ask("what did Ben say about the invoice?").json()["id"]
    assert s.wait(aid)["route"] == "answer"
    before = len(s.provider.requests)
    j, a = _follow(s, aid, "how many emails was that?")
    assert askchat.glued(j["question"]) and j["question"].startswith("what did Ben say about the invoice?")
    plan = _plan(s, a["id"])
    assert plan.source != "quick" and plan.route != "mails"           # not "14 emails that mention invoice"
    assert "plan" in [q.purpose for q in s.provider.requests[before:]]


@pytest.mark.parametrize("before,text", [
    ("Everyone in this mailbox", "and emails to selma?"),
    ("what did Ben say about the invoice?", "how many emails was that?"),
    (f"list all emails we sent to {RHEA}", "now everyone in this mailbox"),
])
def test_the_rules_never_read_a_follow_up_written_out_with_the_question_before(before, text):
    question = askchat.with_context(text, before)
    assert askchat.glued(question)
    assert askplan.quick_route(question) is None


# ------------------------------------------------------- "that" before a verb is not the answer above (20)
@pytest.mark.parametrize("text,leans", [
    ("how many emails was that?", True), ("emails about that project", True), ("and those?", True),
    ("how many did she send", True), ("what about this person", True),
    ("emails we got that mention invoice", False), ("the emails that were sent to us", False),
    ("how many emails did we get that mention the invoice?", False), ("the ones that we sent", False),
])
def test_what_points_at_the_answer_above(text, leans):
    assert bool(askchat.BACK_REFERENCE.search(text)) is leans
    assert askchat.leans(text) is leans


def test_a_whole_question_with_that_mention_is_not_tied_to_the_list_above(site):
    s = site()
    aid = _mail_list(s)
    text = "how many emails did we get that mention the invoice?"
    j, a = _follow(s, aid, text)
    assert j["question"] == text                    # not "emails we sent to Rhea Castellan that mention invoice"
    plan = _plan(s, a["id"])
    assert plan.route == "mails" and plan.person is None and plan.direction == "received"


# ------------------------------------------------------------------ "who is selma?" is its own question (19)
@pytest.mark.parametrize("text", ["who is selma?", "who is ben?", "tell me about rhea castellan"])
def test_who_someone_is_after_a_list_of_emails_is_its_own_question(site, text):
    s = site()
    aid = _mail_list(s)
    j, a = _follow(s, aid, text)
    assert j["question"] == text, j                 # not "List all emails we sent to selma"
    assert a["route"] != "mails" and _plan(s, a["id"]).source != "quick", a
    assert "plan" in [q.purpose for q in s.provider.requests]


def test_who_she_is_after_a_list_of_emails_is_not_a_list_of_emails(site):
    s = site()
    aid = _mail_list(s)
    r = s.post(aid, "/refine", {"text": "who is she?", "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "queued", r.text      # the AI reads it with the list


# -------------------------------------------------------------- a question for everyone that says which (12)
@pytest.mark.parametrize("text,narrows", [
    ("everyone in bluepeak", True), ("everybody besides ben", True), ("all vendors", True), ("all clients", True),
    ("everyone from 2023", True), ("everyone minus ben", True), ("everyone apart from acmetalent", True),
    ("everyone we emailed in 2024", True), ("all people in bluepeak", True), ("everyone in march 2024", True),
    ("everyone we emailed", True), ("everyone in our company", True), ("everyone since march", True),
    ("everyone in this mailbox", False), ("Everyone in this mailbox", False), ("who is in this mailbox", False),
    ("all contacts with their phone numbers", False), ("everyone in my mailbox", False), ("list all contacts", False),
    ("now everyone in this mailbox", False), ("everyone with their vendor and phone", False),
    ("everyone in a table", False),
])
def test_a_question_for_everyone_that_says_which_of_them(text, narrows):
    assert askplan.directory_narrows(text) is narrows


def test_everyone_in_a_company_is_narrowed_by_the_ai(site):
    s = site()
    total = s.table(_people(s), tab="answer", offset=0, limit=1)["total"]
    s.provider.refine_ops["everyone in bluepeak"] = [
        {"op": "filter_rows", "column": "company", "match": "contains", "value": "bluepeak"}]
    r = s.ask("everyone in bluepeak")
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    a = s.wait(aid)
    end = time.monotonic() + 20
    while a["current_v"] < 2 and time.monotonic() < end:     # the list, then its first change
        time.sleep(0.05)
        a = s.get(aid)
    assert a["route"] == "directory" and a["current_v"] >= 2, a
    left = s.table(aid, tab="answer", offset=0, limit=500)
    assert 0 < left["total"] < total
    assert all("bluepeak" in str(row["cells"]["company"].get("v") or "") for row in left["rows"])
    assert [q.purpose for q in s.provider.requests] == ["refine"]


# ------------------------------------------------------------------------ nothing to undo says so (21)
def test_undo_with_nothing_to_undo_says_so(site):
    s = site()
    aid = _mail_list(s)
    for text in ("undo", "go back"):
        r = s.post(aid, "/refine", {"text": text, "base_v": _v(s, aid), "open": True})
        assert r.json() == {"kind": "undo", "v": 1, "reply": NOTHING_TO_UNDO}, r.text
        e = s.get(aid)["chat"][-1]
        assert (e["text"], e["reply"], e["rows"]) == (text, NOTHING_TO_UNDO, 17)
    r = s.post(aid, "/refine", {"text": "undo", "base_v": _v(s, aid)})          # the table's own box too
    assert r.json()["reply"] == NOTHING_TO_UNDO


def test_undo_after_a_change_is_undone(site):
    s = site()
    aid = _mail_list(s)
    r = s.post(aid, "/refine", {"text": "hide subject", "base_v": _v(s, aid), "open": True})
    assert r.json()["kind"] == "local", r.text
    r = s.post(aid, "/refine", {"text": "undo", "base_v": _v(s, aid), "open": True})
    assert r.json()["kind"] == "undo" and r.json()["v"] == 1 and r.json()["reply"] == "Undone."
    assert s.get(aid)["chat"][-1]["reply"] == "Undone."

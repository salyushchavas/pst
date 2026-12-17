"""How a typed chat message is routed, and the life of a list, second round: a whole question for emails is asked as
typed (never merged into the list shown); "who is" is its own question only about someone named; a message that
points back at the answer is never asked alone; nothing is changed or offered as a file while the question still
narrows its list; "changed by the AI" only when the AI changed it; a typed undo stops at the answer as found; a
question for everyone in a file format is not narrowed; and events.jsonl holds no reply or change text. Also: the
"understood" and "stage" events hold no words of the question; a follow-up glued to the question before never
searches its marker word "follow-up"; and "remaining", "the rest", "else" and "others" point back at the answer
only where they stand for its rows ("emails from selma about remaining invoices" is a question of its own).
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider or ScriptedProvider, never Groq."""
import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from fake_ai import ScriptedProvider  # noqa: E402
from pstviewer import app as web  # noqa: E402
from pstviewer.aitypes import AuthFailed  # noqa: E402
from pstviewer import askchat, askexport, askjob, askplan, refine  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import FINAL_STATES, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

RHEA = "rhea@bluepeak.test"
EXCEPT_ACME = "everyone except acmetalent"
NO_ACME = [{"op": "filter_rows", "column": "company", "match": "not_contains", "value": "acmetalent"}]
NARROWED = "102 of the 103 people and companies in this mailbox."
INVOICE = "what did Ben say about the invoice?"
APP_JS = Path(askjob.__file__).with_name("static") / "app.js"


def _v(s, aid) -> int:
    return s.get(aid)["current_v"]


def _list(s, request: str, kind: str = "question") -> str:
    aid = s.ask(request, kind=kind).json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _plan(s, aid):
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        return st.plan()


def _type(s, aid, text):
    """What the page does with a typed message: the reply to the POST (no new question is asked here)."""
    r = s.post(aid, "/refine", {"text": text, "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200, r.text
    return r.json()


def _ask_new(s, aid, j) -> dict:
    """Asks a message that turned out to be another question, as the page does, and waits for its answer."""
    body = {"request": j["question"], "shown": j["question"], "from": {"ask": aid, "n": j["n"]}}
    r = s.c.post(s.url("/asks"), json=body, headers=H)
    assert r.status_code == 201, r.text
    return s.wait(r.json()["id"])


def _settled(s, aid, timeout: float = 30) -> dict:
    """The ask once it is final, no work is queued or running for it and no typed change is still working."""
    end = time.monotonic() + timeout
    while True:
        a = s.get(aid)
        if a["state"] in FINAL_STATES and not manager.ask_active(s.sid, aid) and \
                all(e["state"] != "working" for e in a["chat"]):
            return a
        assert time.monotonic() < end, f"ask still {a['state']}: {a['label']}"
        time.sleep(0.05)


def _narrowed(s) -> tuple[str, dict]:
    s.provider.refine_ops[EXCEPT_ACME] = NO_ACME
    aid = s.c.post(s.url("/asks"), json={"request": EXCEPT_ACME}, headers=H).json()["id"]
    a = _settled(s, aid)
    assert a["state"] == "done" and a["label"] == NARROWED and a["found_v"] == a["current_v"] == 2, a
    return aid, a


def _docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", z.read("word/document.xml").decode()))


def _how(s, aid) -> dict:
    """How the list shown was made (no AI, changed by the AI, sent to it and not changed) and each time it went to
    the AI. (The files no longer carry a How sheet: this is what the chat's "Built from" is made from.)"""
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        return {"How": askexport._how_built(st, st.current_v()), "sent": askexport.ai_sends(st)}


# --------------------------------------------- 12: a whole question for emails is asked as typed, never merged
def test_a_whole_question_the_rules_do_not_read_is_asked_as_typed_not_merged_into_the_list(site):
    """"emails from anyone but rhea" after "list all emails" was merged into "List all emails with rhea" (38
    emails with Rhea, the opposite of what was asked): it is asked as typed and the AI reads it."""
    s = site()
    aid = _list(s, "list all emails")
    j = _type(s, aid, "emails from anyone but rhea")
    assert j["kind"] == "new" and j["question"] == "emails from anyone but rhea", j
    assert askplan.quick_route(j["question"]) is None
    a = _ask_new(s, aid, j)
    assert _plan(s, a["id"]).source != "quick" and "plan" in [q.purpose for q in s.provider.requests]
    assert "38 emails" not in json.dumps(a.get("answer"))


@pytest.mark.parametrize("text", [
    "emails from rhea on or after march 5 2024", "emails from rhea as of march 2024",
    "list emails from rhea in march and april 2024", "emails from rhea on 03/05/2024", "emails sent to me or selma",
    "emails from rhea that we replied to", "emails from the bluepeak team", "emails from rhea up to march 2024",
])
def test_whole_questions_typed_after_a_list_of_emails_are_their_own_question(site, text):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA} in march 2024")
    j = _type(s, aid, text)
    # as typed: never "List all emails we received from rhea from 2024-03-06 to 2024-03-31" built from this list
    assert j["kind"] == "new" and j["question"] == text and not askchat.glued(j["question"]), j
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        assert st.chat_entry(j["n"])["plan"] is None          # nothing read by the rules is carried over
    if askplan.quick_route(text) is None:          # what the rules do not read exactly, the AI reads (PLAN)
        a = _ask_new(s, aid, j)
        assert _plan(s, a["id"]).source != "quick"
        assert "plan" in [q.purpose for q in s.provider.requests]


@pytest.mark.parametrize("text,route", [
    (f"list all emails we sent to {RHEA}", "mails"), ("how many emails from Rhea in 2024", "mails"),
    ("emails to selma last month", "mails"), ("everyone in this mailbox", "directory"),
])
def test_what_the_rules_read_exactly_is_still_answered_with_no_ai(site, text, route):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA} in march 2024")
    j = _type(s, aid, text)
    assert j["kind"] == "new" and j["question"] == text, j
    a = _ask_new(s, aid, j)
    assert a["route"] == route and _plan(s, a["id"]).source == "quick", a
    assert not s.provider.requests


def test_a_message_leaning_on_the_list_is_still_read_with_it(site):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA} in march 2024")
    j = _type(s, aid, "emails from her")             # she is Rhea, of the list above
    assert j["kind"] == "new" and j["question"].startswith("List all emails we received from Rhea"), j
    assert "2024-03-01" in j["question"]


def test_a_leaning_message_the_follow_up_rules_do_not_read_goes_to_the_ai_with_the_list(site):
    """"and how many emails do we have?" leans on the list; the rules read it alone as every email (216), so it
    is never asked alone: the AI reads it with the list."""
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    assert askplan.quick_route("and how many emails do we have?") is not None
    j = _type(s, aid, "and how many emails do we have?")
    assert j["kind"] == "queued", j
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


# ------------------------------------------- 16: "who is" is its own question only about someone named here
@pytest.mark.parametrize("text", ["who is the client?", "who was the latest?", "who is the vendor here?",
                                  "tell me about the rate", "who are the top 5?"])
def test_who_is_about_the_answer_above_after_a_written_answer_is_read_with_it(site, text):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    assert s.wait(aid)["route"] == "answer"
    j = _type(s, aid, text)
    # with the question before it, which only the AI reads (never the whole mailbox on its own)
    assert j["kind"] == "new" and askchat.glued(j["question"]) and j["question"].startswith(INVOICE), j
    assert askplan.quick_route(j["question"]) is None


@pytest.mark.parametrize("first,kind", [(f"list all emails we sent to {RHEA}", "question"),
                                        ("Everyone in this mailbox", "directory")])
@pytest.mark.parametrize("text", ["who was the latest?", "who are the top 5?", "who is the most frequent sender?",
                                  "who are the ones from bluepeak?"])
def test_who_is_about_the_list_goes_to_the_ai_with_the_list(site, first, kind, text):
    s = site()
    aid = _list(s, first, kind)
    j = _type(s, aid, text)
    assert j["kind"] == "queued", j                 # the AI changes the list, or says it is another question
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


@pytest.mark.parametrize("text", ["who is selma?", "who's Ben Achterberg", "tell me about rhea castellan",
                                  f"tell me about {RHEA}", "what do we know about bluepeak?"])
def test_who_is_someone_named_in_this_mailbox_is_asked_as_typed(site, text):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    j = _type(s, aid, text)
    assert j["kind"] == "new" and j["question"] == text, j


def test_who_is_a_name_nobody_here_has_is_read_with_the_answer(site):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, "who is zorblatt?")
    assert j["kind"] == "new" and askchat.glued(j["question"]), j


# --------------------------------------- 17 and 19: a message pointing back at the answer is never asked alone
@pytest.mark.parametrize("text", ["emails from ben on that", "and emails from ben in it",
                                  "emails from ben about the same thing",
                                  "emails from selma@larkspurtech.test about it"])
def test_naming_someone_but_pointing_back_at_a_written_answer_is_read_with_it(site, text):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, text)
    assert j["kind"] == "new" and askchat.glued(j["question"]) and j["question"].startswith(INVOICE), j
    assert not web._own_question(text)


@pytest.mark.parametrize("text", ["emails from ben on that", "emails from selma@larkspurtech.test about it",
                                  "and everyone else?", "what about everyone else", "the rest of them"])
def test_pointing_back_at_a_list_of_people_goes_to_the_ai_with_the_list(site, text):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    j = _type(s, aid, text)
    assert j["kind"] == "queued", j
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


def test_everyone_else_after_a_narrowed_list_is_not_everyone_again(site):
    s = site()
    aid, a = _narrowed(s)
    before = len(s.provider.requests)
    for text in ("and everyone else?", "what about everyone else"):
        j = _type(s, aid, text)
        assert j["kind"] == "queued", j            # not "Everyone in this mailbox: 103", with no word of why
        _settled(s, aid)
    assert [q.purpose for q in s.provider.requests[before:]] == ["refine", "refine"]


@pytest.mark.parametrize("text,points", [
    ("and everyone else?", True), ("the rest", True), ("the others", True), ("the remaining ones", True),
    ("all the rest of them", True), ("anyone else from bluepeak?", True),
    ("list java developers with REST experience", False), ("everyone in this mailbox", False),
])
def test_what_is_not_in_the_answer_points_back_at_it(text, points):
    assert bool(askchat.BACK_REFERENCE.search(text)) is points


# ---------------------------------------------------------- 18: everyone in a file format is not narrowed
@pytest.mark.parametrize("text,narrows", [
    ("everyone in a pdf", False), ("give me everyone in an excel sheet", False),
    ("everyone in this mailbox in an excel file", False), ("all contacts in a word file", False),
    ("list everybody in a csv file", False), ("everyone in the whole mailbox", False),
    ("everyone in one big list", False), ("everyone in the entire mailbox", False),
    ("everybody in this pst in a word doc", False), ("give me everyone in an excel", False),
    ("everyone in a word document", False), ("all people in this mailbox in a csv", False),
    ("everyone in a single excel sheet", False),
    ("everyone in bluepeak", True), ("everyone in a pdf except acmetalent", True), ("everyone in one company", True),
    ("everyone in the whole mailbox from bluepeak", True), ("everyone in a list sorted by company", True),
])
def test_a_file_format_or_the_whole_mailbox_does_not_narrow_everyone(text, narrows):
    assert askplan.quick_route(text).route == "directory"
    assert askplan.directory_narrows(text) is narrows


def test_everyone_in_a_pdf_is_built_at_once_with_no_ai_and_no_note(site):
    s = site()
    r = s.c.post(s.url("/asks"), json={"request": "everyone in a pdf"}, headers=H)
    a = _settled(s, r.json()["id"])
    assert a["kind"] == "directory" and a["state"] == "done" and not a["not_narrowed"], a
    assert s.table(a["id"], tab="answer", offset=0, limit=1)["total"] == 103
    assert not s.provider.requests and not a["ai_changed"]
    doc = _docx_text(s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": "docx"}).content)
    assert "could not be narrowed" not in doc and "changed by the AI" not in doc


# ------------------------------------------ 15 and 22: nothing typed is made while the question still narrows
NARROWING_TEXT = "The list is still being narrowed as your question asks; type this again when it is done."


def _paused_narrowing(s, monkeypatch) -> str:
    s.provider.refine_ops[EXCEPT_ACME] = NO_ACME
    provider = ScriptedProvider([fake_ai.quota(time.time() + 3600)], fallback=s.provider)
    monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(provider))
    aid = s.c.post(s.url("/asks"), json={"request": EXCEPT_ACME}, headers=H).json()["id"]
    end = time.monotonic() + 20
    while not (s.get(aid)["state"] == "paused" and manager.sessions[s.sid].ask_running != aid):
        assert time.monotonic() < end
        time.sleep(0.05)
    return aid


@pytest.mark.parametrize("text", ["as excel", "only people from bluepeak", "the ones who are not vendors", "undo",
                                  "hide phone"])
def test_while_paused_narrowing_nothing_typed_is_made_or_offered_as_a_file(site, monkeypatch, text):
    s = site()
    aid = _paused_narrowing(s, monkeypatch)
    a = s.get(aid)
    assert a["progress"]["narrowing"] is True and a["current_v"] == 1
    r = s.post(aid, "/refine", {"text": text, "base_v": 1, "open": True})
    assert r.status_code == 409 and r.json() == {"error": NARROWING_TEXT, "code": "narrowing"}, r.text
    a = s.get(aid)
    assert a["chat"] == [] and a["current_v"] == 1          # no file reply, no change under the narrowing
    with AskStore(manager.ask_dir(s.sid, aid)) as st:                  # only the question's own narrowing waits
        assert all(t.payload.get("first") for t in st.tasks(status="pending", kinds=("refine",)))


def test_while_narrowing_the_table_buttons_change_nothing_and_it_ends_narrowed(site):
    s = site()
    s.provider.refine_ops[EXCEPT_ACME] = NO_ACME
    oracle_chat, release, asked = s.provider.chat, threading.Event(), threading.Event()

    def chat(req):
        if req.purpose == "refine":
            asked.set()
            assert release.wait(20)
        return oracle_chat(req)

    s.provider.chat = chat
    aid = s.c.post(s.url("/asks"), json={"request": EXCEPT_ACME}, headers=H).json()["id"]
    try:
        assert asked.wait(20)
        r = s.post(aid, "/refine", {"text": "as excel", "base_v": 1, "open": True})
        assert r.status_code == 409 and r.json()["code"] == "narrowing"
        r = s.post(aid, "/ops", {"base_v": 1, "ops": [{"op": "hide_column", "column": "phone"}]})
        assert r.status_code == 409 and r.json()["code"] == "narrowing", r.text
        r = s.post(aid, "/refine", {"text": "who is selma?", "base_v": 1, "open": True})
        assert r.json()["kind"] == "new"              # another question is not a change: it is still asked
    finally:
        release.set()
    a = _settled(s, aid)
    assert a["label"] == NARROWED and a["found_v"] == a["current_v"] == 2, a
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        assert st.version(2)["origin"] == "ai" and st.version(2)["parent"] == 1     # nothing typed under it
    j = _type(s, aid, "as excel")                     # once narrowed, the file is the narrowed list
    assert j["kind"] == "file"


def test_the_page_offers_no_file_of_a_list_still_being_narrowed():
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index('if (f.state === "file") {')
    block = js[i:js.index("}", js.index("fileButtons(info, f.fmt, key", i))]
    assert "(info.st || {}).narrowing" in block
    assert block.index("(info.st || {}).narrowing") < block.index("this.fileButtons(info, f.fmt, key")


# ------------------------------------------------------- 20: "changed by the AI" only when the AI changed it
def test_a_list_the_ai_was_sent_but_did_not_change_never_says_changed_by_the_ai(site):
    """Updated (fixes3, item 2): the list keeps its own "made without the AI" fact; what was sent to the AI for the
    message typed after it is a separate, dated fact of that turn (it used to rewrite the list's provenance)."""
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    j = _type(s, aid, "now the vendors")              # the AI changes nothing: asked as a new question
    assert j["kind"] == "queued"
    a = _settled(s, aid)
    assert a["current_v"] == 1 and a["usage"]["requests"] == 1 and a["ai_changed"] is False, a
    built = next(c["v"] for c in a["understood"] if c["k"] == "Built from")
    assert "changed by the AI" not in built and built.endswith(", no AI")
    assert a["chat"][-1]["ai_sent"]["sent_rows"] <= 5 and a["chat"][-1]["ai_sent"]["at"]
    how = _how(s, aid)
    assert how["How"] == askexport.DIRECTORY_NOTE
    assert how["sent"][-1]["sent_rows"] <= 5 and how["sent"][-1]["n"] is not None     # a message typed after it
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert "changed by the AI" not in doc and "sample rows" not in doc       # the file is the list, no how-made


def test_a_question_that_could_not_be_narrowed_does_not_say_changed_by_the_ai(site):
    s = site()
    aid = s.c.post(s.url("/asks"), json={"request": "everyone except the grumpy ones"}, headers=H).json()["id"]
    a = _settled(s, aid)
    assert a["not_narrowed"] and a["ai_changed"] is False
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert askjob.FILE_NOT_NARROWED in doc and "then changed by the AI" not in doc


def test_a_list_the_ai_changed_says_so(site):
    s = site()
    aid, a = _narrowed(s)
    assert a["ai_changed"] is True
    assert any(c["v"].endswith(", then changed by the AI") for c in a["understood"] if c["k"] == "Built from")
    assert _how(s, aid)["How"] == askexport.AI_CHANGED_NOTE
    # the table's Undo back to everyone: that version has no change by the AI
    r = s.post(aid, "/undo", {"base_v": 2})
    assert r.json()["v"] == 1
    a = s.get(aid)
    # updated (fixes3, item 2): back to the list made without the AI, with the narrowing's send kept beside it
    how = _how(s, aid)
    assert a["ai_changed"] is False and how["How"] == askexport.DIRECTORY_NOTE
    assert how["sent"] and how["sent"][0].get("n") is None                  # the narrowing's send, kept beside it


def test_the_page_keeps_how_an_answer_was_made_out_of_the_chat():
    js = APP_JS.read_text(encoding="utf-8")
    # the owner wants the chat clean: under an answer only the share of the day's AI allowance it used
    for line in ("Made from the emails' senders and recipients", "Sent to the AI, which did not change it",
                 "Listed straight from the mailbox", "in the full table"):
        assert line not in js


# --------------------------------------------------------- 21: a typed undo stops at the answer as found
NOTHING = "Nothing to undo: this is the answer as it was found."


def test_a_typed_undo_never_goes_below_the_question_s_own_narrowing(site):
    s = site()
    aid, a = _narrowed(s)
    for _ in range(2):
        j = _type(s, aid, "undo")
        assert j == {"kind": "undo", "v": 2, "reply": NOTHING}, j
        assert s.table(aid, tab="answer", offset=0, limit=1)["total"] == 102
    j = _type(s, aid, "leave out the bluepeak ones")
    assert j["kind"] == "local" and j["v"] == 3, j
    assert _type(s, aid, "undo") == {"kind": "undo", "v": 2, "reply": "Undone."}
    assert _type(s, aid, "undo")["v"] == 2
    a = s.get(aid)
    assert a["current_v"] == 2 and a["chat"][-1]["rows"] == 102


def test_a_typed_undo_below_the_narrowing_says_what_the_list_is(site):
    s = site()
    aid, a = _narrowed(s)
    assert s.post(aid, "/undo", {"base_v": 2}).json()["v"] == 1          # the table's own Undo button
    j = _type(s, aid, "undo")
    assert j == {"kind": "undo", "v": 1, "reply": web.BEFORE_NARROWED}, j


# ------------------------------------------- privacy: the "refined" event holds no reply or change text
def test_events_hold_no_reply_or_change_text_after_an_ai_change(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    typed = "the ones who are not colleagues"
    reply = "Kept everyone outside the Zephyrine office for you"

    def refine_(req):
        return {"ops": [fake_ai.full_op(**o) for o in NO_ACME], "reply": reply}

    s.provider._refine = refine_
    j = _type(s, aid, typed)
    assert j["kind"] == "queued"
    a = _settled(s, aid)
    (e,) = a["chat"]
    label = "Only rows where Company does not contain acmetalent"
    # kept in the chat: what was done, exactly as the table records it (not also the AI's own words for it)
    assert e["state"] == "done" and label in e["reply"] and reply not in e["reply"], e
    text = (manager.ask_dir(s.sid, aid) / "events.jsonl").read_text(encoding="utf-8")
    for words in (reply, "Zephyrine", label, "does not contain", typed, "colleagues"):
        assert words not in text, words
    (refined,) = [json.loads(x) for x in text.splitlines() if json.loads(x)["type"] == "refined"]
    assert refined["v"] == 2 and refined["n"] == e["n"] and refined.get("changed") is True
    assert set(refined) <= {"seq", "t", "type", "v", "n", "changed", "dropped", "new", "failed", "first"}


def test_the_question_s_own_narrowing_event_holds_no_change_text(site):
    s = site()
    aid, _ = _narrowed(s)
    text = (manager.ask_dir(s.sid, aid) / "events.jsonl").read_text(encoding="utf-8")
    assert "does not contain" not in text
    (refined,) = [json.loads(x) for x in text.splitlines() if json.loads(x)["type"] == "refined"]
    assert refined.get("first") is True and "n" not in refined and "reply" not in refined and "label" not in refined


def test_the_table_page_takes_a_change_s_words_from_the_kept_chat():
    js = APP_JS.read_text(encoding="utf-8")
    assert "ev.label" not in js and "ev.reply" not in js
    assert "if (refined) this.sayRefined(refined);" in js
    i = js.index("sayRefined(ev) {")
    assert "(d.chat || []).find((c) => c.n === ev.n)" in js[i:i + 800]


# ------------------------------- r1-C1: the "understood" and "stage" events hold no words of the question
def _events(s, aid) -> list[dict]:
    text = (manager.ask_dir(s.sid, aid) / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(x) for x in text.splitlines()]


@pytest.mark.parametrize("question,words", [
    (f"list all emails we sent to {RHEA} about the invoice", ("invoice", "Rhea", RHEA, "bluepeak")),
    (INVOICE, ("invoice", "Ben")),
    ("list Java placements in 2024", ("Java", "J2EE", "placed", "Jan-Dec")),
    # r2-C1: nothing left to read; its line said "3 emails mention Guidewire, but none was left to read"
    ("list Guidewire placements in 2019", ("Guidewire", "guidewire")),
])
def test_understood_and_stage_events_hold_counts_only(site, question, words):
    s = site()
    aid = s.ask(question).json()["id"]
    a = _settled(s, aid)
    assert a["understood"]                      # the page reads the chips from the answer's details
    events = _events(s, aid)
    assert [e for e in events if e["type"] == "understood"]
    for e in events:
        if e["type"] == "understood":
            assert set(e) == {"seq", "t", "type"}, e
        elif e["type"] == "stage":
            assert set(e) == {"seq", "t", "type", "n", "name", "count"}, e
            assert isinstance(e["count"], int) and re.fullmatch(r"[a-z_]+", e["name"]), e
        if e["type"] in ("understood", "stage", "state", "done"):
            for w in words:
                assert w not in json.dumps(e), (w, e)
    state_json = (manager.ask_dir(s.sid, aid) / "state.json").read_text(encoding="utf-8")
    for w in words:
        assert w not in state_json, w
    if a["route"] == "table":                    # the stage words are still shown, from the answer's details
        assert any(words[0] in st["label"] for st in a["stages"]), a["stages"]


def test_a_follow_up_glued_to_a_written_answer_writes_no_typed_word_to_the_events(site):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, "and what about the platypus rate?")
    assert j["kind"] == "new" and askchat.glued(j["question"]), j
    a = _ask_new(s, aid, j)
    text = (manager.ask_dir(s.sid, a["id"]) / "events.jsonl").read_text(encoding="utf-8")
    for w in ("platypus", "invoice", "follow-up", "Ben"):
        assert w not in text, w
    assert any("platypus" in c["v"] for c in a["understood"])          # shown from the details, as before


def test_the_page_reloads_the_details_on_understood_and_stage_events():
    js = APP_JS.read_text(encoding="utf-8")
    assert "ev.chips" not in js and js.count('["understood", "stage", "timeline", "units"].includes(ev.type)') == 2


# ------------------------------- r1-C2: a follow-up glued to a written answer never searches "follow-up"
def test_a_glued_follow_up_does_not_search_or_show_the_word_follow_up(site):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, "and what about the platypus rate?")
    assert j["question"] == f"{INVOICE} (follow-up: and what about the platypus rate?)", j
    a = _ask_new(s, aid, j)
    plan = _plan(s, a["id"])
    assert "platypus" in plan.extra_terms and not any("follow" in t.lower() for t in plan.extra_terms), plan
    assert not any("follow" in c["v"].lower() for c in a["understood"]), a["understood"]


@pytest.mark.parametrize("question,terms,kept", [
    (f"{INVOICE} (follow-up: and the rate?)", ["follow-up", "rate", "invoice"], ["rate", "invoice"]),
    (f"{INVOICE} (follow-up: and the rate?)", ["Follow up", "followup", "Follow-Ups", "rate"], ["rate"]),
    # typed by the person: searched for
    (f"{INVOICE} (follow-up: and the follow-up email?)", ["follow-up", "invoice"], ["follow-up", "invoice"]),
    ("what did Ben say in his follow-up?", ["follow-up", "Ben"], ["follow-up", "Ben"]),       # not glued
    ("A (follow-up: B) (follow-up: and the rate?)", ["follow-up", "rate"], ["rate"]),         # glued twice
])
def test_search_terms_leave_out_only_the_marker_s_own_word(question, terms, kept):
    assert askchat.search_terms(question, terms) == kept


def test_unglued_is_the_typed_words_without_the_marker():
    assert askchat.unglued(f"{INVOICE} (follow-up: and the rate?)") == f"{INVOICE} and the rate?"
    assert askchat.unglued("emails to selma (in march)") == "emails to selma (in march)"


# --------------------------- r1-C3: "remaining", "the rest of", "else", "others" only for the rows above
REMAINING = ["list all emails we received from ben@contosohealth.test about remaining work",
             "emails from selma about remaining invoices", "emails from ben about the remaining hours"]


@pytest.mark.parametrize("first,kind", [("Everyone in this mailbox", "directory"), (INVOICE, "question")])
@pytest.mark.parametrize("text", REMAINING)
def test_a_whole_question_with_remaining_is_asked_as_typed_with_no_ai(site, first, kind, text):
    s = site()
    aid = s.ask(first, kind=kind).json()["id"]
    s.wait(aid)
    before = len(s.provider.requests)
    j = _type(s, aid, text)
    assert j["kind"] == "new" and j["question"] == text, j          # never glued, never an AI change of the list
    a = _ask_new(s, aid, j)
    assert a["route"] == "mails" and _plan(s, a["id"]).source == "quick", a
    assert s.provider.requests[before:] == []


@pytest.mark.parametrize("text,points", [
    ("list all emails we received from ben@contosohealth.test about remaining work", False),
    ("emails from selma about remaining invoices", False), ("emails from ben about the remaining hours", False),
    ("emails from selma for the rest of 2024", False), ("emails from ben for the rest of the year", False),
    ("the rest of the month", False), ("emails about the rest of the contract", False),
    ("emails from ben in the rest of march", False), ("the restaurant invoice", False),
    ("who else", True), ("what else did they say", True), ("all the others", True), ("everybody else", True),
    ("no one else?", True), ("the rest of these", True), ("the rest of the list", True), ("and the remaining?", True),
    ("the remaining emails", True), ("the rest of the bluepeak contacts", True), ("the other ones", True),
    # r2-C2: "others", "the remaining clients" and "rest of the team" where a person would stand
    ("emails from others", True), ("how many emails did others send", True), ("emails from all others", True),
    ("emails from the remaining clients", True), ("emails from rest of the team", True),
    ("emails to all others", True), ("emails from the other clients", True), ("emails we sent to others", True),
    ("how many emails from others", True), ("emails from selma and others", True), ("what did others say", True),
    ("emails with other people", True), ("emails to the rest of the candidates", True),
    ("emails from anyone other than rhea", False), ("emails from rhea about the other contract", False),
    ("emails about remaining candidates", False), ("emails from selma about the remaining clients budget", False),
    ("emails to other@larkspurtech.test", False), ("emails from rhea and selma", False),
])
def test_rest_remaining_else_and_others_point_back_only_at_the_rows_above(text, points):
    assert bool(askchat.BACK_REFERENCE.search(text)) is points
    if points:
        assert not web._own_question(text)


def test_reading_rest_and_remaining_is_quick_on_long_messages():
    started = time.monotonic()
    askchat.leans("the remaining " + "? " * 4000 + "x")
    askchat.leans("the rest of " * 3000)
    askchat.leans("emails from all of the " * 2000 + "others")
    askchat.leans("from the rest of the " * 2000)
    askchat.leans("others " * 5000)
    assert time.monotonic() - started < 1.0


# ----------------- r2-C2: "others", "the remaining clients", "rest of the team" typed after an answer point back
OTHERS = ["emails from others", "how many emails did others send", "emails from all others",
          "emails from the remaining clients", "emails from rest of the team"]


@pytest.mark.parametrize("first,kind", [(f"list all emails we sent to {RHEA}", "question"),
                                        ("Everyone in this mailbox", "directory")])
@pytest.mark.parametrize("text", OTHERS)
def test_others_typed_after_a_list_go_to_the_ai_with_the_list(site, first, kind, text):
    """Asked alone they gave "No one called others was found in this mailbox" with no AI, or a whole-mailbox
    table PLAN read with no list: the AI reads them with the list."""
    s = site()
    aid = _list(s, first, kind)
    j = _type(s, aid, text)
    assert j["kind"] == "queued", j
    a = _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]
    assert "No one called others" not in json.dumps(a["chat"])


@pytest.mark.parametrize("first", [f"list all emails we sent to {RHEA}", "list all emails"])
@pytest.mark.parametrize("text", ["emails with other people", "the other ones"])
def test_the_follow_up_rules_never_read_others_as_a_word_to_search_for(site, first, text):
    """Once it points back, the follow-up rules read "other" as a word: "List all emails we sent to Rhea that
    mention “other”" (0 emails), with no AI. What is not in the list only the AI reads, with the list."""
    s = site()
    aid = _list(s, first)
    j = _type(s, aid, text)
    assert j["kind"] == "queued", j
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


@pytest.mark.parametrize("text", ["remove others", "only others", "keep the others", "remove the remaining clients",
                                  "drop the rest", "only the other ones", "keep everyone else"])
def test_others_is_never_a_word_rows_are_kept_or_dropped_by(text):
    assert refine.parse_mention(text) is None
    assert refine.parse_mention("remove ben") == {"match": "not_contains", "value": "ben"}


@pytest.mark.parametrize("text", OTHERS)
def test_others_typed_after_a_written_answer_are_read_with_it(site, text):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, text)
    assert j["kind"] == "new" and askchat.glued(j["question"]) and j["question"].startswith(INVOICE), j
    assert askplan.quick_route(j["question"]) is None


# ------------ r2-C1: state.json and the "state" and "done" events hold the searching and nothing-to-read lines
# with counts only; the line naming what was searched for is kept in ask.db and shown by the page and the files
GUIDEWIRE = "list Guidewire placements in 2019"


def _no_word_on_disk(s, aid, word: str) -> None:
    for name in ("events.jsonl", "state.json"):
        text = (manager.ask_dir(s.sid, aid) / name).read_text(encoding="utf-8")
        assert word.lower() not in text.lower(), (name, text)


def _said_with_words(s, aid, word: str) -> dict:
    """The answer's details say the line with its words, in place of the state's line with counts only."""
    a = s.get(aid)
    w = a["label_words"]
    assert w["label"] == a["label"] and word not in a["label"], (w, a["label"])
    assert word in w["text"] and w["text"] == a["empty_label"], w
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        assert st.said(a["label"]) == w["text"]
        # the file says it with its words too, in place of the empty table
        assert w["text"] in [str(b) for b in askexport.document(st, st.current_v()).blocks]
    return a


def test_nothing_left_to_read_holds_no_searched_word_on_disk_and_is_shown_with_it(site):
    s = site()
    aid = s.ask(GUIDEWIRE).json()["id"]
    a = _settled(s, aid)
    assert a["route"] == "table" and a["state"] == "done", a
    assert a["label"] == "3 emails matched, but none was left to read: 1 conversation outside the dates.", a
    _no_word_on_disk(s, aid, "Guidewire")
    a = _said_with_words(s, aid, "Guidewire")
    assert a["empty_label"] == "3 emails mention Guidewire, but none was left to read: 1 conversation outside the " \
                               "dates.", a


def test_nothing_left_to_read_typed_after_a_written_answer_holds_no_typed_word_on_disk(site):
    s = site()
    aid = s.ask(INVOICE).json()["id"]
    s.wait(aid)
    j = _type(s, aid, "and Guidewire placements in 2019?")
    assert j["kind"] == "new" and askchat.glued(j["question"]), j
    a = _ask_new(s, aid, j)
    a = _settled(s, a["id"])
    assert a["route"] == "table", a
    _no_word_on_disk(s, a["id"], "Guidewire")
    _said_with_words(s, a["id"], "Guidewire")


def test_the_searching_line_is_kept_with_its_words_and_said_on_disk_with_counts_only(site):
    s = site()
    aid = s.ask("list Java placements in 2024").json()["id"]
    a = _settled(s, aid)
    assert a["route"] == "table", a
    w = a["label_words"]
    assert w["label"].startswith("Searching… ") and " emails matched · " in w["label"] and "Java" not in w["label"]
    assert w["text"] == w["label"].replace(" emails matched · ", " emails mention Java · "), w
    _no_word_on_disk(s, aid, "Java")


def test_the_lines_without_words_name_no_one_and_nothing_searched_for():
    import types

    from conftest import make_plan
    table_job = types.SimpleNamespace(plan=make_plan(skills=["java"], company="Bluepeak Systems",
                                                     events=["interview"], event_filter_required=True))
    piles = [{"name": "no_company", "label": "conversations mention Java but not Bluepeak Systems", "count": 2},
             {"name": "no_event_words", "label": "conversations mention Java but not interview", "count": 1},
             {"name": "event_not_near", "label": "conversations in the dates with no email about interviews near "
                                                 "them", "count": 4},
             {"name": "mass", "label": "hotlists and mass emails", "count": 1}]
    person = make_plan()
    person.route, person.person = "person", "Rhea Castellan"
    person_job = types.SimpleNamespace(plan=person)
    lines = [askjob._Job.empty_label(table_job, matched=9, piles=piles, words=False),
             askjob._Job.empty_label(table_job, matched=0, words=False),
             askjob._Job.searching_label(table_job, 95, 3, 400, 100, words=False),
             askjob._Job.empty_label(person_job, words=False),
             askjob._Job.searching_label(person_job, 12, 0, 4, 100, words=False)]
    for line in lines:
        for w in ("Java", "java", "Bluepeak", "interview", "Rhea", "Castellan"):
            assert w not in line, (w, line)
    assert lines[0].startswith("9 emails matched, but none was left to read: 2 conversations that do not mention "
                               "the client; 1 conversation that does not mention the event asked about; 4 ")
    assert "1 hotlist or mass email" in lines[0] and "Widen the dates" in lines[0]
    assert lines[1].startswith("No emails matched (subjects, bodies and attachments searched).")
    assert lines[2].startswith("Searching… 95 emails matched · 3 hotlists") and "reading the best 100" in lines[2]
    assert lines[3] == "No conversations with this person were found to read."
    assert lines[4].startswith("Searching… 12 emails with this person")
    # with words, as before
    assert "Rhea Castellan" in askjob._Job.empty_label(person_job)
    assert "mention Java" in askjob._Job.searching_label(table_job, 95, 3, 40, 100)


def test_the_page_shows_the_kept_line_with_its_words_in_place_of_the_state_s():
    js = APP_JS.read_text(encoding="utf-8")
    i = js.index("function askSaid(st, d) {")
    assert "w.label === st.label ? w.text" in js[i:i + 300]
    assert js.count('askFillTime(askSaid(st, d) || ASK_STATE_WORDS[state] || "", st)') == 2
    assert 'askFillTime(st.label || ASK_STATE_WORDS[state]' not in js
    assert "d.found, d.found_v, d.label_words]" in js          # a line kept after the state's is shown at once


# ------------------------ r3-C1: "for x@y" or "with x@y" typed after a list of emails is never the person's timeline
@pytest.mark.parametrize("first", ["emails from rhea in 2024", "how many emails from Rhea in 2024",
                                   f"list all emails we sent to {RHEA}"])
@pytest.mark.parametrize("text", ["for selma@larkspurtech.test", "for selma@larkspurtech.test please",
                                  "with selma@larkspurtech.test", "for ben@contosohealth.test", f"for {RHEA}",
                                  "With Selma@Larkspurtech.test?", "please for selma@larkspurtech.test"])
def test_for_or_with_an_address_after_a_list_of_emails_goes_to_the_ai_with_the_list(site, first, text):
    """"for selma@larkspurtech.test" after "emails from rhea in 2024" opened Selma's timeline (every date, every
    email, 8 AI reads): the list's dates and kind were dropped. The rules do not read it with the list, so the AI
    reads it with the list (and says when it is another question)."""
    s = site()
    aid = _list(s, first)
    assert askplan.quick_route(text) is not None and askplan.quick_route(text).route == "person"
    j = _type(s, aid, text)
    if j["kind"] == "new":
        # "with selma@...": the follow-up rules read it exactly, as this list with Selma (its dates kept)
        assert text.lower().startswith("with"), j
        with AskStore(manager.ask_dir(s.sid, aid)) as st:
            merged = st.chat_entry(j["n"])["plan"]
        assert merged is not None and merged.route == "mails" and "selma@larkspurtech.test" in merged.person.lower(), j
        a = _ask_new(s, aid, j)
        assert a["route"] == "mails" and "emails with Selma Brightman" in json.dumps(a["answer"]), a["answer"]
        if "2024" in first:
            assert "2024-01-01 to 2024-12-31" in j["question"]
        assert not s.provider.requests
        return
    assert j["kind"] == "queued", j
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


@pytest.mark.parametrize("text", ["about selma@larkspurtech.test", "info for selma@larkspurtech.test",
                                  "show me the history with selma@larkspurtech.test", "selma@larkspurtech.test",
                                  "who is selma@larkspurtech.test?"])
def test_a_question_about_the_person_at_an_address_after_a_list_of_emails_is_still_her_timeline(site, text):
    s = site()
    aid = _list(s, "emails from rhea in 2024")
    j = _type(s, aid, text)
    assert j["kind"] == "new" and j["question"] == text, j
    assert askplan.quick_route(j["question"]).route == "person"
    assert not s.provider.requests


@pytest.mark.parametrize("text", ["for selma@larkspurtech.test", "with selma@larkspurtech.test"])
def test_for_an_address_after_a_list_of_people_goes_to_the_ai_with_the_list(site, text):
    """After "everyone in this mailbox" too, "for x@y" is about the answer shown, never Selma's whole timeline
    asked alone: the AI reads it with the list (and says when it is another question)."""
    s = site()
    aid = _list(s, "everyone in this mailbox")
    j = _type(s, aid, text)
    assert j["kind"] == "queued", j
    _settled(s, aid)
    assert [q.purpose for q in s.provider.requests] == ["refine"]


# ------------------- r3-C2: a widened search clears the "none was left to read" line of the search before it
STALE = "none was left to read"


def _empty_then_widened(s, monkeypatch, *script) -> str:
    aid = _list(s, "list Guidewire placements in 2019")
    d = s.get(aid)
    assert d["progress"]["rows"] == 0 and STALE in (d["empty_label"] or ""), d["empty_label"]
    provider = ScriptedProvider(list(script), fallback=s.provider)
    monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(provider))
    j = _type(s, aid, "any dates")
    assert j["kind"] == "local", j
    return aid


def test_a_widened_search_that_runs_out_of_allowance_does_not_say_none_was_left_to_read(site, monkeypatch):
    s = site()
    aid = _empty_then_widened(s, monkeypatch, fake_ai.quota(time.time() + 10 ** 6))
    d = _settled(s, aid)
    assert d["state"] == "partial" and d["progress"]["unread"], (d["state"], d["progress"])
    assert d["empty_label"] is None, d["empty_label"]       # the page then says "No rows in the answer."
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert STALE not in doc


def test_a_widened_search_whose_key_is_refused_does_not_say_none_was_left_to_read(site, monkeypatch):
    s = site()
    aid = _empty_then_widened(s, monkeypatch, *[AuthFailed() for _ in range(4)])
    d = _settled(s, aid)
    assert d["state"] == "failed" and d["empty_label"] is None, (d["state"], d["empty_label"])

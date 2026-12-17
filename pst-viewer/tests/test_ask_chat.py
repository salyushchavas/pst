"""Ask as a chat: lists of emails made without the AI, questions answered in words, the messages typed after an
answer (a change, a file of it, or a question of its own) kept with their replies, and Word and PDF files.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
import io
import json
import time
import zipfile
from datetime import date
from xml.etree import ElementTree

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
import synth  # noqa: E402
from fake_ai import OracleProvider, ScriptedProvider  # noqa: E402
from pstviewer import app as web  # noqa: E402
from pstviewer import askchat, askexport, askjob, askplan, docxdoc, refine  # noqa: E402
from pstviewer.aitypes import AuthFailed, Refused  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

RHEA = "rhea@bluepeak.test"
SELMA = "selma@larkspurtech.test"


def state(ask_dir) -> dict:
    return json.loads((ask_dir / "state.json").read_text())


# ---------------------------------------------------------------------------------------------- reading a message
@pytest.mark.parametrize("text,fmt", [
    ("give me this in csv", "csv"), ("as a PDF please", "pdf"), ("excel", "xlsx"), ("in word", "docx"),
    ("can I get it as a spreadsheet", "xlsx"), ("download docx", "docx"),
])
def test_a_file_of_the_answer_needs_no_question(text, fmt):
    assert askchat.file_only(text) == fmt


@pytest.mark.parametrize("text", ["emails with the word invoice in pdf", "pdf of the emails we sent to rhea",
                                  "only 2024", "how many emails did we send"])
def test_a_message_with_more_than_a_format_is_not_only_a_file(text):
    assert askchat.file_only(text) is None


def test_the_format_a_question_wants():
    assert askchat.wants("how many mails we sent to rhea, list them and make a pdf") == "pdf"
    assert askchat.wants("emails with the word invoice") is None
    assert askchat.wants("put it in an excel sheet") == "xlsx"


def test_a_short_follow_up_is_written_out_with_the_question_before_it():
    before = "list all emails we sent to rhea@bluepeak.test"
    assert askchat.with_context("and in 2023?", before).startswith(before)
    whole = "Every Java placement in 2024 with client and rate"
    assert askchat.with_context(whole, before) == whole
    assert askchat.with_context("what about selma@larkspurtech.test?", before) == \
        "list all emails we sent to selma@larkspurtech.test"
    assert askchat.with_context("and selma@larkspurtech.test in 2023", before) == \
        "list all emails we sent to selma@larkspurtech.test (follow-up: and selma@larkspurtech.test in 2023)"


# ---------------------------------------------------------------------------------------------- lists of emails
def test_a_list_of_sent_emails_needs_no_ai(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, f"how many emails did we send to {RHEA}? list them", None)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done"
    with AskStore(ask_dir) as s:
        plan = s.plan()
        assert plan.route == "mails" and plan.direction == "sent"
        answer = s.get("answer")
        assert answer["text"].startswith("17 emails we sent to")


# ---------------------------------------------------------------------------------------------- answers in words
def test_a_question_that_is_not_a_table_is_answered_in_words(site):
    s = site()
    aid = s.ask("what did Ben say about the invoice?").json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done" and a["route"] == "answer"
    ans = a["answer"]
    assert ans["text"] and ans["convs"] >= 1
    assert ans["parts"] and all(p["src"] for p in ans["parts"])
    assert all(src["item_id"] for p in ans["parts"] for src in p["src"])
    assert [r.purpose for r in s.provider.requests if r.purpose != "plan"] == ["answer"]


# ---------------------------------------------------------------------------------------------- the chat
def _mail_list(s) -> str:
    aid = s.ask(f"list all emails we sent to {RHEA}").json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _v(s, aid) -> int:
    return s.get(aid)["current_v"]


def test_an_open_message_after_a_written_answer_becomes_a_new_question(site):
    s = site()
    aid = s.ask("what did Ben say about the invoice?").json()["id"]
    s.wait(aid)
    r = s.post(aid, "/refine", {"text": "everyone in this mailbox", "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200 and r.json()["kind"] == "new" and r.json()["question"] == "everyone in this mailbox"


def test_chat_text_is_never_in_events_or_state(site):
    s = site()
    aid = _mail_list(s)
    secret = "zebra-quartz-7731"
    for text in (f"hide subject {secret}", f"pdf {secret}", f"what about {secret}"):
        s.post(aid, "/refine", {"text": text, "base_v": _v(s, aid), "open": True})
    time.sleep(0.2)
    ask_dir = manager.ask_dir(s.sid, aid)
    for name in ("events.jsonl", "state.json"):
        f = ask_dir / name
        if f.exists():
            assert secret not in f.read_text()


# ---------------------------------------------------------------------------------------------- word files
def test_a_word_file_is_valid_and_escapes_its_text():
    data = docxdoc.build("Emails <to> Rhea & co", ["Done"], ["Subject", "To"],
                         [["Rate & start <now>", "rhea@bluepeak.test"]], ["Line one\nline two", "Sources: 2"])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "word/document.xml", "_rels/.rels"} <= names
        for n in names:
            if n.endswith(".xml") or n.endswith(".rels"):
                ElementTree.fromstring(z.read(n))
        body = z.read("word/document.xml").decode()
    assert "Rate &amp; start &lt;now&gt;" in body and "Emails &lt;to&gt; Rhea &amp; co" in body


# ---------------------------------------------------------------------------------------------- review fixes
@pytest.mark.parametrize("text,want", [
    ("only people from bluepeak", ("contains", "bluepeak")),
    ("just the ones at larkspurtech.test", ("contains", "larkspurtech.test")),
    ("people from bluepeak only", ("contains", "bluepeak")),
    ("filter to selma", ("contains", "selma")),
    ("keep only the people who work at bluepeak", ("contains", "bluepeak")),
    ("remove the ones from contoso", ("not_contains", "contoso")),
    ("without larkspurtech", ("not_contains", "larkspurtech")),
])
def test_a_word_to_keep_or_drop_rows_by(text, want):
    got = refine.parse_mention(text)
    assert got is not None and (got["match"], got["value"]) == want


@pytest.mark.parametrize("text", ["only them", "remove duplicates", "make a pdf", "sort by date", "what about selma?"])
def test_not_a_word_to_filter_by(text):
    assert refine.parse_mention(text) is None


def _people(s) -> str:
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _settled(s, aid, timeout: float = 30) -> dict:
    """The last chat message, once the AI has answered it."""
    end = time.monotonic() + timeout
    while True:
        e = s.get(aid)["chat"][-1]
        if e["state"] != "working":
            return e
        assert time.monotonic() < end, "typed change still working"
        time.sleep(0.05)


def test_a_question_for_everyone_but_some_is_narrowed_by_the_ai(site):
    s = site()
    everyone = _people(s)
    total = s.table(everyone, tab="answer", offset=0, limit=1)["total"]
    s.provider.refine_ops["everyone except acmetalent"] = [
        {"op": "filter_rows", "column": "company", "match": "not_contains", "value": "acmetalent"}]
    r = s.c.post(s.url("/asks"), json={"request": "everyone except acmetalent", "depth": "deep"}, headers=H)
    assert r.status_code == 201, r.text
    a = s.wait(r.json()["id"])
    assert a["state"] == "done" and a["route"] == "directory", a
    left = s.table(a["id"], tab="answer", offset=0, limit=500)
    assert 0 < left["total"] < total
    assert all("acmetalent" not in str(row["cells"]["company"].get("v") or "") for row in left["rows"])
    assert a["found"] is None and not a["chat"]        # the headline counts the rows the question asked for
    assert [q.purpose for q in s.provider.requests] == ["refine"]


def test_a_question_for_everyone_the_ai_cannot_narrow_says_so(site):
    s = site()
    r = s.c.post(s.url("/asks"), json={"request": "everyone except the grumpy ones", "depth": "deep"}, headers=H)
    a = s.wait(r.json()["id"])
    assert a["state"] == "done" and "could not be narrowed" in (a.get("note") or ""), a


def test_everyone_in_this_mailbox_needs_no_ai(site):
    s = site()
    r = s.c.post(s.url("/asks"), json={"request": "Everyone in this mailbox", "depth": "deep"}, headers=H)
    assert r.json()["state"] == "done", r.text
    assert not s.provider.requests


def test_a_change_left_working_when_the_work_ended_is_closed(site):
    s = site()
    aid = _people(s)
    with AskStore(manager.ask_dir(s.sid, aid)) as a:
        task = a.add_task("refine", [], [], {"text": "x", "base_v": a.current_v()}, -100)
        a.add_chat("only the ones that matter", "", "working", task_id=task)
        with a._tx() as c:
            c.execute("UPDATE chat SET created='2020-01-01T00:00:00Z'")
    (e,) = s.get(aid)["chat"]
    assert e["state"] == "error" and e["reply"].startswith("That change was not made.")
    with AskStore(manager.ask_dir(s.sid, aid)) as a:
        assert a.task(task).status == "failed"


def test_a_change_just_typed_is_not_closed(site):
    s = site()
    aid = _people(s)
    with AskStore(manager.ask_dir(s.sid, aid)) as a:
        task = a.add_task("refine", [], [], {"text": "x", "base_v": a.current_v()}, -100)
        a.add_chat("only the ones that matter", "", "working", task_id=task)
    (e,) = s.get(aid)["chat"]
    assert e["state"] == "working"


@pytest.mark.parametrize("text,direction", [
    ("and the ones she sent us?", "received"), (f"and from {SELMA}?", "received"), ("both ways", "any"),
    ("and the ones that were sent to us?", "received"), ("who wrote to us about the invoice?", "received"),
])
def test_mail_list_follow_ups_keep_what_they_do_not_change(text, direction):
    before = askplan.quick_route(f"list all emails we sent to {RHEA}")
    merged = askplan.mails_follow_up(text, before, stats={})
    assert merged is not None and merged.direction == direction
    assert (SELMA if SELMA in text else RHEA) in merged.person


@pytest.mark.parametrize("text", ["sort by date", "hide subject", "make a pdf", "Every Java placement in 2024"])
def test_not_a_mail_list_follow_up(text):
    assert askplan.mails_follow_up(text, askplan.quick_route(f"list all emails we sent to {RHEA}"), stats={}) is None


def test_many_question_marks_are_read_at_once():
    started = time.monotonic()
    askchat.leans("and " + "?" * 400)
    askchat.with_context("and to x@y.test" + "?" * 400, f"list all emails we sent to {RHEA}")
    assert time.monotonic() - started < 1.0


def test_someone_no_email_mentions_is_not_answered_from_other_emails(indexed_small, ask_runner):
    prov = OracleProvider(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, "What do we know about nobody.here@freemail.test", prov)
    assert code == askjob.EXIT_DONE and state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as s:
        assert s.plan().route == "answer"
        text = s.get("answer")["text"]
    assert text.startswith("I found no emails about nobody.here@freemail.test")
    assert "answer" not in [r.purpose for r in prov.requests]          # nothing unrelated was sent to the AI


def test_an_answer_the_ai_would_not_give_is_not_called_answered(indexed_small, ask_runner):
    oracle = OracleProvider(indexed_small.truth)

    def refuse_answers(req):
        if req.purpose == "answer":
            raise fake_ai.make_error(Refused)
        return oracle.chat(req)

    prov = ScriptedProvider([refuse_answers] * 5, fallback=oracle)
    code, ask_dir = ask_runner(indexed_small, "what did Ben say about the invoice?", prov)
    st = state(ask_dir)
    assert st["state"] == "done" and st["label"].startswith("Not answered")
    with AskStore(ask_dir) as s:
        assert s.get("answer")["failed"] is True


def test_a_file_of_an_unfinished_answer_is_named_partial(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, "what did Ben say about the invoice?",
                               OracleProvider(indexed_small.truth))
    AskStore.write_state(ask_dir, state="reading", label="Searching…")
    with AskStore(ask_dir) as s:
        # the file's name says it is not finished; its pages hold the answer as the chat shows it, no status line
        assert askexport.is_partial(s) and askexport.file_name(s, "pdf").endswith("-partial.pdf")
        txt = askexport.build_txt(s, s.current_v()).decode("utf-8")
    assert "Not finished" not in txt and "still being worked on" not in txt


def test_a_typed_change_is_not_left_working_when_the_key_is_refused(indexed_small, ask_runner):
    oracle = OracleProvider(indexed_small.truth)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, oracle)
    assert state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as s:
        task = s.add_task("refine", [], [], {"text": "rename rate to Pay", "base_v": s.current_v()}, -70)
        s.add_chat("rename rate to Pay", "", "working", task_id=task)
    refused = [fake_ai.make_error(AuthFailed), fake_ai.make_error(AuthFailed)]
    ask_runner(indexed_small, synth.Q_JAVA_2024, ScriptedProvider(refused, fallback=oracle), ask_dir=ask_dir,
               clock=fake_ai.FakeClock())
    assert state(ask_dir)["state"] == "failed"
    with AskStore(ask_dir) as s:
        (e,) = s.chat()
        assert e["state"] == "error" and e["reply"].startswith("That change was not made.")


@pytest.mark.parametrize("text,person,direction", [
    ("did we email Selma?", "Selma", "sent"), ("list the messages Rhea sent", "Rhea", "received"),
    ("show emails rhea sent", "rhea", "received"), ("emails from Bob", "Bob", "received"),
])
def test_who_a_list_of_emails_is_about(text, person, direction):
    plan = askplan.quick_route(text)
    assert plan is not None and plan.route == "mails"
    assert (plan.person, plan.direction) == (person, direction)


@pytest.mark.parametrize("text", ["emails of all recruiters", "vendor emails", "list emails recently sent"])
def test_not_a_list_about_one_person(text):
    plan = askplan.quick_route(text)
    assert plan is None or plan.person is None


def test_between_two_months():
    plan = askplan.quick_route(f"emails we sent to {RHEA} between March and May 2024")
    assert (plan.date_from, plan.date_to) == ("2024-03-01", "2024-05-31")


# ------------------------------------------------------------------------------- follow-ups and first questions
TODAY = date(2026, 12, 12)


def _known(name: str) -> bool:
    return name.casefold() in {"ben", "selma", "rhea"}


@pytest.mark.parametrize("text,want", [
    ("and from ben", ("ben", "received", "2024-03-01", "2024-03-31", [])),
    ("now selma", ("selma", "sent", "2024-03-01", "2024-03-31", [])),
    ("between me and ben", ("ben", "any", "2024-03-01", "2024-03-31", [])),
    ("with invoice", (RHEA, "sent", "2024-03-01", "2024-03-31", ["invoice"])),
    ("the invoice ones", (RHEA, "sent", "2024-03-01", "2024-03-31", ["invoice"])),
    ("before 2024", (RHEA, "sent", None, "2023-12-31", [])),
    ("and in feb?", (RHEA, "sent", "2024-02-01", "2024-02-29", [])),
    ("the year before", (RHEA, "sent", "2023-03-01", "2023-03-31", [])),
    ("last week of march", (RHEA, "sent", "2024-03-25", "2024-03-31", [])),
])
def test_a_follow_up_changes_only_what_it_says(text, want):
    before = askplan.quick_route(f"list all emails we sent to {RHEA} in march 2024", today=TODAY)
    p = askplan.mails_follow_up(text, before, today=TODAY, stats={}, known=_known)
    assert p is not None and (p.person, p.direction, p.date_from, p.date_to, p.extra_terms) == want


@pytest.mark.parametrize("text", ["Every Java placement in 2024", "hide subject", "from invoice", "only march"])
def test_not_a_follow_up_when_the_words_are_not_someone_here(text):
    before = askplan.quick_route(f"list all emails we sent to {RHEA} in march 2024", today=TODAY)
    assert askplan.mails_follow_up(text, before, today=TODAY, stats={}, known=_known) is None


@pytest.mark.parametrize("text,want", [
    ("emails from me to rhea", ("rhea", "sent", None, None)),
    ("emails from rhea newest first", ("rhea", "received", None, None)),
    ("emails between me and rhea", ("rhea", "any", None, None)),
    ("emails to rhea before march 2024", ("rhea", "sent", None, "2024-02-29")),
    ("emails we got last week of march 2024", (None, "received", "2024-03-25", "2024-03-31")),
    ("emails to rhea in the first week of may 2024", ("rhea", "sent", "2024-05-01", "2024-05-07")),
])
def test_a_first_question_for_a_list_of_emails(text, want):
    p = askplan.quick_route(text, today=TODAY)
    assert p is not None and p.route == "mails" and (p.person, p.direction, p.date_from, p.date_to) == want


@pytest.mark.parametrize("text,narrows", [
    ("Everyone in this mailbox", False), ("who is in this mailbox", False), ("list all contacts", False),
    ("all people with their phone numbers", False), ("everyone except acmetalent", True),
    ("everyone who works at bluepeak", True), ("everyone sorted by company", True), ("everyone at bluepeak.test", True),
])
def test_a_question_for_everyone_that_says_which_of_them(text, narrows):
    assert askplan.directory_narrows(text) is narrows


def test_a_question_in_the_plural_finds_emails_in_the_singular(site):
    s = site()
    a = s.wait(s.ask("what did Ben say about the invoices?").json()["id"])
    assert a["state"] == "done" and a["route"] == "answer" and a["answer"]["convs"] >= 1, a


def test_a_file_of_a_stopped_answer_is_named_partial(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, "what did Ben say about the invoice?",
                               OracleProvider(indexed_small.truth))
    AskStore.write_state(ask_dir, state="partial", label="Read 3 of 9 matching conversations. Stopped by you.")
    with AskStore(ask_dir) as s:
        assert askexport.file_name(s, "pdf").endswith("-partial.pdf")      # its name says it is not finished
        txt = askexport.build_txt(s, s.current_v()).decode("utf-8")
    assert "Stopped by you" not in txt and "Not finished" not in txt           # no status line in the file


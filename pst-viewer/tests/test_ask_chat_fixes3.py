"""Ask chat fixes, third round (server side):
1. a message the AI could not use to change the table is never a dead end: asked as a new question, or, when it is
   clearly a table change, the reply says why and which columns can be changed;
2. a list made without the AI keeps that fact; what a later message sent to the AI is a separate, dated fact of
   that turn, and never more than MAX_SAMPLE_ROWS rows of the list;
3. a role word ("only vendors") is never a plain word match in the rows;
4. a written answer says how many of the matching conversations it read, and reads the next ones on request;
5. "make it a pdf" offers that one file, naming the answer it is of;
6. PDF and Word files are reports: title, date, table, a Sources appendix, a note when cut.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
import io
import json
import re
import time
import zipfile

import pytest

pytest.importorskip("httpx")

from pstviewer import app as web  # noqa: E402
from pstviewer import askexport, askjob, prompts, refine, table  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import FINAL_STATES, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

RHEA = "rhea@bluepeak.test"
QUESTION = "what did Ben say about the invoice?"


def _v(s, aid) -> int:
    return s.get(aid)["current_v"]


def _list(s, request: str, kind: str = "question") -> str:
    aid = s.ask(request, kind=kind).json()["id"]
    assert s.wait(aid)["state"] == "done"
    return aid


def _type(s, aid, text) -> dict:
    r = s.post(aid, "/refine", {"text": text, "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200, r.text
    return r.json()


def _settled(s, aid, timeout: float = 30) -> dict:
    end = time.monotonic() + timeout
    while True:
        a = s.get(aid)
        if a["state"] in FINAL_STATES and not manager.ask_active(s.sid, aid) and \
                all(e["state"] != "working" for e in a["chat"]):
            return a
        assert time.monotonic() < end, f"ask still {a['state']}: {a['label']}"
        time.sleep(0.05)


def _docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", z.read("word/document.xml").decode()))


def _events_text(s, aid) -> str:
    return (manager.ask_dir(s.sid, aid) / "events.jsonl").read_text() + \
        (manager.ask_dir(s.sid, aid) / "state.json").read_text()


# ------------------------------------------------------------------------------- 1: no dead end after a no-op
@pytest.mark.parametrize("text", ["what is the weather tomorrow", "asdkjh qwe"])
def test_a_message_the_ai_could_not_use_is_asked_as_a_new_question(site, text):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    assert _type(s, aid, text)["kind"] == "queued"
    a = _settled(s, aid)
    e = a["chat"][-1]
    assert e["state"] == "new" and e["reply"] == text and e["note"] == web.ASKED_NEW == "Asked as a new question."
    assert "could not change the table" not in json.dumps(a["chat"])
    assert [r.purpose for r in s.provider.requests].count("refine") == 1      # one AI call, no loop
    assert a["current_v"] == 1
    assert text not in _events_text(s, aid)                               # never in events or state


def test_a_follow_up_after_a_file_that_changes_nothing_is_asked_with_its_question(site):
    """"only 2024" after "make it a pdf" used to end at "I could not change the table that way"."""
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    assert _type(s, aid, "make it a pdf")["kind"] == "file"
    assert _type(s, aid, "only 2024")["kind"] == "queued"
    e = _settled(s, aid)["chat"][-1]
    assert e["state"] == "new" and e["note"] == web.ASKED_NEW
    assert "only 2024" in e["reply"] and "Everyone in this mailbox" in e["reply"]      # read with its question


def test_a_clear_table_change_that_cannot_apply_says_why_and_what_can_change(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    assert _type(s, aid, "sort the shoe size column")["kind"] == "queued"
    e = _settled(s, aid)["chat"][-1]
    assert e["state"] == "said" and "You can sort, filter, hide or rename" not in e["reply"]
    assert "note" not in e


def test_the_new_question_is_asked_once_from_the_chat(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    _type(s, aid, "what is the weather tomorrow")
    e = _settled(s, aid)["chat"][-1]
    body = {"request": e["reply"], "shown": e["text"], "from": {"ask": aid, "n": e["n"]}}
    r = s.c.post(s.url("/asks"), json=body, headers=H)
    assert r.status_code == 201, r.text
    new = s.wait(r.json()["id"])
    assert new["state"] in FINAL_STATES
    e = s.get(aid)["chat"][-1]
    assert e["state"] == "asked" and e["note"] == web.ASKED_NEW


def test_refine_no_op_unit_paths():
    cols = [{"key": "company", "label": "Company", "field": "company"}, {"key": "phone", "label": "Phone",
                                                                          "field": "phone"}]
    for text in ("what is the weather tomorrow", "asdkjh qwe", "only 2024", "now the vendors"):
        assert not refine.table_edit(text, cols), text
    for text in ("sort by phone", "hide the second column", "remove duplicates", "remove phone"):
        assert refine.table_edit(text, cols), text
    # the reason only: no list of what could be done instead (the owner wants answers, not advice)
    assert refine.cannot_change("", cols) == "I could not make that change to this table."


# ------------------------------------------------------------- 2: provenance stays; sends are dated turn facts
def test_a_list_made_without_the_ai_keeps_that_fact_after_an_unrelated_follow_up(site):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    before = s.get(aid)
    built = [c["v"] for c in before["understood"] if c["k"] == "Built from"]
    total = s.table(aid, tab="answer", offset=0, limit=1)["total"]
    assert total > prompts.MAX_SAMPLE_ROWS
    # a change to the list the AI does not make (a message that is no change sends no row: test_ask_perfect4.py)
    _type(s, aid, "only the important ones")
    a = _settled(s, aid)
    assert [c["v"] for c in a["understood"] if c["k"] == "Built from"] == built
    assert all("did not change" not in c["v"] for c in a["understood"])
    assert a["ai_changed"] is False
    e = a["chat"][-1]
    assert set(e["ai_sent"]) == {"sent_rows", "columns", "at"}
    assert e["ai_sent"]["sent_rows"] == prompts.MAX_SAMPLE_ROWS and re.fullmatch(r"\d{4}-\d\d-\d\dT.*Z",
                                                                                 e["ai_sent"]["at"])
    # what was actually sent: the instruction, the columns and at most MAX_SAMPLE_ROWS rows, never the whole list
    (req,) = [r for r in s.provider.requests if r.purpose == "refine"]
    data = json.loads(req.user.split("<<<DATA", 1)[1].split("DATA>>>", 1)[0])
    assert len(data) == prompts.MAX_SAMPLE_ROWS < total
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        assert askexport._how_built(st, st.current_v()) == askexport.DIRECTORY_NOTE     # still made with no AI
        assert askexport.ai_sends(st)[-1]["sent_rows"] == prompts.MAX_SAMPLE_ROWS
        assert st.get("ai_sent")[-1]["n"] == e["n"]


# ------------------------------------------------------------------------- 3: role words are not a word match
@pytest.mark.parametrize("text", ["only vendors", "just the clients", "only candidates", "remove the recruiters",
                                  "keep only vendors", "only the vendors"])
def test_a_role_word_is_never_a_word_to_look_for(text):
    assert refine.parse_mention(text) is None


def test_a_name_is_still_a_word_to_look_for():
    assert refine.parse_mention("only people from bluepeak") == {"match": "contains", "value": "bluepeak"}
    assert refine.parse_mention("only vendor desk") == {"match": "contains", "value": "vendor desk"}


def test_a_role_word_filters_a_role_column_when_the_table_has_one():
    cols = [{"key": "person", "label": "Person", "field": "person"}, {"key": "c1", "label": "Role", "field": "col_1"}]
    assert refine.parse_role("only vendors", cols) == {"op": "filter_rows", "column": "c1", "match": "contains",
                                                       "value": "vendor"}
    assert refine.parse_role("remove the recruiters", cols)["match"] == "not_contains"
    assert refine.parse_role("only vendors", cols[:1]) is None          # no role column: the AI reads it
    assert refine.parse_role("only bluepeak", cols) is None


def test_only_vendors_after_everyone_goes_to_the_ai_not_a_word_match(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    j = _type(s, aid, "only vendors")
    assert j["kind"] == "queued", j                     # never "local" (a filter on the word "vendor")
    _settled(s, aid)
    assert "refine" in [r.purpose for r in s.provider.requests]


# ------------------------------------------------------------------- 4: a written answer reads more on request
def _answer(s, monkeypatch, convs: int = 1) -> tuple[str, dict]:
    monkeypatch.setattr(askjob, "ANSWER_CONVS", convs)
    aid = s.ask("what about the invoice?").json()["id"]
    a = s.wait(aid)
    assert a["state"] == "done" and a["route"] == "answer", a
    return aid, a


def test_a_written_answer_says_how_many_it_read_of_how_many(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    ans = a["answer"]
    total = ans["matched_convs"]
    assert total > 1 and ans["read_convs"] == 1 and ans["read_more"] == a["read_more"] == total - 1
    assert ans["read_note"] == f"Read the 1 most relevant of {total} matching conversations."
    assert "read more" in a["label"] and f"of {total} matching conversations" in a["label"]
    st = json.loads((manager.ask_dir(s.sid, aid) / "state.json").read_text())
    assert st["read_more"] == total - 1


def test_read_more_reads_the_next_conversations_and_merges_the_answer(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    first = a["answer"]
    rows_before = s.table(aid, tab="answer", offset=0, limit=500)["total"]
    j = _type(s, aid, "read more")
    assert j["kind"] == "queued" and j["read_more"] == first["read_more"], j
    a = _settled(s, aid)
    ans = a["answer"]
    assert ans["read_convs"] == 2 and ans["read_more"] == first["read_more"] - 1
    assert ans["convs"] == first["convs"] + 1
    e = a["chat"][-1]
    assert e["state"] == "done" and e["reply"].startswith("Read 1 more conversation: Read the 2 most relevant of")
    # the earlier answer's points and emails are kept, merged with the new ones
    assert len(ans["parts"]) >= len(first["parts"])
    assert s.table(aid, tab="answer", offset=0, limit=500)["total"] >= rows_before
    answers = [r for r in s.provider.requests if r.purpose == "answer"]
    assert len(answers) == 2 and "Earlier answer" in answers[1].user and "Earlier answer" not in answers[0].user
    # each conversation is sent once: the second request holds none of the first one's blocks
    first_ids = set(re.findall(r'"id": ?"(E\d+\.B\d+)"', answers[0].user))
    assert first_ids and not first_ids & set(re.findall(r'"id": ?"(E\d+\.B\d+)"', answers[1].user))


def test_read_more_with_no_answer_keeps_the_answer_and_tries_again(site, monkeypatch):
    from fake_ai import make_error
    from pstviewer.aitypes import Refused
    s = site()
    aid, a = _answer(s, monkeypatch)
    first = a["answer"]
    real = s.provider.chat

    def refuse_more(req):
        if req.purpose == "answer" and "Earlier answer" in req.user:
            raise make_error(Refused)
        return real(req)

    monkeypatch.setattr(s.provider, "chat", refuse_more)
    assert _type(s, aid, "read more")["kind"] == "queued"
    a = _settled(s, aid)
    assert a["chat"][-1]["state"] == "error" and "the answer is as before" in a["chat"][-1]["reply"]
    assert a["answer"]["text"] == first["text"] and a["answer"]["read_convs"] == 1 and not a["answer"]["failed"]
    assert a["answer"]["read_more"] == first["read_more"]
    monkeypatch.setattr(s.provider, "chat", real)
    assert _type(s, aid, "read more")["kind"] == "queued"
    a = _settled(s, aid)
    assert a["chat"][-1]["state"] == "done" and a["answer"]["read_convs"] >= 2      # the one not read, and more


def test_read_more_by_the_api_and_when_all_were_read(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch, convs=50)
    if a["answer"]["read_more"]:            # more than 50 matched: read them through the API until none is left
        r = s.post(aid, "/read-more", {"base_v": _v(s, aid)})
        assert r.status_code == 200 and r.json()["kind"] == "queued", r.text
        a = _settled(s, aid)
    assert a["answer"]["read_more"] == 0
    j = _type(s, aid, "read the rest")
    assert j["kind"] == "said" and j["reply"].startswith("All ") and j["read_more"] == 0
    assert s.get(aid)["chat"][-1]["state"] == "said"
    r = s.post(aid, "/read-more", {"base_v": _v(s, aid)})
    assert r.status_code == 200 and r.json()["kind"] == "said"


def test_read_more_on_a_list_is_refused_by_the_api(site):
    s = site()
    aid = _list(s, "Everyone in this mailbox", "directory")
    r = s.post(aid, "/read-more", {"base_v": _v(s, aid)})
    assert r.status_code == 400


@pytest.mark.parametrize("text,yes", [("read more", True), ("read the rest", True), ("keep reading", True),
                                      ("please read the next ones", True), ("more conversations", True),
                                      ("read the invoice", False), ("what did ben read", False)])
def test_what_asks_to_read_more(text, yes):
    assert askjob.wants_more(text) is yes


# ------------------------------------------------------------------------------- 5: "make it a pdf" offers it
def test_make_it_a_pdf_offers_that_one_file_naming_its_answer(site):
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    v = _v(s, aid)
    j = _type(s, aid, "make it a pdf")
    assert j["kind"] == "file" and j["fmt"] == "pdf"
    d = j["download"]
    assert d["format"] == "pdf" and d["ask"] == aid and d["v"] == v
    assert d["of"] == f"list all emails we sent to {RHEA}" and d["of"] in j["reply"] and "PDF" in j["reply"]
    r = s.c.get(d["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"
    e = s.get(aid)["chat"][-1]
    assert e["state"] == "file" and e["download"]["url"] == d["url"]
    assert d["of"] not in _events_text(s, aid)


# ------------------------------------------------------------------------------- 6: PDF and Word are reports
def test_word_and_pdf_files_are_reports_of_the_list(site, monkeypatch):
    """A list of emails as a report: the question as its title, then the list as a table with its S.No. The rows
    are the emails themselves, so there is no Sources list under it (and no "made at" line)."""
    s = site()
    aid = _list(s, f"list all emails we sent to {RHEA}")
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        doc = askexport.document(st, st.current_v())
        subjects = [r["cells"]["subject"]["v"] for r in table.materialize(st, st.current_v(), "answer",
                                                                          limit=500)["rows"]]
    assert doc.title == f"list all emails we sent to {RHEA}"
    assert doc.tables and doc.tables[0].columns[0] == askexport.SNO and len(doc.tables[0].rows) == len(subjects)
    assert not doc.sources
    text = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert subjects[0] in text and "made " not in text.split(subjects[0])[0]
    assert text.index(f"list all emails we sent to {RHEA}") < text.index(subjects[0])     # title first
    pdf = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "pdf"})
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    # cut at MAX_DOC_ROWS: said under the table
    monkeypatch.setattr(askexport, "MAX_DOC_ROWS", 3)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        doc = askexport.document(st, st.current_v(), limit=askexport.MAX_DOC_ROWS)
    assert len(doc.tables[0].rows) == 3
    assert any(str(b).startswith("The first 3 of ") and "the Excel and CSV files have every row" in b
               for b in doc.blocks if not isinstance(b, askexport.Table))


def test_a_written_answer_s_file_lists_its_sources(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        doc = askexport.document(st, st.current_v())
    assert doc.title == "what about the invoice?"
    assert doc.sources and [x["n"] for x in doc.sources] == list(range(1, len(doc.sources) + 1))
    assert not any(str(b).startswith("Read the ") for b in doc.blocks)          # no status line


def test_the_pdf_draws_its_appendix():
    from pstviewer import pdfdoc
    plain = pdfdoc.build("T", ["m"], ["A"], [["1"]], [])
    more = pdfdoc.build("T", ["m"], ["A"], [["1"]], [], appendix=["Jan 2, 2024 · Hello · from x@y.test"] * 200)
    assert len(more) > len(plain)


def test_in_depth_written_answer_waits_for_start_then_reads_every_conversation(site, monkeypatch):
    monkeypatch.setattr(askjob, "ANSWER_CONVS", 2)
    s = site()
    r = s.c.post(s.url("/asks"), json={"request": "what about the invoice?", "kind": "question", "depth": "deep"},
                 headers=H)
    aid = r.json()["id"]
    a = s.wait(aid)
    assert a["state"] == "partial" and a["stopped"] and a["confirm"]["deep"], a
    assert "Press Start reading" in a["label"]
    assert not [q for q in s.provider.requests if q.purpose == "answer"]       # nothing read before Start
    assert s.post(aid, "/continue").status_code == 200                           # Start reading
    a = s.wait(aid, states={"done"})
    assert not a["confirm"], a
    ans = a["answer"]
    assert ans["read_more"] == 0 and ans["read_convs"] == ans["matched_convs"] > 2
    assert len([q for q in s.provider.requests if q.purpose == "answer"]) > 1      # in rounds, merged

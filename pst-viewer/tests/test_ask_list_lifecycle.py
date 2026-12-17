"""The life of a list made without the AI (everyone in the mailbox, a list of emails) that the AI then narrows or
changes: "everyone except acmetalent" is never shown done before it is narrowed; the first reply counts and
downloads what the question itself found; "could not be narrowed" stays with the question and its files; and a
change the AI cannot make now (allowance, busy service, refused key, Stop, the session ending) never pauses, cuts
short or fails the finished list. Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider or
ScriptedProvider, never Groq."""
import csv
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
from fake_ai import OracleProvider, ScriptedProvider  # noqa: E402
from pstviewer import askexport, askjob  # noqa: E402
from pstviewer.aitypes import AuthFailed, ProviderUnavailable, TlsFailed  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import FINAL_STATES, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

EVERYONE = "Everyone in this mailbox: 103 people and companies."
NARROWED = "102 of the 103 people and companies in this mailbox."
EXCEPT_ACME = "everyone except acmetalent"
NOT_COLLEAGUES = "the ones who are not colleagues"
NO_ACME = [{"op": "filter_rows", "column": "company", "match": "not_contains", "value": "acmetalent"}]
NO_BLUEPEAK = [{"op": "filter_rows", "column": "company", "match": "not_contains", "value": "bluepeak"}]
STATIC_WORDS = ("Paused", "Not finished", "Read 0 of 0", "Something went wrong", "Starting", "Narrowing")


def state(ask_dir) -> dict:
    return json.loads((Path(ask_dir) / "state.json").read_text())


def _docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", z.read("word/document.xml").decode()))


def _how(ask_dir) -> str | None:
    """How the list shown was made (no AI, changed by the AI, sent to it and not changed): what the chat's "Built
    from" says. (The files no longer carry a How sheet.)"""
    with AskStore(ask_dir) as s:
        return askexport._how_built(s, s.current_v())


def _file_words(ask_dir) -> list[str]:
    """The words a file of the list shows above its table."""
    with AskStore(ask_dir) as s:
        return [str(b) for b in askexport.document(s, s.current_v()).blocks if not isinstance(b, askexport.Table)]


# ---------------------------------------------------------------------------------------------- in the ask child
def _people_list(indexed_small, ask_runner) -> Path:
    """'Everyone in this mailbox', built, with one typed change waiting for the AI."""
    code, ask_dir = ask_runner(indexed_small, "Everyone in this mailbox", None, kind="directory")
    assert code == askjob.EXIT_DONE and state(ask_dir)["state"] == "done"
    with AskStore(ask_dir) as s:
        task = s.add_task("refine", [], [], {"text": NOT_COLLEAGUES, "base_v": s.current_v()}, -100)
        s.add_chat(NOT_COLLEAGUES, "", "working", task_id=task)
    return ask_dir


def _raise(exc):
    def step(req):
        raise exc
    return step


@pytest.mark.parametrize("case,steps,why", [
    ("quota", lambda c: [fake_ai.quota(c() + 600)], "The free AI allowance is used up for now. Type it again later."),
    ("day quota", lambda c: [fake_ai.quota(c() + 3 * 86400)], askjob.WHY_QUOTA),
    ("busy", lambda c: [fake_ai.make_error(ProviderUnavailable)] * 12, "The AI service is busy."),
    ("key refused", lambda c: [fake_ai.make_error(AuthFailed)] * 2, askjob.LABEL_AUTH),
    ("certificate", lambda c: [fake_ai.make_error(TlsFailed)], askjob.LABEL_TLS),
    ("internal", lambda c: [_raise(RuntimeError("boom"))], "Something went wrong."),
])
def test_a_change_the_ai_cannot_make_now_leaves_the_finished_list_done(indexed_small, ask_runner, case, steps, why):
    ask_dir = _people_list(indexed_small, ask_runner)
    clock = fake_ai.FakeClock()
    oracle = OracleProvider(indexed_small.truth, refine_ops={NOT_COLLEAGUES: NO_ACME})
    code, _ = ask_runner(indexed_small, "Everyone in this mailbox", ScriptedProvider(steps(clock), fallback=oracle),
                         ask_dir=ask_dir, clock=clock)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE
    assert st["state"] == "done" and st["label"] == EVERYONE and st["rows"] == 103, st
    assert not st.get("resume_at") and not st.get("narrowing")
    # a refused key or certificate: the Manager switches Ask off, the list stays done
    assert st.get("error") == {"key refused": "auth", "certificate": "tls"}.get(case), st
    with AskStore(ask_dir) as s:
        (e,) = s.chat()
        assert e["state"] == "error" and e["reply"].startswith("That change was not made.") and why in e["reply"], e
        assert not s.tasks(status="pending") and not s.tasks(status="running")
        assert not askexport.is_partial(s)
        assert "-partial" not in askexport.file_name(s, "docx")


@pytest.mark.parametrize("flag,why", [("stop", askjob.WHY_STOPPED), ("deadline", askjob.WHY_DEADLINE)])
def test_stop_or_the_session_ending_closes_the_change_not_the_list(indexed_small, ask_runner, flag, why):
    ask_dir = _people_list(indexed_small, ask_runner)
    clock = fake_ai.FakeClock()
    if flag == "stop":
        (ask_dir / "stop.flag").touch()
    deadline = clock() - 1 if flag == "deadline" else None
    code, _ = ask_runner(indexed_small, "Everyone in this mailbox", OracleProvider(indexed_small.truth),
                         ask_dir=ask_dir, clock=clock, deadline=deadline)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done" and st["label"] == EVERYONE, st
    assert not (ask_dir / "stop.flag").exists()
    with AskStore(ask_dir) as s:
        (e,) = s.chat()
        assert e["state"] == "error" and why in e["reply"]
        assert not s.get("stopped")          # a finished list offers no "Continue reading"


def test_a_list_run_again_with_nothing_to_do_ends_done_with_its_own_label(indexed_small, ask_runner):
    """Continue (or any rerun) of a list with no change waiting: done, never left "queued" (then failed)."""
    code, ask_dir = ask_runner(indexed_small, "Everyone in this mailbox", None, kind="directory")
    AskStore.write_state(ask_dir, state="queued", label="Starting…")
    with AskStore(ask_dir) as s:
        s.put("stopped", True)
    code, _ = ask_runner(indexed_small, "Everyone in this mailbox", OracleProvider(indexed_small.truth),
                         ask_dir=ask_dir)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done" and st["label"] == EVERYONE, st
    with AskStore(ask_dir) as s:
        assert not s.get("stopped")


@pytest.mark.parametrize("case,steps,why", [
    ("day quota", lambda c: [fake_ai.quota(c() + 3 * 86400)], askjob.WHY_QUOTA),
    ("key refused", lambda c: [fake_ai.make_error(AuthFailed)] * 2, askjob.LABEL_AUTH),
])
def test_a_narrowing_that_cannot_be_made_lists_everyone_and_says_why(indexed_small, ask_runner, case, steps, why):
    clock = fake_ai.FakeClock()
    oracle = OracleProvider(indexed_small.truth, refine_ops={EXCEPT_ACME: NO_ACME})
    code, ask_dir = ask_runner(indexed_small, EXCEPT_ACME, ScriptedProvider(steps(clock), fallback=oracle),
                               clock=clock)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done" and st["label"] == EVERYONE, st
    assert st["note"] == f"{askjob.NOTE_NOT_NARROWED} {why}" and not st.get("narrowing")
    with AskStore(ask_dir) as s:
        assert s.get("not_narrowed") == {"why": why}
        assert askexport.not_narrowed(s) == st["note"]
    words = " ".join(_file_words(ask_dir))
    assert askjob.FILE_NOT_NARROWED in words and why in words          # the file says so above the list


def test_a_narrowing_paused_by_the_allowance_narrows_when_it_returns(indexed_small, ask_runner):
    clock = fake_ai.FakeClock()
    oracle = OracleProvider(indexed_small.truth, refine_ops={EXCEPT_ACME: NO_ACME})
    provider = ScriptedProvider([fake_ai.quota(clock() + 120)], fallback=oracle)
    code, ask_dir = ask_runner(indexed_small, EXCEPT_ACME, provider, clock=clock)
    st = state(ask_dir)
    assert code == askjob.EXIT_PAUSED and st["state"] == "paused" and st["narrowing"] is True, st
    assert "results so far are below" not in st["label"]      # nothing is shown below until it is narrowed
    clock.advance(130)
    code, _ = ask_runner(indexed_small, EXCEPT_ACME, provider, ask_dir=ask_dir, clock=clock)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done", st
    assert st["label"] == NARROWED and st["rows"] == 102 and not st.get("note") and not st.get("narrowing")
    assert not any(w in st["label"] for w in STATIC_WORDS)
    with AskStore(ask_dir) as s:
        assert s.get("found_v") == s.current_v() == 2 and s.get("not_narrowed") is None


def test_a_narrowing_made_only_in_part_says_so(indexed_small, ask_runner):
    """The AI's answer had a part a list cannot take (a column read from the emails): the list is narrowed by
    the rest, and never shown as if all of the question was done."""
    visa = {"op": "add_field", "field": "col_1", "label": "Visa status"}
    oracle = OracleProvider(indexed_small.truth, refine_ops={EXCEPT_ACME: [*NO_ACME, visa]})
    code, ask_dir = ask_runner(indexed_small, EXCEPT_ACME, oracle)
    st = state(ask_dir)
    assert code == askjob.EXIT_DONE and st["state"] == "done" and st["label"] == NARROWED, st
    assert st["note"] == askjob.NOTE_NARROWED_IN_PART
    with AskStore(ask_dir) as s:
        assert s.get("found_v") == s.current_v() == 2
    assert askjob.NOTE_NARROWED_IN_PART in _file_words(ask_dir)


# ---------------------------------------------------------------------------------------------- through the app
def _wait(s, aid, timeout: float = 30) -> dict:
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
    r = s.c.post(s.url("/asks"), json={"request": EXCEPT_ACME}, headers=H)
    assert r.status_code == 201, r.text
    a = _wait(s, r.json()["id"])
    assert a["state"] == "done" and a["route"] == "directory" and a["kind"] == "question", a
    return a["id"], a


def _csv_rows(s, aid, v: int) -> list[list[str]]:
    r = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "csv", "v": v})
    assert r.status_code == 200
    return list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))[1:]


def test_everyone_except_is_not_shown_done_until_the_ai_has_narrowed_it(site):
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
        a = s.get(aid)
        # the browser keeps checking a state that is not final; nothing of everyone is offered as the answer
        assert a["state"] not in FINAL_STATES and a["label"] == askjob.LABEL_NARROWING, a
        assert a["progress"]["narrowing"] is True and a["partial"] is True
        events = s.c.get(s.url(f"/asks/{aid}/events"), params={"after": 0}).json()
        assert events["state"]["state"] not in FINAL_STATES
        assert not [e for e in events["events"] if e["type"] == "done"]
    finally:
        release.set()
    a = _wait(s, aid)
    assert a["state"] == "done" and a["label"] == NARROWED and a["progress"]["rows"] == 102, a
    assert not a["progress"]["narrowing"] and a["found"] is None and a["found_v"] == a["current_v"] == 2
    assert s.table(aid, tab="answer", offset=0, limit=1)["total"] == 102


def test_the_first_reply_counts_and_downloads_what_the_question_found(site):
    s = site()
    aid, a = _narrowed(s)
    assert a["found"] is None and a["found_v"] == 2
    # a file of the answer, or a reply that changed nothing, leaves the first reply as it is
    r = s.post(aid, "/refine", {"text": "as excel", "base_v": a["current_v"], "open": True})
    assert r.json()["kind"] == "file", r.text
    s.provider.refine_ops.pop(NOT_COLLEAGUES, None)
    r = s.post(aid, "/refine", {"text": "the ones who were in the zephyrine talks", "base_v": a["current_v"],
                                "open": True})
    assert r.json()["kind"] == "queued", r.text
    a = _wait(s, aid)
    # the AI changed nothing: asked as a new question, never a dead end (test_ask_chat_fixes3)
    assert [e["state"] for e in a["chat"]] == ["file", "new"], a["chat"]
    assert a["found"] is None and a["current_v"] == 2
    # a change typed after it: the first reply still says, and downloads, the 102 the question found
    r = s.post(aid, "/refine", {"text": "leave out the bluepeak ones", "base_v": a["current_v"], "open": True})
    assert r.json()["kind"] == "local", r.text
    a = s.get(aid)
    assert a["current_v"] == 3 and a["found"] == 102 and a["found_v"] == 2, a
    first = _csv_rows(s, aid, a["found_v"])
    assert len(first) == 102 and not [row for row in first if "acmetalent" in ",".join(row)]
    assert len(_csv_rows(s, aid, a["current_v"])) == s.table(aid, tab="answer", offset=0, limit=1)["total"] < 102


def test_a_list_asked_as_a_question_keeps_its_label_while_the_ai_changes_it(site):
    s = site()
    aid, a = _narrowed(s)
    assert a["label"] == NARROWED
    s.provider.refine_ops["the ones who are not vendors"] = NO_BLUEPEAK
    oracle_chat, release, asked = s.provider.chat, threading.Event(), threading.Event()

    def chat(req):
        if req.purpose == "refine":
            asked.set()
            assert release.wait(20)
        return oracle_chat(req)

    s.provider.chat = chat
    r = s.post(aid, "/refine", {"text": "the ones who are not vendors", "base_v": a["current_v"], "open": True})
    assert r.json()["kind"] == "queued", r.text
    try:
        assert asked.wait(20)
        a = s.get(aid)
        assert a["state"] == "done" and a["label"] == NARROWED, a        # never "Starting…" or "Waiting"
    finally:
        release.set()
    a = _wait(s, aid)
    assert a["state"] == "done" and a["label"] == NARROWED and a["chat"][-1]["state"] == "done", a
    assert a["progress"]["rows"] == s.table(aid, tab="answer", offset=0, limit=1)["total"] < 102
    listed = {x["id"]: x for x in s.c.get(s.url("/ask/status")).json()["asks"]}
    assert listed[aid]["label"] == NARROWED


def test_could_not_be_narrowed_stays_with_the_question_and_its_files(site):
    s = site()
    r = s.c.post(s.url("/asks"), json={"request": "everyone except the grumpy ones"}, headers=H)
    aid = r.json()["id"]
    a = _wait(s, aid)
    assert a["state"] == "done" and a["not_narrowed"] == askjob.NOTE_NOT_NARROWED, a
    ask_dir = manager.ask_dir(s.sid, aid)
    with AskStore(ask_dir) as st:
        assert st.get("not_narrowed") == {"why": ""}          # kept in ask.db, not only in state.json
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert askjob.FILE_NOT_NARROWED in doc
    assert askjob.FILE_NOT_NARROWED in _file_words(ask_dir)
    # a change the AI makes later keeps it (state.json's note is rewritten by every round)
    s.provider.refine_ops[NOT_COLLEAGUES] = NO_ACME
    r = s.post(aid, "/refine", {"text": NOT_COLLEAGUES, "base_v": a["current_v"], "open": True})
    assert r.json()["kind"] == "queued", r.text
    a = _wait(s, aid)
    assert a["chat"][-1]["state"] == "done" and a["state"] == "done"
    assert a["not_narrowed"] == askjob.NOTE_NOT_NARROWED and a["note"] == askjob.NOTE_NOT_NARROWED, a
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert askjob.FILE_NOT_NARROWED in doc and "Changed after it was found" not in doc   # the list, no history


def test_files_of_a_list_the_ai_narrowed_or_changed_do_not_say_no_ai(site):
    s = site()
    aid, a = _narrowed(s)
    assert _how(manager.ask_dir(s.sid, aid)) == askexport.AI_CHANGED_NOTE
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        chips = askexport.understood(st)
    assert any(c["v"].endswith(", then changed by the AI") for c in chips if c["k"] == "Built from")
    # the file is the narrowed list: no "no AI", and none of how it was made (tokens, notes)
    doc = _docx_text(s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).content)
    assert "no AI" not in doc and "Tokens" not in doc and "Changed after it was found" not in doc
    assert "no AI" not in json.dumps(a["understood"])
    # a list nobody changed still says so
    everyone = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    assert _how(manager.ask_dir(s.sid, everyone)) == askexport.DIRECTORY_NOTE


def test_a_refused_key_during_a_change_switches_ask_off_but_keeps_the_list(site, monkeypatch):
    s = site()
    monkeypatch.setattr(manager, "ai_broken", None)           # put back after the test
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    a = _wait(s, aid)
    oracle_chat = s.provider.chat

    def chat(req):
        if req.purpose == "refine":
            raise fake_ai.make_error(AuthFailed)
        return oracle_chat(req)

    s.provider.chat = chat
    r = s.post(aid, "/refine", {"text": NOT_COLLEAGUES, "base_v": a["current_v"], "open": True})
    assert r.json()["kind"] == "queued", r.text
    a = _wait(s, aid)
    assert a["state"] == "done" and a["label"] == EVERYONE and a["partial"] is False, a
    assert a["chat"][-1]["state"] == "error" and askjob.LABEL_AUTH in a["chat"][-1]["reply"]
    end = time.monotonic() + 10
    while manager.ai_broken is None and time.monotonic() < end:
        time.sleep(0.05)
    assert manager.ai_broken == "auth"
    name = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "docx"}).headers["content-disposition"]
    assert "-partial" not in name


def test_stop_on_a_narrowing_waiting_for_the_allowance_keeps_everyone_and_says_so(site, monkeypatch):
    s = site()
    s.provider.refine_ops[EXCEPT_ACME] = NO_ACME
    provider = ScriptedProvider([fake_ai.quota(time.time() + 3600)], fallback=s.provider)
    monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(provider))
    aid = s.c.post(s.url("/asks"), json={"request": EXCEPT_ACME}, headers=H).json()["id"]
    end = time.monotonic() + 20
    while not (s.get(aid)["state"] == "paused" and manager.sessions[s.sid].ask_running != aid):
        assert time.monotonic() < end       # paused, and its child has ended (it waits in the queue)
        time.sleep(0.05)
    r = s.post(aid, "/stop")
    assert r.status_code == 200 and r.json()["state"] == "done", r.text
    a = _wait(s, aid)
    assert a["state"] == "done" and a["label"] == EVERYONE and not a["stopped"], a
    assert a["not_narrowed"] == f"{askjob.NOTE_NOT_NARROWED} {askjob.WHY_STOPPED}"
    assert s.post(aid, "/continue").status_code == 409            # nothing to continue: the list is finished
    assert s.get(aid)["state"] == "done"


# ---------------------------------------------------------------------------------------------- the page
APP_JS = Path(askjob.__file__).with_name("static") / "app.js"


def test_the_page_uses_what_the_question_found_and_keeps_the_not_narrowed_line():
    js = APP_JS.read_text(encoding="utf-8")
    # the first reply's files: the version the question found (its own narrowing included), never a fixed 1
    assert "const firstV = d.found !== null && d.found !== undefined ? (d.found_v || 1) : null;" in js
    # "could not be narrowed" comes from the question (kept after later changes), not from state.json's note
    assert "if (d.not_narrowed) out.push(" in js
    # while narrowing, neither everyone's rows nor its files are shown as the answer
    assert "!st.narrowing) out.push(...this.previewNodes(info, \"Found so far\"))" in js
    assert "(final || !st.narrowing)" in js
    # no Stop for a list on the table page either
    assert "el.stop.hidden = final || ASK_STATIC.has(d.kind) || ASK_STATIC.has(d.route);" in js

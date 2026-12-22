"""Stage 6 verifier fixes (F1-F6), each with the case that showed it. Scripted AI only (never Groq).

- F1 a read_all stopped partway (or with batches that could not be read) says what it read and what it did not, is
  not kept as a finished step, and a resumed ask reads only the rest.
- F2 a second read_all with another instruction in the same ask reads the attachments again.
- F3 pstviewer.askwork imports first, on its own.
- F4 a marker line inside a code block names no block.
- F5 a tool's error logs its type only (no traceback with the dataset's values) unless debugging.
- F6 a Python run reused from the calculation log makes its charts again for the new ask."""

from __future__ import annotations

import logging
import re
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

import fake_ai
from pstviewer import agentadapters, askagent, askreadall, askwork, config, indexdb
from pstviewer.aitypes import BadOutput
from pstviewer.askstore import AskStore
from test_ask_agent_v2 import Script, _ask, _paid

pytestmark = pytest.mark.agent

PER_BATCH = 40


@pytest.fixture()
def session(session_copy, indexed_small, monkeypatch):
    _paid(monkeypatch)
    return session_copy(indexed_small)


def _small_batches(monkeypatch):
    monkeypatch.setattr(askreadall, "_pack", lambda us, r, c: [us[i:i + PER_BATCH] for i in range(0, len(us), PER_BATCH)])


def _scope(session):
    conn = indexdb.open_mail(session.dir)
    box = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))
    where, wargs, _ = box._where("")
    return conn, box, askreadall.scope(conn, where, wargs, attachments=True, cpt=box.cpt, room_tokens=40_000)


# ---------------------------------------------------------------------------------------------- F1
def test_a_stopped_read_all_says_what_it_did_not_read_and_continue_reads_only_the_rest(session, monkeypatch):
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 50_000_000)
    _small_batches(monkeypatch)
    _, _, sc = _scope(session)
    total = len(sc.packed)
    assert total >= 4
    aid = ("a" + secrets.token_hex(8))[:16]
    ask_dir = session.dir / "asks" / aid
    state = {"run": 1, "sent": {1: [], 2: []}, "atts": {1: 0, 2: 0}}

    def chat(req):
        if req.schema_name == "read_all":
            ids = [int(x) for x in re.findall(r"(?m)^#(\d+) \|", req.user)]
            state["sent"][state["run"]].append(ids[0])
            state["atts"][state["run"]] += len(re.findall(r"(?m)^Attachment ", req.user))
            if state["run"] == 1 and len(state["sent"][1]) == 2:
                (ask_dir / "stop.flag").write_text("1")         # Stop pressed while batch 2 is read
            return fake_ai.chat_result({"notes": [{"text": f"batch fact {ids[0]}", "ids": ids[:1]}]}, req)
        if "Read " in req.user:
            return fake_ai.chat_result({"content": "Here is every rate."}, req)
        return fake_ai.chat_result({"step": "read_all", "query": "", "instruction": "list every rate"}, req)

    prov = Script()
    prov.chat = chat
    _, _, _, steps = _ask(session, "every rate", prov, aid=aid)
    assert len(state["sent"][1]) == 2
    step = steps[-1]
    assert step["action"]["tool"] == "read_all" and step.get("partial") == "stopped"
    read = sum(len(b) for b in sc.packed[:2])
    files = sum(len(u.blobs) for b in sc.packed[:2] for u in b)
    res = step["result"]
    assert res.startswith(f"Read {read:,} of {len(sc.units):,} emails and {files:,} of {sc.n_files:,} attachments "
                          f"in 2 of {total:,} batches.")
    assert f"Stopped before the other {total - 2:,} batches were read." in res
    assert f"NOT READ: {len(sc.units) - read:,} emails and {sc.n_files - files:,} attachments." in res
    with AskStore(ask_dir) as st:
        assert st.get("stopped")
        st.put("stopped", False)
        st.put("confirmed", True)
        st.release_held()
    (ask_dir / "stop.flag").unlink(missing_ok=True)
    state["run"] = 2
    _, _, answer, steps2 = _ask(session, "every rate", prov, aid=aid)
    # only the batches not read before were sent, each attachment once over both runs
    assert len(state["sent"][2]) == total - 2 and not set(state["sent"][1]) & set(state["sent"][2])
    assert state["atts"][1] + state["atts"][2] == sc.n_files
    ra = [s for s in steps2 if s["action"]["tool"] == "read_all"]
    assert len(ra) == 1 and not ra[0].get("partial")
    assert ra[0]["result"].startswith(f"Read {len(sc.units):,} emails and {sc.n_files:,} attachments in {total:,} "
                                      "batches (2 from notes saved before).")
    assert "NOT READ" not in ra[0]["result"] and answer["text"] == "Here is every rate."


def test_batches_that_could_not_be_read_are_not_counted_as_read(session, monkeypatch):
    _small_batches(monkeypatch)
    conn, box, sc = _scope(session)
    total = len(sc.packed)
    seen = []

    def call(req):
        seen.append(req)
        if len(seen) == 2:
            raise BadOutput("bad")
        ids = [int(x) for x in re.findall(r"(?m)^#(\d+) \|", req.user)]
        return fake_ai.chat_result({"notes": [{"text": "a fact", "ids": ids[:1]}]}, req)

    out = askreadall.run(conn, sc, instruction="list every start date", call=call, mask=lambda t: t,
                         session_dir=session.dir, chat="", ask="a1", cpt=box.cpt, room_tokens=40_000,
                         result_chars=200_000)
    bad = sc.packed[1]
    assert out.failed == 1 and out.batches == total - 1 and out.partial and not out.stopped
    assert out.emails == len(sc.units) - len(bad) and out.failed_emails == len(bad)
    head = askwork.read_all_head(out)
    assert head.startswith(f"Read {out.emails:,} of {len(sc.units):,} emails") and "could not be read" in head
    assert f"NOT READ: {len(bad):,} emails" in head
    # the batches read are saved: what is left to read costs only the failed batch
    done = askreadall.saved_batches(sc, instruction="list every start date", session_dir=session.dir,
                                    room_tokens=40_000, cpt=box.cpt)
    assert done == set(range(total)) - {1}
    est_all, est_left = askreadall.estimate(sc), askreadall.estimate(sc, done=done)
    assert est_left["tokens"] < est_all["tokens"] and est_left["batches"] == est_all["batches"] - (total - 1)


# ---------------------------------------------------------------------------------------------- F2
def test_a_second_instruction_in_the_same_ask_reads_the_attachments_again(session, monkeypatch):
    monkeypatch.setattr(config, "AGENT_AUTO_TOKENS", 50_000_000)
    per_call: list[int] = []
    calls = {"n": 0}

    def chat(req):
        if req.schema_name == "read_all":
            per_call[-1] += len(re.findall(r"(?m)^Attachment ", req.user))
            return fake_ai.chat_result({"notes": []}, req)
        calls["n"] += 1
        if calls["n"] <= 2:
            per_call.append(0)
            what = "list every rate" if calls["n"] == 1 else "list every start date"
            return fake_ai.chat_result({"step": "read_all", "query": "", "instruction": what}, req)
        return fake_ai.chat_result({"content": "done"}, req)

    prov = Script()
    prov.chat = chat
    _, _, _, steps = _ask(session, "rates and start dates", prov)
    _, _, sc = _scope(session)
    assert per_call == [sc.n_files, sc.n_files] and sc.n_files > 0
    heads = [s["result"].split("\n")[0] for s in steps if s["action"]["tool"] == "read_all"]
    assert len(heads) == 2 and all(f"and {sc.n_files:,} attachments" in h for h in heads)


# ---------------------------------------------------------------------------------------------- F3
def test_askwork_imports_first_on_its_own():
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-c", "import pstviewer.askwork as w; print(len(w.TOOLS))"], cwd=root,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == str(len(askwork.TOOLS))


# ---------------------------------------------------------------------------------------------- F4
def test_a_marker_inside_a_code_block_names_no_block():
    text = ("[[table:a]]\n```\n[[table:b]]\n```\n  [[chart:c1]]  \n~~~~\n[[file:f1]]\n~~~\n[[file:f2]]\n~~~~\n"
            "````python\n[[table:c]]\n```\n[[table:d]]\n````\n[[file:f3]]")
    assert askwork.markers(text) == [("table", "a"), ("chart", "c1"), ("file", "f3")]
    # an inline ``` on a line of its own text does not open a block
    assert askwork.markers("use ```x``` here\n[[table:a]]") == [("table", "a")]


# ---------------------------------------------------------------------------------------------- F5
def test_a_tool_error_logs_its_type_only(session, monkeypatch, caplog):
    def boom(self, args):
        raise KeyError("Rhea Castellan 4111-1111")

    monkeypatch.setattr(askwork.AgentWork, "t_unread", boom)
    prov = Script({"step": "unread"}, {"content": "Nothing."})
    with caplog.at_level(logging.INFO, logger="pstviewer"):
        _, _, _, steps = _ask(session, "what could not be read?", prov)
    assert steps[0]["result"].startswith("That call could not be run")
    recs = [r for r in caplog.records if r.name == "pstviewer.askwork" and "failed" in r.getMessage()]
    assert recs and not any(r.exc_info for r in recs)
    assert "Rhea" not in caplog.text and "4111" not in caplog.text


# ---------------------------------------------------------------------------------------------- F6
def test_a_reused_python_run_makes_its_charts_again(session, monkeypatch):
    class Info:
        def __init__(self, name):
            self.name = name

    class Res:
        ok, seconds, status_lost, error = True, 0.1, False, ""

        def text(self, mask=None):
            return mask("two rows")

        def close(self):
            pass

    runs = []

    def save_results(ws, res, *, code, inputs, ask):
        with ws.create("stats", ["k", "v"], made_by={"tool": "python"}) as w:
            w.add(["a", 1])
            w.add(["b", 2])
            w.close()
        return [Info("stats")], [{"type": "column", "x": "k", "y": "v", "source": "stats", "title": "By k"}]

    fake = type("Sandbox", (), {})()
    fake.available = lambda: (True, "")
    fake.inputs_from = lambda ws, names: []
    fake.Limits = lambda seconds: {"seconds": seconds}
    fake.run = lambda code, tables, limits, **kw: runs.append(code) or Res()
    fake.save_results = save_results
    monkeypatch.setattr(agentadapters, "load_sandbox", lambda: fake)
    call = {"step": "python", "code": "make the stats", "inputs": []}
    _, ask1, answer1, _ = _ask(session, "the stats with a chart", Script(call, {"content": "[[chart:c1]]"}))
    assert answer1["blocks"]["charts"]["c1"]["type"] == "column" and len(runs) == 1
    _, _, answer2, steps2 = _ask(session, "the stats with a chart again",
                                 Script(call, {"content": "Again:\n[[chart:c1]]"}), earlier=ask1.name)
    assert len(runs) == 1                                   # not run again: reused from the calculation log
    assert "run before" in steps2[0]["result"] and "[[chart:c1]]" in steps2[0]["result"]
    assert answer2["blocks"]["charts"]["c1"]["type"] == "column"
    assert answer2["blocks"]["charts"]["c1"]["source"] == "stats"

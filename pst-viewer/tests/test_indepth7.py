"""In depth reads everything it says it read (made-up mailboxes and words only):

- every part of a long conversation is stored and sent; parts that do not fit a round wait (unread) for the next
  round, on the free and the paid sizes;
- a round cut off (OutputTruncated) loses nothing: the parts dropped from it are sent in a later round, and parts
  the AI service gave no answer for are sent again, up to MAX_PART_TRIES times each;
- conversations are counted as a set (never "160 of 142"), and the labels say exactly what was read ("Read N of
  M parts" while anything is left, never a complete label then);
- a Stop keeps the parts not read, and Continue reads them;
- the AI's answer is kept whole: never cut to 1,500 characters or 8 points, its line breaks and indents kept;
- the cost shown before Start is for what is sent;
- Moderate still reads only the first parts of a long conversation, on purpose.
"""
import json
import shutil
import sqlite3

import pytest

import fake_ai
from conftest import run_ask
from fake_ai import OracleProvider, make_error
from pstviewer import askjob, funnel, indexdb, prompts, store, units
from pstviewer.aitypes import OutputTruncated
from pstviewer.askstore import AskStore, Plan
from pstviewer.mask import Masker

WORD = "zephyrine"          # a made-up word only the last section of the long attachment holds
Q = f"What did the emails say about {WORD}?"


# ---------------------------------------------------------------------------------------------- the mailbox
@pytest.fixture()
def long_box(indexed_small, session_copy):
    """A copy of the small mailbox where one email's attachment is about 60,000 characters of made-up text, with
    WORD only in its last section: that conversation is many parts long."""
    box = session_copy(indexed_small)
    ix = sqlite3.connect(box.dir / "index" / "index.db")
    blob = ix.execute("SELECT blob FROM att_text WHERE status='ok' ORDER BY length(text) DESC LIMIT 1").fetchone()[0]
    words = ("The statement of work covers onboarding milestones, laptop shipment, timesheet approvals and invoice "
             "schedules for the Lumenfield program. ")
    text = "\n".join(f"Section {i}. " + words * 3 for i in range(1, 140))[:58_000]
    text += f"\nSection 140. The {WORD} clause closes the program on the last day of the term."
    ix.execute("UPDATE att_text SET text=? WHERE blob=?", (text, blob))
    ix.commit()
    ix.close()
    mail = sqlite3.connect(box.dir / "mail.db")
    item = mail.execute("SELECT item_id FROM attachments WHERE blob=? LIMIT 1", (blob,)).fetchone()[0]
    mail.close()
    box.long_item = item
    return box


def _conn(box):
    conn = store.connect(box.dir / "mail.db", readonly=True)
    indexdb.attach(conn, box.dir)
    return conn


def _long_conv(box) -> str:
    conn = _conn(box)
    try:
        return conn.execute("SELECT conv FROM ix.item_flags WHERE item_id=?", (box.long_item,)).fetchone()[0]
    finally:
        conn.close()


def _all_convs(box) -> set:
    conn = _conn(box)
    try:
        return {r.conv for r in funnel.all_conversations(conn)}
    finally:
        conn.close()


class Rec(OracleProvider):
    """The oracle, recording the units of every answer request; `fail(n, ids, req)` may cut a reply off."""

    def __init__(self, truth, fail=None, on_answer=None):
        super().__init__(truth)
        self.sent: list[list[str]] = []
        self.users: list[str] = []
        self.fail = fail
        self.on_answer = on_answer

    def chat(self, req):
        if req.purpose == "answer":
            data = json.loads((fake_ai.between(req.user, "<<<DATA", "DATA>>>") or "{}").strip())
            ids = [u["unit"] for u in data.get("units") or []]
            self.sent.append(ids)
            self.users.append(req.user)
            if self.on_answer is not None:
                self.on_answer(len(self.sent), ids, req)
            if self.fail is not None and self.fail(len(self.sent), ids, req):
                raise make_error(OutputTruncated, "cut off")
        return super().chat(req)

    def ever(self) -> set:
        return {u for r in self.sent for u in r}


def _new_deep(root, name="deepask000000001", request=Q):
    ask_dir = root / name
    with AskStore(ask_dir, create=True) as st:
        st.put("request", request)
        st.put("kind", "question")
        st.put("depth", "deep")
        st.put("confirmed", True)       # Start was pressed
        st.put("stopped", False)
    return ask_dir


@pytest.fixture(params=["free", "paid"])
def plan_size(request, monkeypatch):
    if request.param == "paid":
        monkeypatch.setattr(askjob._Job, "_paid", lambda self: True)
    return request.param


def _run(box, tmp_path, provider, ask_dir, ledger="ledger.json", **kw):
    return run_ask(box, Q, provider, ask_root=tmp_path, ledger=tmp_path / ledger, ask_dir=ask_dir, **kw)


# ---------------------------------------------------------------------------------------------- every part
def test_every_part_of_a_long_conversation_is_read(long_box, tmp_path, plan_size):
    prov = Rec(long_box.truth)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    conv = _long_conv(long_box)
    with AskStore(ask_dir) as st:
        state = AskStore.read_state(ask_dir)
        mine = [u for u in st.units() if u.conv == conv]
        # the long conversation is kept whole, in many parts (1,300 tokens each): more than one request holds
        assert len(mine) >= 10 and [u.part for u in mine] == list(range(1, len(mine) + 1))
        assert sum(u.est_tokens for u in mine) > askjob._Job.answer_budget.__get__(_job(st, plan_size))()
        assert {u.unit_id for u in mine} <= prov.ever()           # every part reached the AI
        assert all(u.status == "read" for u in st.units())        # and every part of every conversation
        assert {u.unit_id for u in st.units()} <= prov.ever()
        assert {r.conv for r in st.ranked()} == _all_convs(long_box)
        answer = st.get("answer")
        assert answer["parts"] and not answer.get("failed")
        assert answer["convs"] <= st.get("answer_total")
        assert askjob.left_out(st).get("parts") is None
    assert state["state"] == "done" and state["read_more"] == 0, state
    assert state["label"].startswith("Answered from ") and "parts of" not in state["label"], state["label"]


def _job(st, plan_size):
    """Just enough of a job for answer_budget at these sizes."""
    job = askjob._Job.__new__(askjob._Job)
    job.store = st
    job.limits = fake_ai.fast_limits()
    job.provider = None
    job.limiter = type("L", (), {"paid": plan_size == "paid"})()
    return job


def test_the_word_in_the_last_part_is_answered(long_box, tmp_path, plan_size):
    """The answer quotes the last section of the long file: the AI saw it (before, free sent 2 of 16 parts)."""
    prov = Rec(long_box.truth)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        answer = st.get("answer")
        cited = {s["item_id"] for p in answer["parts"] for s in p["src"]}
    assert long_box.long_item in cited, answer
    assert any(f"the {WORD} clause" in u.lower() for u in prov.users)


def test_a_part_of_a_long_conversation_says_which_part_it_is(long_box, tmp_path):
    prov = Rec(long_box.truth)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    conv = _long_conv(long_box)
    with AskStore(ask_dir) as st:
        n = len([u for u in st.units() if u.conv == conv])
    titles = []
    for user in prov.users:
        data = json.loads(fake_ai.between(user, "<<<DATA", "DATA>>>").strip())
        titles += [u["title"] for u in data["units"]]
    assert any(f"(part 2 of {n} of this conversation" in t for t in titles), titles[:5]
    assert any(f"(part {n} of {n} of this conversation" in t for t in titles)


# ---------------------------------------------------------------------------------------------- cut off
def test_a_round_cut_off_loses_no_part(long_box, tmp_path, plan_size):
    """The first try of every round is cut off (OutputTruncated): the halved request is answered and the parts
    dropped from it are sent in a later round. Before: they were marked failed and never sent again."""
    flip = {"f": False}

    def every_round_once(n, ids, req):
        if len(ids) > 1 and not flip["f"]:
            flip["f"] = True
            return True
        flip["f"] = False
        return False

    prov = Rec(long_box.truth, fail=every_round_once)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        counts = st.unit_counts()
        total = int(st.get("answer_total"))
        answer = st.get("answer")
        read_convs = {u.conv for u in st.units("read")}
    state = AskStore.read_state(ask_dir)
    assert counts["failed"] == 0 and counts["unread"] == 0 and counts["read"] > 0, counts
    assert answer["convs"] == len(read_convs) <= total          # a set: never 160 of 142
    assert state["state"] == "done" and state["read_more"] == 0
    assert state["label"].startswith("Answered from "), state["label"]


def test_the_last_round_cut_off_once_still_reads_everything(long_box, tmp_path):
    """Small parts (300 tokens), so a round holds several: the last round is cut off once and halved. Before, the
    parts halved away were marked failed and the ask said done ("Answered from 142 conversations.")."""
    small = fake_ai.fast_limits(unit_tokens=300)
    plain = Rec(long_box.truth)
    _run(long_box, tmp_path, plain, _new_deep(tmp_path, "deepplain0000001"), limits=small, ledger="l1.json")
    last = plain.sent[-1]
    assert len(plain.sent) > 2 and len(last) > 1
    done = {"once": False}

    def last_once(n, ids, req):
        if ids == last and not done["once"]:
            done["once"] = True
            return True
        return False

    prov = Rec(long_box.truth, fail=last_once)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir, limits=small, ledger="l2.json")      # the same rounds as the first
    assert done["once"]
    with AskStore(ask_dir) as st:
        assert st.unit_counts() == {"unread": 0, "read": len(st.units()), "failed": 0}
        assert {u.unit_id for u in st.units()} <= prov.ever()
    state = AskStore.read_state(ask_dir)
    assert state["state"] == "done" and state["read_more"] == 0 and state["label"].startswith("Answered from ")


def test_a_part_never_answered_is_tried_a_few_times_then_said(long_box, tmp_path):
    """One part the AI service never answers: sent MAX_PART_TRIES times, then given up; every other part is read
    and the label says exactly what was read."""
    conv = _long_conv(long_box)
    bad: dict = {}

    def pick(n, ids, req):
        if not bad:
            with AskStore(ask_dir) as st:
                mine = [u.unit_id for u in st.units() if u.conv == conv]
            if mine:
                bad["id"] = mine[3]

    prov = Rec(long_box.truth, fail=lambda n, ids, req: bad.get("id") in ids, on_answer=pick)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        us = st.units()
        failed = [u.unit_id for u in us if u.status == "failed"]
        tries = st.get(askjob.DEEP_TRIES)
        note = askjob.answer_read_note(st)
        n = len(us)
    assert failed == [bad["id"]] and tries[bad["id"]] == askjob.MAX_PART_TRIES
    # three tries a round, and a round that halved it away (answered for the others) is not counted against it
    assert sum(bad["id"] in r for r in prov.sent) <= 4 * askjob.MAX_PART_TRIES
    state = AskStore.read_state(ask_dir)
    assert state["state"] == "done" and state["read_more"] == 1
    assert state["label"].startswith(f"Answered: Read {n - 1:,} of {n:,} parts of "), state["label"]
    assert "1 part could not be read" in state["label"] and "Read all" not in state["label"]
    assert note in state["label"]


def test_a_service_that_never_answers_stops_and_keeps_every_part(long_box, tmp_path):
    """Every answer cut off: the reading stops after DEEP_FAILED_ROUNDS rounds (never hundreds of calls), says
    nothing was read, and keeps the parts for "read more", which reads them all."""
    prov = Rec(long_box.truth, fail=lambda n, ids, req: True)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    assert len(prov.sent) <= 3 * askjob.DEEP_FAILED_ROUNDS
    state = AskStore.read_state(ask_dir)
    assert state["state"] == "done" and state["label"].startswith("Not answered: the AI service gave no answer. "
                                                                  "Read 0 of "), state["label"]
    with AskStore(ask_dir) as st:
        assert st.units() and not st.units("read")
        assert st.units("unread")            # the parts never sent are kept
        task_id = st.add_task("read_more", [], [], {"answer": True}, -100)
        st.add_chat("read more", "", "working", task_id=task_id)       # as the chat's "read more" does
    good = Rec(long_box.truth)
    _run(long_box, tmp_path, good, ask_dir)
    with AskStore(ask_dir) as st:
        assert st.unit_counts()["read"] == len(st.units()) and {r.conv for r in st.ranked()} == _all_convs(long_box)
        reply = st.chat()[-1]
    assert reply["reply"].startswith("Read ") and "more part" in reply["reply"], reply
    state = AskStore.read_state(ask_dir)
    assert state["state"] == "done" and state["label"].startswith("Answered from "), state["label"]


# ---------------------------------------------------------------------------------------------- counts, labels
def test_conversations_are_counted_once(long_box, tmp_path):
    """A conversation whose parts go over several rounds is one conversation: before, each round added its
    conversations again ("Answered from 160 conversations" for 142). Small parts, the first try of every round
    cut off, so parts of one conversation go in many rounds."""
    flip = {"f": False}

    def every_round_once(n, ids, req):
        if len(ids) > 1 and not flip["f"]:
            flip["f"] = True
            return True
        flip["f"] = False
        return False

    prov = Rec(long_box.truth, fail=every_round_once)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir, limits=fake_ai.fast_limits(unit_tokens=300))
    with AskStore(ask_dir) as st:
        answer = st.get("answer")
        total = int(st.get("answer_total"))
        convs = {u.conv for u in st.units("read")}
        emails = {i for u in st.units("read") for i in u.item_ids}
    assert answer["convs"] == len(convs) <= total == len(_all_convs(long_box))
    assert answer["emails"] == len(emails)
    assert AskStore.read_state(ask_dir)["label"].startswith(f"Answered from {len(convs):,} conversations.")


def test_the_chat_says_what_was_read(long_box, tmp_path):
    from pstviewer import app as web
    conv = _long_conv(long_box)
    prov = Rec(long_box.truth)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        total = int(st.get("answer_total"))
        whole = web._answer(st)
        assert whole["read_note"] == f"Read all {total:,} matching conversations." and whole["read_more"] == 0
        # two parts of the long conversation left (as after a Stop): never "Read all", and what is left is said
        left = [u for u in st.units() if u.conv == conv][-2:]
        for u in left:
            st.set_unit_status(u.unit_id, "unread")
        n = len(st.units())
        a = web._answer(st)
        assert a["read_note"] == f"Read {n - 2:,} of {n:,} parts of {total:,} conversations.", a["read_note"]
        assert a["read_more"] == 1 and a["read_convs"] == total - 1
        assert "parts" not in (a["left_out"] or "")                  # not told twice
        # the files get it from left_out (askexport.left_out_note)
        assert "2 parts of 1 conversation were not read." in askjob.left_out_note(askjob.left_out(st))


def test_a_stop_keeps_the_parts_not_read_and_continue_reads_them(long_box, tmp_path):
    def stop_after_two(n, ids, req):
        if n == 2:
            (ask_dir / "stop.flag").write_text("")

    prov = Rec(long_box.truth, on_answer=stop_after_two)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    state = AskStore.read_state(ask_dir)
    with AskStore(ask_dir) as st:
        unread = {u.unit_id for u in st.units("unread")}
        before = {u.unit_id: u.conv for u in st.units()}
        n, done = len(st.units()), len(st.units("read"))
        assert st.get("stopped")
    assert state["state"] == "partial" and len(prov.sent) == 2
    assert unread, "the parts cut for the next round are kept"
    assert state["label"].startswith(f"Read {done:,} of {n:,} parts of "), state["label"]
    assert state["label"].endswith("Stopped by you.") and "more conversations were not read yet" in state["label"]
    with AskStore(ask_dir) as st:        # Continue (sessions.continue_ask)
        st.put("stopped", False)
        st.put("confirmed", True)
    again = Rec(long_box.truth)
    _run(long_box, tmp_path, again, ask_dir)
    with AskStore(ask_dir) as st:
        after = {u.unit_id: u.conv for u in st.units()}
        assert st.unit_counts()["read"] == len(after)
        # the parts kept are the ones read on: none was cut again
        assert {k: v for k, v in after.items() if k in before} == before
        per_conv: dict = {}
        for u in st.units():
            per_conv.setdefault(u.conv, []).append(u.part)
        assert all(parts == list(range(1, len(parts) + 1)) for parts in per_conv.values())
    assert unread <= again.ever()
    assert AskStore.read_state(ask_dir)["state"] == "done"


# ---------------------------------------------------------------------------------------------- the answer, whole
LONG_ANSWER = "\n".join(
    ["Summary of what the emails say:", "", "1. The program:"] +
    [f"   - point {i}: the onboarding milestone number {i} was confirmed in writing by the vendor team." for i in
     range(1, 40)] + ["", "That is all."])


class Wordy(Rec):
    """Answers with a long, formatted answer and 12 points per round, each citing a block it was sent."""

    def chat(self, req):
        if req.purpose != "answer":
            return super().chat(req)
        data = json.loads((fake_ai.between(req.user, "<<<DATA", "DATA>>>") or "{}").strip())
        self.sent.append([u["unit"] for u in data.get("units") or []])
        self.users.append(req.user)
        blocks = [b["id"] for u in data.get("units") or [] for b in u.get("blocks") or []]
        n = len(self.sent)
        points = [{"text": f"Fact {k} of round {n}, written at some length " + "and more words " * 25,
                   "cites": [blocks[k % len(blocks)]]} for k in range(12)]
        return fake_ai.chat_result({"answer": f"Round {n}.\n{LONG_ANSWER}", "points": points}, req)


def test_the_answer_is_kept_whole(long_box, tmp_path, plan_size):
    prov = Wordy(long_box.truth)
    ask_dir = _new_deep(tmp_path)
    _run(long_box, tmp_path, prov, ask_dir)
    rounds = len(prov.sent)
    assert rounds > 2
    with AskStore(ask_dir) as st:
        answer = st.get("answer")
    assert len(LONG_ANSWER) > prompts.MAX_ANSWER_CHARS
    assert answer["text"] == f"Round {rounds}.\n{LONG_ANSWER}"           # not cut, line breaks and indents kept
    assert len(answer["parts"]) == 12 * rounds > 2 * prompts.MAX_POINTS
    assert all(len(p["text"]) > 300 for p in answer["parts"])
    # the answer so far goes whole to the next round, to be merged
    assert f"Round {rounds - 1}.\n{LONG_ANSWER}" in prov.users[-1]


# ---------------------------------------------------------------------------------------------- the cost shown first
def test_the_estimate_is_for_what_is_sent(long_box, tmp_path, monkeypatch, plan_size):
    """The cost shown before Start counts every part of every conversation, and every part it counts is sent:
    before, a long conversation's later parts were counted and never sent (free: 2 of its 16)."""
    monkeypatch.setattr(askjob, "ESTIMATE_SAMPLE", 10 ** 6)      # every conversation, not a scaled sample
    ask_dir = tmp_path / "deepestimate0001"
    with AskStore(ask_dir, create=True) as st:
        st.put("request", Q)
        st.put("kind", "question")
        st.put("depth", "deep")
    prov = Rec(long_box.truth)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        est = st.get("estimate")
        assert est and est["deep"] and AskStore.read_state(ask_dir)["why"] == "confirm"
        st.put("stopped", False)
        st.put("confirmed", True)
    _run(long_box, tmp_path, prov, ask_dir)
    with AskStore(ask_dir) as st:
        stored = st.units()
        assert st.unit_counts()["read"] == len(stored)
    assert {u.unit_id for u in stored} <= prov.ever()
    assert abs(len(stored) - est["parts"]) <= max(2, est["parts"] // 20), (len(stored), est["parts"])
    # and the tokens shown cover what the rounds sent
    assert est["tokens"] >= sum(r.est_input_tokens for r in prov.requests if r.purpose == "answer")


# ---------------------------------------------------------------------------------------------- Moderate unchanged
def test_moderate_still_reads_only_the_first_parts_of_a_long_conversation(long_box, tmp_path):
    """Moderate (a written answer that is not In depth) cuts a long best conversation to its first parts on
    purpose, now says how many parts it did not read, and its "read more" reads the next conversations."""
    import zlib
    body = "\n\n".join(f"Paragraph {i}. The vendor confirmed milestone {i} of the Northwind MSA and its invoice "
                       "schedule." for i in range(1, 500))
    with sqlite3.connect(long_box.dir / "mail.db") as mail:
        mail.execute("UPDATE items SET body_kind='text', body_text=?, body_full=? WHERE id=?",
                     (body[:2000], zlib.compress(body.encode()), long_box.long_item))
    q = "What did the emails say about the Northwind MSA?"
    conv = _long_conv(long_box)
    code, ask_dir = run_ask(long_box, q, OracleProvider(long_box.truth), ask_root=tmp_path / "m",
                            ledger=tmp_path / "lm.json")
    with AskStore(ask_dir) as st:
        assert st.get("depth") is None and not st.get("agent")
        mine = [u for u in st.units() if u.conv == conv]
        cut = askjob.left_out(st)
        n_convs = len({u.conv for u in st.units()})
        total = int(st.get("answer_total"))
        task_id = st.add_task("read_more", [], [], {"answer": True}, -100)
        st.add_chat("read more", "", "working", task_id=task_id)
    state = AskStore.read_state(ask_dir)
    assert mine and [u.part for u in mine] == list(range(1, len(mine) + 1))      # its first parts only
    assert cut["parts"] >= 5 and cut["parts_convs"] == 1
    assert state["label"].startswith(f"Answered: Read the {n_convs} most relevant of {total} matching conversations.")
    assert f"{cut['parts']} parts of 1 conversation were not read." in state["label"], state["label"]
    run_ask(long_box, q, OracleProvider(long_box.truth), ask_root=tmp_path / "m", ledger=tmp_path / "lm.json",
            ask_dir=ask_dir)
    with AskStore(ask_dir) as st:
        assert [u.unit_id for u in st.units() if u.conv == conv] == [u.unit_id for u in mine]   # not read on
        assert len({u.conv for u in st.units()}) > n_convs                                 # the next ones
        assert st.chat()[-1]["reply"].startswith("Read ")

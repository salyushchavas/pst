"""A long read gives way when another question waits and goes on where it was; an answer that came back broken is paid for, so it
counts in every budget and cost shown; a read started again sends nothing twice. Made-up mailboxes, a scripted AI: no cost."""
from __future__ import annotations

import pytest

import fake_ai
from collect_mailbox import FakeAI, Mailbox, email_of, person, sheet, xlsx
from pstviewer import askagent, askjob, askreadall, askwork, indexdb, llm, sessions
from pstviewer.aitypes import ChatRequest, OutputTruncated, Usage
from pstviewer.askstore import AskStore
from test_ask_agent_v2 import Script, _ask, _paid
from test_ask_sessions import child_ends, entries, env, state_of  # noqa: F401 - env is a fixture
from test_ask_sessions import _running
from test_collect import FIELDS, free_text, go, rows, spec, values

pytestmark = pytest.mark.agent


def _notes(tmp_path, n: int = 24):
    """n emails, one start each, in its own words."""
    mb = Mailbox(tmp_path / "sess")
    truth = [{"Name": person(i), "Email": email_of(person(i), "bluepeak.test"), "Start date": f"{1 + i} July 2024", "Company": "Bluepeak"} for i in range(n)]
    for k, t in enumerate(truth):               # each in its own words: what emails share is sent once
        pad = "\n".join(f"Agenda point {k}-{j}: item {(k * 7919 + j * 104729) % 99991} of the week, room {(j * 31 + k) % 997}." for j in range(400))
        mb.mail(f"Note {k}", free_text(t) + "\n" + pad, date=f"2024-06-{1 + k:02d}T09:00:00Z", sender=(f"Sender {k}", f"s{k}@northwind.test"))
    return mb, truth


class _Session:
    def __init__(self, root):
        self.dir = root


class _Both:
    """The lookup's requests to a script, a read's own to another; the flag is raised when the k-th read request is out."""
    name, model = "scripted", "scripted-model"

    def __init__(self, script, reader, at: int):
        self.script, self.reader, self.at, self.reads, self.dir = script, reader, at, [], None

    def chat(self, req):
        if req.schema_name == "read_all" or str(req.schema_name).startswith("collect_"):
            self.reads.append(req)
            if len(self.reads) == self.at:
                (self.dir / "yield.flag").touch()
            return self.reader(req)
        return self.script.chat(req)


def _twice(session, prov, q="list everyone who started"):
    """The question's first round and, when it gave way, its next."""
    aid = "turnturnturn0001"
    prov.dir = session.dir / "asks" / aid
    codes = []
    for _ in range(4):
        code, ask_dir, answer, steps = _ask(session, q, prov, aid=aid)
        codes.append(code)
        if code != askjob.EXIT_YIELD:
            break
        assert AskStore.read_state(ask_dir)["state"] == "queued" and not (ask_dir / "yield.flag").exists()
    return codes, answer, steps


def test_a_read_of_everything_gives_way_and_goes_on_where_it_was(tmp_path, monkeypatch):
    _paid(monkeypatch)
    mb, truth = _notes(tmp_path)
    session = _Session(mb.build())
    prov = _Both(Script({"step": "read_all", "query": "", "instruction": "note who starts and when"}, {"content": "All read."}),
                 lambda req: fake_ai.chat_result({"notes": []}, req), at=2)
    codes, answer, steps = _twice(session, prov)
    assert codes == [askjob.EXIT_YIELD, askjob.EXIT_DONE] and answer["text"] == "All read."
    sent = [r.user for r in prov.reads]
    assert len(sent) > 3 and len(set(sent)) == len(sent)                        # nothing sent twice
    assert len(steps) == 1 and "partial" not in steps[0] and f"Read {len(truth)} emails" in steps[0]["result"]


def test_a_list_gives_way_and_goes_on_where_it_was(tmp_path, monkeypatch):
    _paid(monkeypatch)
    mb, truth = _notes(tmp_path)
    session = _Session(mb.build())
    call = {"step": "collect", "what": "a person who started at a company", "fields": list(FIELDS), "query": "", "match_on": ["Name", "Start date"]}
    prov = _Both(Script(call, {"content": "Here they are."}), FakeAI(truth), at=6)
    codes, answer, steps = _twice(session, prov)
    assert codes == [askjob.EXIT_YIELD, askjob.EXIT_DONE]
    (name, block), = [(k, b) for k, b in answer["blocks"]["tables"].items()]
    ws = askwork.workspace.Workspace.open(session.dir, askwork.workspace.chat_of(prov.dir), create=False)
    try:
        assert {tuple(r.values) for r in ws.iter_rows(block.get("name") or name)} == {tuple(t[f] for f in FIELDS) for t in truth}
    finally:
        ws.close()
    assert "unfinished" not in block and askwork.PAUSED not in steps[0]["result"]


def test_the_yes_to_a_cost_holds_after_a_pause(tmp_path, monkeypatch):
    """Continue was pressed under the estimate; the read gives way: it goes on by itself and is not asked about again."""
    _paid(monkeypatch)
    monkeypatch.setattr(askwork.config, "AGENT_AUTO_TOKENS", 10)
    mb, truth = _notes(tmp_path)
    session = _Session(mb.build())
    prov = _Both(Script({"step": "read_all", "query": "", "instruction": "note who starts and when"}, {"content": "It needs your yes."}, {"content": "All read."}),
                 lambda req: fake_ai.chat_result({"notes": []}, req), at=2)
    codes, answer, _ = _twice(session, prov)
    assert codes == [askjob.EXIT_DONE] and answer["estimate"]["tokens"] > 10 and not prov.reads
    with AskStore(prov.dir) as st:
        st.put("confirmed", True)
    codes, answer, steps = _twice(session, prov)
    assert codes == [askjob.EXIT_YIELD, askjob.EXIT_DONE] and answer["text"] == "All read."
    assert f"Read {len(truth)} emails" in steps[-1]["result"] and len({r.user for r in prov.reads}) == len(prov.reads)


def test_a_question_stopped_for_anothers_turn_waits_for_its_own_again(env):       # noqa: F811
    m = env.manager
    s, aid = _running(env)
    other = env.session(owner="owner-b")
    aid_b, _ = m.start_ask(other.id, other.owner, "Guidewire placements")
    m._ai_running[aid].turned_out = True                # what _take_turns notes when the child does not end by itself
    child_ends(env, -15, state="reading", label="Reading emails")
    assert env.launched[-1][0].ask_dir.name == aid_b and entries(m) == [aid]
    st = state_of(s, aid)
    assert st["state"] == "queued" and "Yours continues" in st["label"] and not st.get("error")
    s.asks[aid].turned_out = sessions.MAX_TURNED_OUT    # one step that never ends: it is told, not tried for ever
    child_ends(env, 0, state="done", label="Done")
    m._ai_running[aid].turned_out = True
    child_ends(env, -15, state="reading", label="Reading emails")
    assert state_of(s, aid)["state"] == "failed"


# ------------------------------------------------------------------------------------------------ what broken answers cost
@pytest.mark.parametrize("told", [True, False])
def test_a_list_counts_answers_that_were_cut_off(tmp_path, told):
    mb, truth = _notes(tmp_path)
    root = mb.build()
    good, paid = FakeAI(truth), [0]

    def ai(req: ChatRequest):
        used = Usage(prompt=req.est_input_tokens or 4_000, completion=2_000)
        if req.schema_name == "collect_extract" and req.user.count("Subject: Note") > 1:
            paid[0] += used.prompt + (used.completion if told else req.max_output_tokens)
            raise OutputTruncated(usage=used if told else None)
        res = good(req)
        res.usage = used
        paid[0] += used.prompt + used.completion
        return res
    out = go(root, spec(), ai, budget_tokens=60_000)
    used = out.coverage["tokens"]
    assert used["in"] + used["out"] == paid[0]
    assert paid[0] < 60_000 * 1.35 and out.coverage["stopped"] == "budget"             # one request may still pass it


def test_a_read_of_everything_counts_answers_that_were_cut_off(tmp_path):
    mb, _ = _notes(tmp_path)
    root = mb.build()
    conn = indexdb.open_mail(root)
    where, wargs, _ = askagent.Mailbox(conn, askagent.sizes(True, 48_000, 6000))._where("")
    sc = askreadall.scope(conn, where, wargs, attachments=True, cpt=3.0, room_tokens=20_000)
    sent = []

    def call(req):
        sent.append(req)
        if len(sent) == 1:
            raise OutputTruncated(usage=Usage(prompt=9_000, completion=3_000))
        res = fake_ai.chat_result({"notes": []}, req)
        res.usage = Usage(prompt=1_000, completion=10)
        return res
    out = askreadall.run(conn, sc, instruction="note every start", call=call, mask=lambda t: t, session_dir=root, chat="", ask="a1", cpt=3.0,
                         room_tokens=20_000, result_chars=10_000)
    assert out.failed == 1 and (out.tokens_in, out.tokens_out) == (9_000 + 1_000 * (len(sent) - 1), 3_000 + 10 * (len(sent) - 1))


def test_an_answer_cut_off_without_a_count_is_counted_at_its_most(tmp_path):
    class Cut:
        name, model = "x", "m"

        def chat(self, req):
            raise OutputTruncated()
    from pstviewer.ratelimit import Ledger, Limiter
    limiter = Limiter(Ledger(tmp_path / "l.json", "m"), tpm=250_000, rpd=500_000, tpd=10**9)
    with pytest.raises(OutputTruncated) as e:
        llm.call(Cut(), limiter, ChatRequest("agent", "s" * 3_200, "u" * 3_200, "agent", {}, 1_000), should_stop=lambda: False, on_wait=lambda s, w: None)
    assert e.value.usage.completion == 1_000 and e.value.usage.prompt > 1_500


def test_a_read_started_again_packs_the_same_way(tmp_path):
    """The learned characters a token move with every request: from 3.20 to 3.25 the packs shifted, and 6 of 8 were paid for again."""
    kept = {}
    work = askwork.AgentWork.__new__(askwork.AgentWork)
    work.get, work.put, work.cpt = kept.get, kept.__setitem__, 3.20
    args = {"instruction": "note every start", "query": "start"}
    first = work._read_rate(args)
    work.cpt = 3.61                             # the same question goes on
    assert work._read_rate(args) == first == 3.0
    kept.clear()
    work.cpt = 3.25                             # another question of the same words
    assert work._read_rate(args) == first


def test_replies_that_are_all_thinking_end_after_four(indexed_small):
    """Ten requests went out, eight of them the same byte for byte, and each was paid for."""
    from test_ask_agent_loop import _box, _run, _scripted
    box = _box(indexed_small, paid=True)
    prov = _scripted({"step": "search", "query": "java"}, *[OutputTruncated(usage=Usage(prompt=9_000, completion=8_000)) for _ in range(9)])
    with pytest.raises(askagent.Stop):
        _run(box, prov)
    asked = [(r.user, r.max_output_tokens, r.effort, r.tool_choice) for r in prov.requests[1:]]
    assert len(asked) == 4 and len(set(asked)) == 4 and asked[-1][2:] == ("low", "none")

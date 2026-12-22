"""The session memory (stage 2b, memory.py): L3 entities and facts with evidence, typed relations and contradictions,
L4 notes reused by hash, the ingestion batches and queue (durable, idempotent, resumable), recall over every layer
with chat isolation, the bounded memory brief, forgetting by exact id, concurrency and clean-up. Every value is made
up."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from pstviewer import chatmemory as CM
from pstviewer import memory as M
from pstviewer import workspace as W
from pstviewer.askstore import AskStore
from pstviewer.memory import Batch, Memory, MemoryStoreError, SessionMemory

ROOT = Path(__file__).resolve().parent.parent
CHAT_A, CHAT_B = "askAAAA01", "askBBBB02"
HEX = "c3" * 32
KAVYA = ("person", "Kavya Raghunathan")
RAVI = ("person", "Ravi Kumar")
NORTHWIND = ("company", "Northwind")


@pytest.fixture()
def session(tmp_path):
    (tmp_path / "asks").mkdir()
    return tmp_path


@pytest.fixture()
def mem(session):
    with Memory(session) as m:
        yield m


def _ask(session: Path, aid: str, chat: str) -> Path:
    d = session / "asks" / aid
    st = AskStore(d, create=True)
    st.put("request", "a question")
    st.put("chat", chat)
    st.close()
    return d


def _count(mem: Memory, table: str) -> int:
    return mem.store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ---------------------------------------------------------------------------------------------- facts and evidence
def test_a_fact_with_its_evidence_round_trips_exactly(mem):
    b = Batch("t:1", chat=CHAT_A, ask="ask1aaaaa", extractor="collect")
    who = b.entity(*KAVYA, aliases=["K. Raghunathan", "kavya@northwind.test"], alias_type="identifier")
    quote = "Rate: 1,250.50 € / Tag — naïve 売上 🐊\n  (net)"
    b.fact(who, "Daily rate", 1250.5, vtype="money", unit="EUR", confidence=0.9, observed_at="2024-01-15T10:00:00Z",
           valid_from="2024-01", valid_to="2024-12-31", note="from the signed order",
           evidence=[{"ref": "e:1", "quote": quote, "observed_at": "2024-01-15T10:00:00Z"},
                     {"ref": f"s:{HEX}:0:1:7", "quote": "1250.5"},
                     {"result": "orders", "row": 3, "column": "rate", "hash": "h1", "quote": "1250.5"}])
    b.fact(who, "employee number", 9_007_199_254_740_993, evidence=["e:2"])
    b.fact(who, "note", "  Two  spaces and\ttab  ", evidence=[f"f:{HEX}"])
    res = mem.submit(b)
    assert [f.new for f in res.facts] == [True, True, True] and res.entities == [1]
    f = mem.store.fact(res.facts[0].id)
    assert (f.subject_kind, f.subject_name, f.attribute, f.value, f.vtype, f.unit, f.confidence) == \
        ("person", "Kavya Raghunathan", "Daily rate", 1250.5, "money", "EUR", 0.9)
    assert (f.origin, f.status, f.observed_at, f.valid_from, f.valid_to, f.note) == \
        ("asserted", "asserted", "2024-01-15T10:00:00Z", "2024-01", "2024-12-31", "from the signed order")
    assert (f.chat, f.ask, f.batch, f.extractor, f.n_evidence) == (CHAT_A, "ask1aaaaa", "t:1", "collect", 3)
    assert f.learned_at and f.updated_at == f.learned_at
    ev = f.evidence
    assert ev[0].ref == "e:1" and ev[0].quote == quote and ev[0].observed_at == "2024-01-15T10:00:00Z"
    assert ev[1].ref == f"s:{HEX}:0:1:7" and ev[1].quote == "1250.5"
    assert (ev[2].chat, ev[2].result, ev[2].row, ev[2].column, ev[2].result_hash) == (CHAT_A, "orders", 3, "rate", "h1")
    assert type(mem.store.fact(res.facts[1].id).value) is int
    assert mem.store.fact(res.facts[1].id).value == 9_007_199_254_740_993
    assert mem.store.fact(res.facts[2].id).value == "  Two  spaces and\ttab  "
    e = mem.store.entity(1)
    assert e.aliases == [{"alias": "K. Raghunathan", "type": "identifier"},
                         {"alias": "kavya@northwind.test", "type": "identifier"}] and e.n_facts == 3
    # the entity is found by its name or any alias, exactly (case and spacing aside), never fuzzily
    assert [x.id for x in mem.store.find_entities("person", "KAVYA  raghunathan")] == [1]
    assert [x.id for x in mem.store.find_entities(None, "kavya@northwind.test")] == [1]
    assert mem.store.find_entities("person", "Kavya R.") == []


def test_bad_facts_are_refused_before_anything_is_written(mem):
    b = Batch()
    with pytest.raises(MemoryStoreError, match="evidence"):
        b.fact(KAVYA, "email", "x@y.test")
    with pytest.raises(MemoryStoreError, match="ref"):
        b.fact(KAVYA, "email", "x@y.test", evidence=["email 12"])
    with pytest.raises(MemoryStoreError):
        b.fact(KAVYA, "flag", True, evidence=["e:1"])
    with pytest.raises(MemoryStoreError):
        b.fact(KAVYA, "x", float("nan"), evidence=["e:1"])
    with pytest.raises(MemoryStoreError, match="ISO"):
        b.fact(KAVYA, "x", 1, evidence=["e:1"], observed_at="15/01/2024")
    with pytest.raises(MemoryStoreError, match="before"):
        b.fact(KAVYA, "x", 1, evidence=["e:1"], valid_from="2024-05", valid_to="2024-01")
    with pytest.raises(MemoryStoreError, match="chat"):
        b.fact(KAVYA, "x", 1, evidence=[{"result": "orders", "row": 1}])
    with pytest.raises(MemoryStoreError):
        b.fact(("", "Kavya"), "x", 1, evidence=["e:1"])
    assert len(b) == 0 and not M.memory_path(mem.session_dir).exists()
    # one item given alone is one item (never its characters)
    b.fact(KAVYA, "email", "x@y.test", evidence="e:1", supersedes=None)
    assert b.ops[0]["evidence"][0]["ref"] == "e:1" and len(b.ops[0]["evidence"]) == 1
    assert Batch().entity(*KAVYA, aliases="Kavi") and len(b.ops) == 1


def test_the_same_fact_is_kept_once_and_its_evidence_is_merged(mem):
    def batch(bid, value, evidence, **kw):
        b = Batch(bid)
        b.fact(NORTHWIND, "Invoice total", value, evidence=evidence, **kw)
        return mem.submit(b).facts[0]

    one = batch("a", 1200, [{"ref": "e:1", "quote": "$1,200", "observed_at": "2024-02-01"}])
    same = batch("b", 1200.0, [{"ref": "e:1", "quote": "$1,200", "observed_at": "2024-02-01"}])
    more = batch("c", 1200, [{"ref": "e:6", "quote": "1200.00", "observed_at": "2024-01-10"}])
    assert same.id == one.id and not same.new and same.evidence_added == 0
    assert more.id == one.id and more.evidence_added == 1
    f = mem.store.fact(one.id)
    assert f.n_evidence == 2 and [e.ref for e in f.evidence] == ["e:1", "e:6"]
    assert f.observed_at == "2024-01-10"           # the earliest the sources show
    assert f.value == 1200                         # kept as first written
    # spacing and case of text values do not make a second fact; another type or unit does
    t1 = mem.store.add_fact(NORTHWIND, "status", "Paid  in full", evidence=["e:2"])
    t2 = mem.store.add_fact(("Company", "NORTHWIND"), "STATUS", "paid in FULL", evidence=["e:3"])
    assert t2.id == t1.id and mem.store.fact(t1.id).n_evidence == 2
    assert mem.store.add_fact(NORTHWIND, "Invoice total", "1200", evidence=["e:1"]).id != one.id
    assert mem.store.add_fact(NORTHWIND, "Invoice total", 1200, unit="EUR", evidence=["e:1"]).id != one.id
    assert _count(mem, "entities") == 1


def test_contradictions_are_kept_side_by_side_with_their_evidence(mem):
    a = mem.store.add_fact(RAVI, "phone", "+1 214 555 0142", evidence=[{"ref": "e:3", "quote": "214-555-0142"}])
    b = mem.store.add_fact(RAVI, "phone", "+1 214 555 0199", evidence=[{"ref": "e:8", "quote": "214 555 0199"}])
    assert b.conflicts == [a.id]
    assert mem.store.fact(a.id).conflicts == [b.id] and mem.store.fact(a.id).status == "asserted"
    assert mem.store.contradictions() == [[a.id, b.id]]
    assert mem.store.fact(b.id).evidence[0].quote == "214 555 0199"
    # stated, non-overlapping validity is a change over time, not a contradiction
    mem.store.add_fact(RAVI, "title", "Analyst", evidence=["e:1"], valid_from="2023-01", valid_to="2023-12")
    mem.store.add_fact(RAVI, "title", "Manager", evidence=["e:2"], valid_from="2024-01")
    assert mem.store.contradictions(attribute="title") == []
    hits = mem.recall("Ravi phone")
    assert {h.id for h in hits if h.layer == "fact"} >= {f"fact:{a.id}", f"fact:{b.id}"}
    assert any("CONFLICTS" in h.text for h in hits)


def test_supersedes_makes_a_chain_and_deletes_nothing(mem):
    b = Batch("chain")
    v1 = b.fact(KAVYA, "address", "1 Old Road", evidence=["e:1"], observed_at="2024-01-01")
    v2 = b.fact(KAVYA, "address", "2 Mid Street", evidence=["e:2"], observed_at="2024-02-01", supersedes=[v1])
    b.fact(KAVYA, "address", "3 New Avenue", evidence=["e:3"], observed_at="2024-03-01", supersedes=[v2])
    ids = [f.id for f in mem.submit(b).facts]
    assert [mem.store.fact(i).status for i in ids] == ["superseded", "superseded", "asserted"]
    assert mem.store.fact(ids[0]).superseded_by == ids[1] and mem.store.fact(ids[1]).superseded_by == ids[2]
    assert mem.store.history(ids[0]) == ids and mem.store.history(ids[2]) == ids
    assert {"rel": "updates", "to": ids[0]} in mem.store.fact(ids[1]).relations
    assert mem.store.contradictions() == []                     # superseded is history, not a conflict
    assert [h.id for h in mem.recall("address") if h.layer == "fact"] == [f"fact:{ids[2]}"]
    assert [f.id for f in mem.store.facts(KAVYA, "address", statuses=M.STATUSES)] == ids
    with pytest.raises(MemoryStoreError, match="already supersedes"):
        bad = Batch()
        bad.relate(ids[0], "updates", ids[2])
        mem.submit(bad)
    other = mem.store.add_fact(RAVI, "address", "9 Elsewhere", evidence=["e:4"])
    with pytest.raises(MemoryStoreError, match="same entity"):
        bad = Batch()
        bad.relate(other.id, "updates", ids[2])
        mem.submit(bad)
    assert mem.store.fact(ids[2]).status == "asserted"


def test_a_derived_fact_is_never_evidence_for_another_fact(mem):
    b = Batch("derive")
    jan = b.fact(NORTHWIND, "revenue 2024-01", 1200, evidence=["e:1"])
    feb = b.fact(NORTHWIND, "revenue 2024-02", 975, evidence=["e:6"])
    total = b.fact(NORTHWIND, "revenue 2024 Q1", 2175, derived=True, derived_from=[jan, feb],
                   evidence=[{"result": "totals", "chat": CHAT_A, "row": 1, "quote": "2175"}])
    res = mem.submit(b)
    t = mem.store.fact(res.facts[2].id)
    assert (t.origin, t.status) == ("derived", "derived")
    assert sorted(r["to"] for r in t.relations if r["rel"] == "derives") == [res.facts[0].id, res.facts[1].id]
    n_facts = _count(mem, "facts")
    for attempt in (
            lambda x: x.fact(NORTHWIND, "share", 0.5, evidence=[{"fact": t.id}]),
            lambda x: x.fact(NORTHWIND, "share", 0.5, derived=True, derived_from=[t.id]),
            lambda x: x.relate(res.facts[0].id, "derives", res.facts[1].id)):
        x = Batch()
        x.fact(RAVI, "unrelated", "kept only if the batch goes through", evidence=["e:2"])
        attempt(x)
        with pytest.raises(MemoryStoreError, match="derived"):
            mem.submit(x)
    assert _count(mem, "facts") == n_facts                       # all or nothing: the whole batch was refused
    ok = mem.store.add_fact(NORTHWIND, "check", "agrees", evidence=[{"fact": res.facts[0].id}])
    assert mem.store.fact(ok.id).evidence[0].fact == res.facts[0].id
    with pytest.raises(MemoryStoreError, match="derived"):
        Batch().fact(NORTHWIND, "x", 1, derived_from=[res.facts[0].id])     # derived_from needs derived=True
    assert any("derived, not evidence" in h.text for h in mem.recall("revenue Q1"))


def test_evidence_past_the_per_fact_cap_is_counted_and_said(mem, monkeypatch):
    monkeypatch.setattr(M, "MAX_EVIDENCE_PER_FACT", 3)
    w = mem.store.add_fact(NORTHWIND, "domain", "northwind.test", evidence=[f"e:{i}" for i in range(1, 6)])
    assert (w.evidence_added, w.evidence_cut) == (3, 2)
    f = mem.store.fact(w.id)
    assert (f.n_evidence, f.evidence_more) == (3, 2)
    assert "+2 more" in mem.recall("northwind domain")[0].text


def test_values_and_quotes_past_their_caps_are_refused_not_cut(mem, monkeypatch):
    monkeypatch.setattr(M, "MAX_QUOTE_CHARS", 10)
    with pytest.raises(MemoryStoreError, match="nothing is cut"):
        Batch().fact(KAVYA, "x", 1, evidence=[{"ref": "e:1", "quote": "q" * 11}])
    monkeypatch.setattr(M, "MAX_BATCH_OPS", 2)
    b = Batch()
    b.fact(KAVYA, "a", 1, evidence=["e:1"])
    b.fact(KAVYA, "b", 1, evidence=["e:1"])
    with pytest.raises(M.MemoryFull, match="start another"):
        b.fact(KAVYA, "c", 1, evidence=["e:1"])
    monkeypatch.setattr(M, "MAX_MEMORY_BYTES", 1)
    mem.store.conn.execute("SELECT 1")
    with pytest.raises(M.MemoryFull, match="size budget"):
        mem.submit(b)


# ---------------------------------------------------------------------------------------------- notes
def test_a_note_is_reused_for_an_unchanged_source_and_stale_after_it_changes(mem):
    prompt = CM.content_hash("Summarise what happened, with dates.")
    sources = [("e:1", "h-e1-v1"), ("e:2", "h-e2")]
    n1 = mem.store.put_note(prompt, sources, "Northwind ordered in January; Dana confirmed.", kind="map",
                            title="January")
    assert not n1.reused and n1.sources == sorted(sources)
    assert mem.store.find_note(prompt, list(reversed(sources))).id == n1.id          # order does not matter
    again = mem.store.put_note(prompt, sources, "a different wording the second time")
    assert again.reused and again.id == n1.id and mem.store.note(n1.id).text.startswith("Northwind ordered")
    assert mem.store.find_note(CM.content_hash("another instruction"), sources) is None
    # the source changed: no reuse, and the new note makes the old one stale
    changed = [("e:1", "h-e1-v2"), ("e:2", "h-e2")]
    assert mem.store.find_note(prompt, changed) is None
    n2 = mem.store.put_note(prompt, changed, "Northwind ordered in January and changed the order.")
    assert mem.store.note(n1.id).status == "stale" and mem.store.note(n2.id).status == "active"
    assert [h.id for h in mem.recall("Northwind ordered") if h.layer == "note"] == [f"note:{n2.id}"]
    # or a source change is told directly
    assert mem.store.invalidate_source("e:2", "h-e2-v2") == 1
    assert mem.store.note(n2.id).status == "stale" and mem.store.find_note(prompt, changed) is None
    # back to the content it was written from: right again
    assert mem.store.put_note(prompt, sources, "x").id == n1.id and mem.store.note(n1.id).status == "active"


def test_a_note_needs_its_sources_and_chat_notes_stay_in_their_chat(mem):
    with pytest.raises(MemoryStoreError, match="only copy"):
        mem.store.put_note("p", [], "text")
    with pytest.raises(MemoryStoreError, match="chat"):
        mem.store.put_note("p", [("turn:3", "h")], "older turns compacted")
    n = mem.store.put_note("p", [("turn:3", "h")], "Bluepeak compacted turns", chat=CHAT_A, kind="turns")
    assert [h.id for h in mem.recall("Bluepeak", CHAT_A)] == [f"note:{n.id}"]
    assert mem.recall("Bluepeak", CHAT_B) == [] and mem.recall("Bluepeak") == []
    assert mem.fetch([f"note:{n.id}"], CHAT_B)[0]["error"] == "not found"


def test_source_hashes_follow_the_real_sources(session):
    import ws_mailbox
    blobs = ws_mailbox.build(session)["blobs"]
    ws_mailbox.index(session)
    with sqlite3.connect(session / "index" / "index.db") as ix:
        blob, tab, seg, row = ix.execute("SELECT blob, tab, seg, row_no FROM sheet_rows WHERE role='data' "
                                         "LIMIT 1").fetchone()
    sref = f"s:{blob}:{tab}:{seg}:{row}"
    got = M.source_hashes(session, ["e:1", "e:5", f"f:{blobs['csv']}", sref, "e:999"])
    assert got["f:" + blobs["csv"]] == blobs["csv"] and got["e:999"] is None
    assert len(got["e:1"]) == 64 and got["e:1"] != got["e:5"] and len(got[sref]) == 64
    assert M.source_hashes(session, ["e:1"]) == {"e:1": got["e:1"]}                 # stable


# ---------------------------------------------------------------------------------------------- batches and the queue
def test_writing_the_same_batch_twice_makes_no_duplicates(mem):
    def build():
        b = Batch("collect:run1:0", chat=CHAT_A)
        who = b.entity(*KAVYA, aliases=["K. Raghunathan"])
        h = b.fact(who, "email", "kavya@northwind.test", evidence=[{"ref": "e:1", "quote": "kavya@northwind.test"}])
        b.fact(who, "email", "kavya.r@northwind.test", evidence=["e:6"], supersedes=[h])
        b.note("p1", [("e:1", "h1")], "Kavya wrote about the order.")
        return b

    first = mem.submit(build())
    counts = {t: _count(mem, t) for t in ("entities", "aliases", "facts", "evidence", "relations", "notes", "mem_fts")}
    second = mem.submit(build())
    assert second.reused and [f.id for f in second.facts] == [f.id for f in first.facts]
    assert {t: _count(mem, t) for t in counts} == counts
    # the same content under another batch id (a retry that lost its id): applied again, still no duplicates
    b = build()
    b.id = "collect:run1:0:retry"
    third = mem.submit(b)
    assert not third.reused and [f.new for f in third.facts] == [False, False]
    assert {t: _count(mem, t) for t in counts} == counts
    assert mem.store.done_batches("collect:run1:") == {"collect:run1:0", "collect:run1:0:retry"}


def test_a_batch_left_in_the_inbox_by_a_crash_is_applied_once_by_drain(mem, monkeypatch):
    b = Batch("q:1")
    b.fact(RAVI, "city", "Dallas", evidence=["e:3"])
    bid = mem.store.enqueue(b)
    assert mem.store.batch_state(bid)["state"] == "pending" and _count(mem, "facts") == 0
    # a crash in the middle of applying: nothing half-written
    real = SessionMemory._apply_fact

    def boom(self, *a, **k):
        real(self, *a, **k)
        raise KeyboardInterrupt

    monkeypatch.setattr(SessionMemory, "_apply_fact", boom)
    with pytest.raises(KeyboardInterrupt):
        mem.store.drain()
    monkeypatch.setattr(SessionMemory, "_apply_fact", real)
    assert _count(mem, "facts") == 0 and mem.store.batch_state(bid)["state"] == "pending"
    with Memory(mem.session_dir) as later:          # any later open applies it
        assert later.store.batch_state(bid)["state"] == "done" and later.store.drain() == []
    assert _count(mem, "facts") == 1 and mem.store.batch_state(bid)["state"] == "done"
    assert mem.store.enqueue(b) == bid and mem.store.batch_state(bid)["state"] == "done"    # applied: not again


def test_the_ingestion_queue_applies_in_order_and_records_refusals(session):
    with M.IngestQueue(session) as q:
        for i in range(30):
            b = Batch(f"run:{i}")
            b.fact(("item", f"Widget {i % 5}"), "count", i, evidence=[f"e:{i + 1}"])
            q.put(b)
        bad = Batch("run:bad")
        bad.fact(KAVYA, "x", 1, evidence=[{"fact": 999}])
        q.put(bad)
        q.flush()
        assert q.errors() and q.errors()[0][0] == "run:bad"
    with Memory(session) as m:
        assert _count(m, "facts") == 30 and _count(m, "entities") == 5
        assert m.store.batch_state("run:bad")["state"] == "failed"
        assert "fact:999" in m.store.batch_state("run:bad")["error"]
        assert len(m.store.done_batches("run:")) == 30


_KILLED_WRITER = textwrap.dedent("""
    import sys
    from pstviewer.memory import Batch, SessionMemory
    store = SessionMemory(sys.argv[1])
    for i in range(int(sys.argv[2])):
        b = Batch(f"crash:{i}")
        for k in range(20):
            b.fact(("row", f"R{i}-{k}"), "value", i * 100 + k, evidence=[f"e:{i * 100 + k + 1}"])
        store.submit(b)
        print(i, flush=True)
""")


def _batch(i: int) -> Batch:
    b = Batch(f"crash:{i}")
    for k in range(20):
        b.fact(("row", f"R{i}-{k}"), "value", i * 100 + k, evidence=[f"e:{i * 100 + k + 1}"])
    return b


def test_a_writer_killed_mid_run_resumes_with_no_duplicates_and_nothing_lost(session):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p = subprocess.Popen([sys.executable, "-c", _KILLED_WRITER, str(session), "400"], stdout=subprocess.PIPE,
                         env=env, text=True)
    seen = 0
    for line in p.stdout:
        seen += 1
        if seen >= 15:
            break
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    with Memory(session) as m:
        done = m.store.done_batches("crash:")
        assert len(done) >= 15
        n = _count(m, "facts")
        assert n == 20 * len(done)                      # every applied batch whole, none half
        for i in range(400):                            # the resumed run writes every batch again
            res = m.submit(_batch(i))
            assert res.reused == (f"crash:{i}" in done)
        assert _count(m, "facts") == 8_000 and _count(m, "evidence") == 8_000 and _count(m, "entities") == 8_000


_CONCURRENT_WRITER = textwrap.dedent("""
    import sys
    from pstviewer.memory import Batch, SessionMemory
    store = SessionMemory(sys.argv[1])
    k = int(sys.argv[2])
    for i in range(25):
        b = Batch(f"w{k}:{i}")
        for j in range(8):
            # every writer writes the same facts; each with its own evidence
            b.fact(("company", f"Contoso {j}"), "office", f"Floor {i}", evidence=[f"e:{k * 1000 + i}"])
        store.submit(b)
""")


def test_several_writers_at_once_lose_nothing_and_duplicate_nothing(session):
    SessionMemory(session).close()
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    procs = [subprocess.Popen([sys.executable, "-c", _CONCURRENT_WRITER, str(session), str(k)], env=env,
                              stderr=subprocess.PIPE, text=True) for k in range(4)]
    errs = [p.communicate(timeout=120)[1] for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0, 0], errs
    with Memory(session) as m:
        assert _count(m, "entities") == 8 and _count(m, "facts") == 8 * 25
        assert _count(m, "evidence") == 4 * 8 * 25          # each writer's evidence merged into the one fact
        assert {r[0] for r in m.store.conn.execute("SELECT n_evidence FROM facts")} == {4}
        assert len(m.store.done_batches("w")) == 100


def test_threads_with_their_own_connections_write_at_once(session):
    errors = []

    def writer(k):
        try:
            with Memory(session) as m:
                for i in range(20):
                    b = Batch(f"t{k}:{i}")
                    b.fact(("company", "Fabrikam"), "year", 2000 + i, evidence=[f"e:{k * 100 + i}"])
                    m.submit(b)
        except Exception as exc:                        # pragma: no cover - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with Memory(session) as m:
        assert _count(m, "facts") == 20 and _count(m, "evidence") == 80


# ---------------------------------------------------------------------------------------------- recall
def _two_chats(session: Path, mem: Memory) -> None:
    a = mem.chat(CHAT_A, create=True)
    a.add_turn("askAAAA01", "user", "What did Contoso pay for the Bluepeak project?")
    a.add_turn("askAAAA01", "assistant", "Contoso paid 4,000 for the Bluepeak project.")
    b = mem.chat(CHAT_B, create=True)
    b.add_turn("askBBBB02", "user", "Secret plan about Contoso and Bluepeak in chat B")
    mem.store.add_fact(("company", "Contoso"), "paid for project", 4000, unit="USD",
                       evidence=[{"ref": "e:4", "quote": "Contoso paid $4,000"}])


def test_recall_never_returns_another_chats_turns(session, mem):
    _two_chats(session, mem)
    a = mem.recall("Contoso Bluepeak", CHAT_A)
    assert {h.layer for h in a} == {"turn", "fact", "entity"}
    assert all(h.chat in ("", CHAT_A) for h in a)
    assert not any("Secret" in h.text for h in a)
    b = mem.recall("Contoso Bluepeak", CHAT_B)
    assert any("Secret" in h.text for h in b) and not any("4,000 for" in h.text for h in b)
    # without a chat: the session-wide layers only
    assert {h.layer for h in mem.recall("Contoso Bluepeak")} <= {"fact", "entity", "note"}
    # turn ids belong to their chat: the same id read from chat B is B's own turn, never A's
    turn_id = next(h.id for h in a if h.layer == "turn")
    assert mem.fetch([turn_id], CHAT_A)[0]["ask"] == "askAAAA01"
    assert mem.fetch([turn_id], CHAT_B)[0]["ask"] == "askBBBB02"
    assert mem.fetch([turn_id])[0]["error"] == "not found"


def test_recall_ranks_better_matches_first_and_result_sets_high(session, mem):
    for i, (who, what) in enumerate([("Northwind", "renewal invoice March overdue"), ("Northwind", "invoice"),
                                     ("Fabrikam", "renewal March"), ("Contoso", "lunch menu")]):
        mem.store.add_fact(("company", who), "subject", what, evidence=[f"e:{i + 1}"])
    hits = [h for h in mem.recall("overdue renewal invoice for March") if h.layer == "fact"]
    assert hits[0].text.startswith("Northwind (company) · subject = renewal invoice March overdue")
    assert "lunch" not in " ".join(h.text for h in hits)
    with W.Workspace.open(session, CHAT_A) as ws:
        with ws.create("overdue_invoices", ["client", "amount"], title="Overdue renewal invoices March") as w:
            w.add(["Northwind", 10], src="e:1")
    top = mem.recall("overdue renewal invoice for March", CHAT_A)
    assert top[0].id == "result:overdue_invoices" and top[0].refs == ["result:overdue_invoices"]
    assert mem.recall("overdue", CHAT_A, layers=["fact"])[0].layer == "fact"


def test_recall_finds_a_fact_through_its_evidence_quote_and_an_entity_through_an_alias(mem):
    b = Batch()
    who = b.entity(*KAVYA, aliases=["Kavi"])
    b.fact(who, "start", "2024-04-01", evidence=[{"ref": "e:9", "quote": "joining on the first of April"}])
    mem.submit(b)
    assert mem.recall("first of April")[0].id == "fact:1"
    hits = mem.recall("Kavi")
    assert hits[0].id == "entity:1" and "fact:1" in [h.id for h in hits]       # the entity brings its facts


@pytest.mark.parametrize("query", [
    '"', '""', "'", "Kavya's rate", 'NEAR(Kavya rate, 2)', "Kavya*", "*", "Kavya AND", "OR OR OR", "NOT Kavya",
    "body:Kavya", "layer:fact", "(Kavya", "Kavya)", "^Kavya", "Kavya + rate - x", "a\x00b", "{Kavya rate}",
    "kavya@northwind.test", "売上 Kavya", "🐊", "-- DROP TABLE facts; --", "x" * 30_000])
def test_user_text_never_reaches_fts5_as_syntax(mem, query):
    mem.store.add_fact(KAVYA, "rate", 50, evidence=[{"ref": "e:1", "quote": "Kavya's rate is 50"}])
    mem.chat(CHAT_A, create=True).add_turn("askAAAA01", "user", "Kavya rate?")
    hits = mem.recall(query, CHAT_A)                # never raises
    assert isinstance(hits, list)
    if "kavya" in query.lower():
        assert hits
    assert _count(mem, "facts") == 1
    brief = mem.brief(CHAT_A, query, 300)
    assert brief.tokens <= 300


# ---------------------------------------------------------------------------------------------- the brief
def test_the_brief_has_a_static_and_a_dynamic_part_with_ids(session, mem):
    import ws_mailbox
    ws_mailbox.build(session)
    ws_mailbox.index(session)
    with W.Workspace.open(session, CHAT_A) as ws:
        with ws.create("orders_by_client", ["client", "amount"], title="Orders by client") as w:
            w.add(["Northwind", 1200.5], src="e:1")
            w.add(["Contoso", 975], src="e:6")
    cm = mem.chat(CHAT_A)
    cm.add_turn("askAAAA01", "user", "Totals of the orders by client")
    mem.store.add_fact(("company", "Contoso"), "order amount", 975, evidence=[{"ref": "e:6", "quote": "975"}])
    br = mem.brief(CHAT_A, "What did Contoso order?", 600)
    assert "emails from 2024-01-15 to 2024-03-12" in br.static and "spreadsheet tables" in br.static
    assert "[result:orders_by_client] 2 rows; columns: client, amount — Orders by client" in br.static
    assert "Recent in this chat:" in br.dynamic and "[turn:1] user: Totals of the orders" in br.dynamic
    assert "[fact:1] Contoso (company) · order amount = 975" in br.dynamic and "e:6" in br.dynamic
    assert {"result:orders_by_client", "turn:1", "fact:1"} <= set(br.ids)
    assert br.tokens <= 600
    # every listed line is fetchable by its id, exactly
    got = {r["ref"]: r for r in mem.fetch(br.ids, CHAT_A)}
    assert got["fact:1"]["evidence"][0]["quote"] == "975" and got["turn:1"]["text"].startswith("Totals")
    assert got["result:orders_by_client"]["n_rows"] == 2
    # no dataset text (names, subjects) in the static part: counts only
    assert "Kavya" not in br.static and "Q1 order" not in br.static


def test_the_brief_stays_within_its_budget_with_10000_facts(session, mem):
    b = Batch("many")
    for i in range(10_000):
        b.fact(("record", f"Record {i:05d}"), "amount", i, unit="USD",
               evidence=[{"ref": f"e:{i + 1}", "quote": f"amount {i} for record {i:05d}"}])
    t0 = time.monotonic()
    mem.submit(b)
    write_s = time.monotonic() - t0
    cm = mem.chat(CHAT_A, create=True)
    for i in range(50):
        cm.add_turn(f"ask{i:06d}", "user", f"question {i} about record amounts " + "words " * 40)
    for budget in (150, 800, 3_000):
        t0 = time.monotonic()
        br = mem.brief(CHAT_A, "record amount 00042", budget)
        assert br.tokens <= budget, (budget, br.tokens)
        assert br.left_out > 0 and "use recall" in br.text
        assert time.monotonic() - t0 < 5
    assert "10,000 facts" in br.text
    assert any(i.startswith("fact:") for i in br.ids)
    assert all(line.startswith("- [") is False or line[3:].split("]")[0] in br.ids
               for line in br.text.splitlines() if line.startswith("- [") and "] " in line)
    assert write_s < 60


# ---------------------------------------------------------------------------------------------- forget
def test_forget_is_by_exact_id_only_and_keeps_the_evidence(session, mem):
    a = mem.store.add_fact(RAVI, "phone", "+1 214 555 0142", evidence=[{"ref": "e:3", "quote": "214-555-0142"}])
    n = mem.store.put_note("p", [("e:3", "h")], "Ravi's phone appears in the shipment email")
    cm = mem.chat(CHAT_A, create=True)
    t = cm.add_turn("askAAAA01", "user", "Ravi phone?")
    out = mem.forget(["Ravi", "phone", "fact:*", f"fact:{a.id}", f"note:{n.id}", f"turn:{t.id}", "fact:999"], CHAT_A)
    assert out["forgotten"] == [f"fact:{a.id}", f"note:{n.id}", f"turn:{t.id}"]
    assert set(out["unknown"]) == {"Ravi", "phone", "fact:*", "fact:999"}
    assert mem.recall("Ravi phone", CHAT_A) and all(h.layer == "entity" for h in mem.recall("Ravi phone", CHAT_A))
    assert "214" not in mem.brief(CHAT_A, "Ravi phone", 500).text
    f = mem.store.fact(a.id)
    assert f.status == "forgotten" and f.evidence[0].quote == "214-555-0142"
    assert mem.forget([f"fact:{a.id}"])["already"] == [f"fact:{a.id}"]
    # the same fact found again later stays forgotten (the owner asked); its new evidence is still kept
    again = mem.store.add_fact(RAVI, "phone", "+1 214 555 0142", evidence=["e:8"])
    assert again.id == a.id and again.status == "forgotten" and mem.store.fact(a.id).n_evidence == 2
    with pytest.raises(MemoryStoreError, match="forgotten"):
        mem.store.add_fact(RAVI, "x", 1, evidence=[{"fact": a.id}])


# ---------------------------------------------------------------------------------------------- lifecycle
def test_session_deletion_removes_memory(session, mem):
    mem.store.add_fact(KAVYA, "email", "kavya@northwind.test", evidence=["e:1"])
    assert M.memory_path(session).exists() and M.memory_path(session).parent == session / "memory"
    mem.close()
    import shutil
    shutil.rmtree(session)                           # what Manager.delete does with the session folder
    assert not M.memory_path(session).exists()


def test_reads_never_create_the_memory(session):
    with Memory(session) as m:
        assert m.recall("anything") == [] and m.fetch(["fact:1"]) == [{"id": "fact:1", "error": "not found"}]
        assert "Dataset: not available" in m.brief(None, "anything").text
        assert m.forget(["fact:1"])["unknown"] == ["fact:1"]
    assert not (session / "memory").exists() and not (session / "chats").exists()


def test_chat_deletion_removes_what_is_known_only_from_that_chat(session, mem):
    _ask(session, "askAAAA01", CHAT_A)
    _ask(session, "askAAAA02", CHAT_A)
    _ask(session, "askBBBB02", CHAT_B)
    b = Batch("a:1", chat=CHAT_A)
    only = b.fact(NORTHWIND, "total", 2175, evidence=[{"result": "totals", "row": 1, "quote": "2175"}])
    both = b.fact(NORTHWIND, "city", "Seattle", evidence=["e:1", {"result": "totals", "row": 2}])
    b.fact(NORTHWIND, "share", 0.5, derived=True, derived_from=[only],
           evidence=[{"result": "totals", "row": 3}])
    old = b.fact(NORTHWIND, "phone", "555 0100", evidence=["e:2"])
    b.fact(NORTHWIND, "phone", "555 0111", evidence=[{"result": "totals", "row": 4}], supersedes=[old])
    b.note("p", [("result:totals", "h")], "notes on the totals table", chat=CHAT_A)
    ids = [f.id for f in mem.submit(b).facts]
    mem.store.put_note("p", [("e:1", "h")], "a session-wide note")
    cm = mem.chat(CHAT_A, create=True)
    cm.add_turn("askAAAA01", "user", "first")
    cm.add_turn("askAAAA02", "user", "second")
    cm.record_step("askAAAA01", 1, "sql", {}, "r")
    mem.close()
    # deleting one ask of the chat: its turns and steps go, the chat's knowledge stays
    import shutil
    shutil.rmtree(session / "asks" / "askAAAA01")
    M.ask_removed(session, CHAT_A, "askAAAA01")
    with Memory(session) as m:
        assert [t.ask for t in m.chat(CHAT_A).turns()] == ["askAAAA02"] and m.chat(CHAT_A).steps("askAAAA01") == []
        assert m.store.fact(ids[0]) is not None
    # deleting its last ask: the workspace goes (workspace.remove_chat_if_unused) and so does what only it knew
    shutil.rmtree(session / "asks" / "askAAAA02")
    assert W.remove_chat_if_unused(session, CHAT_A)
    M.ask_removed(session, CHAT_A, "askAAAA02")
    with Memory(session) as m:
        assert m.store.fact(ids[0]) is None and m.store.fact(ids[2]) is None          # only from the chat
        city = m.store.fact(ids[1])
        assert city is not None and [e.ref for e in city.evidence] == ["e:1"]         # rests on an email too
        assert m.store.fact(ids[3]).status == "asserted"                             # its updater went
        assert m.store.fact(ids[4]) is None
        assert [n.text for n in m.store.notes(chat=CHAT_A)] == ["a session-wide note"]
        assert [h.id for h in m.recall("phone")] == [f"fact:{ids[3]}"] or \
            f"fact:{ids[3]}" in [h.id for h in m.recall("phone")]
    assert not (session / "chats" / CHAT_A).exists()


def test_memory_code_names_no_domain():
    for name in ("memory.py", "chatmemory.py"):
        src = (ROOT / "pstviewer" / name).read_text().lower()
        for word in ("candidate", "placement", "staffing", "recruit", "vendor", "timesheet"):
            assert word not in src, (name, word)


# ---------------------------------------------------------------------------------------------- verifier fixes m1-m6
def _chat_result(session: Path, chat: str, name: str, rows: list) -> None:
    with W.Workspace.open(session, chat) as ws:
        with ws.create(name, ["name", "city"], title=name, made_by={"tool": "sql", "args": {}}) as w:
            for r in rows:
                w.add(r, src="e:1")


def _delete_chat(session: Path, chat: str, aid: str) -> None:
    import shutil
    shutil.rmtree(session / "asks" / aid)
    W.remove_chat_if_unused(session, chat)
    M.ask_removed(session, chat, aid)


def test_a_fact_that_outlives_its_chat_has_its_evidence_count_and_search_row_updated(session):
    _ask(session, "askAAAA01", CHAT_A)
    _chat_result(session, CHAT_A, "rows", [["Rhea Castellan", "Lisbon"]])
    with Memory(session) as m:
        b = Batch(chat=CHAT_A)
        f = b.fact(("person", "Rhea Castellan"), "city", "Lisbon",
                   evidence=[{"result": "rows", "row": 1, "quote": "zanzibarquote cell"}, "e:5"])
        fid = m.submit(b).facts[0].id
        assert m.store.fact(fid).n_evidence == 2
        assert [h.id for h in m.recall("zanzibarquote", CHAT_A)] == [f"fact:{fid}"]     # its own chat finds it
        assert m.recall("zanzibarquote") == []          # a result-set quote is private to its chat (verifier m2)
    _delete_chat(session, CHAT_A, "askAAAA01")
    with Memory(session) as m:
        fact = m.store.fact(fid)
        assert fact.n_evidence == 1 and [e.ref for e in fact.evidence] == ["e:5"]
        line = next(h.text for h in m.recall("Rhea Castellan city") if h.id == f"fact:{fid}")
        assert "evidence e:5" in line and "more" not in line
        assert m.recall("zanzibarquote") == [] == m.recall("zanzibarquote", CHAT_A)   # its quote is gone
        rec = m.fetch([f"fact:{fid}"])[0]
        assert rec["n_evidence"] == len(rec["evidence"]) == 1


def test_entities_learned_only_from_a_deleted_chat_go_with_it(session):
    _ask(session, "askAAAA01", CHAT_A)
    _ask(session, "askBBBB02", CHAT_B)
    _chat_result(session, CHAT_A, "rows", [["Rhea Castellan", "Lisbon"]])
    with Memory(session) as m:
        b = Batch(chat=CHAT_A)
        rhea = b.entity("person", "Rhea Castellan", aliases=["rhea.c@fabrikam.test", "+1 555 0100"])
        only = b.fact(rhea, "salary", 99000, evidence=[{"result": "rows", "row": 1, "quote": "99000"}])
        b.fact(rhea, "band", "high", derived=True, derived_from=[only])
        dana = b.entity("person", "Dana Whitfield", aliases=["dana@contoso.test"])
        b.fact(dana, "city", "Oslo", evidence=["e:3"])                       # rests on an email: stays
        b.entity("company", "Fabrikam", aliases=["fabrikam.test"])           # named again by chat B below
        b.entity("company", "Bluepeak")                                      # no fact, only this chat
        m.submit(b)
        shared = Batch(chat=CHAT_B)
        shared.entity("company", "Fabrikam")
        m.submit(shared)
        assert {h.id for h in m.recall("rhea fabrikam")} >= {"entity:1"}
    _delete_chat(session, CHAT_A, "askAAAA01")
    with Memory(session) as m:
        names = {e.name for e in m.store.find_entities(None, "Rhea Castellan")}
        assert names == set() and m.store.find_entities(None, "rhea.c@fabrikam.test") == []
        assert m.store.find_entities(None, "Bluepeak") == []
        assert [e.name for e in m.store.find_entities(None, "dana@contoso.test")] == ["Dana Whitfield"]
        assert [e.name for e in m.store.find_entities(None, "Fabrikam")] == ["Fabrikam"]
        assert "Rhea" not in " ".join(h.text for h in m.recall("rhea castellan 555 0100"))
        assert m.store.conn.execute("SELECT COUNT(*) FROM aliases a LEFT JOIN entities e ON e.id=a.entity "
                                    "WHERE e.id IS NULL").fetchone()[0] == 0


def test_a_derived_fact_never_updates_an_asserted_one(mem):
    sourced = mem.store.add_fact(RAVI, "title", "Lead", evidence=["e:1"]).id
    b = Batch()
    guess = b.fact(RAVI, "title", "Manager", derived=True, derived_from=[sourced], supersedes=[sourced])
    with pytest.raises(MemoryStoreError, match="never updates an asserted"):
        mem.submit(b)
    b = Batch()
    guess = b.fact(RAVI, "title", "Manager", derived=True, derived_from=[sourced])
    gid = mem.submit(b).facts[0].id
    b = Batch()
    b.relate(gid, "updates", sourced)
    with pytest.raises(MemoryStoreError, match="never updates an asserted"):
        mem.submit(b)
    assert mem.store.fact(sourced).status == "asserted"
    assert mem.store.contradictions(RAVI, "title") == [[sourced, gid]]
    # the other way round is fine: a sourced fact replaces an inference, and inferences replace each other
    newer = mem.store.add_fact(RAVI, "title", "Director", evidence=["e:2"], supersedes=[gid])
    assert newer.status == "asserted" and mem.store.fact(gid).status == "superseded"
    b = Batch()
    g2 = b.fact(RAVI, "level", "senior", derived=True, derived_from=[sourced])
    g3 = b.fact(RAVI, "level", "principal", derived=True, derived_from=[sourced], supersedes=[g2])
    res = mem.submit(b)
    assert [f.status for f in res.facts] == ["superseded", "derived"]


def test_the_same_amount_in_another_unit_is_a_conflict(mem):
    usd = mem.store.add_fact(KAVYA, "rate", 10, unit="USD", evidence=["e:1"]).id
    eur = mem.store.add_fact(KAVYA, "rate", 10, unit="EUR", evidence=["e:2"]).id
    usd12 = mem.store.add_fact(KAVYA, "rate", 12, unit="usd", evidence=["e:3"]).id
    assert mem.store.fact(usd).conflicts == [eur, usd12] and mem.store.fact(eur).conflicts == [usd, usd12]
    # units known to be equal (the same text key) and a value written without a unit agree
    assert mem.store.add_fact(KAVYA, "rate", 10, unit=" usd ", evidence=["e:4"]).id == usd
    plain = mem.store.add_fact(RAVI, "rate", 10, evidence=["e:5"]).id
    unit = mem.store.add_fact(RAVI, "rate", 10, unit="USD", evidence=["e:6"]).id
    assert mem.store.fact(plain).conflicts == [] and mem.store.fact(unit).conflicts == []
    assert mem.store.contradictions(KAVYA, "rate") == [[usd, eur, usd12]]
    assert mem.store.contradictions(RAVI, "rate") == []
    assert mem.store.counts()["conflicting_attributes"] == 1


def test_validity_at_different_precisions_compares_by_what_it_means(mem):
    lead = mem.store.add_fact(RAVI, "title", "Lead", valid_to="2024-05", evidence=["e:1"]).id
    manager = mem.store.add_fact(RAVI, "title", "Manager", valid_from="2024-05-20", evidence=["e:2"]).id
    assert mem.store.fact(manager).conflicts == [lead]                  # May 2024 overlaps from 20 May
    later = mem.store.add_fact(RAVI, "title", "Director", valid_from="2024-06", evidence=["e:3"]).id
    assert lead not in mem.store.fact(later).conflicts                  # June starts after May ends
    # the end of a month is after a day in it; a year spans its months
    assert mem.store.add_fact(RAVI, "x", 1, valid_from="2024-05-15", valid_to="2024-05", evidence=["e:1"]).new
    assert mem.store.add_fact(RAVI, "y", 1, valid_from="2024-03", valid_to="2024", evidence=["e:1"]).new
    with pytest.raises(MemoryStoreError, match="before valid_from"):
        mem.store.add_fact(RAVI, "z", 1, valid_from="2024-06", valid_to="2024-05-31", evidence=["e:1"])
    # offsets: 01:00+02:00 is 23:00 UTC the day before
    a = mem.store.add_fact(KAVYA, "desk", "A", valid_to="2024-04-30T23:30Z", evidence=["e:1"]).id
    b = mem.store.add_fact(KAVYA, "desk", "B", valid_from="2024-05-01T01:00+02:00", evidence=["e:2"]).id
    assert mem.store.fact(b).conflicts == [a]


@pytest.mark.parametrize("bad", ["2024-13-45", "2024-00", "2023-02-29", "2024-04-31", "2024-05-01T24:00",
                                 "2024-05-01T10:60", "2024-05-01T10:00:61", "2024-05-01T10:00+15:00", "0000"])
def test_impossible_dates_are_refused(mem, bad):
    with pytest.raises(MemoryStoreError, match="real ISO 8601"):
        mem.store.add_fact(RAVI, "start", "x", valid_from=bad, evidence=["e:1"])
    with pytest.raises(MemoryStoreError):
        Batch().fact(RAVI, "start", "x", observed_at=bad, evidence=["e:1"])
    with pytest.raises(MemoryStoreError):
        Batch().fact(RAVI, "start", "x", evidence=[{"ref": "e:1", "observed_at": bad}])


def test_real_dates_are_kept_as_written(mem):
    f = mem.store.add_fact(RAVI, "start", "x", valid_from="2024-02-29", valid_to="2024-12-31T23:59:59.5Z",
                           observed_at="2024-05-01 10:00", evidence=["e:1"])
    got = mem.store.fact(f.id)
    assert (got.valid_from, got.valid_to, got.observed_at) == ("2024-02-29", "2024-12-31T23:59:59.5Z",
                                                               "2024-05-01 10:00")
    assert M.time_bound("2024-02", upper=True) == "2024-02-29T23:59:59.999999999"
    assert M.time_bound("2024", upper=False) == "2024-01-01T00:00:00.000000000"


@pytest.mark.parametrize("where", ["value", "attribute", "name", "alias", "quote", "note", "unit", "kind"])
def test_text_with_a_lone_surrogate_is_refused_clearly(mem, where):
    bad = "bad\ud800"
    with pytest.raises(MemoryStoreError, match="broken character"):
        b = Batch()
        if where == "note":
            b.note("p", [("e:1", "h")], bad)
        elif where == "alias":
            b.entity("person", "Ravi Kumar", aliases=[bad])
        else:
            b.fact(("person", bad if where == "name" else "Ravi Kumar") if where != "kind" else (bad, "Ravi"),
                   bad if where == "attribute" else "city", bad if where == "value" else "Oslo",
                   unit=bad if where == "unit" else "",
                   evidence=[{"ref": "e:1", "quote": bad if where == "quote" else "Oslo"}])
        mem.submit(b)
    assert mem.store.counts()["facts"] == 0
    assert mem.store.find_entities(None, bad) == [] and mem.store.facts(attribute=bad) == []


def test_fetch_shows_one_chat_what_recall_shows_it(session):
    _ask(session, "askAAAA01", CHAT_A)
    _chat_result(session, CHAT_A, "zebra_secret", [["Kavya Raghunathan", "Pune"]])
    with Memory(session) as m:
        b = Batch(chat=CHAT_A)
        fid = b.fact(KAVYA, "city", "Pune", evidence=[{"result": "zebra_secret", "row": 1, "quote": "zebra cell"},
                                                      "e:7"])
        fid = m.submit(b).facts[0].id
        other = m.fetch([f"fact:{fid}"], CHAT_B)[0]
        assert [e["ref"] for e in other["evidence"]] == ["e:7"] and other["evidence_hidden"] == 1
        assert "zebra" not in repr(other)
        assert m.fetch([f"fact:{fid}"])[0]["evidence_hidden"] == 1               # no chat: no chat's tables
        own = m.fetch([f"fact:{fid}"], CHAT_A)[0]
        assert own["evidence_hidden"] == 0 and own["evidence"][0]["quote"] == "zebra cell"
        # forgotten: out of recall and the brief, and out of fetch unless asked for
        gone = m.store.add_fact(KAVYA, "phone", "555 0199", evidence=["e:8"]).id
        cm = m.chat(CHAT_A, create=True)
        tid = cm.add_turn("askAAAA01", "user", "Kavya's phone?").id
        m.forget([f"fact:{gone}", f"turn:{tid}"], CHAT_A)
        assert m.fetch([f"fact:{gone}", f"turn:{tid}"], CHAT_A) == [
            {"id": f"fact:{gone}", "error": "forgotten"}, {"id": f"turn:{tid}", "error": "forgotten"}]
        kept = m.fetch([f"fact:{gone}", f"turn:{tid}"], CHAT_A, include_forgotten=True)
        assert [r["status"] for r in kept] == ["forgotten", "forgotten"] and kept[0]["value"] == "555 0199"
        ent = m.fetch(["entity:1"], CHAT_A)[0]
        assert ent["facts"] == [fid]
        assert m.fetch(["entity:1"], CHAT_A, include_forgotten=True)[0]["facts"] == [fid, gone]
        m.forget(["entity:1"])
        assert m.fetch(["entity:1"]) == [{"id": "entity:1", "error": "forgotten"}]


# ---------------------------------------------------------------------------------------------- verifier round 2
def test_evidence_past_the_cap_is_kept_as_its_source_once_and_comes_back_when_room_is_made(session, monkeypatch):
    monkeypatch.setattr(M, "MAX_EVIDENCE_PER_FACT", 3)
    _ask(session, "askAAAA01", CHAT_A)
    _chat_result(session, CHAT_A, "rows", [["Northwind", "10"]] * 3)
    with Memory(session) as m:
        def write():
            b = Batch(chat=CHAT_A)      # no batch id: applied again each time, deduplicated by evidence keys
            b.fact(("company", "Fabrikam"), "size", 10,
                   evidence=[{"result": "rows", "row": r, "quote": "10"} for r in (1, 2, 3)] + ["e:4", "e:5"])
            return m.submit(b).facts[0]
        cuts = [write().evidence_cut for _ in range(3)]
        assert cuts == [2, 0, 0]                                           # counted once, not on every write
        f = m.store.fact(1)
        assert (f.n_evidence, f.evidence_more) == (3, 2)
        assert [e.label() for e in m.store.more_evidence(1)] == ["e:4", "e:5"]   # the refs are kept, not lost
        assert m.more_evidence("fact:1") == {"id": "fact:1", "refs": ["e:4", "e:5"], "hidden": 0, "total": 2}
        assert "+2 more" in next(h.text for h in m.recall("Fabrikam size", CHAT_A) if h.id == "fact:1")
    _delete_chat(session, CHAT_A, "askAAAA01")
    with Memory(session) as m:                    # the chat's rows went: the dataset refs move back under the cap
        f = m.store.fact(1)
        assert (f.n_evidence, f.evidence_more) == (2, 0) and [e.ref for e in f.evidence] == ["e:4", "e:5"]
        assert m.store.more_evidence(1) == []


def test_over_cap_evidence_of_another_chat_is_not_shown(session, monkeypatch):
    monkeypatch.setattr(M, "MAX_EVIDENCE_PER_FACT", 1)
    _ask(session, "askAAAA01", CHAT_A)
    _chat_result(session, CHAT_A, "rows", [["Northwind", "10"]] * 2)
    with Memory(session) as m:
        b = Batch(chat=CHAT_A)
        b.fact(NORTHWIND, "size", 10, evidence=["e:1", {"result": "rows", "row": 2, "quote": "10"}])
        m.submit(b)
        assert m.more_evidence("fact:1", CHAT_A)["refs"] == ["result:rows#2"]
        assert m.more_evidence("fact:1", CHAT_B) == {"id": "fact:1", "refs": [], "hidden": 1, "total": 1}
        assert m.more_evidence("fact:01")["error"] == "not a fact id"


def test_a_quote_from_a_chats_result_set_is_searchable_only_from_that_chat(session):
    _ask(session, "askAAAA01", CHAT_A)
    _ask(session, "askBBBB02", CHAT_B)
    _chat_result(session, CHAT_A, "alpha_rows", [["Ravi Kumar", "zebracorn"]])
    _chat_result(session, CHAT_B, "beta_rows", [["Ravi Kumar", "quokkafin"]])
    with Memory(session) as m:
        b = Batch(chat=CHAT_A)
        b.fact(NORTHWIND, "mascot", "unicorn", evidence=[{"result": "alpha_rows", "row": 1, "quote": "zebracorn cell"}])
        fid = m.submit(b).facts[0].id
        b = Batch(chat=CHAT_B)
        b.fact(NORTHWIND, "mascot", "unicorn", evidence=[{"result": "beta_rows", "row": 1, "quote": "quokkafin cell"},
                                                         {"ref": "e:9", "quote": "the pelicanword memo"}])
        assert m.submit(b).facts[0].id == fid                          # the same fact, evidence from both chats
        ids = lambda q, chat: [h.id for h in m.recall(q, chat)]       # noqa: E731
        assert ids("zebracorn", CHAT_B) == [] and ids("zebracorn", None) == []
        assert ids("zebracorn", CHAT_A) == [f"fact:{fid}"]
        assert ids("quokkafin", CHAT_A) == [] and ids("quokkafin", None) == []
        assert ids("quokkafin", CHAT_B) == [f"fact:{fid}"]
        for chat in (CHAT_A, CHAT_B, None):                             # a dataset quote: from everywhere, once
            assert ids("pelicanword", chat) == [f"fact:{fid}"]
            assert ids("Northwind mascot unicorn", chat).count(f"fact:{fid}") == 1
        assert "zebracorn" not in m.brief(CHAT_B, "zebracorn", 2000).text
        m.forget([f"fact:{fid}"])
        assert ids("zebracorn", CHAT_A) == [] and ids("pelicanword", None) == []
        assert m.store.conn.execute("SELECT COUNT(*) FROM mem_fts WHERE layer='fact'").fetchone()[0] == 0


@pytest.mark.parametrize("raw", ["fact:01", " fact:1", "fact:1 ", "fact:1\n", "fact:0", "Fact:1", "fact:１",
                                 "result:Totals", " result:totals", "fact:+1", "fact:1_0", 1, None])
def test_ids_are_accepted_only_as_the_memory_prints_them(mem, raw):
    w = mem.store.add_fact(KAVYA, "city", "Pune", evidence=["e:1"])
    assert w.id == 1 and M.parse_id(raw) is None
    assert mem.forget([raw])["forgotten"] == [] and mem.store.fact(1).status == "asserted"
    assert "error" in mem.fetch([raw])[0]
    assert M.parse_id("fact:1") == ("fact", 1) and M.parse_id("result:by_month") == ("result", "by_month")
    assert mem.forget(["fact:1"])["forgotten"] == ["fact:1"]


def test_a_fact_its_source_does_not_hold_word_for_word_is_shown_not_confirmed(mem):
    b = Batch("t:nc", chat=CHAT_A, extractor="collect")
    who = b.entity(*KAVYA)
    b.fact(who, "Rate", "$90/hr", evidence=[{"ref": "e:5", "quote": "rate 90 an hour"}], confidence=0.3,
           note="not found word for word in its source")
    b.fact(who, "Client", "Northwind", evidence=[{"ref": "e:6", "quote": "client: Northwind"}])
    res = mem.submit(b)
    weak, sure = (Memory._fact_line(mem.store.fact(r.id), CHAT_A) for r in res.facts)
    assert "NOT CONFIRMED (confidence 0.3: not found word for word in its source)" in weak
    assert "NOT CONFIRMED" not in sure and "no source kept" not in sure

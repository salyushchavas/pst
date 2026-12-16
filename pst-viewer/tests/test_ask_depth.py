"""Reading more with fewer tokens (made-up mailboxes and names only):

- "In depth" reads every conversation of the mailbox, not only those the search finds; mass and machine-sent
  mail is still never read;
- a reply's subject that repeats the one just before it, and a signature already sent, are not sent again;
- the pre-index finds candidates named in subjects such as "Service Agreement_ Ravi Kumar" and "Support
  Confirmation - Northwind-11-06-2026- Kavya Rao-02:00 PM" (the second only when the person's own address is in
  the conversation: a company such as "Harlow Bennett" reads like a name too);
- "Northwind/ Big Bank" is a partner and an end client, each in its own column.
"""
import types

import pytest

from conftest import run_ask
from fake_ai import OracleProvider, fallback_plan
from pstviewer import askjob, funnel, indexdb, preindex, store, units, verify
from pstviewer.askstore import AskStore, Ranked
from pstviewer.mask import Masker


# ------------------------------------------------------------------------------------------------ subjects
@pytest.mark.parametrize("subject,name", [
    ("Service Agreement_ Kavya Raghunathan", "Kavya Raghunathan"),
    ("RE: Welcome aboard_ Nikhil Hari Anand !!!", "Nikhil Hari Anand"),
    ("ON-DEMAND SERVICE AGREEMENT _Ravi Kumar Yadav__Northwind !!!", "Ravi Kumar Yadav"),
    ("Onboarding Checklist__ Jay Prakash Iyer !!!", "Jay Prakash Iyer"),
    ("Submission - Ravi Kumar - Java", "Ravi Kumar"),
    ("Assignment Amendment_ Kavitha", None),           # one word is not a name to go on
    ("Q3_Report_Final", None),
    ("Resume_Ravi_Kumar.pdf", None),
    ("Team Lunch_ Friday Noon", None),
    ("Invoice_ Acme Corp", None),
    ("Support Confirmation - Northwind-10-28-2026- Ravi Kumar - 11.30 AM EST", None),   # needs the address
])
def test_subject_name(subject, name):
    assert preindex._subject_name(subject) == name


def _person(pid, email, kind="freemail", names=()):
    p = preindex._Person(email=email, pid=pid, kind=kind)
    p.names.update(names)
    return p


def _item(subject):
    return preindex._Item(id=1, date="2026-11-06", day=1, parent=None, thread_key=None, message_id="",
                          in_reply_to="", subject=subject, att_count=0, newsletter=False)


def _fake(by_pid):
    """Just enough of the pre-index builder for its subject rules."""
    me = types.SimpleNamespace(by_pid=by_pid)
    me._own_address = types.MethodType(preindex._Builder._own_address, me)
    return me


SUPPORT = "Reg: Support Confirmation -Harlow Bennett-11-09-2026- Kavya Raghunathan-11:45 AM EST !!!"


def test_subject_person_needs_their_own_address():
    me = _fake({1: _person(1, "dana@acmetalent.test", "owner", ["Dana Owner"]),
                                       2: _person(2, "kavyar81@freemail.test")})
    found = preindex._Builder._subject_person(me, _item(SUPPORT), {1, 2})
    assert found is not None and found[0] == "Kavya Raghunathan" and found[1].email == "kavyar81@freemail.test"
    # no address of theirs in the conversation: neither the person nor the company that reads like a name
    assert preindex._Builder._subject_person(me, _item(SUPPORT), {1}) is None
    # the address shown with their name
    me.by_pid[3] = _person(3, "k.r.work@freemail.test", names=["Kavya Raghunathan"])
    assert preindex._Builder._subject_person(me, _item(SUPPORT), {1, 3})[1].pid == 3
    # two addresses that could be theirs: nothing is guessed
    me.by_pid[4] = _person(4, "kavya.r@freemail.test")
    assert preindex._Builder._subject_person(me, _item(SUPPORT), {1, 2, 4}) is None
    # a shorter form of the name, shown with an address that spells it
    me3 = _fake({6: _person(6, "kavyar81@freemail.test", names=["Kavya R"]),
                                        7: _person(7, "kavya.work@freemail.test", names=["Kavya Raghunathan"])})
    assert preindex._Builder._subject_person(me3, _item(SUPPORT), {6})[1].pid == 6
    assert preindex._Builder._subject_person(me3, _item(SUPPORT), {6, 7})[1].pid == 7     # the full name wins
    # a shown name that is someone else's, even with an address that could fit
    me4 = _fake({8: _person(8, "kavyar81@freemail.test", names=["Rohan Mehta"])})
    assert preindex._Builder._subject_person(me4, _item(SUPPORT), {8}) is None
    # a company address is never taken for the person's own
    me2 = _fake({5: _person(5, "kavya@northwind.test", "external")})
    assert preindex._Builder._subject_person(me2, _item(SUPPORT), {5}) is None


# ------------------------------------------------------------------------------------------------ companies
@pytest.mark.parametrize("field,value,out", [
    ("vendor", "Northwind/ Big Bank", [("vendor", "Northwind"), ("end_client", "Big Bank")]),
    ("implementation_partner", "Northwind / Big Bank",
     [("implementation_partner", "Northwind"), ("end_client", "Big Bank")]),
    ("end_client", "Northwind/Big Bank", [("implementation_partner", "Northwind"), ("end_client", "Big Bank")]),
    ("vendor", "N/A", [("vendor", "N/A")]),
    ("vendor", "Bluepeak Systems", [("vendor", "Bluepeak Systems")]),
    ("vendor", "a/b/c", [("vendor", "a/b/c")]),
    ("job_title", "QA/Test Lead", [("job_title", "QA/Test Lead")]),
])
def test_split_pair(field, value, out):
    assert verify.split_pair(field, value) == out


# ------------------------------------------------------------------------------------------------ tokens
def _all_units(session):
    conn = store.connect(session.dir / "mail.db", readonly=True)
    indexdb.attach(conn, session.dir)
    ranked = funnel.all_conversations(conn)
    us, blocks, metas = units.build_units(conn, session.dir / "blobs", ranked, askread_plan(), Masker(),
                                          unit_tokens=6000, resume_tokens=3000, cpt=4.0, start_unit=1, start_e=1,
                                          start_a=1, sent=set())
    return conn, ranked, us, blocks, {m.item_id: m for m in metas}


def askread_plan():
    from pstviewer.askstore import Plan
    return Plan.from_dict(fallback_plan("placements"))


def test_repeats_are_not_sent_twice(indexed_small):
    conn, ranked, us, blocks, metas = _all_units(indexed_small)
    assert us and blocks
    by_unit: dict[str, list] = {}
    for b in blocks:
        by_unit.setdefault(b.unit_id, []).append(b)
    dropped = 0
    for bs in by_unit.values():
        heads = [b for b in bs if b.kind == "header"]
        assert units.SUBJECT_PART in heads[0].text            # every unit starts with a subject
        for prev, cur in zip(heads, heads[1:]):
            if units.SUBJECT_PART not in cur.text:
                dropped += 1
                subject = lambda b: units._header_subject("x" + units.SUBJECT_PART + metas[b.item_id].subject)  # noqa
                assert subject(prev) == subject(cur)
        sigs = [b.text for b in bs if b.kind == "signature"]
        assert len(sigs) == len(set(sigs))
    assert dropped > 0


def test_all_conversations_is_every_conversation_person_mail_first(indexed_small):
    conn = store.connect(indexed_small.dir / "mail.db", readonly=True)
    indexdb.attach(conn, indexed_small.dir)
    every = funnel.all_conversations(conn)
    convs = [r.conv for r in every]
    assert len(convs) == len(set(convs)) and [r.rank for r in every] == list(range(1, len(every) + 1))
    assert set(convs) == {c for (c,) in conn.execute("SELECT DISTINCT conv FROM ix.item_flags")}
    bulk = {c for (c,) in conn.execute("SELECT conv FROM ix.item_flags GROUP BY conv HAVING min(mass) = 1")}
    assert bulk, "the small mailbox has bulk mail"
    first_bulk = min(i for i, c in enumerate(convs) if c in bulk)
    assert not (set(convs[first_bulk:]) - bulk - _machine(conn))      # bulk and machine mail come last
    some = set(convs[:3])
    assert not ({r.conv for r in funnel.all_conversations(conn, exclude=some)} & some)
    assert all(r.match == funnel.DEEP_MATCH and r.title is not None for r in every)


def _machine(conn) -> set:
    return {c for (c,) in conn.execute(
        """SELECT f.conv FROM ix.item_flags f GROUP BY f.conv HAVING sum(CASE WHEN EXISTS (
               SELECT 1 FROM ix.person_items pi JOIN ix.people p ON p.pid = pi.pid
               WHERE pi.item_id = f.item_id AND pi.role = 'from' AND p.kind = 'role') OR f.mass = 1
               THEN 0 ELSE 1 END) = 0""")}


def test_in_depth_sends_everything(indexed_small):
    """In depth keeps bulk emails, every attachment whole and every email of a thread; Moderate trims them."""
    conn = store.connect(indexed_small.dir / "mail.db", readonly=True)
    indexdb.attach(conn, indexed_small.dir)
    ranked = funnel.all_conversations(conn)
    kw = dict(unit_tokens=1300, resume_tokens=700, cpt=3.2, start_unit=1, start_e=1, start_a=1)
    mod = units.build_units(conn, indexed_small.dir / "blobs", ranked, askread_plan(), Masker(), sent=set(), **kw)
    deep = units.build_units(conn, indexed_small.dir / "blobs", ranked, askread_plan(), Masker(), sent=set(),
                             deep=True, **kw)
    items = lambda r: {b.item_id for b in r[1]}  # noqa: E731
    readable = {i for (i,) in conn.execute(
        """SELECT DISTINCT a.item_id FROM attachments a JOIN ix.att_text t ON t.blob = a.blob
           WHERE t.status IN ('ok','truncated') AND a.inline = 0 AND a.embedded_item_id IS NULL""")}
    every = {i for (i,) in conn.execute("SELECT item_id FROM ix.item_flags")}
    assert items(deep) == every                       # every email, bulk mail included
    assert items(mod) <= every
    att_items = {b.item_id for b in deep[1] if b.kind == "att_header"}
    assert readable <= att_items                       # every readable attachment is sent
    assert any("(whole file)" in b.text for b in deep[1] if b.kind == "att_header")
    assert sum(u.est_tokens for u in deep[0]) > sum(u.est_tokens for u in mod[0])


def _ranked_count(ask_dir) -> int:
    with AskStore(ask_dir) as st:
        return len(st.ranked())


def test_in_depth_reads_every_conversation(indexed_small, tmp_path):
    q = "Who was placed at Northwind Bank?"
    _, moderate = run_ask(indexed_small, q, OracleProvider(indexed_small.truth), ask_root=tmp_path / "a",
                          ledger=tmp_path / "l1.json")
    deep_dir = tmp_path / "a" / "deep"
    with AskStore(deep_dir, create=True) as st:
        st.put("request", q)
        st.put("kind", "question")
        st.put("depth", "deep")
    code, deep = run_ask(indexed_small, q, OracleProvider(indexed_small.truth), ask_root=tmp_path / "a",
                         ledger=tmp_path / "l2.json", ask_dir=deep_dir)
    with AskStore(deep) as st:          # In depth waits for Start, with what it will send and cost
        est = st.get("estimate")
        assert st.get("stopped") and not st.units() and est["deep"]
        assert est["convs"] == len(st.ranked()) and est["tokens"] > 0 and est["emails"] > 0
        assert AskStore.read_state(deep)["why"] == "confirm"
        assert askjob.confirm_label(est).startswith("Ready to read every conversation:")
        st.put("stopped", False)
        st.put("confirmed", True)
    code, deep = run_ask(indexed_small, q, OracleProvider(indexed_small.truth), ask_root=tmp_path / "a",
                         ledger=tmp_path / "l2.json", ask_dir=deep_dir)
    assert AskStore.read_state(deep)["state"] == "done"
    conn = store.connect(indexed_small.dir / "mail.db", readonly=True)
    indexdb.attach(conn, indexed_small.dir)
    every = {r.conv for r in funnel.all_conversations(conn)}
    with AskStore(deep) as st:
        read = {r.conv for r in st.ranked()}
        assert st.get("cap") == len(st.ranked())
        assert not st.ranked("over_cap")
    assert every <= read
    assert _ranked_count(deep) > _ranked_count(moderate)


def test_depth_reaches_the_store(tmp_path):
    from pstviewer.sessions import Manager
    Manager._create_store(tmp_path / "d", "q", "question", 0.0, depth="deep")
    Manager._create_store(tmp_path / "m", "q", "question", 0.0)
    with AskStore(tmp_path / "d") as d, AskStore(tmp_path / "m") as m:
        assert d.get("depth") == "deep" and m.get("depth") is None

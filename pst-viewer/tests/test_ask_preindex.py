"""preindex (spec 4.1.6-4.1.8) on the small synthetic mailbox: owner, eligible items, people, mass flags,
doc types, candidates, mentions, conversations, attachment text, atomic writes and process hygiene."""
import json
import os
import queue
import shutil
import signal
import sqlite3
import time
from types import SimpleNamespace

import pytest

import fake_ai
from pstviewer import docworker, indexdb, preindex
from pstviewer.textutil import loose, name_key


@pytest.fixture(scope="module")
def ix(indexed_small):
    con = sqlite3.connect(indexdb.db_path(indexed_small.dir))
    con.row_factory = sqlite3.Row
    yield con
    con.close()


def _flags(ix, item_id):
    return ix.execute("SELECT * FROM item_flags WHERE item_id=?", (item_id,)).fetchone()


def _cands(ix, key: str) -> list[sqlite3.Row]:
    return ix.execute("SELECT * FROM candidates WHERE name_key=?", (key,)).fetchall()


def _cid(ix, name: str) -> int:
    rows = _cands(ix, name_key(name))
    assert rows, f"candidate {name} not detected"
    return rows[0]["cid"]


# ---------------------------------------------------------------------------------------------- status and owner
def test_status_ready_and_version(indexed_small):
    st = indexdb.status(indexed_small.dir)
    assert st["state"] == "ready"
    assert indexdb.ready(indexed_small.dir)
    assert not (indexed_small.dir / "index" / "index.db.part").exists()


def test_owner_from_meta_stats(ix, indexed_small):
    meta = {r["key"]: r["value"] for r in ix.execute("SELECT key, value FROM meta")}
    owner = indexed_small.truth["owner"]
    assert meta["owner_email"] == owner["email"]
    assert meta["owner_domain"] == owner["domain"]
    names = json.loads(meta["owner_names"])
    assert "acmetalent" in [loose(n) for n in names]
    assert any(loose(owner["company"]) in loose(n) or loose(n) in loose(owner["company"]) for n in names
               if loose(n) != "acmetalent")
    assert meta["version"] == str(indexdb.VERSION)
    with indexdb.open_mail(indexed_small.dir) as con:
        assert indexdb.has_index(con)
        o = indexdb.owner(con)
        assert o["email"] == owner["email"] and o["domain"] == owner["domain"]


# ---------------------------------------------------------------------------------------------- eligible items
def test_only_eligible_items_are_flagged(ix, indexed_small):
    t = indexed_small.truth
    flagged = {r[0] for r in ix.execute("SELECT item_id FROM item_flags")}
    assert flagged == set(t["eligible"])
    assert not flagged & {int(k) for k in t["dups"]}            # duplicate copies (DUP)
    assert not flagged & set(t["non_mail"])                       # contacts, calendar items
    assert int(next(iter(t["embedded"]))) in flagged             # an attached .msg is eligible (E01)
    skilled = {r[0] for r in ix.execute("SELECT DISTINCT item_id FROM item_skills")}
    assert skilled <= flagged


def test_embedded_item_takes_parent_conversation(ix, indexed_small):
    for child, parent in indexed_small.truth["embedded"].items():
        assert _flags(ix, int(child))["conv"] == _flags(ix, parent)["conv"]


# ---------------------------------------------------------------------------------------------- people
def test_people_kinds_and_counts(ix, indexed_small):
    truth = indexed_small.truth["addresses"]
    rows = {r["email"]: r for r in ix.execute("SELECT * FROM people")}
    assert set(truth) <= set(rows)
    for email, want in truth.items():
        got = rows[email]
        assert got["kind"] == want["kind"], email
        assert (got["n_from"], got["n_to"]) == (want["n_from"], want["n_to"]), email
        assert got["domain"] == want["domain"]


def test_people_phones_from_own_signatures(ix, indexed_small):
    for email, want in indexed_small.truth["addresses"].items():
        if want.get("phone") and want["kind"] in ("external", "internal", "owner"):
            phones = json.loads(ix.execute("SELECT phones FROM people WHERE email=?", (email,)).fetchone()[0] or "[]")
            digits = "".join(ch for ch in want["phone"] if ch.isdigit())
            assert any(p.endswith(digits) for p in phones), email


# ---------------------------------------------------------------------------------------------- mass flags
def test_hotlists_and_blasts_are_mass(ix, indexed_small):
    mass = indexed_small.truth["cases"]["MASS"]
    for item_id in mass["hotlists"]:
        f = _flags(ix, item_id)
        assert f["mass"] == 1 and f["doc_type"] == "hotlist"
        assert "hotlist" in f["mass_reasons"].split(",")
    for item_id in mass["blasts"]:
        f = _flags(ix, item_id)
        assert f["mass"] == 1, item_id
        assert {"blast", "recipients", "bcc_only"} & set(f["mass_reasons"].split(","))


def test_placements_are_never_mass(ix, indexed_small):
    for p in indexed_small.truth["placements"]:
        if p["event"] in ("start", "placed", "offer_accepted"):
            f = _flags(ix, p["item"])
            if f is not None and f["doc_type"] in ("start_confirmation", "offer", "po_sow", "onboarding"):
                assert f["mass"] == 0, p["case"]


# ---------------------------------------------------------------------------------------------- doc types
def test_doc_types_of_planted_emails(ix, indexed_small):
    cases = indexed_small.truth["cases"]
    expected = {int(k): v for k, v in cases["P10"]["expect_doc_type"].items()}
    expected.update({int(k): v for k, v in cases["IN1"]["doc_types"].items()})
    expected[cases["D11"]["item"]] = "requirement"
    expected[cases["L01"]["item"]] = "po_sow"
    for item_id, want in expected.items():
        assert _flags(ix, item_id)["doc_type"] == want, item_id
    assert "start" in (_flags(ix, cases["P01"]["thread"]["start"])["cues"] or "").split(",")
    assert "start" not in (_flags(ix, cases["D11"]["item"])["cues"] or "").split(",")


def test_skills_never_from_signatures(ix, indexed_small):
    """D13: a vendor signature listing "Java | .NET | SAP | Salesforce | QA" tags none of them."""
    item = indexed_small.truth["cases"]["D13"]["signature_item"]
    fams = {r[0] for r in ix.execute("SELECT family FROM item_skills WHERE item_id=?", (item,))}
    assert "java" not in fams and "salesforce" not in fams and "sap" not in fams


def test_javascript_decoys_are_not_java(ix, indexed_small):
    for item_id in indexed_small.truth["cases"]["DECOYS"]["items"]:
        fams = {r[0] for r in ix.execute("SELECT family FROM item_skills WHERE item_id=?", (item_id,))}
        assert "java" not in fams, item_id


# ---------------------------------------------------------------------------------------------- candidates
@pytest.mark.parametrize("case", ["P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "R01", "R02"])
def test_planted_candidates_detected(ix, indexed_small, case):
    name = indexed_small.truth["cases"][case]["candidate"]
    rows = _cands(ix, name_key(name))
    assert rows, name
    assert any(loose(r["name"]) == loose(name) for r in rows)


def test_candidate_contacts_from_resume_or_subject(ix, indexed_small):
    t = indexed_small.truth["candidates"]
    want = t["Nikhil Varmaan"]
    row = _cands(ix, name_key("Nikhil Varmaan"))[0]
    assert set(want["emails"]) <= set(json.loads(row["emails"] or "[]"))


def test_no_candidates_from_job_subjects(ix, indexed_small):
    j01 = indexed_small.truth["cases"]["J01"]["items"]
    rows = ix.execute(f"SELECT name FROM candidates WHERE item_id IN ({','.join('?' * len(j01))})", j01).fetchall()
    assert rows == []
    names = {loose(r[0]) for r in ix.execute("SELECT name FROM candidates")}
    for bad in ("javadeveloper", "seniorconsultant", "northwindbank", "contosohealth", "professionalsummary",
                "curriculumvitae"):
        assert bad not in names


def test_n01_same_name_kept_apart_and_ambiguous(ix, indexed_small):
    case = indexed_small.truth["cases"]["N01"]
    rows = _cands(ix, name_key(case["candidate"]))
    assert len(rows) >= 2
    assert all(r["ambiguous"] == 1 for r in rows)
    emails = [set(json.loads(r["emails"] or "[]")) for r in rows]
    for e in case["emails"]:
        assert sum(e in s for s in emails) == 1, e


# ---------------------------------------------------------------------------------------------- mentions
def _mentioned(ix, cid: int, item_id: int) -> set[str]:
    return {r["how"] for r in ix.execute("SELECT how FROM candidate_mentions WHERE cid=? AND item_id=?",
                                         (cid, item_id))}


def test_mentions_link_placements_in_other_threads(ix, indexed_small):
    cases = indexed_small.truth["cases"]
    p07 = cases["P07"]
    assert _mentioned(ix, _cid(ix, p07["candidate"]), p07["placement_item"])
    p08 = cases["P08"]
    assert "email" in _mentioned(ix, _cid(ix, p08["candidate"]), p08["placement_item"])
    l01 = cases["L01"]           # "Varmaan, Nikhil" in a PO email of another thread
    assert "name" in _mentioned(ix, _cid(ix, l01["joins"]), l01["item"])


# ---------------------------------------------------------------------------------------------- conversations
def test_g01_generic_subjects_split_into_three_conversations(ix, indexed_small):
    threads = indexed_small.truth["cases"]["G01"]["threads"]
    convs = []
    for pair in threads:
        c = {_flags(ix, i)["conv"] for i in pair}
        assert len(c) == 1, pair
        convs.append(c.pop())
    assert len(set(convs)) == 3


def test_planted_threads_are_one_conversation(ix, indexed_small):
    for key in ("P01", "P02", "P03", "P06", "U01", "V02", "P11"):
        thread = indexed_small.truth["cases"][key]["thread"]
        items = [i for v in thread.values() for i in (v if isinstance(v, list) else [v])]
        assert len({_flags(ix, i)["conv"] for i in items}) == 1, key


def test_v02_other_vendor_thread_is_another_conversation(ix, indexed_small):
    case = indexed_small.truth["cases"]["V02"]
    main = _flags(ix, case["thread"]["submission"])["conv"]
    others = [i for i in case["items"] if i not in case["thread"].values()]
    assert others and all(_flags(ix, i)["conv"] != main for i in others)


def test_c_thread_keys_kept(ix, indexed_small):
    item = indexed_small.truth["cases"]["P07"]["placement_item"]
    assert _flags(ix, item)["conv"].startswith("c:")
    others = [r[0] for r in ix.execute("SELECT conv FROM item_flags WHERE conv LIKE 't:%'")]
    assert others and all("#" in c for c in others)


# ---------------------------------------------------------------------------------------------- attachments
def _att(ix, blob):
    return ix.execute("SELECT * FROM att_text WHERE blob=?", (blob,)).fetchone()


def test_att_text_statuses(ix, indexed_small):
    cases = indexed_small.truth["cases"]
    assert _att(ix, cases["R03"]["blob"])["status"] == "scanned"
    r05 = _att(ix, cases["R05"]["blob"])
    assert r05["status"] == "truncated" and r05["pages_read"] == 6 and r05["is_resume"] == 1
    r01 = _att(ix, cases["R01"]["blob"])
    assert r01["hidden_text"] == 1 and cases["R01"]["hidden"] not in r01["text"]
    for blob in cases["X01"]["blobs"]:
        assert _att(ix, blob)["is_tracker"] == 1
    for blob, meta in indexed_small.truth["blobs"].items():
        row = _att(ix, blob)
        if row is not None and meta.get("is_resume") and row["status"] in ("ok", "truncated"):
            assert row["is_resume"] == 1, meta["filename"]


def test_pdf_reread_rule(ix, indexed_small):
    """A non-resume PDF under the size limit is read again in full; a resume stays at 6 pages."""
    case = indexed_small.truth["cases"]["PDF_REREAD"]
    row = _att(ix, case["blob"])
    assert row["status"] == "ok" and row["pages_read"] == case["pages"]
    assert case["word"] in row["text"]
    hits = ix.execute("SELECT rowid FROM fts_att WHERE fts_att MATCH ?", (case["word"],)).fetchall()
    assert hits


def test_att_text_only_for_eligible_items(ix, indexed_small):
    con = sqlite3.connect(indexed_small.db_path)
    try:
        eligible = set(indexed_small.truth["eligible"])
        allowed = {r[0] for r in con.execute("SELECT DISTINCT blob FROM attachments WHERE blob IS NOT NULL AND item_id IN "
                                            f"({','.join(map(str, eligible))})")}
    finally:
        con.close()
    stored = {r[0] for r in ix.execute("SELECT blob FROM att_text")}
    assert stored <= allowed


# ---------------------------------------------------------------------------------------------- build behaviour
def _opts(**kw):
    return preindex.PreindexOptions(**{**fake_ai.PREINDEX_DEFAULTS, **kw})


def test_failed_build_leaves_no_index(session_copy, synth_small, monkeypatch):
    s = session_copy(synth_small)

    def progress(stage, done, total):
        if stage == "candidates":
            raise RuntimeError("stop here")

    with pytest.raises(RuntimeError):
        preindex.build(s.dir, _opts(), progress)
    idx = s.dir / "index"
    assert not (idx / "index.db").exists()
    assert not (idx / "index.db.part").exists()


def test_build_installs_no_signal_handler_and_closes_its_pool(session_copy, synth_small, monkeypatch):
    s = session_copy(synth_small)
    calls = []
    monkeypatch.setattr(signal, "signal", lambda *a: calls.append(a))
    pools = []
    before = signal.getsignal(signal.SIGTERM)
    stats = preindex.build(s.dir, _opts(), lambda *a: None, on_pool=pools.append)
    assert calls == []
    assert signal.getsignal(signal.SIGTERM) is before
    assert isinstance(stats, dict)
    assert (s.dir / "index" / "index.db").exists() and not (s.dir / "index" / "index.db.part").exists()
    assert len(pools) == 1 and pools[0].pgids == []


def _gone(pgid: int, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.05)
    return False


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_docpool_close_kills_every_worker_group(tmp_path, monkeypatch):
    seen: list[list[int]] = []
    pool = docworker.DocPool(2, 20.0, 1.0, on_change=lambda pgids: seen.append(list(pgids)))
    try:
        f = tmp_path / "a.txt"
        f.write_text("Java developer, 5 years")
        r = pool.extract(f, "txt", limit=1000, pdf_pages=6)
        assert r.status == "ok" and "Java developer" in r.text
        live = pool.pgids
        assert live
    finally:
        pool.close()
    assert pool.pgids == []
    assert seen and seen[-1] == []
    for pgid in live:
        assert _gone(pgid), pgid
    pool.close()      # idempotent


class _FakeWorker:
    """Stands in for docworker._Worker: answers every request at once, unless it died (or cannot start)."""
    cannot_start = False

    def __init__(self, memory_gb: float):
        if _FakeWorker.cannot_start:
            raise OSError("no more processes")
        self.dead = False
        self.answers: queue.Queue = queue.Queue()
        worker = self

        class _Stdin:
            def write(self, data: bytes) -> None:
                worker.answers.put(None if worker.dead else b'{"status": "ok", "text": "hello"}')

            def flush(self) -> None:
                pass

        self.proc = SimpleNamespace(stdin=_Stdin(), pid=0)

    @property
    def pgid(self) -> int:
        return 0

    def alive(self) -> bool:
        return True

    def kill(self) -> None:
        self.dead = True


def test_docpool_never_waits_for_a_worker_that_could_not_start(tmp_path, monkeypatch):
    """A worker dies and its replacement cannot be started: reading goes on (as failed) instead of waiting
    forever for an idle worker, and the slot is filled again once workers can start."""
    monkeypatch.setattr(docworker, "_Worker", _FakeWorker)
    monkeypatch.setattr(_FakeWorker, "cannot_start", False)
    pool = docworker.DocPool(1, 1.0, 1.0, on_change=lambda pgids: None)
    f = tmp_path / "a.txt"
    try:
        assert pool.extract(f, "txt", limit=100, pdf_pages=1).status == "ok"
        pool._workers[0].dead = True
        _FakeWorker.cannot_start = True
        assert pool.extract(f, "txt", limit=100, pdf_pages=1).note == "worker"
        assert pool._workers == []
        start = time.monotonic()
        r = pool.extract(f, "txt", limit=100, pdf_pages=1)
        assert r.status == "failed" and r.note == "no worker" and time.monotonic() - start < 3
        _FakeWorker.cannot_start = False
        assert pool.extract(f, "txt", limit=100, pdf_pages=1).status == "ok"
        assert len(pool._workers) == 1
    finally:
        pool.close()


def test_docworker_environment_has_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_never_inherited")
    monkeypatch.setenv("PSTV_ASK_CODE", "ask-code")
    monkeypatch.setenv("PSTV_ACCESS_CODE", "site-code")
    envs = []
    real = docworker.subprocess.Popen

    def spy(*a, **kw):
        envs.append(kw.get("env"))
        return real(*a, **kw)

    monkeypatch.setattr(docworker.subprocess, "Popen", spy)
    pool = docworker.DocPool(1, 20.0, 1.0, on_change=lambda pgids: None)
    try:
        f = tmp_path / "a.txt"
        f.write_text("hello")
        assert pool.extract(f, "txt", limit=100, pdf_pages=1).status == "ok"
    finally:
        pool.close()
    assert envs, "the docworker was not started through subprocess.Popen"
    for env in envs:
        assert env is not None
        assert not {"GROQ_API_KEY", "PSTV_ASK_CODE", "PSTV_ACCESS_CODE"} & set(env)


def test_rebuild_replaces_index_atomically(session_copy, indexed_small):
    s = session_copy(indexed_small)
    old = (s.dir / "index" / "index.db").stat().st_ino
    assert fake_ai.run_preindex(s.dir) == 0
    assert (s.dir / "index" / "index.db").stat().st_ino != old
    assert indexdb.ready(s.dir)
    shutil.rmtree(s.dir / "index")
    assert indexdb.status(s.dir) == {"state": "missing"}

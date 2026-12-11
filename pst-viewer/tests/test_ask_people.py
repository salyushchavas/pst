"""people (spec 4.4.5): the directory equals truth.people, requested columns, the person timeline and the
template summary (sentences only from verified facts)."""
import re

import pytest

import synth
from pstviewer import funnel, indexdb, people


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


@pytest.fixture(scope="module")
def directory(conn):
    return people.directory_rows(conn)


def v(row, key):
    return row.info["cells"][key]["v"]


def _emails(row) -> set[str]:
    raw = v(row, "emails")
    return set() if raw == "Not stated" else {e.strip() for e in re.split(r"[;,]\s*", raw) if e.strip()}


def _digits(s) -> str:
    d = "".join(ch for ch in str(s or "") if ch.isdigit())
    return d[-10:]


def test_directory_matches_truth(directory, indexed_small):
    rows, _ = directory
    truth = indexed_small.truth["people"]
    assert len(rows) == len(truth)
    index: dict[tuple, list] = {}
    for r in rows:
        assert r.info["kind"] == "directory" and r.anchored
        index.setdefault((v(r, "company"), synth.name_key(v(r, "person"))), []).append(r)
    for want in truth:
        key = (want["company"], synth.name_key(want["person"]))
        cands = index.get(key)
        assert cands, f"missing directory row {key}"
        got = next((r for r in cands if _emails(r) == set(want["emails"])), None)
        assert got is not None, (key, want["emails"], [_emails(r) for r in cands])
        if want["kind"] == "person":
            assert int(got.info["cells"]["emails_exchanged"]["norm"]) == want["emails_exchanged"], key
            assert v(got, "first_seen").startswith(want["first_seen"]) and v(got, "last_seen").startswith(want["last_seen"])
            if want.get("phone"):
                phones = {_digits(x) for x in re.split(r"[;,]", v(got, "phone"))}
                assert _digits(want["phone"]) in phones, key
        else:
            assert v(got, "emails_exchanged").startswith("0 (mentioned in ")


def test_directory_merging_rules(directory):
    rows, _ = directory
    by = {}
    for r in rows:
        by.setdefault(synth.name_key(v(r, "person")), []).append(r)
    rhea = by[synth.name_key("Rhea Castellan")]
    assert len(rhea) == 1 and _emails(rhea[0]) == {"rhea@bluepeak.test", "r.castellan@bluepeak.test"}
    owen = by[synth.name_key("Owen Partridge")]
    assert sorted(v(r, "company") for r in owen) == ["bluepeak.test", "larkspurtech.test"]
    companies = {v(r, "company") for r in rows}
    assert "(personal email)" in companies and "(candidate)" in companies
    assert not any("freemail.test" == c for c in companies)
    emails = {e for r in rows for e in _emails(r)}
    assert "dana@acmetalent.test" not in emails           # the owner is left out
    assert "jobs@acmetalent.test" not in emails           # role addresses are left out


def test_candidates_who_never_emailed(directory, indexed_small):
    rows, _ = directory
    never = [c for c in indexed_small.truth["candidates"].values() if c.get("never_emailed")]
    cand_rows = [r for r in rows if v(r, "company") == "(candidate)"]
    assert len(cand_rows) == sum(1 for p in indexed_small.truth["people"] if p["kind"] == "candidate")
    assert len(cand_rows) >= 4 and never
    aditi = next(r for r in cand_rows if v(r, "person") == "Aditi Ramaswamy")
    assert "Java" in v(aditi, "skills")


def test_directory_sources_and_metas(directory):
    rows, metas = directory
    meta_ids = {m.item_id for m in metas}
    for r in rows[:50]:
        for s in r.info["cells"]["person"]["src"]:
            assert s["item_id"] in meta_ids


def test_requested_columns():
    cols = people.directory_columns("all vendors with email and phone")
    shown = [c["key"] for c in cols if not c["hidden"]]
    assert shown == ["company", "person", "emails", "phone"]
    assert [c["key"] for c in cols] == people.DIRECTORY_COLUMNS
    everyone = people.directory_columns("Everyone in this mailbox")
    assert all(not c["hidden"] for c in everyone)
    tech = people.directory_columns("all clients and the skills they hire for")
    assert {"company", "skills"} <= {c["key"] for c in tech if not c["hidden"]} or \
        {"company", "hires_for"} <= {c["key"] for c in tech if not c["hidden"]}


def test_person_timeline(conn, indexed_small):
    who = funnel.resolve_person(conn, synth.PERSON_EMAIL)[0]
    timeline, metas = people.person_timeline(conn, who)
    assert timeline
    dates = [t["date"] for t in timeline]
    assert dates == sorted(dates, reverse=True)
    assert [t["n"] for t in timeline] == sorted(t["n"] for t in timeline) or len({t["n"] for t in timeline}) == len(timeline)
    ids = {t["item_id"] for t in timeline}
    assert set(indexed_small.truth["cases"]["P01"]["items"]) <= ids
    assert indexed_small.truth["cases"]["L01"]["item"] in ids           # "Varmaan, Nikhil"
    assert not ids & set(indexed_small.truth["cases"]["MASS"]["items"])
    assert {m.item_id for m in metas} >= ids
    for t in timeline:
        assert len(t["subject"]) <= 80
        assert set(t) >= {"n", "date", "direction", "doc_type", "subject", "counterpart", "skills", "item_id"}


def _cell(v, norm=None, fid=1):
    return {"v": v, "norm": norm if norm is not None else v, "src": [{"fact_id": fid}], "also": [], "flag": "ok"}


def test_template_summary_only_from_given_facts():
    timeline = [{"n": 1, "date": "2024-03-08T10:00:00Z", "item_id": 3}, {"n": 2, "date": "2024-02-02T10:00:00Z",
                                                                         "item_id": 1}]
    who = {"cid": 1, "name": "Nikhil Varmaan", "email": synth.PERSON_EMAIL, "n_items": 3}
    rows = [
        {"id": 1, "cells": {"event": _cell("Submitted", "submitted", 1), "event_date": _cell("2024-02-02", fid=2),
                            "vendor": _cell("Bluepeak Systems", fid=3)}},
        {"id": 2, "cells": {"event": _cell("Interview", "interview", 4)}},
        {"id": 3, "cells": {"event": _cell("Started", "start", 5), "event_date": _cell("2024-03-11", fid=6),
                            "end_client": _cell("Northwind Bank", fid=7), "vendor": _cell("Bluepeak Systems", fid=8),
                            "rate": _cell("$68/hr", fid=9), "technology": _cell("Java", "java", 10)}},
    ]
    out = people.template_summary(rows, timeline, who)
    texts = [s["text"] for s in out]
    assert texts[0].startswith("3 emails from Feb 2, 2024 to Mar 8, 2024")
    assert any(t.startswith("Submitted 1 time") and "Bluepeak Systems" in t for t in texts)
    assert "Interviews: 1." in texts
    placed = next(t for t in texts if t.startswith("Placed"))
    assert "Northwind Bank" in placed and "Bluepeak Systems" in placed and "$68/hr" in placed
    assert any(t.startswith("Skills seen") and "Java" in t for t in texts)
    for s in out:
        assert s["src"] and all(("fact_id" in x) or ("item_id" in x) for x in s["src"])
    alone = people.template_summary([], timeline, who)
    assert [s["text"] for s in alone] == [texts[0]]           # no facts: only the email count
    assert people.template_summary([], [], who) == []


def test_template_summary_tells_one_placement_once():
    """"Placed" and "Started" on the same day at the same client are one placement: one sentence, the fuller one."""
    who = {"cid": 1, "name": "Nikhil Varmaan", "email": synth.PERSON_EMAIL, "n_items": 2}
    rows = [
        {"id": 1, "cells": {"event": _cell("Placed", "placed", 1), "event_date": _cell("2024-03-11", fid=2),
                            "end_client": _cell("Northwind Bank", fid=3)}},
        {"id": 2, "cells": {"event": _cell("Started", "start", 4), "event_date": _cell("2024-03-11", fid=5),
                            "end_client": _cell("Northwind Bank", fid=6), "vendor": _cell("Bluepeak Systems", fid=7),
                            "rate": _cell("$68/hr", fid=8)}},
    ]
    placed = [s["text"] for s in people.template_summary(rows, [], who) if s["text"].startswith("Placed")]
    assert placed == ["Placed at Northwind Bank via Bluepeak Systems, start Mar 11, 2024, $68/hr."]

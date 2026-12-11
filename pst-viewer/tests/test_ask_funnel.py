"""funnel (spec 4.3.3) on the large synthetic mailbox: recall over planted placements, decoys, mass piles,
the company group, dates per conversation, stage counts, rank order, eligible items only, safe FTS phrases."""
import dataclasses

import pytest

import synth
from conftest import TODAY, make_plan
from pstviewer import askplan, funnel, indexdb

PLACED = {"offer_accepted", "placed", "start"}


@pytest.fixture(scope="module")
def conn(indexed_large):
    c = indexdb.open_mail(indexed_large.dir)
    yield c
    c.close()


@pytest.fixture(scope="module")
def truth(indexed_large):
    return indexed_large.truth


def plan_for(conn, truth, question):
    return askplan.validate(truth["questions"][question]["plan"], question, askplan.mailbox_stats(conn), TODAY)


@pytest.fixture(scope="module")
def java2024(conn, truth):
    plan = plan_for(conn, truth, synth.Q_JAVA_2024)
    return plan, funnel.run(conn, plan)


def conv_of(conn, item_id: int) -> str | None:
    row = conn.execute("SELECT conv FROM ix.item_flags WHERE item_id=?", (item_id,)).fetchone()
    return row[0] if row else None


def test_plan_from_truth(java2024):
    plan, _ = java2024
    assert plan.skills == ["java"]
    assert set(plan.events) == PLACED and plan.event_filter_required
    assert (plan.date_from, plan.date_to) == ("2024-01-01", "2024-12-31")


def test_recall_over_planted_placements(conn, truth, java2024):
    _, res = java2024
    ranked = {r.conv for r in res.ranked}
    want = [p for p in truth["placements"]
            if p["skill"] == "java" and p["event"] in PLACED and "2024-01-01" <= p["date"] <= "2024-12-31"
            and not p.get("held_out") and not p.get("no_skill_evidence")]
    assert len(want) >= 25
    missed = [p for p in want if conv_of(conn, p["item"]) not in ranked]
    recall = 1 - len(missed) / len(want)
    assert recall >= 0.95, [(p["case"], p["candidate"]) for p in missed][:20]


@pytest.mark.parametrize("case,key", [("P07", "placement_item"), ("P08", "placement_item"), ("T03", "start"),
                                      ("L01", "item")])
def test_s6_and_s4_cases_found(conn, truth, java2024, case, key):
    _, res = java2024
    c = truth["cases"][case]
    assert conv_of(conn, c[key]) in {r.conv for r in res.ranked}, case


def test_p10_found(conn, truth, java2024):
    _, res = java2024
    start = truth["cases"]["P10"]["thread"]["start"]
    assert conv_of(conn, start) in {r.conv for r in res.ranked}


def test_s6_links_and_match_label(conn, truth, java2024):
    _, res = java2024
    names = {(lk.name, lk.how) for lk in res.links}
    assert ("Rohan Talwarkar", "subject") in names or ("Rohan Talwarkar", "resume") in names
    p07 = conv_of(conn, truth["cases"]["P07"]["placement_item"])
    r = next(r for r in res.ranked if r.conv == p07)
    assert "Rohan Talwarkar" in r.match and "linked to a Java" in r.match
    for lk in res.links:
        assert lk.family == "java" and len(lk.quote) <= 200


def test_javascript_decoys_never_selected(truth, java2024):
    _, res = java2024
    decoys = set(truth["cases"]["DECOYS"]["items"])
    for r in res.ranked:
        assert not decoys & set(r.item_ids), r.conv


def test_mass_items_only_in_piles(truth, java2024):
    _, res = java2024
    mass = set(truth["cases"]["MASS"]["items"])
    for r in res.ranked:
        assert not mass & set(r.item_ids), r.conv
    piles = {p["name"]: p for p in res.piles}
    assert piles["mass"]["count"] >= 4 and res.set_aside == piles["mass"]["count"]
    assert set(piles["mass"]["sample"]) <= set(truth["eligible"])


def test_stage_counts_consistent(java2024):
    _, res = java2024
    stages = {s["name"]: s for s in res.stages}
    counts = [s["count"] for s in sorted(res.stages, key=lambda s: s["n"])]
    assert res.stages[0]["count"] == res.matched
    assert res.matched >= res.set_aside
    assert all(isinstance(c, int) and c >= 0 for c in counts)
    assert stages and len(res.ranked) <= res.matched
    last = sorted(res.stages, key=lambda s: s["n"])[-1]
    assert last["count"] == len(res.ranked)


def test_ranked_order_and_shape(java2024, truth):
    _, res = java2024
    ranks = [r.rank for r in res.ranked]
    assert ranks == sorted(ranks)
    assert len({r.conv for r in res.ranked}) == len(res.ranked)
    eligible = set(truth["eligible"])
    for r in res.ranked:
        assert set(r.item_ids) <= eligible          # empty for conversations reached only through S6
        assert r.item_ids or r.cids
        assert r.first_date <= r.last_date
    best = res.ranked[0]
    assert best.score >= res.ranked[-1].score


def test_only_eligible_items(conn, truth, java2024):
    _, res = java2024
    dups = {int(k) for k in truth["dups"]} | set(truth["non_mail"])
    for r in res.ranked:
        assert not dups & set(r.item_ids)


def test_s4_dates_per_conversation(conn, truth):
    """T03: the submission is from 2023, the start from 2024: the conversation is kept, whole."""
    plan = plan_for(conn, truth, synth.Q_JAVA_2024)
    res = funnel.run(conn, plan)
    t03 = truth["cases"]["T03"]
    conv = conv_of(conn, t03["start"])
    assert conv_of(conn, t03["submission"]) == conv
    assert conv in {r.conv for r in res.ranked}
    narrow = dataclasses.replace(plan, date_from="2021-01-01", date_to="2021-06-30")
    res2 = funnel.run(conn, narrow)
    assert res2.ranked == [] or all(r.last_date >= "2020-11-01" for r in res2.ranked)
    assert any(p["name"] == "outside_dates" for p in res2.piles)


def test_company_group(conn, truth):
    """CO1: "Java placements at Northwind Bank" keeps only conversations that also name Northwind."""
    plan = plan_for(conn, truth, synth.Q_JAVA_NORTHWIND)
    assert plan.company and "northwind" in plan.company.lower()
    res = funnel.run(conn, plan)
    assert res.ranked
    piles = {p["name"]: p["count"] for p in res.piles}
    assert piles.get("no_company", 0) > 0
    ch = truth["cases"]["P02"]["thread"]["start"]          # a Contoso Health placement: S6 must not add it back
    assert conv_of(conn, ch) not in {r.conv for r in res.ranked}
    nb = truth["cases"]["P01"]["thread"]["start"]
    assert conv_of(conn, nb) in {r.conv for r in res.ranked}


def test_event_filter_pile(conn, truth, java2024):
    _, res = java2024
    piles = {p["name"]: p["count"] for p in res.piles}
    assert piles.get("no_event_words", 0) > 0          # Java requirements with no placement words


def test_exclude_convs(conn, java2024):
    plan, res = java2024
    first = {r.conv for r in res.ranked[:5]}
    again = funnel.run(conn, plan, exclude_convs=first)
    assert not first & {r.conv for r in again.ranked}
    assert len(again.ranked) == len(res.ranked) - len(first)


def test_guidewire_skill_word(conn, truth):
    plan = plan_for(conn, truth, synth.Q_GUIDEWIRE)
    assert plan.skills == [] and any("guidewire" in w.lower() for w in plan.skill_words)
    res = funnel.run(conn, plan)
    u01 = truth["cases"]["U01"]["thread"]["start"]
    assert conv_of(conn, u01) in {r.conv for r in res.ranked}


@pytest.mark.parametrize("word", ['Java"', 'Spring*', '"*"', 'NEAR(x', "a'b\"c", "-", "AND", "OR NOT"])
def test_fts_phrases_sanitised(conn, word):
    plan = make_plan(skills=[], skill_words=[word], extra_terms=[word], company=word, events=["start"],
                     event_filter_required=True)
    res = funnel.run(conn, plan)          # never raises
    assert isinstance(res.ranked, list)


def test_no_skills_words_or_company_uses_events(conn, truth):
    plan = make_plan(events=["start"], event_filter_required=True, date_from="2024-01-01", date_to="2024-12-31")
    res = funnel.run(conn, plan)
    assert res.ranked
    start = truth["cases"]["P01"]["thread"]["start"]
    assert conv_of(conn, start) in {r.conv for r in res.ranked}


def test_resolve_person(conn, truth):
    found = funnel.resolve_person(conn, synth.PERSON_EMAIL)
    assert found and found[0].get("email") == synth.PERSON_EMAIL
    by_name = funnel.resolve_person(conn, "Varmaan, Nikhil")
    assert by_name and synth.name_key(by_name[0]["name"]) == synth.name_key("Nikhil Varmaan")
    two = funnel.resolve_person(conn, "Priya Sharma")
    assert len(two) >= 2
    assert funnel.resolve_person(conn, "Nobody Atallhere") == []


def test_person_convs(conn, truth):
    who = funnel.resolve_person(conn, synth.PERSON_EMAIL)[0]
    res = funnel.person_convs(conn, who)
    convs = {r.conv for r in res.ranked}
    for item in truth["cases"]["P01"]["items"]:
        assert conv_of(conn, item) in convs
    dates = [r.last_date for r in res.ranked]
    assert dates == sorted(dates, reverse=True)


def test_javascript_question_finds_nodejs_and_typescript_threads(conn, truth):
    """A JavaScript question also searches Node.js and TypeScript (skills.expand): placement threads that name
    only "Node.js" or "TypeScript" are found."""
    plan = make_plan(skills=["javascript"], events=sorted(PLACED), event_filter_required=True)
    res = funnel.run(conn, plan)
    ranked = {r.conv for r in res.ranked}
    want = [p for p in truth["placements"] if p["skill"] == "javascript" and p["event"] in PLACED
            and not p.get("held_out") and not p.get("no_skill_evidence")]
    assert want
    missed = [(p["case"], p["candidate"]) for p in want if conv_of(conn, p["item"]) not in ranked]
    assert not missed, missed


def _events_plan(events, date_from, date_to, meaning="event"):
    return make_plan(skills=[], events=events, event_filter_required=True, date_from=date_from, date_to=date_to,
                     date_meaning=meaning)


def test_near_events_read_only_conversations_with_that_event_near_the_dates(conn, truth):
    """"Interviews in March 2024": an interview is dated by its email or a week or two from it, so only
    conversations with an interview email sent from 21 days before to 7 days after are read (the wide 60/30-day
    window is for placements, whose start is written weeks ahead). Every March interview is still read, and far
    fewer conversations are."""
    plan = _events_plan(["interview"], "2024-03-01", "2024-03-31")
    res = funnel.run(conn, plan)
    read = {r.conv for r in res.ranked}
    want = [p for p in truth["placements"] if p["event"] == "interview" and not p["held_out"]
            and p["date"].startswith("2024-03")]
    assert want and all(conv_of(conn, p["item"]) in read for p in want)
    wide = funnel._Funnel(conn, plan, set())
    wide.near = None
    assert len(res.ranked) < len(wide.run().ranked) / 2


@pytest.mark.parametrize("events,meaning,near", [
    (["interview"], "event", True),
    (["submitted", "interview"], "event", True),
    (["start"], "event", False),                       # a start is written weeks before it
    (["interview", "start"], "event", False),
    (["interview"], "email", False),                   # "emails from March": the window is the dates themselves
])
def test_near_window_only_for_near_events_dated_by_event(events, meaning, near):
    plan = _events_plan(events, "2024-03-01", "2024-03-31", meaning)
    got = funnel._near_window(plan)
    assert (got == ("2024-02-09", "2024-04-07")) if near else got is None
    assert funnel._near_window(dataclasses.replace(plan, event_filter_required=False)) is None

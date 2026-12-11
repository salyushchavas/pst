"""Review round J, funnel (finding 15): with the near-event window, each set-aside conversation goes in the pile
that says truly why. Outside the dates: no email in the dates. No event words: no email shows the event (the
"include submissions" hint keys on this pile). Its own pile: in the dates and showing the event, but no email
showing it was sent near the dates. The near window never drops a conversation whose event email is in the dates."""
import pytest

from conftest import make_plan
from pstviewer import funnel, indexdb

MARCH = ("2024-03-01", "2024-03-31")


@pytest.fixture(scope="module")
def conn(indexed_large):
    c = indexdb.open_mail(indexed_large.dir)
    yield c
    c.close()


def _plan(**kw):
    return make_plan(events=["interview"], event_filter_required=True, date_from=MARCH[0], date_to=MARCH[1], **kw)


def _run(conn, plan):
    f = funnel._Funnel(conn, plan, set())
    res = f.run()
    return f, res


def _all_convs(f, plan):
    """Every conversation S1-S3 kept, with its items (no sample limit), for checking the piles."""
    hits = f.group_a() if (plan.skills or plan.skill_words) else {}
    ids = set(hits) if hits else (f.group_b() if plan.company else f.event_items())
    info = f.ix.items(ids)
    convs = {it.conv for it in info.values() if not it.mass}
    return f.ix.conv_items(convs)


@pytest.mark.parametrize("kw", [dict(skills=["java"]), dict(skill_words=["java"]), dict(company="Northwind Bank")])
def test_near_piles_say_why(conn, kw):
    plan = _plan(**kw)
    f, res = _run(conn, plan)
    piles = {p["name"]: p for p in res.piles}
    # Conversations in March with no interview email are "no interview", not "outside the dates", and keep the hint.
    assert piles["no_event_words"]["count"] > 0
    assert piles["event_not_near"]["count"] > 0
    assert piles["event_not_near"]["label"] == "conversations in the dates with no email about interviews near them"
    stages = {s["n"]: s for s in res.stages}
    assert stages[4]["label"] == "conversations with an email in the dates"
    assert stages[5]["label"] == "conversations with an email about interviews near the dates"
    assert stages[4]["count"] - piles["no_event_words"]["count"] - piles["event_not_near"]["count"] \
        == stages[5]["count"]

    conv_items = _all_convs(f, plan)
    by_item = {it.item_id: it.conv for items in conv_items.values() for it in items}
    for i in piles["outside_dates"]["sample"]:
        assert not f.in_dates(conv_items[by_item[i]])
    for i in piles["no_event_words"]["sample"]:
        items = conv_items[by_item[i]]
        assert f.in_dates(items)
        assert not any(not it.mass and funnel._shows_event(it, f.evs, f.docs) for it in items)
    for i in piles["event_not_near"]["sample"]:
        items = conv_items[by_item[i]]
        assert f.in_dates(items) and not f.event_near(items)
        assert any(not it.mass and funnel._shows_event(it, f.evs, f.docs) for it in items)


def test_near_reads_the_same_conversations(conn):
    """The piles changed, not what is read: every read conversation has an interview email near the dates."""
    plan = _plan(skills=["java"])
    f, res = _run(conn, plan)
    items = f.ix.conv_items([r.conv for r in res.ranked])
    assert res.ranked and all(f.in_window(items[r.conv]) for r in res.ranked)


def test_singular_label(conn):
    f = funnel._Funnel(conn, _plan(skills=["java"]), set())
    f.pile("event_not_near", "many", 1, [1], one="conversation in the dates with no email about interviews near it")
    assert f.piles[0]["label"].endswith("near it")


@pytest.mark.parametrize("kw", [dict(), dict(skills=["java"]), dict(company="Northwind Bank")])
def test_event_email_in_the_dates_is_never_set_aside_by_dates(conn, kw):
    """A conversation whose own interview email was sent in March is read (or, when the skill or company
    filter drops it, it is never in a date pile)."""
    plan = _plan(**kw)
    f, res = _run(conn, plan)
    conv_items = _all_convs(f, plan)
    lo, hi = MARCH
    in_march = {c for c, items in conv_items.items()
                if any(not it.mass and it.day and lo <= it.day <= hi and funnel._shows_event(it, f.evs, f.docs)
                       for it in items)}
    assert in_march
    read = {r.conv for r in res.ranked}
    piled = {c for p in res.piles if p["name"] in ("outside_dates", "event_not_near")
             for c, items in conv_items.items() if items and any(it.item_id in p["sample"] for it in items)}
    assert not in_march & piled
    if not kw:
        assert in_march <= read


def test_event_near_window_edges():
    """The near window is 21 days before to 7 days after the dates, edges included; mass mail and emails that
    do not show the event never count."""
    f = funnel._Funnel.__new__(funnel._Funnel)
    f.window = funnel._window(*MARCH, "event")
    f.near = ("2024-02-09", "2024-04-07")
    f.evs, f.docs = funnel.event_targets(["interview"])

    def item(day, mass=False, cues=("interview",)):
        return funnel._Item(item_id=1, conv="c", mass=mass, doc_type="other", cues=frozenset(cues), day=day)

    assert f.event_near([item("2024-02-09")]) and f.event_near([item("2024-04-07")])
    assert f.event_near([item("2024-03-15")])
    assert not f.event_near([item("2024-02-08")]) and not f.event_near([item("2024-04-08")])
    assert not f.event_near([item("2024-03-15", mass=True)])
    assert not f.event_near([item("2024-03-15", cues=())])
    assert f.in_dates([item("2024-03-15", cues=())])
    assert not f.in_window([item("2024-03-15", cues=())])


def test_empty_label_says_how_to_read_the_event_not_near_pile():
    """When every conversation was set aside because its emails about the event are further from the dates,
    the empty answer says to widen the dates (J-D1), next to the counts the chips show."""
    import types

    from conftest import make_plan
    from pstviewer import askjob
    job = types.SimpleNamespace(plan=make_plan(events=["interview"], event_filter_required=True,
                                               date_from="2024-03-01", date_to="2024-03-31", date_meaning="event"))
    piles = [{"name": "event_not_near", "label": "conversations in the dates with no email about interviews near them",
              "count": 4}]
    text = askjob._Job.empty_label(job, matched=9, piles=piles)
    assert "4 conversations in the dates with no email about interviews near them" in text
    assert "Widen the dates" in text
    assert "Widen the dates" not in askjob._Job.empty_label(job, matched=9, piles=[])

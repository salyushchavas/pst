"""refine (spec 4.4.4): parse_local phrases, chip examples, followup tasks, the AI refine through a scripted
provider, and add_field re-reading units in small batches."""
import pytest

import fake_ai
import synth
from conftest import make_plan
from pstviewer import askplan, refine, table
from pstviewer.aitypes import BadOutput
from pstviewer.askstore import AskStore

PLACED = ["offer_accepted", "placed", "start"]
COLS = [("candidate_name", "Candidate"), ("technology", "Technology"), ("event", "Event"), ("event_date", "Date"),
        ("start_date", "Start date"), ("end_client", "Client"), ("vendor", "Vendor"), ("rate", "Rate"),
        ("candidate_email", "Email")]


@pytest.fixture()
def plan():
    return make_plan(columns=COLS, skills=["java"], events=PLACED, event_filter_required=True,
                     date_from="2024-01-01", date_to="2024-12-31")


def parse(text, plan, **kw):
    return refine.parse_local(text, plan.columns, plan, **kw)


def one(text, plan, **kw) -> dict:
    ops = parse(text, plan, **kw)
    assert ops, text
    return ops[0]


# ---------------------------------------------------------------------------------------------- parse_local
@pytest.mark.parametrize("text,op", [
    ("hide rate", {"op": "hide_column", "column": "rate"}),
    ("remove the rate column", {"op": "hide_column", "column": "rate"}),
    ("show rate", {"op": "show_column", "column": "rate"}),
    ("rename rate to Bill rate", {"op": "rename_column", "column": "rate", "label": "Bill rate"}),
    ("sort by start date newest", {"op": "sort", "column": "start_date", "order": "desc"}),
    ("sort by date oldest", {"op": "sort", "column": "event_date", "order": "asc"}),
    ("remove duplicates", {"op": "dedupe", "column": None}),
    ("remove duplicates by email", {"op": "dedupe", "column": "candidate_email"}),
    ("read more", {"op": "read_more", "n": 50}),
    ("read the rest", {"op": "read_more", "n": 50}),
])
def test_parse_local_table_ops(plan, text, op):
    got = one(text, plan)
    assert {k: got.get(k) for k in op} == op


def test_parse_local_row_filters(plan):
    assert one("only rows where vendor is Bluepeak Systems", plan) == \
        {"op": "filter_rows", "column": "vendor", "match": "contains", "value": "Bluepeak Systems"} or \
        one("only rows where vendor is Bluepeak Systems", plan)["match"] == "equals"
    got = one("remove rows where rate contains C2C", plan)
    assert got["op"] == "filter_rows" and got["match"] == "not_contains" and got["value"] == "C2C"


@pytest.mark.parametrize("text,dates", [
    ("only 2025", ("2025-01-01", "2025-12-31")), ("2024 only", ("2024-01-01", "2024-12-31")),
    ("in 2024", ("2024-01-01", "2024-12-31")), ("Jan-Jun 2024", ("2024-01-01", "2024-06-30")),
    ("from March 2024", ("2024-03-01", None)), ("before 2025", (None, "2024-12-31")),
    ("after June 2024", ("2024-07-01", None)),
])
def test_parse_local_dates(plan, text, dates):
    got = one(text, plan)
    assert got["op"] == "set_filters"
    assert (got["date_from"], got["date_to"]) == dates


def test_parse_local_events_skills_company(plan):
    assert one("dates mean email dates", plan)["date_meaning"] == "email"
    assert one("only started", plan)["events"] == ["start"]
    assert set(one("include offers", plan)["events"]) == set(PLACED) | {"offer"}
    assert set(one("include submissions", plan)["events"]) == set(PLACED) | {"submitted"}
    got = one("only placements", plan)
    assert set(got["events"]) == set(PLACED) and got["event_filter_required"] is True
    assert one("Java anywhere in the resume", plan)["skill_meaning"] == "any"
    assert "Spring" in one("also search Spring", plan)["skills"]
    assert one("only Java", plan)["skills"] == ["Java"] or one("only Java", plan)["skills"] == ["java"]
    assert "northwind" in one("only Northwind", plan, companies=["Northwind Bank", "Bluepeak Systems"])["company"].lower()
    assert "northwind" in one("only client Northwind", plan)["company"].lower()
    assert "northwind" in one("only at Northwind", plan)["company"].lower()
    anyc = one("any client", make_plan(columns=COLS, company="Northwind Bank"))
    assert anyc["op"] == "set_filters" and not anyc["company"]


def test_parse_local_add_columns(plan):
    ops = parse("add prime vendor column", plan)
    assert any(o["op"] in ("add_column", "add_field") and o["field"] == "prime_vendor" for o in ops)
    visa = parse("add a visa status column", plan)
    assert any(o["op"] == "add_field" for o in visa)
    shown = parse("add email column", plan)
    assert shown and shown[0]["op"] in ("show_column", "add_column") and "add_field" not in [o["op"] for o in shown]


def test_undo_and_unknown(plan):
    assert parse("undo", plan) == []
    assert parse("what is the weather like", plan) is None
    assert parse("", plan) is None


def test_every_chip_say_parses(plan):
    plans = [plan,
             make_plan(columns=COLS, skills=["java"], events=PLACED, event_filter_required=True, company="Northwind Bank"),
             make_plan(columns=COLS, skills=[], skill_words=["Guidewire"], events=PLACED, event_filter_required=True),
             make_plan(columns=COLS, row_kind="event", skills=["salesforce"], events=["submitted"],
                       event_filter_required=True)]
    piles = [{"name": "mass", "label": "hotlists and mass emails", "count": 12, "sample": []}]
    stages = [{"n": 1, "name": "match", "label": "emails mention Java", "count": 90}]
    seen = 0
    for p in plans:
        for chip in askplan.chips(p, stages=stages, piles=piles):
            assert {"k", "v", "say"} <= set(chip)
            if chip["say"]:
                seen += 1
                assert refine.parse_local(chip["say"], p.columns, p) is not None, chip
    assert seen >= 4


# ---------------------------------------------------------------------------------------------- followup
def test_followup(plan):
    searched = {"skills": ["java"], "date_from": "2024-01-01", "date_to": "2024-12-31", "events": PLACED,
                "event_filter_required": True, "company": None}
    narrow = one("Jan-Jun 2024", plan)
    assert refine.followup([narrow], plan, searched) == []
    wide = one("only 2025", plan)
    specs = refine.followup([wide], plan, searched)
    assert [s["kind"] for s in specs] == ["replan"] and specs[0]["priority"] == -60
    assert [s["kind"] for s in refine.followup([one("include submissions", plan)], plan, searched)] == ["replan"]
    assert [s["kind"] for s in refine.followup([one("also search Spring", plan)], plan, searched)] == ["replan"]
    assert refine.followup([one("only started", plan)], plan, searched) == []
    more = refine.followup([{"op": "read_more", "n": 50}], plan, searched)
    assert more == [{"kind": "read_more", "payload": {"n": 50}, "priority": -40}]
    add = refine.followup(parse("add a visa status column", plan), plan, searched)
    assert [s["kind"] for s in add] == ["ops"] and add[0]["priority"] == -50
    assert add[0]["payload"]["ops"][0]["op"] == "add_field"
    assert refine.followup([{"op": "hide_column", "column": "rate"}], plan, searched) == []


# ---------------------------------------------------------------------------------------------- AI refine
@pytest.fixture(scope="module")
def done_ask(indexed_small, tmp_path_factory):
    """A finished Java ask (OracleProvider, exact) to refine."""
    from conftest import run_ask
    root = tmp_path_factory.mktemp("refine")
    code, ask_dir = run_ask(indexed_small, synth.Q_JAVA_2024, fake_ai.OracleProvider(indexed_small.truth),
                            ask_root=root / "asks", ledger=root / "ledger.json")
    assert AskStore.read_state(ask_dir)["state"] in ("done", "partial")
    return ask_dir


def _copy(done_ask, tmp_path):
    import shutil
    dest = tmp_path / done_ask.name
    shutil.copytree(done_ask, dest)
    return dest


def test_ai_refine_makes_a_version_and_tasks(done_ask, tmp_path):
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        base = st.current_v()
        tid = st.add_task("refine", [], [], {"text": "make the rate column say pay and add visa", "base_v": base}, -70)
        task = st.next_task()
        assert task.task_id == tid
        ops = [fake_ai.full_op(op="rename_column", column="rate", label="Pay"),
               fake_ai.full_op(op="add_field", field="work_authorization", label="Visa status")]
        prov = fake_ai.ScriptedProvider([fake_ai.chat_result({"ops": ops, "reply": "Renamed Rate; adding visa."})])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        assert st.current_v() > base
        ver = st.version(st.current_v())
        assert ver["origin"] == "ai" and "Pay" in ver["label"]
        cols = table.materialize(st, st.current_v(), "answer")["columns"]
        assert next(c for c in cols if c["key"] == "rate")["label"] == "Pay"
        kinds = [t.kind for t in st.tasks(status="pending")]
        assert "ops" in kinds
        assert st.task(tid).status == "done"
        req = prov.requests[0]
        assert req.purpose == "refine" and "make the rate column say pay" in req.user
        assert req.user.count('"id"') <= 5                     # at most 5 sample rows


def test_ai_refine_drops_edits_the_user_did_not_type(done_ask, tmp_path):
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        rid = table.materialize(st, st.current_v(), "answer")["rows"][0]["id"]
        st.add_task("refine", [], [], {"text": "fix that row", "base_v": st.current_v()}, -70)
        task = st.next_task()
        base = st.current_v()
        bad = [fake_ai.full_op(op="edit_cell", rows=[rid], column="rate", value="$1/hr"),
               fake_ai.full_op(op="drop_everything")]
        prov = fake_ai.ScriptedProvider([fake_ai.chat_result({"ops": bad, "reply": "ok"})])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        assert st.current_v() == base
        events, _ = AskStore.events_after(ask_dir, 0, 1000)
        refined = [e for e in events if e.get("type") == "refined"][-1]
        # the event says how many were dropped, never in words (the reply is kept with the typed message)
        assert refined["dropped"] == 2 and "reply" not in refined and "label" not in refined


def test_ai_refine_bad_output_twice_fails_the_task(done_ask, tmp_path):
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        tid = st.add_task("refine", [], [], {"text": "something odd", "base_v": st.current_v()}, -70)
        task = st.next_task()
        prov = fake_ai.ScriptedProvider([BadOutput(), BadOutput()])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        assert prov.calls == 2
        assert st.task(tid).status == "failed"


def test_add_field_rereads_read_units_in_batches_of_three(done_ask, tmp_path, fast_limits):
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        plan = st.plan()
        op = {"op": "add_field", "field": "work_authorization", "label": "Visa status"}
        before = {t.task_id for t in st.tasks()}
        ids = refine.enqueue_ai_ops(st, [op], plan, fast_limits)
        assert ids and not set(ids) & before
        read = {u.unit_id for u in st.units("read")}
        covered = []
        for tid in ids:
            t = st.task(tid)
            assert t.kind == "extract" and t.priority == -50
            assert t.fields[0] == "work_authorization" and "candidate_name" in t.fields
            assert 1 <= len(t.unit_ids) <= 3
            assert set(t.unit_ids) <= read
            covered += t.unit_ids
        assert len(covered) == len(set(covered))


@pytest.mark.parametrize("text", ["only C2C", "only remote", "only W2", "only H1B", "only Texas", "only full time"])
def test_only_x_is_a_client_only_when_known(plan, text):
    """A bare "only X" is a client filter only for a company this answer has seen; anything else goes to the
    AI refine instead of moving every row to Outside as "different client"."""
    ops = parse(text, plan, companies=["Northwind Bank", "Contoso Health", "Bluepeak Systems"])
    assert not ops or all(o.get("company") is None for o in ops), ops


@pytest.mark.parametrize("text,events", [
    ("only the started ones", ["start"]), ("only placed ones", sorted(PLACED)), ("only the started", ["start"]),
])
def test_only_event_phrasings(plan, text, events):
    got = one(text, plan, companies=["Northwind Bank"])
    assert got["op"] == "set_filters" and sorted(got["events"]) == sorted(events) and not got["company"]


def test_ai_refine_lands_on_the_version_current_after_the_call(done_ask, tmp_path):
    """The person hid a column while the AI was being asked: the AI's change is added on top of it, and the
    hidden column stays hidden."""
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        st.add_task("refine", [], [], {"text": "call the rate column pay", "base_v": st.current_v()}, -100)
        task = st.next_task()
        inner = fake_ai.ScriptedProvider([fake_ai.chat_result(
            {"ops": [fake_ai.full_op(op="rename_column", column="rate", label="Pay")], "reply": "ok"})])
        made = []

        def web_edits_during_call(req):
            with AskStore(ask_dir) as web:
                made.append(table.apply_local(web, web.current_v(), [{"op": "hide_column", "column": "vendor"}],
                                              origin="user"))
            return inner.chat(req)

        refine.run_ai_refine(st, task, web_edits_during_call, st.plan())
        cur = st.current_v()
        assert st.version(cur)["parent"] == made[0]
        cols = {c["key"]: c for c in table.columns(st, cur)}
        assert cols["vendor"]["hidden"] is True and cols["rate"]["label"] == "Pay"


def test_ai_row_changes_only_for_rows_the_person_named(done_ask, tmp_path):
    """Row operations from the AI need the row's S.No (the number the chat shows) in what the person typed: "hide
    that row" must not let the model pick rows (or all of them)."""
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        rows = table.materialize(st, st.current_v(), "answer")["rows"]
        named, other = rows[0]["id"], rows[1]["id"]
        st.add_task("refine", [], [], {"text": "remove row 1 please", "base_v": st.current_v()}, -100)
        task = st.next_task()
        ops = [fake_ai.full_op(op="delete_rows", rows=[1]), fake_ai.full_op(op="delete_rows", rows=[2])]
        prov = fake_ai.ScriptedProvider([fake_ai.chat_result({"ops": ops, "reply": "ok"})])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        left = {r["id"] for r in table.materialize(st, st.current_v(), "answer", limit=500)["rows"]}
        assert named not in left and other in left


@pytest.mark.parametrize("events,key,value", [
    (["placed"], "Placed means", "offer accepted, placed or started"),
    (["placed", "start"], "Placed means", "offer accepted, placed or started"),
    (["offer_accepted", "start"], "Placed means", "offer accepted or started"),
    (["start"], "Event", "started"),
])
def test_placed_chip_says_what_the_answer_holds(events, key, value):
    """PLAN often answers events ["placed"]; the search and the table read "placed" as every placement event
    (offer accepted, placed, started), so the chip must say so, not "Placed means: placed" over a table that
    shows "Offer accepted" rows."""
    p = make_plan(columns=COLS, skills=["java"], events=events, event_filter_required=True)
    chip = next(c for c in askplan.chips(p, stages=[], piles=[]) if c["k"] in ("Placed means", "Event"))
    assert (chip["k"], chip["v"]) == (key, value)
    held = table._Ctx(None, p, p.filters(), frozenset()).events & set(PLACED)     # what the table lets through
    assert {askplan.EVENT_LABELS[e] for e in held} == {x.strip() for x in value.replace(" or ", ", ").split(",")}
    assert refine.parse_local(chip["say"], p.columns, p) is not None


@pytest.mark.parametrize("events,value", [
    (["submitted", "start"], "submitted or started"),
    (["interview", "offer_accepted", "start"], "interview, offer accepted or started"),
])
def test_mixed_events_chip_names_every_event(events, value):
    """Extra round G #8: "submissions and starts" gave the chip "Event: started", as if only starts were shown."""
    p = make_plan(columns=COLS, skills=["java"], events=events, event_filter_required=True)
    got = [c for c in askplan.chips(p, stages=[], piles=[]) if c["k"] in ("Placed means", "Event", "Events")]
    assert [(c["k"], c["v"]) for c in got] == [("Events", value)]
    held = table._Ctx(None, p, p.filters(), frozenset()).events
    assert {askplan.EVENT_LABELS[e] for e in held} == {x.strip() for x in value.replace(" or ", ", ").split(",")}


@pytest.mark.parametrize("text,want", [
    # live gpt-oss-20b could not answer this one (bad JSON twice); the program reads it by itself
    ("only people who started after April 2024", {"date_from": "2024-05-01"}),
    ("people who joined in May 2024", {"date_from": "2024-05-01", "date_to": "2024-05-31"}),
    ("those placed since 2024", {"date_from": "2024-01-01"}),
    ("candidates who started between Jan 2024 and Mar 2024", {"date_from": "2024-01-01", "date_to": "2024-03-31"}),
])
def test_a_date_said_about_who_started_is_a_date_filter(plan, text, want):
    # on a placements answer only the date changes; the events stay the answer's own (review J-C2)
    assert refine._parse_dates(text, plan.filters()) == {**want, "events": ["start", "placed", "offer_accepted"],
                                                         "event_filter_required": True, "date_meaning": "event"}


def test_people_who_joined_a_company_is_not_a_date(plan):
    assert refine._parse_dates("people who joined Northwind Bank", plan.filters()) is None


def test_ai_refine_uses_the_answer_a_strict_form_error_carries(done_ask, tmp_path):
    """gpt-oss-20b often slips on the strict form; Groq then returns its answer as failed_generation. A usable
    one is applied like any answer (each op cleaned and validated), instead of "I could not work out that
    change"."""
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        base = st.current_v()
        tid = st.add_task("refine", [], [], {"text": "hide the rate column", "base_v": base}, -70)
        task = st.next_task()
        draft = {"reply": "Hid Rate.", "ops": [{"op": "hide_column", "column": "rate"}]}
        prov = fake_ai.ScriptedProvider([BadOutput(draft=draft)])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        assert prov.calls == 1 and st.task(tid).status == "done"
        assert st.current_v() != base
        cols = {c["key"]: c for c in table.columns(st, st.current_v())}
        assert cols["rate"].get("hidden")

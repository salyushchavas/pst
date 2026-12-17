"""With the AI on, it reads every question first and gives a search-box query for it; the app runs that query as
the search box does and reads only what it finds. A message typed after an answer goes to the AI too, which says
what it wants of the table: a change, the table again, a count, a file or another question."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import run_ask
from fake_ai import OracleProvider
from pstviewer import askplan, funnel, indexdb, table
from pstviewer.askstore import AskStore

pytestmark = pytest.mark.ai_first


class _Planner(OracleProvider):
    """The oracle, with its PLAN answer changed as given (route, search ...)."""

    def __init__(self, truth, patch: dict):
        super().__init__(truth)
        self.patch = patch

    def _plan(self, req):
        data = super()._plan(req)
        data.update(self.patch)
        return data


def _rows(ask_dir) -> list[dict]:
    with AskStore(ask_dir) as st:
        return table.materialize(st, st.current_v(), "answer", limit=10_000)["rows"]


def test_the_ai_reads_a_list_question_first(indexed_small, tmp_path):
    provider = _Planner(indexed_small.truth, {"route": "directory", "search": ""})
    code, ask_dir = run_ask(indexed_small, "Everyone in this mailbox", provider, ask_root=tmp_path / "a",
                            ledger=tmp_path / "l.json")
    assert [r.purpose for r in provider.requests][:1] == ["plan"]
    with AskStore(ask_dir) as st:
        assert st.plan().route == "directory" and st.plan().source == "ai"


def test_a_list_of_emails_holds_only_what_the_search_finds(indexed_small, tmp_path):
    provider = _Planner(indexed_small.truth, {"route": "mails", "search": "subject:tracker", "person": None,
                                              "extra_terms": [], "direction": "any"})
    code, ask_dir = run_ask(indexed_small, "who sent the trackers and who got them", provider,
                            ask_root=tmp_path / "a", ledger=tmp_path / "l.json")
    rows = _rows(ask_dir)
    assert rows and all("tracker" in str(r["cells"]["subject"]["v"]).casefold() for r in rows)
    with AskStore(ask_dir) as st:
        assert st.plan().search == "subject:tracker"


def test_the_funnel_keeps_only_conversations_the_search_finds(indexed_small):
    data = {"route": "table", "row_kind": "candidate", "columns": [], "skills": [], "events": ["placed"],
            "extra_terms": [], "person": None, "company": None, "search": "subject:tracker"}
    plan = askplan.validate(data, "placements in the trackers", {},
                            date.fromisoformat(indexed_small.truth["today"]))
    conn = indexdb.open_mail(indexed_small.dir)
    try:
        allowed = set(funnel.search_convs(conn, plan) or [])
        res = funnel.run(conn, plan)
        plan.search = ""
        wide = funnel.run(conn, plan)
    finally:
        conn.close()
    assert allowed and res.ranked
    assert {r.conv for r in res.ranked} <= allowed
    assert len(res.ranked) < len(wide.ranked)
    assert [r.rank for r in res.ranked] == list(range(1, len(res.ranked) + 1))


@pytest.mark.parametrize("text,state", [("how many are there?", "said"), ("give me this with s.no", "done"),
                                        ("as a pdf please", "file")])
def test_a_typed_message_does_what_the_ai_says(indexed_small, tmp_path, text, state):
    provider = _Planner(indexed_small.truth, {"route": "directory", "search": ""})
    code, ask_dir = run_ask(indexed_small, "Everyone in this mailbox", provider, ask_root=tmp_path / "a",
                            ledger=tmp_path / "l.json")
    from pstviewer import refine
    with AskStore(ask_dir) as st:
        n = len(table.materialize(st, st.current_v(), "answer", limit=10_000)["rows"])
        task_id = st.add_task("refine", [], [], {"text": text, "base_v": st.current_v()}, -100)
        st.add_chat(text, "", "working", task_id=task_id)
        task = next(t for t in st.tasks() if t.task_id == task_id)
        refine.run_ai_refine(st, task, lambda req: provider.chat(req), st.plan())
        entry = st.chat()[-1]
    assert entry["state"] == state
    if state == "said":
        assert entry["reply"].startswith(f"{n:,} ")
    if state == "file":
        assert entry["fmt"] == "pdf"
    assert "You can sort" not in (entry["reply"] or "")


# ------------------------------------------------------------------------------- the AI's search, checked in code
@pytest.mark.parametrize("route,query,want", [
    # a table finds events and skills in the emails itself, in any wording; its dates are event dates
    ("table", "placed java after:2024-01-01 before:2025-01-01", ""),
    ("table", "submission .net subject:contoso", "subject:contoso"),
    ("table", "has:attachment resume received", "has:attachment resume"),
    # mails keep their own search dates when the plan has none
    ("mails", "from:kavya year:2025", "from:kavya year:2025"),
    ("mails", "everything sent received", ""),
    ("answer", '"h1b transfer" submission', '"h1b transfer" submission'),
    ("directory", "from:northwind", ""),
])
def test_plan_search(route, query, want):
    assert askplan.plan_search(query, route) == want


def test_plan_dates_win_over_the_search_dates_and_people_widen_the_direction():
    from conftest import make_plan
    p = make_plan(columns=[("candidate_name", "Candidate")], date_from="2025-11-01", date_to="2025-11-30")
    p.route, p.direction = "mails", "sent"
    assert askplan.plan_search("from:northwind after:2026-11-01 before:2026-12-01", "mails", p) == "from:northwind"
    assert p.direction == "any"        # "mails sent by Northwind": from: says it; "sent" from our side would empty it

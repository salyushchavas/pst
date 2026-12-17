"""Arranging an answer by asking: remove a row or a column, put a row first or last, move a column. The AI sees each
row by its S.No (the number the chat shows) and may only touch the rows the message points at."""
import shutil

import pytest

import fake_ai
import synth
from pstviewer import refine, table
from pstviewer.askstore import AskStore


@pytest.fixture(scope="module")
def done_ask(indexed_small, tmp_path_factory):
    from conftest import run_ask
    root = tmp_path_factory.mktemp("arrange")
    code, ask_dir = run_ask(indexed_small, synth.Q_JAVA_2024, fake_ai.OracleProvider(indexed_small.truth),
                            ask_root=root / "asks", ledger=root / "ledger.json")
    assert AskStore.read_state(ask_dir)["state"] in ("done", "partial")
    return ask_dir


@pytest.fixture()
def st(done_ask, tmp_path):
    dest = tmp_path / done_ask.name
    shutil.copytree(done_ask, dest)
    with AskStore(dest) as store:
        yield store


def _ids(st) -> list[int]:
    return [r["id"] for r in table.materialize(st, st.current_v(), "answer", limit=500)["rows"]]


def _keys(st) -> list[str]:
    return [c["key"] for c in table.columns(st, st.current_v()) if not c.get("hidden")]


def _refine(st, text: str, reply: dict):
    st.add_task("refine", [], [], {"text": text, "base_v": st.current_v()}, -100)
    task = st.next_task()
    prov = fake_ai.ScriptedProvider([fake_ai.chat_result(reply)])
    refine.run_ai_refine(st, task, prov.chat, st.plan())
    return prov


# ------------------------------------------------------------------------------------------- the table edits
def test_move_rows_to_the_top_and_the_bottom(st):
    before = _ids(st)
    assert len(before) >= 4
    v = table.apply_local(st, st.current_v(), [{"op": "move_rows", "rows": [before[3], before[2]], "value": "first"}])
    st.set_current(v) if hasattr(st, "set_current") else None
    after = [r["id"] for r in table.materialize(st, v, "answer", limit=500)["rows"]]
    assert after[:2] == [before[3], before[2]] and sorted(after) == sorted(before)
    v2 = table.apply_local(st, v, [{"op": "move_rows", "rows": [before[0]], "value": "last"}])
    assert [r["id"] for r in table.materialize(st, v2, "answer", limit=500)["rows"]][-1] == before[0]
    assert st.version(v)["label"] == "Moved 2 rows to the top"


def test_move_column_first_last_and_next_to_another(st):
    keys = [c["key"] for c in table.columns(st, st.current_v())]
    last, first = keys[-1], keys[0]
    v = table.apply_local(st, st.current_v(), [{"op": "move_column", "column": last, "value": "first"}])
    assert [c["key"] for c in table.columns(st, v)][0] == last
    v = table.apply_local(st, v, [{"op": "move_column", "column": last, "value": f"after:{keys[1]}"}])
    order = [c["key"] for c in table.columns(st, v)]
    assert order.index(last) == order.index(keys[1]) + 1
    v = table.apply_local(st, v, [{"op": "move_column", "column": first, "value": "last"}])
    assert [c["key"] for c in table.columns(st, v)][-1] == first
    # the rows carry the columns in the new order for the chat and every file
    assert [c["key"] for c in table.materialize(st, v, "answer")["columns"]][-1] == first


@pytest.mark.parametrize("op", [
    {"op": "move_column", "column": "nope", "value": "first"},
    {"op": "move_column", "column": "rate", "value": "after:nope"},
    {"op": "move_column", "column": "rate", "value": "sideways"},
    {"op": "move_rows", "rows": [], "value": "first"},
    {"op": "move_rows", "rows": ["3"], "value": "first"},
])
def test_bad_moves_are_refused(st, op):
    with pytest.raises(table.OpError):
        table.validate_ops([op], table.columns(st, st.current_v()))


# ------------------------------------------------------------------------------------------- rows a message names
ROWS = [{"id": 40 + i, "cells": {"candidate_name": {"v": name}, "rate": {"v": rate}, "technology": {"v": tech}}}
        for i, (name, rate, tech) in enumerate([
            ("Kavya Raghunathan", "$70/hr", "Java"), ("Ravi Kumar", "$65/hr", "Java"), ("Dana Whitfield", "$80/hr", "Java"),
            ("Arjun Mehta", "$55/hr", "Python"), ("Lena Ortiz", "$90/hr", "Java")])]
COLS = [{"key": "candidate_name", "label": "Candidate"}, {"key": "rate", "label": "Rate"},
        {"key": "technology", "label": "Technology"}]


@pytest.mark.parametrize("text,snos", [
    ("remove row 3", [3]),
    ("delete rows 2-4", [2, 3, 4]),
    ("drop 2 and 5", [2, 5]),
    ("put the 3rd row first", [3]),
    ("move the last row to the top", [5]),
    ("remove ravi", [2]),
    ("put Dana first", [3]),
    ("arjun to the bottom please", [4]),
    ("remove the rate column", []),
    ("only rates above $60/hr", []),
    ("rows from 2024-03-01", []),
])
def test_named_rows(text, snos):
    got = refine.named_rows(text, ROWS, COLS)
    assert sorted(got) == sorted(snos), text


def test_a_word_in_many_rows_is_a_filter_not_rows():
    many = [{"id": i, "cells": {"technology": {"v": "Java"}}} for i in range(1, 40)]
    assert refine.named_rows("remove the java ones", many, [{"key": "technology", "label": "Skill"}]) == []


# ------------------------------------------------------------------------------------------- through the AI
def test_put_a_named_row_first(st):
    ids = _ids(st)
    name_col = next(c["key"] for c in table.columns(st, st.current_v()) if c["field"] == "candidate_name")
    third = table.materialize(st, st.current_v(), "answer", limit=5)["rows"][2]
    name = str(third["cells"][name_col]["v"]).split()[0]
    sno = 1 + next(i for i, r in enumerate(table.materialize(st, st.current_v(), "answer", limit=500)["rows"])
                   if name.lower() in str(r["cells"][name_col]["v"]).lower())
    prov = _refine(st, f"put {name} first", {"action": "change", "reply": "Done.", "ops": [
        fake_ai.full_op(op="move_rows", rows=[sno], value="first")]})
    req = prov.requests[0]
    assert '"id": %d' % sno in req.user.replace('"id":', '"id": ').replace("  ", " ") or f'"id":{sno}' in req.user
    after = _ids(st)
    assert after[0] == ids[sno - 1] and sorted(after) == sorted(ids)


def test_remove_row_by_its_s_no(st):
    ids = _ids(st)
    _refine(st, "remove row 2", {"action": "change", "reply": "Done.", "ops": [
        fake_ai.full_op(op="delete_rows", rows=[2])]})
    left = _ids(st)
    assert ids[1] not in left and ids[0] in left and len(left) == len(ids) - 1


def test_rows_the_message_did_not_name_stay(st):
    """The rows the AI sees come from emails: rows the person did not point at are never removed or moved."""
    ids = _ids(st)
    _refine(st, "remove row 2", {"action": "change", "reply": "Done.", "ops": [
        fake_ai.full_op(op="delete_rows", rows=[1, 2, 3])]})
    assert _ids(st) == ids
    _refine(st, "tidy this up", {"action": "change", "reply": "Done.", "ops": [
        fake_ai.full_op(op="move_rows", rows=[4], value="first")]})
    assert _ids(st) == ids


def test_remove_and_move_columns(st):
    keys = _keys(st)
    _refine(st, "remove the rate column and put email first", {"action": "change", "reply": "Done.", "ops": [
        fake_ai.full_op(op="hide_column", column="rate"),
        fake_ai.full_op(op="move_column", column="candidate_email", value="first")]})
    now = _keys(st)
    assert "rate" not in now and now[0] == "candidate_email" and set(now) == (set(keys) - {"rate"}) | {"candidate_email"}


def test_the_fake_ai_arranges_like_a_person_says_it(st):
    """The dev site's fake AI understands the same messages (so the page can be tried without the AI)."""
    ids = _ids(st)
    st.add_task("refine", [], [], {"text": "row 4 to the top", "base_v": st.current_v()}, -100)
    task = st.next_task()
    refine.run_ai_refine(st, task, fake_ai.OracleProvider({}).chat, st.plan())
    assert _ids(st)[0] == ids[3]
    st.add_task("refine", [], [], {"text": "remove the vendor column", "base_v": st.current_v()}, -100)
    task = st.next_task()
    refine.run_ai_refine(st, task, fake_ai.OracleProvider({}).chat, st.plan())
    assert "vendor" not in _keys(st)


# ------------------------------------------------------------------------------------------- what the owner typed
@pytest.mark.parametrize("a,b,same", [
    ("List out every email from the mailbox.", "list out evey email", True),
    ("List out every email.", "list out evey email", True),
    ("emails from Contoso in 2024", "list out evey email", False),
    ("list every person", "list every email", False),
])
def test_same_question_typos_aside(a, b, same):
    assert refine._same_question(a, b) is same


def test_the_current_question_again_shows_the_table(st):
    """The AI turning "with s.no" into the current question again: the table is shown, never asked again."""
    _refine(st, "with s.no", {"action": "question", "reply": "", "ops": [],
                              "new_question": str(st.get("request") or "") + " from the mailbox"})
    chat = st.chat()
    assert not chat or chat[-1]["state"] != "new"


def test_any_column_filter_is_in_the_schema():
    from pstviewer import prompts
    col = prompts.refine_schema(["from", "to"])["properties"]["ops"]["items"]["properties"]["column"]
    assert "*" in col["anyOf"][0]["enum"]


def test_people_lists_start_with_the_person_and_company_lists_with_the_company():
    from pstviewer import people
    assert [c["key"] for c in people.directory_columns("Everyone in this mailbox")][0] == "person"
    assert [c["key"] for c in people.directory_columns("all vendors with email and phone")][0] == "company"

"""/ops with a list or object where a column or field name belongs: table.validate_ops tests it with `in` against
a set, which raises TypeError (unhashable) -> 500 "internal" instead of 400 "bad_op". (refine.py:994 already
catches TypeError for the AI's ops; the user's route does not.)"""
import pytest
from test_ask_api import site  # noqa


@pytest.mark.parametrize("op", [{"op": "sort", "column": ["x"]}, {"op": "hide_column", "column": {}},
                                {"op": "dedupe", "column": []}, {"op": "add_column", "field": ["x"]}])
def test_unhashable_column_is_a_bad_op(site, op):
    s = site()
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    a = s.wait(aid)
    r = s.post(aid, "/ops", {"base_v": a["current_v"], "ops": [op]})
    assert r.status_code == 400 and r.json()["code"] == "bad_op", (r.status_code, r.text)

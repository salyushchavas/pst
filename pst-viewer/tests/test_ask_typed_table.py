"""A table whose values the AI typed into its own call (SELECT 'x' …, a list in Python) is no table of the mailbox: it was drawn as one,
without a source and past every check, and people prepared for an interview stood in it as placed. Made-up names; a scripted AI."""

from __future__ import annotations

import sys

import pytest

from pstviewer import askwork
from test_ask_agent_v2 import SQL_BY_SENDER, Script, _ask, _paid

pytestmark = [pytest.mark.agent, pytest.mark.ai_first]

SQL = ("SELECT 'Ravi Kumar' AS Name, 'Northwind' AS Client, '2026-11-16' AS Date UNION ALL "
       "SELECT 'Rhea Castellan', 'Bluepeak', '2026-11-18'")
CODE = ("save_table('placed', [{'Name': 'Ravi Kumar', 'Client': 'Northwind', 'Date': '2026-11-16'}, "
        "{'Name': 'Rhea Castellan', 'Client': '', 'Date': '2026-11-18'}])")
SHOW = {"content": "[[table:placed]]"}


@pytest.fixture()
def session(session_copy, indexed_small, monkeypatch):
    _paid(monkeypatch)
    return session_copy(indexed_small)


@pytest.mark.parametrize("step", [{"step": "sql", "query": SQL, "name": "placed"}, pytest.param({"step": "python", "code": CODE}, marks=pytest.mark.skipif(sys.platform == "win32", reason="no Python for the AI on Windows"))])
def test_a_table_the_ai_typed_is_not_drawn_and_goes_back_for_its_emails(session, step):
    prov = Script({"step": "search", "query": "java"}, step, *[SHOW] * 6)
    _, _, answer, _ = _ask(session, "list the people who got a job, with client and date", prov)
    told = [r.user for r in prov.requests]
    assert "typed into your own call" in told[2] and "[[table:placed]] on a line" not in told[2]
    assert "You typed the rows of that table yourself" in told[3] and "| Ravi Kumar | Northwind | 2026-11-16 |" in told[3]        # sent back once, with its rows
    assert "You typed the rows" not in "".join(told[4:])
    assert "placed" not in ((answer.get("blocks") or {}).get("tables") or {}) and "[[table:placed]]" not in answer["text"]


def test_a_table_made_from_a_typed_one_is_typed_too(session):
    prov = Script({"step": "sql", "query": SQL, "name": "placed"}, {"step": "sql", "query": "SELECT * FROM placed ORDER BY Name", "name": "sorted_"},
                  *[{"content": "[[table:sorted_]]"}] * 6)
    _, _, answer, _ = _ask(session, "list the people who got a job", prov)
    assert not ((answer.get("blocks") or {}).get("tables") or {})


def test_a_table_of_the_mailbox_is_drawn_as_before(session):
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "senders"}, {"content": "[[table:senders]]"})
    _, _, answer, _ = _ask(session, "who wrote the most", prov)
    assert "senders" in answer["blocks"]["tables"] and not prov.replies


def test_what_counts_as_typed():
    values, rows = askwork.sql_values, [["Ravi Kumar", "Northwind"], ["Rhea Castellan", "Bluepeak"]]
    typed = lambda q, r=rows: askwork.typed_by_hand(r, values(q))      # noqa: E731
    assert typed("WITH p(n, c, i) AS (VALUES ('Ravi Kumar','Northwind',3),('Rhea Castellan','Bluepeak',4)) SELECT n, c, e.date FROM p JOIN emails e ON e.id=i",
                 [[*rows[0], "2024-01-02"], [*rows[1], "2024-02-03"]])
    assert typed("SELECT 'Ravi Kumar', 'Northwind' UNION ALL SELECT 'Rhea Castellan', NULL", [["Ravi Kumar", "Northwind"], ["Rhea Castellan", None]])
    # looked for, not given; and a label beside what is counted
    assert not typed("SELECT name, company FROM people WHERE name IN ('Ravi Kumar','Rhea Castellan') AND company IN ('Northwind','Bluepeak')")
    assert not typed("SELECT 'May' AS m, 'sent' AS k, count(*) FROM emails WHERE month='05' UNION ALL SELECT 'June', 'sent', count(*) FROM emails",
                     [["May", "sent", 12], ["June", "sent", 9]])
    assert not typed("SELECT id, CASE WHEN x > 1 THEN 'late' ELSE 'on time' END, CASE WHEN y THEN 'big' ELSE 'small' END FROM t",
                     [[1, "late", "big"], [2, "on time", "small"], [3, "late", "small"], [4, "late", "big"]])

"""Strange arguments into the tools of an Ask: a RESULT that says what is wrong, never a fault, and what was meant is still found."""
from __future__ import annotations

import json
import random
import sqlite3

import pytest

from pstviewer import askagent, askwork, indexdb, search
from collect_mailbox import Mailbox

ODD = ["", " ", "*", '"', '"abc', "(((", ")(", "OR", "NOT", "OR OR", "NEAR(a b)", "a NEAR/3 b", "-", "'; DROP TABLE items;--", "%", "_", "\\", "\0", "a\0b",
       "\u202e abc", "🙂", "日本語", "from:", 'from:""', "subject:(", "date:2025-13-45", "year:99999", "newer_than:-5d", "has:", "filename:*.pdf", "a" * 5000,
       '"' + "x " * 300 + '"', "-(a OR b)", '{"query": "x"}', "null", "1e999", "€1.000,00", "#1", "@1"]
IDS = [None, [], 0, -1, 1, "1", "#2", "@3", "abc", [1, 2, 3], [None], [{}], 10 ** 30, 1.5, "1-5", [[1]], True, {"a": 1}]
PAGES = [None, 1, 0, -3, 999999, "2", "x", 10 ** 25, 2.7, [1]]


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("odd") / "mb")
    for n, who in enumerate(("Rhea Castellan", "Omar Haddad", "Lena Moreau")):
        mb.mail(f"Crane permit {n}", f"{who} has the crane permit for the north yard, 1{n} pages.", sender=(who, f"{who.split()[0].lower()}@northwind.test"),
                date=f"2026-03-0{n + 1}T10:00:00Z", files=[(f"permit{n}.csv", "csv", b"Name,Pages\nNorth,1\n")])
    return indexdb.open_mail(mb.build())


def _box(conn):
    box = askagent.Mailbox(conn, askagent.sizes(True, 7_500, 1_500))
    box.ids |= {r[0] for r in conn.execute("SELECT id FROM items")}
    box.atts |= {r[0] for r in conn.execute("SELECT id FROM attachments")}
    return box


def test_no_strange_argument_breaks_a_lookup(conn, caplog):
    r = random.Random(7)
    calls = [{"step": t, "query": q} for t in ("search", "by_date", "list_emails", "count", "files") for q in ODD]
    calls += [{"step": t, k: r.choice(IDS), "page": r.choice(PAGES), "part": r.choice(PAGES)} for t, k in (("read", "ids"), ("read_file", "ids"), ("thread", "id"))
              for _ in range(40)]
    calls += [{"step": "count", "query": "crane", "group_by": g, "then_by": b} for g in ("sender", "x", 7, ["sender", "month"]) for b in (None, "year", "x")]
    for call in calls:
        out = _box(conn).run(askagent._normal(json.loads(json.dumps(call))))
        assert out and "could not be looked up" not in out and "could not be run as written" not in out, call
    assert not caplog.records


def test_an_invisible_null_character_does_not_spoil_a_search(conn):
    """Text pasted from another program can hold one; SQLite ends a text there and the search failed."""
    assert search.fitted_query("crane\0 permit\0") == "crane permit"
    plain, spoilt = (_box(conn).run(askagent._normal({"step": "search", "query": q})) for q in ("crane permit", "crane\0 permit\0"))
    assert plain == spoilt and "3 emails match" in plain


def test_one_id_where_a_list_is_meant():
    assert askwork._names(5) == ["5"] and askwork._names("fact:1, fact:2") == ["fact:1", "fact:2"]
    assert askwork._names(None) == askwork._names([]) == askwork._names({"a": 1}) == askwork._names(1.5) == []


def test_a_row_that_ends_in_empty_cells_says_which():
    text = "[Sheet: Papers]\nName | Licence | Radio | Doctor\nR. Kumar | 2028-03-31 | 2027-05-31 | 2026-08-31\nO. Haddad | 2027-10-31 | 2026-11-30\nnote"
    assert askagent._empty_ends(text) == text.replace("2026-11-30", "2026-11-30 | (empty: Doctor)")
    for as_it_is in ("A | B | C\nx | y", "[Sheet: S]\n12 | 14 | 15\n1 | 2", "", "[Sheet: S]", "[Sheet: S]\nName | Hours\nTotal"):       # no headings to go by
        assert askagent._empty_ends(as_it_is) == as_it_is
    wide = "[Sheet: W]\n" + " | ".join(f"Heading number {n}" for n in range(30)) + "\n" + "\n".join("a | b" for _ in range(200))
    assert askagent._empty_ends(wide) == wide                    # more marks than text: left as it is


def test_a_lookup_the_database_refuses_is_in_the_log_without_what_was_asked(conn, caplog):
    box = _box(conn)

    def gone(*_a):
        raise sqlite3.OperationalError("no such column: castellan")
    box.read = gone
    out = box.run(askagent._normal({"step": "read", "ids": [1]}))
    assert "could not be looked up" in out
    assert [r.getMessage() for r in caplog.records] == ["lookup step read failed in the database: no such column"]

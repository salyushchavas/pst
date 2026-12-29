"""A downloaded file holds the data and nothing else (config.FILES_DATA_ONLY; the owner, 2026-12-29: the question stood
on top of every PDF and Excel file, with notes and a list of sources). Made-up names only; a scripted AI (never Groq)."""

from __future__ import annotations

import csv
import io
import json

import pytest

from pstviewer import askexport, config
from pstviewer.askstore import AskStore
from test_ask_agent_product3 import grouped, rich  # noqa: F401  (fixtures)
from test_ask_agent_v2_fixes2 import SQL_BY_SENDER, Script, _ask, _docx_text, _pdf_text, _xlsx_text, session  # noqa: F401
from test_ask_export import read_sheet, sheet_names

NOTE = "Check this one: the answer says one thing, the email another."


@pytest.fixture(autouse=True)
def data_only(monkeypatch):
    monkeypatch.setattr(config, "FILES_DATA_ONLY", True)


def _files(st) -> dict[str, str]:
    """Every file type's words."""
    v = st.current_v()
    out = {k: b(st, v).decode("utf-8") for k, b in askexport.BUILDERS.items()}
    return out | {"csv": askexport.build_csv(st, v).decode("utf-8-sig"), "xlsx": _xlsx_text(askexport.build_xlsx(st, v)),
                  "pdf": " ".join(_pdf_text(askexport.build_pdf(st, v)).split()),
                  "docx": _docx_text(askexport.build_docx(st, v))}


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.check_repair
def test_a_file_of_an_answer_with_a_table_is_the_table_alone(grouped):  # noqa: F811
    with AskStore(grouped) as st:
        v, files = st.current_v(), _files(st)
        for fmt, words in files.items():
            low = words.casefold()
            for extra in ("what are the newest java emails", "came in two groups", "all three are recent", "sources", "[1]"):
                assert extra not in low, (fmt, extra)
            assert "Newest" in words and "Older" in words, fmt         # every row, with its group
        x = askexport.build_xlsx(st, v)
        assert sheet_names(x) == ["Data"]
        assert read_sheet(x, 1)[0]["A"][1] == "S.No"                    # the first row is the header
        assert files["txt"].startswith("S.No") and files["md"].startswith("| S.No")
        assert files["pdf"].startswith("S.No")
        assert list(csv.reader(io.StringIO(files["csv"])))[0][0] == "S.No"
        table, = json.loads(files["json"])["tables"]
        assert set(table) == {"columns", "rows"} and len(table["rows"]) == 3


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.check_repair
def test_a_file_of_an_answer_in_words_is_its_words(rich):  # noqa: F811
    with AskStore(rich) as st:
        for fmt, words in _files(st).items():
            assert "what are the newest java emails" not in words.casefold(), fmt
            assert "wrote first" in words and "That is all" in words, fmt
            assert "[1]" not in words and "Sources" not in words, fmt


@pytest.mark.agent
@pytest.mark.ai_first
def test_two_tables_each_have_their_name_and_nothing_of_the_notes(session, monkeypatch):  # noqa: F811
    small = SQL_BY_SENDER + " LIMIT 2"
    prov = Script({"step": "sql", "query": SQL_BY_SENDER, "name": "by_sender", "title": "Emails by sender"},
                  {"step": "sql", "query": small, "name": "top_two", "title": "The top two"},
                  {"content": "Intro words.\n\n[[table:by_sender]]\n\nBetween words.\n\n[[table:top_two]]\n\nEnd words."})
    _, ask_dir, _a, _ = _ask(session, "who wrote the most, twice", prov)
    with AskStore(ask_dir) as st:
        monkeypatch.setattr(askexport.askagent, "answer_notes", lambda _checks: [NOTE])
        v, files = st.current_v(), _files(st)
        for fmt, words in files.items():
            for extra in ("who wrote the most", "Intro words", "Between words", "End words", NOTE[:14], "Sources", "Not in this file"):
                assert extra not in words, (fmt, extra)
            if fmt != "csv":
                assert "Emails by sender" in words and "The top two" in words, fmt
        assert sheet_names(askexport.build_xlsx(st, v)) == ["Emails by sender", "The top two"]
        rows = list(csv.reader(io.StringIO(files["csv"])))
        assert rows.count(rows[0]) == 2 and [] in rows                 # both tables, an empty line between them


def test_a_file_the_ai_makes_has_a_title_only_with_words_of_its_own(session):  # noqa: F811
    from pstviewer import artifacts
    rows = artifacts.ListSource(["Name", "Rate"], [["Priya Nair", "61"], ["Omar Haddad", "58"]])
    part = {"type": "table", "source": "t"}
    for fmt, read in (("pdf", _pdf_text), ("docx", _docx_text)):
        for parts, titled in (([part], False), (["A short summary.", part], True)):
            made = artifacts.make_file({"format": fmt, "title": "Rates of everyone", "parts": parts}, {"t": rows})
            words = read(made.data)
            assert "Priya Nair" in words and ("Rates of everyone" in words) == titled, (fmt, titled)


def test_a_table_cut_short_still_says_so(monkeypatch):
    t = askexport.Table(["S.No", "Name"], [["1", "Priya Nair"]], ["sno", "text"], "", True, 9)
    doc = askexport._data_only(askexport.Doc("the question", [askexport.Block("Intro."), t]))
    assert [str(b) for b in doc.blocks if isinstance(b, askexport.Block)] == [
        "The first 1 of 9 rows are shown here; the Excel and CSV files have every row."]

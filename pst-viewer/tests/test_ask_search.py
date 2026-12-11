"""search with the pre-index (spec 4.1.9): skill:, in:attachments, symbol skills, behaviour without the index,
and the export path."""
import csv
import io
import sqlite3
import zipfile

import pytest

from pstviewer import export, indexdb, search, store
from pstviewer.search import SearchError


def _ids(con, q: str, limit: int = 500) -> set[int]:
    return {r["id"] for r in search.list_items(con, {"q": q}, limit=limit)["items"]}


@pytest.fixture()
def with_ix(indexed_small):
    con = indexdb.open_mail(indexed_small.dir)
    assert indexdb.has_index(con)
    yield con
    con.close()


@pytest.fixture()
def without_ix(synth_small):
    con = store.connect(synth_small.db_path, readonly=True)
    assert not indexdb.has_index(con)
    yield con
    con.close()


def test_skill_java_excludes_javascript_decoys(with_ix, indexed_small):
    cases = indexed_small.truth["cases"]
    found = _ids(with_ix, "skill:java")
    assert set(cases["P01"]["items"]) <= found
    assert not found & set(cases["DECOYS"]["items"])
    assert found <= set(indexed_small.truth["eligible"])
    expected = {r[0] for r in with_ix.execute("SELECT DISTINCT item_id FROM ix.item_skills WHERE family='java'")}
    assert found == expected


def test_plain_java_with_index_has_no_prefix_match(with_ix, indexed_small):
    """With the index attached, "java" is not a prefix search, so JavaScript-only emails are not found."""
    decoys = set(indexed_small.truth["cases"]["DECOYS"]["items"])
    js_only = {i for i in decoys
               if not with_ix.execute("SELECT 1 FROM items WHERE id=? AND (body_text LIKE '%java %' OR subject LIKE "
                                      "'%java %' OR body_text LIKE '%java,%' OR subject LIKE '%- java')", (i,)).fetchone()}
    assert js_only, "the decoys must include JavaScript-only emails"
    assert not _ids(with_ix, "java") & js_only


def test_in_attachments_finds_attachment_text(with_ix, indexed_small):
    case = indexed_small.truth["cases"]["PDF_REREAD"]
    assert _ids(with_ix, f"in:attachments {case['word']}") == {case["item"]}
    assert _ids(with_ix, case["word"]) == set()           # the word is only inside the PDF


def test_in_attachments_resume_text(with_ix, indexed_small):
    """A word that is only in R01's resume (not in any email) is found through the attachment."""
    case = indexed_small.truth["cases"]["R01"]
    found = _ids(with_ix, 'in:attachments "Pinecrest Analytics"')
    assert set(case["items"]) & found


def test_symbol_skill_rewritten_only_with_index(with_ix, without_ix, indexed_small):
    dotnet = {r[0] for r in with_ix.execute("SELECT DISTINCT item_id FROM ix.item_skills WHERE family='dotnet'")}
    assert dotnet
    assert _ids(with_ix, "C#") == dotnet
    plain = _ids(without_ix, "C#")          # today's plain FTS term: no error, whatever it finds
    assert isinstance(plain, set)


@pytest.mark.parametrize("q", ["skill:java", "in:attachments resume", "skill:salesforce Northwind"])
def test_index_only_searches_wait_for_the_index(without_ix, q):
    with pytest.raises(SearchError) as ei:
        search.list_items(without_ix, {"q": q})
    assert "still being prepared" in str(ei.value)


def test_plain_search_without_index_unchanged(without_ix, synth_small):
    found = _ids(without_ix, "Varmaan")
    assert set(synth_small.truth["cases"]["P01"]["items"]) <= found


def test_unknown_skill_is_a_plain_message(with_ix):
    with pytest.raises(SearchError) as ei:
        search.list_items(with_ix, {"q": "skill:zzqqxx"})
    assert "No skill called" in str(ei.value)


def test_fts_phrases_with_quotes_and_stars_never_fail(with_ix):
    for q in ['"Java', 'java*', '"*"', 'NEAR(', 'a"b"c', "in:attachments \"*\""]:
        search.list_items(with_ix, {"q": q})


def test_folder_named_attachments_reachable_through_folder(with_ix):
    q = search.build({"q": "folder:attachments"}, has_index=True)
    assert q is not None


def test_export_with_skill_filter(tmp_path, indexed_small):
    out = tmp_path / "out.zip"
    result = export.Exporter(indexed_small.dir, out, {"q": "skill:java"}, "csv").run()
    assert isinstance(result, dict)
    with zipfile.ZipFile(out) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        rows = list(csv.reader(io.StringIO(z.read(name).decode("utf-8-sig"))))
    con = sqlite3.connect(indexdb.db_path(indexed_small.dir))
    try:
        n = con.execute("SELECT COUNT(DISTINCT item_id) FROM item_skills WHERE family='java'").fetchone()[0]
    finally:
        con.close()
    assert len(rows) - 1 == n

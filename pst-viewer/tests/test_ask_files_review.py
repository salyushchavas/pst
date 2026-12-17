"""The independent review of the attachment lists, zips and new formats (2026-12-15): each bug it proved, now
answered right. Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
import io
import json
import sqlite3
import warnings
import zipfile
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("httpx")

from pstviewer import app as web, askchat, askexport, askplan, files, indexdb, mails  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)

TODAY = date(2024, 7, 1)
STATS = {"date_from": "2023-01-09", "date_to": "2024-06-30"}
JS = Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.js"


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def _plan(text):
    return askplan.quick_route(text, today=TODAY, stats=STATS)


def _files(conn, text):
    plan = _plan(text)
    assert plan is not None and plan.route == "files", (text, plan and plan.route)
    info = files.file_rows(conn, plan)
    return info, plan, files.headline(info, plan)


def _names(info):
    return [r.info["cells"]["file"]["v"] for r in info["rows"]]


def _db(s):
    return sqlite3.connect(manager.root / s.sid / "mail.db")


def _ask(s, text):
    aid = s.ask(text).json()["id"]
    return aid, s.wait(aid)


# ---------------------------------------------------------------------------------------------- reading questions
def test_or_lists_files_with_either_word(conn):
    both, plan, said = _files(conn, "resumes that mention java or python")
    java, _p, _s = _files(conn, "resumes that mention java")
    py, _p, _s = _files(conn, "resumes that mention python")
    assert plan.any_terms and plan.extra_terms == ["java", "python"]
    assert both["count"] >= max(java["count"], py["count"]) > 0
    assert "“java” or “python”" in said, said


def test_or_in_names_lists_files_with_either_name(conn):
    both, plan, said = _files(conn, "attachments named resume or tracker")
    a, _p, _s = _files(conn, "attachments named resume")
    b, _p, _s = _files(conn, "attachments named tracker")
    assert plan.any_names and both["count"] == a["count"] + b["count"] > 0
    assert "“resume” or “tracker”" in said, said


def test_and_with_or_goes_to_the_ai():
    assert _plan("files that mention java or python and sql") is None


def test_a_resume_pdf_is_a_resume_that_is_a_pdf(conn):
    info, plan, _said = _files(conn, "resumes that are pdfs")
    names = _names(info)
    assert sorted(plan.file_kinds) == ["pdf", "resume"] and names
    assert all(n.lower().endswith(".pdf") for n in names), names
    every_pdf, _p, _s = _files(conn, "all pdfs")
    assert info["count"] < every_pdf["count"]


def test_two_kinds_of_file_are_either(conn):
    info, _plan_, _s = _files(conn, "pdfs and excel files")
    pdfs, _p, _s = _files(conn, "all pdfs")
    sheets, _p, _s = _files(conn, "all excel files")
    assert info["count"] == pdfs["count"] + sheets["count"]


def test_received_by_someone_is_what_we_sent_them(conn):
    info, plan, _said = _files(conn, "resumes received by rhea")
    sent, _p, _s = _files(conn, "resumes we sent to rhea")
    assert (plan.person, plan.direction) == ("rhea", "sent")
    assert info["count"] == sent["count"] > 0


@pytest.mark.parametrize("text", ["did anyone send pdfs", "has anyone sent us resumes", "did somebody send a resume"])
def test_anyone_is_no_one_in_particular(conn, text):
    plan = _plan(text)
    assert plan is not None and plan.person is None and plan.direction == "received", plan
    info = files.file_rows(conn, plan)
    assert info["count"] > 0 and not info.get("not_found")


def test_a_year_inside_quotes_is_words_never_a_date(conn):
    plan = _plan('resumes that mention "2023"')
    assert (plan.date_from, plan.date_to) == (None, None) and plan.extra_terms == ["2023"]
    plan = _plan('attachments named "budget 2024"')
    assert (plan.date_from, plan.date_to) == (None, None) and plan.name_terms == ["budget 2024"]


@pytest.mark.in_depth
def test_a_year_in_a_quoted_name_finds_the_file(site):
    s = site()
    with _db(s) as db:
        att = db.execute("SELECT a.id FROM attachments a JOIN items i ON i.id = a.item_id WHERE a.inline = 0 "
                         "AND i.date LIKE '2023%' AND a.embedded_item_id IS NULL LIMIT 1").fetchone()[0]
        db.execute("UPDATE attachments SET filename = 'Budget 2024.xlsx', ext = 'xlsx' WHERE id = ?", (att,))
    _aid, a = _ask(s, 'attachments named "budget 2024"')
    assert a["answer"]["count"] == 1, a["answer"]


def test_no_match_says_what_was_looked_for(conn):
    info, _plan_, said = _files(conn, "resumes that mention zzqxneverwritten")
    assert info["count"] == 0 and "zzqxneverwritten" in said, said


def test_the_inbox_is_the_inbox(conn):
    info, plan, said = _files(conn, "attachments in the inbox")
    folders = {r.info["cells"]["folder"]["v"] for r in info["rows"]}
    every, _p, _s = _files(conn, "show me all attachments")
    assert plan.folder == "inbox" and info["count"] and info["count"] < every["count"]
    assert all("inbox" in f.lower() for f in folders), folders
    assert "inbox folder" in said, said
    sent, plan, _s = _files(conn, "pdfs in the sent items folder")
    assert plan.folder == "sent"
    assert all("sent" in r.info["cells"]["folder"]["v"].lower() for r in sent["rows"])


def test_files_with_the_owner_are_every_file(conn):
    owner = indexdb.owner(conn).get("email")
    info, _plan_, _s = _files(conn, f"files with {owner.split('@')[0]}")
    every, _p, _s = _files(conn, "show me all attachments")
    assert info["count"] == every["count"]


@pytest.mark.parametrize("text", ["what documents do we need from rhea", "send the resumes to rhea",
                                  'files that mention "-"', 'attachments named "#"', "files from anyone"])
def test_questions_the_rules_cannot_read_go_to_the_ai(text):
    assert _plan(text) is None, text


@pytest.mark.parametrize("text", ["send me the resumes from rhea", "i need all pdfs from rhea",
                                  "please send me all pdfs"])
def test_asking_the_viewer_for_files_is_still_a_list(text):
    plan = _plan(text)
    assert plan is not None and plan.route == "files", text


@pytest.mark.in_depth
def test_letters_beyond_a_to_z_are_found_in_any_case(site):
    s = site()
    with _db(s) as db:
        att = db.execute("SELECT id FROM attachments WHERE inline = 0 AND embedded_item_id IS NULL "
                         "AND blob IS NOT NULL LIMIT 1").fetchone()[0]
        db.execute("UPDATE attachments SET filename = 'LEBENSLAUF_MÜLLER.docx', ext = 'docx' WHERE id = ?", (att,))
    _aid, a = _ask(s, "attachments named müller")
    assert a["answer"]["count"] == 1, a["answer"]


# ---------------------------------------------------------------------------------------------- never suggested
def test_a_typo_is_answered_for_the_closest_name_said_so(conn):
    plan = _plan("emails from tarq")
    info = mails.mail_rows(conn, plan)
    said = mails.headline(info, plan)
    assert info["count"] > 0 and info.get("typo_of") == "tarq", said
    assert "Did you mean" not in said and "closest name" in said, said
    assert plan.person and "tarq" not in plan.person.lower()


def test_a_typo_in_a_file_question_is_answered_too(conn):
    plan = _plan("files from tarq")
    info = files.file_rows(conn, plan)
    said = files.headline(info, plan)
    assert "Did you mean" not in said, said
    if info["count"]:
        assert info.get("typo_of") == "tarq" and "closest name" in said, said


def test_nothing_anywhere_suggests_a_question():
    code = "\n".join(p.read_text(encoding="utf-8") for p in
                     (JS.parent.parent).glob("*.py")) + JS.read_text(encoding="utf-8")
    assert "Did you mean" not in code
    assert "ASK_STARTERS" not in code and "chat-chip" not in code


# ---------------------------------------------------------------------------------------------- downloads
@pytest.mark.in_depth
def test_an_attached_email_downloads_as_an_eml(site):
    s = site()
    with _db(s) as db:
        n = db.execute("SELECT COUNT(*) FROM attachments WHERE embedded_item_id IS NOT NULL AND inline = 0 "
                       "AND blob IS NULL").fetchone()[0]
    if not n:
        pytest.skip("this mailbox has no attached emails")
    aid, _a = _ask(s, "attached emails")
    cell = s.table(aid, tab="answer", limit=5)["rows"][0]["cells"]["file"]
    r = s.c.get(f"/api/sessions/{s.sid}/attachments/{cell['att']}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("message/rfc822")
    assert ".eml" in r.headers["content-disposition"]


@pytest.mark.in_depth
def test_a_file_named_like_the_zips_own_index_never_overwrites_it(site):
    s = site()
    aid, _a = _ask(s, "all pdfs")
    att = s.table(aid, tab="answer", limit=1)["rows"][0]["cells"]["file"]["att"]
    with _db(s) as db:
        db.execute("UPDATE attachments SET filename = '_index.csv' WHERE id = ?", (att,))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=attachments")
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert names.count("_index.csv") == 1 and "_index (2).csv" in names, names


@pytest.mark.in_depth
def test_a_listed_file_not_stored_is_named_in_left_out(site):
    s = site()
    with _db(s) as db:
        att = db.execute("SELECT a.id FROM attachments a JOIN items i ON i.id = a.item_id WHERE lower(a.ext) = 'pdf' "
                         "AND a.inline = 0 AND i.parent_item_id IS NULL AND i.dup_of IS NULL LIMIT 1").fetchone()[0]
        db.execute("UPDATE attachments SET blob = NULL WHERE id = ?", (att,))
    aid, a = _ask(s, "all pdfs")
    z = zipfile.ZipFile(io.BytesIO(s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=attachments").content))
    real = [x for x in z.namelist() if x not in ("_index.csv", "_left-out.txt")]
    assert len(real) == a["answer"]["count"] - 1
    assert "not stored inside the mailbox" in z.read("_left-out.txt").decode()


@pytest.mark.in_depth
def test_the_emails_zip_keeps_to_its_size_limit(site, monkeypatch):
    s = site()
    aid, a = _ask(s, "emails we sent to rhea@bluepeak.test")
    plain = zipfile.ZipFile(io.BytesIO(s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=emails").content))
    sizes = sorted(i.file_size for i in plain.infolist() if i.filename.endswith(".eml"))
    monkeypatch.setattr(web, "MAX_ZIP_BYTES", sizes[0] + sizes[1])
    z = zipfile.ZipFile(io.BytesIO(s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=emails").content))
    emls = [i for i in z.infolist() if i.filename.endswith(".eml")]
    assert sum(i.file_size for i in emls) <= sizes[0] + sizes[1] and len(emls) < len(sizes)
    assert "larger than" in z.read("_left-out.txt").decode()
    monkeypatch.setattr(web, "MAX_ZIP_BYTES", 10)
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=emails")
    assert r.status_code == 404 and "larger than" in r.json()["error"]


def test_a_full_disk_leaves_files_out_said_so(site, monkeypatch):
    s = site()
    aid, _a = _ask(s, "all pdfs")
    monkeypatch.setattr(web, "_room_for", lambda size: False)
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=attachments")
    assert r.status_code == 404 and "short of disk space" in r.json()["error"]


@pytest.mark.in_depth
def test_json_keeps_two_columns_of_the_same_name(site):
    s = site()
    aid, a = _ask(s, "all pdfs")
    r = s.post(aid, "/ops", {"ops": [{"op": "rename_column", "column": "type", "label": "File"}],
                             "base_v": a.get("v") or 1})
    assert r.status_code == 200, r.text
    data = json.loads(s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=json").content)
    (t,) = data["tables"]
    # rows are lists in the columns' order, so two columns of one name are both kept, each with its own value
    assert t["columns"].count("File") == 2 and all(len(r) == len(t["columns"]) for r in t["rows"])
    second = len(t["columns"]) - 1 - t["columns"][::-1].index("File")
    assert t["rows"][0][second] == "PDF"


def test_every_format_downloads_with_every_column_hidden(site):
    s = site()
    aid, a = _ask(s, "all pdfs")
    cols = [c["key"] for c in s.table(aid, tab="answer", limit=1)["columns"]]
    r = s.post(aid, "/ops", {"ops": [{"op": "hide_column", "column": k} for k in cols], "base_v": a.get("v") or 1})
    assert r.status_code == 200, r.text
    for fmt in ("txt", "md", "json", "html", "csv", "xlsx", "pdf", "docx"):
        assert s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format={fmt}").status_code == 200, fmt


def test_markdown_never_carries_links_pictures_or_html():
    assert askexport._md_cell("<img src=x onerror=alert(1)>").startswith("\\<img")
    assert askexport._md_cell("[x](javascript:alert(1))").startswith("\\[x\\]")
    assert askexport._md_cell("a|b") == "a\\|b"


@pytest.mark.in_depth
def test_zip_typed_as_a_format_is_the_files_of_a_files_list(site):
    s = site()
    aid, _a = _ask(s, "all pdfs")
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=zip")
    assert r.status_code == 200 and "attachments" in r.headers["content-disposition"]


@pytest.mark.parametrize("text", ["excel file we sent to ben", "the pdf file named offer", "zip files from rhea",
                                  "excel sheets we sent to ben", "word document named offer letter"])
def test_a_kind_of_file_never_starts_a_download(text):
    plan = _plan(text)
    assert plan is not None and plan.route == "files" and plan.file_kinds, text
    assert askchat.wants_for(text, "files") is None, text


@pytest.mark.parametrize("text, fmt", [("resumes from rhea as excel", "xlsx"), ("all pdfs in a zip", "attachments"),
                                       ("download all attachments from rhea", "attachments"),
                                       ("emails from rhea as a pdf", "pdf")])
def test_a_format_said_as_a_format_still_downloads(text, fmt):
    route = "mails" if text.startswith("emails") else "files"
    assert askchat.wants_for(text, route) == fmt, text


def test_the_page_reads_no_format_from_the_question():
    """The page no longer copies the server's format rules: a file starts only when the AI asks for one."""
    js = JS.read_text(encoding="utf-8")
    assert "ASK_AS_FORMAT" not in js and "askWantFor" in js

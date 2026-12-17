"""Attachments asked about in the chat: found, listed and downloaded with no AI ("resumes from rhea", "pdfs from
2024", "attachments named invoice", "files that mention java", "Priya Sharma's resume"), one row per attachment
with its own download, and all of them in one zip. Synthetic mailbox only (owner dana@acmetalent.test); the AI
is OracleProvider, never Groq."""
import io
import zipfile
from datetime import date

import pytest

pytest.importorskip("httpx")

from pstviewer import askplan, files, indexdb, mails  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401  (site is a fixture)

TODAY = date(2024, 7, 1)
STATS = {"date_from": "2023-01-09", "date_to": "2024-06-30"}


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def _plan(text: str):
    return askplan.quick_route(text, today=TODAY, stats=STATS)


def _rows(conn, text: str):
    plan = _plan(text)
    assert plan is not None and plan.route == "files", (text, plan and plan.route)
    info = files.file_rows(conn, plan)
    return info, plan, files.headline(info, plan)


def _names(info) -> list[str]:
    return [r.info["cells"]["file"]["v"] for r in info["rows"]]


# ---------------------------------------------------------------------------------------------- reading questions
@pytest.mark.parametrize("text, kinds, person, direction, names, terms", [
    ("resumes we received from rhea", ["resume"], "rhea", "received", [], []),
    ("list all pdfs from 2024", ["pdf"], None, "any", [], []),
    ("attachments named invoice", [], None, "any", ["invoice"], []),
    ("files that mention java", [], None, "any", [], ["java"]),
    ("find the resume of Priya Sharma", ["resume"], None, "any", [], ["Priya Sharma"]),
    ("Priya Sharma's resume", ["resume"], None, "any", [], ["Priya Sharma"]),
    ("show me all attachments", [], None, "any", [], []),
    ("excel files we sent to ben", ["excel"], "ben", "sent", [], []),
    ("which resumes did rhea send", ["resume"], "rhea", "received", [], []),
    ("word documents named offer letter", ["word"], None, "any", ["offer letter"], []),
    ("resumes that mention java and python", ["resume"], None, "any", [], ["java", "python"]),
    ("placement trackers", ["tracker"], None, "any", [], []),
])
def test_attachment_questions_are_read_exactly(text, kinds, person, direction, names, terms):
    plan = _plan(text)
    assert plan is not None and plan.route == "files", text
    assert plan.file_kinds == kinds and plan.person == person and plan.direction == direction
    assert plan.name_terms == names and plan.extra_terms == terms


@pytest.mark.parametrize("text", ["emails with attachments", "how many emails had attachments",
                                  "give me this in pdf", "make a pdf of emails from rhea",
                                  "list candidates with their resumes"])
def test_questions_for_emails_or_a_format_are_never_a_file_list(text):
    plan = _plan(text)
    assert plan is None or plan.route != "files", text


def test_two_people_or_unplaced_words_go_to_the_ai():
    assert _plan("attachments from rhea and selma") is None
    assert _plan("the attachments that look like contracts in the budget review") is None


def test_the_dates_are_the_emails_dates():
    plan = _plan("how many resumes did we receive in 2024")
    assert (plan.date_from, plan.date_to, plan.direction) == ("2024-01-01", "2024-12-31", "received")


# ---------------------------------------------------------------------------------------------- the list
def test_every_resume_is_listed_with_its_email(conn):
    info, plan, said = _rows(conn, "all resumes")
    every = conn.execute("SELECT COUNT(*) FROM attachments a LEFT JOIN ix.att_text t ON t.blob = a.blob "
                         "JOIN items i ON i.id = a.item_id WHERE a.inline = 0 AND i.parent_item_id IS NULL "
                         "AND i.dup_of IS NULL AND (t.is_resume = 1 OR lower(a.filename) LIKE '%resume%')"
                         ).fetchone()[0]
    assert info["count"] == every == len(info["rows"]) and every > 20
    row = info["rows"][0].info["cells"]
    assert {"file", "type", "size", "date", "from", "subject"} <= set(row)
    assert isinstance(row["file"]["att"], int) and row["file"]["src"][0]["item_id"]
    assert said.startswith(f"{every} resumes"), said
    assert "different file" in said          # one resume was sent five times: said so, every copy listed


def test_a_kind_lists_only_that_kind(conn):
    info, _plan_, _said = _rows(conn, "all pdfs")
    assert info["count"] and all(n.lower().endswith(".pdf") for n in _names(info))
    info, _plan_, _said = _rows(conn, "excel files")
    assert info["count"] and all(n.lower().endswith((".xlsx", ".xls", ".csv")) for n in _names(info))


def test_a_name_finds_the_files_named_so(conn):
    info, _plan_, said = _rows(conn, "find the resume of Priya Sharma")
    assert info["count"] >= 1 and all("Priya_Sharma" in n for n in _names(info)), _names(info)
    assert "“Priya Sharma”" in said


def test_words_in_the_file_name(conn):
    info, _plan_, said = _rows(conn, "attachments named tracker")
    assert info["count"] == 3 and all("Tracker" in n for n in _names(info))
    assert "named “tracker”" in said


def test_words_no_file_holds_fall_back_to_the_emails_said_so(conn):
    info, plan, said = _rows(conn, 'attachments that mention "zzqx-never-written"')
    assert info["count"] == 0 and said.startswith("No attachments"), said


def test_nothing_is_ever_left_out_silently(conn):
    info, _plan_, said = _rows(conn, "show me all attachments")
    every = conn.execute("SELECT COUNT(*) FROM attachments a JOIN items i ON i.id = a.item_id WHERE a.inline = 0 "
                         "AND i.parent_item_id IS NULL AND i.dup_of IS NULL").fetchone()[0]
    assert info["count"] == every == len(info["rows"])
    assert said.startswith(f"{every} attachments"), said


# ---------------------------------------------------------------------------------------------- in the chat
def _ask(s, text):
    aid = s.ask(text).json()["id"]
    a = s.wait(aid)
    return aid, a


def test_asked_in_the_chat_it_is_built_at_once_without_the_ai(site):
    s = site()
    before = len(s.provider.requests)
    aid, a = _ask(s, "resumes we received in 2024")
    assert a["state"] == "done" and len(s.provider.requests) == before
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        assert st.plan().route == "files"
        chips = st.get("understood")
    assert any(c["k"] == "Files" and c["v"] == "resumes" for c in chips), chips
    t = s.table(aid, tab="answer", limit=5)
    assert t["rows"] and isinstance(t["rows"][0]["cells"]["file"].get("att"), int)
    att = t["rows"][0]["cells"]["file"]["att"]
    r = s.c.get(f"/api/sessions/{s.sid}/attachments/{att}")
    assert r.status_code == 200 and r.content


def test_every_file_listed_downloads_as_one_zip(site):
    s = site()
    aid, a = _ask(s, "all pdfs")
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=attachments")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = [n for n in z.namelist() if not n.startswith("_")]
    assert len(names) == a["answer"]["count"] and all(n.lower().endswith(".pdf") for n in names)
    assert all(z.read(n) for n in names)


def test_how_many_counts_attachments(site):
    s = site()
    aid, a = _ask(s, "all pdfs")
    r = s.post(aid, "/refine", {"text": "how many?", "base_v": a.get("v") or 1, "open": True}).json()
    assert "attachment" in r["reply"], r


# ---------------------------------------------------------------------------------------------- more formats
import json  # noqa: E402


@pytest.mark.parametrize("fmt, ctype, ext", [("json", "application/json", ".json"), ("txt", "text/plain", ".txt"),
                                             ("md", "text/markdown", ".md"), ("html", "text/html", ".html")])
def test_an_answer_downloads_in_every_format_with_every_row(site, fmt, ctype, ext):
    s = site()
    aid, a = _ask(s, "emails we sent to rhea@bluepeak.test")
    n = a["answer"]["count"]
    assert n > 0
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format={fmt}")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith(ctype)
    assert r.headers["content-disposition"].endswith(f'{ext}"') or ext in r.headers["content-disposition"]
    body = r.content.decode("utf-8")
    if fmt == "json":
        data = json.loads(body)
        (t,) = data["tables"]
        assert len(t["rows"]) == n and t["columns"][0] == "S.No" and "Subject" in t["columns"]
        assert [r[0] for r in t["rows"]] == list(range(1, n + 1))
        assert data["question"] and data["answer"]
    elif fmt == "html":
        assert body.startswith("<!DOCTYPE html>") and "<script" not in body.lower()
        assert body.count("<tr>") == n + 1
    elif fmt == "md":
        assert body.startswith("# ") and body.count("\n| ") == n + 1
    else:
        import re
        assert "\r\nS.No   " in body             # the table, its columns lined up, or (too wide for a 110-character
        #                                          line) one "S.No   7" block per row; every row either way
        nums = {int(x) for x in re.findall(r"\r\n(?:S\.No +)? *(\d+)(?:   \S|\r\n)", body)}
        assert nums == set(range(1, n + 1)), nums
        assert max(len(line) for line in body.split("\r\n")) <= 110


def test_a_web_page_never_runs_what_an_email_says(site, monkeypatch):
    from pstviewer import askexport
    s = site()
    aid, _a = _ask(s, "emails we sent to rhea@bluepeak.test")
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        st.put("shown", "<script>alert(1)</script> & <b>x</b>")
        page = askexport.build_html(st, st.current_v()).decode()
    assert "<script>alert" not in page and "&lt;script&gt;" in page


def test_the_emails_behind_an_answer_download_as_one_zip(site):
    s = site()
    aid, a = _ask(s, "emails we sent to rhea@bluepeak.test")
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=emails")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "-emails.zip" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    emls = [n for n in z.namelist() if n.endswith(".eml")]
    assert len(emls) == a["answer"]["count"] and "_index.csv" in z.namelist()
    assert b"Subject:" in z.read(emls[0])


def test_attachments_of_a_mail_list_download_too(site):
    s = site()
    aid, _a = _ask(s, "emails from rhea@bluepeak.test")
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=attachments")
    assert r.status_code in (200, 404)
    if r.status_code == 200:
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        assert "_index.csv" in names and len(names) > 1
    else:
        assert "no attachments" in r.json()["error"]


@pytest.mark.parametrize("text, fmt", [("as json", "json"), ("make it a text file", "txt"), ("markdown please", "md"),
                                       ("as a web page", "html"), ("zip of the emails", "emails"),
                                       ("download the attachments", "attachments")])
def test_a_format_typed_in_the_chat_is_just_that_file(site, text, fmt):
    s = site()
    aid, a = _ask(s, "emails we sent to rhea@bluepeak.test")
    r = s.post(aid, "/refine", {"text": text, "base_v": a.get("v") or 1, "open": True}).json()
    assert r["kind"] == "file" and r["fmt"] == fmt, r
    assert f"format={fmt}" in r["download"]["url"]


def test_a_zip_typed_after_a_list_of_files_is_those_files(site):
    s = site()
    aid, a = _ask(s, "all resumes")
    r = s.post(aid, "/refine", {"text": "as a zip", "base_v": a.get("v") or 1, "open": True}).json()
    assert r["fmt"] == "attachments", r
    aid2, a2 = _ask(s, "emails we sent to rhea@bluepeak.test")
    r = s.post(aid2, "/refine", {"text": "as a zip", "base_v": a2.get("v") or 1, "open": True}).json()
    assert r["fmt"] == "emails", r


def test_unknown_formats_are_refused(site):
    s = site()
    aid, _a = _ask(s, "emails we sent to rhea@bluepeak.test")
    r = s.c.get(f"/api/sessions/{s.sid}/asks/{aid}/download?format=exe")
    assert r.status_code == 400


@pytest.mark.parametrize("text", ["emails we sent to rhea@bluepeak.test as markdown", "emails from rhea as json",
                                  "emails we sent to rhea as a zip", "emails from rhea as a web page"])
def test_a_new_format_named_in_a_question_keeps_it_a_list_without_the_ai(text):
    plan = _plan(text)
    assert plan is not None and plan.route == "mails" and plan.person and not plan.extra_terms, text


def test_the_page_never_offers_a_file_for_a_list_that_found_nothing():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.js").read_text()
    assert "(head.rows || (ans && !listed))" in js and 'ASK_STATIC = new Set(["directory", "mails", "files"])' in js
    assert "ASK_STARTERS" not in js and "nextSteps" not in js and "chat-chip" not in js     # no suggestions

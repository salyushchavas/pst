"""User-chosen views, projected fields and the actual Excel download with synthetic mail."""
from datetime import date

import pytest

import fake_ai
import synth
from conftest import TODAY, UNROUTABLE
from pstviewer import askchat, askplan, askread
from pstviewer.askstore import Task
from test_ask_api import site
from test_ask_export import read_sheet, serial_to_date, sheet_names

QUERY = ("list that date and vendor name perosn name technology name persons emails how many dolars "
         "project start time and ending time i need excel sheet like that")
COLUMNS = ["Latest email date", "Vendor", "Person", "Technology", "Email", "Amount or rate",
           "Start date", "Start time", "End date", "End time"]
PROJECTS = [
    ("Aditi Rao", "aditi@studio.test", "Bluepeak", "Java", "$85/hr", "06/03/2024", "9 AM ET", "08/30/2024", "5 PM ET"),
    ("Ben Hall", "ben@studio.test", "Larkspur", "Python", "$4,000", "06/10/2024", "", "", ""),
    ("Aditi Rao", "aditi@studio.test", "Maplecrest", "React", "$90/hr", "09/03/2024", "8 AM CT", "12/20/2024", ""),
]


def headings(plan):
    return [c["label"] for c in plan.columns if not c["hidden"]]


def test_report_route_and_format():
    for route in ("files", "mails", "directory", "answer", "table"):
        plan = askplan.validate(synth._plan(route=route, search="vendor", events=["start"]), QUERY, {}, TODAY)
        assert plan.route == "table" and headings(plan) == COLUMNS
        assert not plan.events and not plan.search
    assert headings(askplan.rules_plan(QUERY, TODAY, {})) == COLUMNS
    assert askchat.wants_for(QUERY, "table") == "xlsx"
    assert askchat.wants_for("Which Excel sheet did Maya send?", "answer") is None


def test_columns_are_not_criteria():
    q = "List Java placements in 2024 with vendor, person name, rate, project start date and end date"
    plan = askplan.rules_plan(q, TODAY, {})
    assert "java" in plan.skills and "placed" in plan.events and plan.date_from == "2024-01-01"
    p = askplan.validate(synth._plan(skills=["Java"], company="Larkspur", events=["submitted"]),
                         "Larkspur Java submissions. Columns: Vendor, Name, Technology, Rate", {}, TODAY)
    assert p.events == ["submitted"] and p.company == "Larkspur" and "java" in p.skills
    assert headings(p) == ["Vendor", "Person", "Technology", "Rate"]


@pytest.mark.parametrize("q", [
    "Which invoices are disputed? Show invoice, amount and owner in Excel",
    "What did the customer approve? Give me a short summary",
    "List the parts ordered with quantity, vendor and delivery date",
    "Compare travel plans for each office in a table",
    "Give me a numbered list of concerns the team raised",
])
def test_open_questions_stay_open(q):
    assert askplan.validate(synth._plan(route="answer"), q, {}, TODAY).route == "answer"


def test_all_user_fields_reach_extraction():
    plan = askplan.rules_plan(QUERY, TODAY, {})
    plan.columns = askplan.build_columns("event", [(field, "") for field in askplan.prompts.FIELDS])
    task = Task(task_id=1, kind="extract", unit_ids=[], fields=[], payload={}, priority=0,
                status="pending", attempts=0, round=1, note=None)
    assert set(askread.fields_for(plan, task)) == set(askplan.prompts.FIELDS) - {"last_email"}


@pytest.fixture
def indexed_small(tmp_path):
    box = synth._Box(tmp_path / "mail", 8)
    for i, (name, email, vendor, tech, amount, start, clock, end, close) in enumerate(PROJECTS):
        body = (f"{name} ({email}) has been placed through {vendor} as a {tech} developer. "
                f"Agreed rate or amount: {amount}. Start date confirmed: {start} {clock}."
                + (f" End date: {end} {close}." if end else ""))
        box.mail(at=synth.D(f"2024-05-0{i+1} 09:21"), frm=synth.BLUEPEAK.contact, to=[synth.OWNER],
                 subject=f"Sample project {i+1} placement confirmed for {name}", body=body)
    box.write("small", 8, TODAY)
    assert fake_ai.run_preindex(box.root) == 0
    return synth.load(box.root)


def sample_extract(req):
    _, units, allowed = fake_ai.parse_extract(req)
    rows = []
    for unit in units:
        for b in unit["blocks"]:
            for record in PROJECTS:
                if record[1] not in b["text"] or record[2] not in b["text"]:
                    continue
                fields = ["candidate_name", "candidate_email", "vendor", "technology", "col_1",
                          "start_date", "col_2", "end_date", "col_3"]
                facts = [{"field": f, "value": v, "cite": b["id"]} for f, v in zip(fields, record)
                         if f in allowed and v and v in b["text"]]
                rows.append({"about": record[0], "about_cite": b["id"],
                             "facts": facts + [{"field": "event", "value": "placed", "cite": b["id"]}]})
    return {"rows": rows}


@pytest.mark.agent
@pytest.mark.ai_first
@pytest.mark.planned
def test_report_from_mail_to_download(site, monkeypatch, tmp_path):
    s = site(GROQ_BASE_URL=UNROUTABLE)

    def chat(req):
        if req.purpose == "plan":
            return fake_ai.chat_result(synth._plan(route="files", columns=[]), req)
        assert req.purpose == "extract"
        assert "never calculate a total" in req.user and "clock time with timezone" in req.user
        return fake_ai.chat_result(sample_extract(req), req)

    monkeypatch.setattr(s.provider, "chat", chat)
    aid = s.ask(QUERY).json()["id"]
    answer = s.wait(aid)
    assert answer["state"] == "done", answer
    page = s.table(aid)
    assert headings_from_page(page) == COLUMNS
    response = s.c.get(s.url(f"/asks/{aid}/download"), params={"format": "xlsx", "v": answer["current_v"]})
    assert response.status_code == 200
    data = response.content
    (tmp_path / "Sample_projects.xlsx").write_bytes(data)
    # the redesigned files: the Answer sheet reads like the chat (title, then the table), Sources after it; no
    # empty "Needs review" sheet and no "How this was made"
    assert sheet_names(data) == ["Answer", "Sources"]
    sheet = _table_rows(read_sheet(data, 1))
    assert [v for _, v in sheet[0].values()][:11] == ["S.No", *COLUMNS]
    assert page["total"] == len(sheet) - 1 == len(PROJECTS), sheet
    by_vendor = {row["C"][1]: row for row in sheet[1:]}
    for i, (name, email, vendor, tech, amount, start, clock, end, close) in enumerate(PROJECTS):
        row = by_vendor[vendor]
        assert [row[k][1] for k in "DEFG"] == [name, tech, email, amount]
        assert serial_to_date(row["B"][1]) == date(2024, 5, i+1)
        assert serial_to_date(row["H"][1]).strftime("%m/%d/%Y") == start
        assert row.get("I", ("", ""))[1] == (clock or "")       # a blank stays blank, never "Not stated"
        assert row.get("K", ("", ""))[1] == (close or "")
        if end:
            assert serial_to_date(row["J"][1]).strftime("%m/%d/%Y") == end
        else:
            assert "J" not in row
    sources = read_sheet(data, 2)          # one row per email the table came from, never one per cell
    assert [v for _, v in sources[0].values()] == ["S.No", "Date", "From", "To", "Subject"]
    assert len(sources) - 1 == len(PROJECTS)


def _table_rows(sheet):
    """The table on a document-style Answer sheet: its header row (S.No first) and the numbered rows under it."""
    at = next(i for i, r in enumerate(sheet) if r.get("A", ("", ""))[1] == "S.No")
    out = [sheet[at]]
    for r in sheet[at + 1:]:
        if r.get("A", ("", ""))[0] != "num":
            break
        out.append(r)
    return out


def headings_from_page(page):
    return [c["label"] for c in page["columns"] if not c["hidden"]]


@pytest.mark.check_repair
def test_composer_headings_and_custom_columns():
    """The old check path (config.ASK_CHECK_REPAIR, off on the site): the rules read the menu's columns and its
    Excel line. The pass-through path never reads them: test_ask_fix_review covers what it does."""
    text = ("List projects\nColumns: Date, Vendor, Person, Technology, Email, Rate, Project start, Project end"
            "\nExport the answer as Excel.")
    want = ["Latest email date", "Vendor", "Person", "Technology", "Email", "Rate", "Start date", "End date"]
    assert headings(askplan.quick_route(text)) == want
    assert headings(askplan.validate(synth._plan(route="files"), text, {}, TODAY)) == want
    assert askchat.wants_for(text, "table") == "xlsx"
    extra = "Show placements\nColumns: Team name, Person, Technology, Vendor, Office floor\nUse a table."
    assert headings(askplan.validate(synth._plan(), extra, {}, TODAY)) == [
        "Team name", "Person", "Technology", "Vendor", "Office floor"]


@pytest.mark.check_repair
def test_generic_headings_keep_sources_and_missing_values():
    """The old check path only (store_agent_answer reorders to the requested columns only when ASK_CHECK_REPAIR
    is on); the pass-through path keeps the AI's columns as written (test_ask_fix_review)."""
    from pstviewer import askagent, askjob
    q = "Summarize travel\nColumns: Traveler, Destination, Seat, seat\nUse a table."
    final = askagent.Final(columns=["destination", "Traveler"], rows=[(["Paris", "Ana"], [1])])
    cols, rows = askjob._agent_table(final, askplan.requested_columns(q))
    assert [c["label"] for c in cols] == ["Traveler", "Destination", "Seat"]
    cells = rows[0].info["cells"]
    assert cells["c1"]["v"] == "Ana" and cells["c2"]["v"] == "Paris"
    assert cells["c1"]["src"] == [{"item_id": 1}]
    assert cells["c3"]["flag"] == "missing" and not cells["c3"]["src"]
    other = askagent.Final(columns=["Travel agency", "Traveler"], rows=[(["Agency", "Ana"], [1])])
    cols, rows = askjob._agent_table(other, askplan.requested_columns(q))
    assert [c["label"] for c in cols] == ["Travel agency", "Traveler"]


def test_download_links_keep_literal_dates():
    from pstviewer import askexport
    url = "https://files.example.test/2024-05-06/report-2024-05-06.pdf"
    assert askexport._days_in(f"On 2024-05-06 see {url}") == f"On May 6, 2024 see {url}"


def test_preferences_do_not_change_lookup_terms():
    for view in ["Use a table.", "Answer briefly.", "Explain in detail.", "Use a numbered list.",
                 "Columns: Traveler, Destination, Seat\nExport the answer as Excel."]:
        question = "Who approved the photobook?"
        assert askplan.question_words(question + "\n" + view) == askplan.question_words(question)
    q = "Summarize travel\nColumns: Traveler, Destination, Seat\nUse a table."
    assert askplan.rules_plan(q, TODAY, {}).route == "answer"


@pytest.mark.agent
@pytest.mark.ai_first
def test_nonstaffing_lookup_to_xlsx(indexed_small, ask_runner):
    from pstviewer import askexport
    from pstviewer.askstore import AskStore
    from test_ask_agent_product import _Lookup, _shown, _step, _steps

    def agent(req):
        if not _steps(req):
            return _step("search", query="confirmed", order="newest")
        # the AI writes the columns asked for, in order, a blank where the emails say nothing (SYSTEM); the app
        # shows and files its table as written, never reordering or filling it
        rows = _shown(req)
        body = "\n".join(f"| {sender} | {subject} | [#{i}] |" for i, sender, subject in rows)
        return {"content": f"| Author | Topic | Rating |\n|---|---|---|\n{body}"}

    query = "Make a reading log\nColumns: Author, Topic, Rating\nExport the answer as Excel."
    _, ask_dir = ask_runner(indexed_small, query, _Lookup(indexed_small.truth, agent=agent))
    with AskStore(ask_dir) as store:
        data = askexport.build_xlsx(store, store.current_v())
        rows = _table_rows(read_sheet(data, 1))
        assert [v for _, v in rows[0].values()][:4] == ["S.No", "Author", "Topic", "Rating"]
        assert len(rows) == 4
        for row in rows[1:]:
            assert "Sample project" in row["C"][1]
            assert row.get("D", ("", ""))[1] == ""          # a blank stays blank, never "Not stated"

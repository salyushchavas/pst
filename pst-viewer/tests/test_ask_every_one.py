"""A question whose right answer needs every one of something is not answered from searches: every email is read for it first. Whether it is such a
question the AI is asked by itself, in one small request. Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from collect_mailbox import FakeAI, Mailbox
from pstviewer import askagent, config
from pstviewer.aitypes import Refused
from test_table_checks import _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent

DANA = ("Dana Whitfield", "dana@fabrikam.test")
LEFT = (("Rhea Castellan", "hands in the keys on Friday"), ("Omar Haddad", "has the last day on Monday"), ("Kenji Sato", "is no longer with us"),
        ("Lena Moreau", "went back to the family farm for good"))


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASK_EVERY_ONE", True)
    mb = Mailbox(tmp_path / "mb")
    for n, (who, how) in enumerate(LEFT):
        mb.mail(f"News {n}", f"{who} {how}.", sender=DANA, date=f"2025-03-0{1 + n}T10:00:00Z")
    return mb.build()


class AI:
    """The steps as scripted; the small request answered with `kind`; the full read answered from the truth."""
    name, model = "scripted", "scripted-model"

    def __init__(self, kind, *replies):
        self.kind, self.replies, self.steps, self.small = kind, list(replies), [], []
        self.reads = FakeAI([{"Name": who} for who, _how in LEFT])

    def chat(self, req):
        if req.schema_name == "every":
            self.small.append(req)
            return fake_ai.chat_result({"kind": self.kind, "what": "a person who left", "fields": ["Name"]}, req)
        if req.schema_name.startswith("collect"):
            return self.reads(req)
        self.steps.append(req)
        return fake_ai.chat_result(self.replies.pop(0), req)


def _told(req):
    return req.user + "".join(str(t.get("content") or "") for t in req.turns or ())


SEARCH, READ, DRAFT = {"step": "search", "query": "keys"}, {"step": "read", "ids": [1]}, {"content": "Rhea Castellan left [#1]."}
COLLECT = {"step": "collect", "what": "a person who left", "fields": ["Name"], "query": ""}


def test_every_email_is_read_before_a_list_from_searches_stands(root, paid):  # noqa: F811
    ai = AI("every", SEARCH, READ, DRAFT, {"content": "Four people left: Rhea Castellan, Omar Haddad, Kenji Sato and Lena Moreau."})
    _, a = _ask(root, "who has left us this year?", ai)
    assert "Lena Moreau" in a["text"] and not ai.replies
    last = _told(ai.steps[-1])
    assert "you were about to answer" in last and ai.reads.kinds.get("collect_records")     # the app read them all itself
    seen = "".join(str(t.get("content") or "") for t in ai.steps[-1].turns or ()) + ai.steps[-1].user
    assert "Lena Moreau" in seen and "collect_a_person_who_left" in seen                     # and opened the rows it found
    assert len(ai.small) == 1 and "who has left us this year?" in ai.small[0].user and len(ai.small[0].system) + len(ai.small[0].user) < 1900


def test_a_question_about_one_matter_is_answered_as_it_was(root, paid):  # noqa: F811
    ai = AI("one", SEARCH, READ, DRAFT)
    _, a = _ask(root, "did rhea leave?", ai)
    assert "Rhea Castellan left" in a["text"] and len(ai.small) == 1 and not ai.reads.requests and not ai.replies


def test_an_answer_that_saw_everything_is_not_asked_about(root, paid):  # noqa: F811
    ai = AI("every", COLLECT, {"content": "Four people left, among them Lena Moreau [#4]."})
    _, a = _ask(root, "who has left us this year?", ai)
    assert "Four people" in a["text"] and not ai.small


def test_a_small_request_that_fails_or_says_nothing_leaves_the_answer(root):
    from pstviewer import indexdb
    conn = indexdb.open_mail(root)
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))

    def fails(_req):
        raise Refused("no")
    assert askagent._every_one(fails, box, "who left?", "Rhea") == {}
    for data in ({}, {"kind": "every", "what": "", "fields": ["Name"]}, {"kind": "every", "what": "a person", "fields": []}, {"kind": "one", "what": "a person", "fields": ["Name"]}):
        assert askagent._every_one(lambda r, d=data: fake_ai.chat_result(d, r), box, "who left?", "Rhea") == {}
    assert askagent._every_one(lambda r: fake_ai.chat_result({"kind": "every", "what": " a  person ", "fields": ["Name", ""]}, r), box, "who?", "") == {
        "what": "a person", "fields": ["Name"], "query": ""}
    conn.close()


def test_an_answer_read_off_an_opened_spreadsheet_is_no_answer_from_searches(tmp_path):
    from collect_mailbox import sheet, xlsx
    from pstviewer import indexdb
    mb = Mailbox(tmp_path / "s")
    mb.mail("Fees", "See the file.", sender=DANA, date="2025-03-01T10:00:00Z", files=[("Fees.xlsx", "xlsx", xlsx(sheet("Main", [["Name", "Paid"], ["Omar Haddad", "no"]])))])
    mb.mail("Hello", "Omar says hello.", sender=DANA, date="2025-03-02T10:00:00Z")
    conn = indexdb.open_mail(mb.build())
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
    box.work, box.ids = object(), {1, 2}
    steps = [{"action": {"tool": "search"}, "result": "x"}]
    assert askagent._from_searches(steps, box, "Omar [#1]") and askagent._from_searches(steps, box, "Omar [#2]")
    box.files_read = {1}
    assert not askagent._from_searches(steps, box, "Omar [#1]") and askagent._from_searches(steps, box, "Omar [#2]")
    assert not askagent._from_searches(steps, box, "Omar") and not askagent._from_searches([{"action": {"tool": "collect"}, "result": "x"}], box, "Omar [#2]")
    conn.close()


@pytest.mark.parametrize("query, search", [
    ("SELECT e.id FROM emails e WHERE e.body LIKE '%handed in%'", True), ("SELECT id FROM emails WHERE date > '2025' AND lower(subject) LIKE '%left%'", True),
    ("SELECT count(*) FROM emails WHERE instr(body, 'left') > 0", True), ("SELECT sender_name, count(*) FROM emails GROUP BY 1", False),
    ("SELECT sum(num(cell(cells, header, 'Amount'))) FROM sheet_records", False), ("SELECT * FROM collect_a_person", False),
    ("SELECT name FROM sheet_records WHERE cells LIKE '%Omar%'", False)])
def test_sql_that_looks_for_words_in_emails_is_a_search_too(query, search):
    """The AI searched seven times, then looked for "handed in" by SQL: that sees no more than a search does (28 December 2026)."""
    assert askagent._is_search({"action": {"tool": "sql", "args": {"query": query}}}) is search

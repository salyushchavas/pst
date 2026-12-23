"""After the AI reads one file a search found, the files the same search found that it has not read are named to it:
an answer from one of two matching files leaves out a newer value of the same record, or a second person of the
same name. Code finds those files; the AI reads them. Made-up mailboxes only."""

from __future__ import annotations

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, indexdb

HEAD = ["Site", "Contractor", "Value", "Status"]


def _box(root):
    return askagent.Mailbox(indexdb.open_mail(root), askagent.sizes(True, 48_000, 6000))


def _two_contract_sheets(tmp_path, second=None):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Contracts January", "attached", date="2024-01-20T10:00:00Z", files=[("j.xlsx", "xlsx", xlsx(
        sheet("Jan", [HEAD, ["Dock 9", "Fabrikam Works", "60,000", "Signed"]])))])
    mb.mail("Contracts March", "attached", date="2024-03-20T10:00:00Z", files=[("m.xlsx", "xlsx", second or xlsx(
        sheet("Mar", [HEAD, ["Dock 9", "Fabrikam Works", "64,000", "Signed"]])))])
    return mb.build()


def _steps(box, query):
    box.run({"tool": "search", "query": query, "brief": True})
    box.run({"tool": "read", "ids": [2, 1]})


def test_reading_the_older_of_two_matching_files_names_the_newer_one_until_it_is_read(tmp_path):
    box = _box(_two_contract_sheets(tmp_path))
    _steps(box, "Dock 9 in:attachments")
    out = box.run({"tool": "read_file", "ids": [1]})
    assert "60,000" in out
    assert out.endswith("[1 other file shown holds the words searched, not read yet: @2 m.xlsx (in #2, 2024-03-20, "
                        "newer)]")
    assert any("Before answering from @1 alone" in a and "same name" in a for a in box.app)
    out = box.run({"tool": "read_file", "ids": [2]})
    assert "64,000" in out and "not read yet" not in out and box.app == []


def test_the_plain_words_of_a_search_name_the_files_too(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Dock 9 January", "Dock 9 contract attached", date="2024-01-20T10:00:00Z", files=[("j.xlsx", "xlsx",
            xlsx(sheet("Jan", [HEAD, ["Dock 9", "Fabrikam Works", "60,000", "Signed"]])))])
    mb.mail("Dock 9 March", "Dock 9 contract attached", date="2024-03-20T10:00:00Z", files=[("m.xlsx", "xlsx",
            xlsx(sheet("Mar", [HEAD, ["Dock 9", "Fabrikam Works", "64,000", "Signed"]])))])
    box = _box(mb.build())
    _steps(box, "Dock 9")
    out = box.run({"tool": "read_file", "ids": [2]})
    assert "@1 j.xlsx (in #1, 2024-01-20, older)" in out


def test_a_file_that_does_not_hold_the_words_is_not_named(tmp_path):
    other = xlsx(sheet("Mar", [HEAD, ["Pier 4", "Bluepeak Builders", "120,000", "Signed"]]))
    box = _box(_two_contract_sheets(tmp_path, second=other))
    box.run({"tool": "search", "query": "Contracts", "brief": True})
    box.run({"tool": "search", "query": "Dock 9 in:attachments", "brief": True})
    box.run({"tool": "read", "ids": [2, 1]})
    out = box.run({"tool": "read_file", "ids": [1]})
    assert "not read yet" not in out and box.app == []


def test_the_same_file_sent_again_counts_as_read(tmp_path):
    same = xlsx(sheet("Jan", [HEAD, ["Dock 9", "Fabrikam Works", "60,000", "Signed"]]))
    box = _box(_two_contract_sheets(tmp_path, second=same))
    _steps(box, "Dock 9 in:attachments")
    out = box.run({"tool": "read_file", "ids": [1]})
    assert "not read yet" not in out


def test_two_people_of_one_name_in_two_files(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Email", "City"]
    mb.mail("Contacts A", "attached", date="2024-01-10T10:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("A", [
        head, ["Arjun Mehta", "arjun.mehta@northwind.test", "Austin"]])))])
    mb.mail("Contacts B", "attached", date="2024-02-10T10:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("B", [
        head, ["Arjun Mehta", "amehta@contoso.test", "Boston"]])))])
    box = _box(mb.build())
    _steps(box, '"Arjun Mehta" in:attachments')
    out = box.run({"tool": "read_file", "ids": [1]})
    assert "@2 b.xlsx (in #2, 2024-02-10, newer)" in out

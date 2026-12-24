"""What a lookup leaves out it says: a hidden sheet, an accent, a note that ends otherwise, an old list forwarded again, a new month's
document under the old name. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from pstviewer import askagent, askwork, indexdb, mask

from collect_mailbox import FakeAI, Mailbox, sheet, xlsx
from synth import make_pdf

RHEA = ("Rhea Castellan", "rhea@northwind.test")
OPENING = ("Dear Dana, I hope you are doing well and that the work is going smoothly. This is our regular note about the open balance on your "
           "account with us, sent every month by our accounts desk so that both sides keep the same view of what is still to be settled "
           "between the two companies, as we agreed when we began to work together last year.\n\n")


def _box(mb, tmp_path, asked=""):
    root = mb.build()
    conn = indexdb.open_mail(root)
    b = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
    b.said = asked
    kept: dict = {}
    b.work = askwork.AgentWork(session_dir=root, ask_dir=tmp_path / "ask", ask="b" * 16, chat="orders0001", conn=conn, masker=mask.Masker(), call=FakeAI([]),
                               cpt=4.0, tz_min=0, today=date(2026, 12, 1), room_tokens=20_000, result_chars=20_000, get=lambda k, d=None: kept.get(k, d), put=kept.__setitem__)
    b.atts.update(r[0] for r in conn.execute("SELECT id FROM attachments"))
    return b


def _hidden(name, rows):
    return {**sheet(name, rows), "state": "hidden"}


def test_a_hidden_sheet_is_named_and_read_by_sql(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Book", "See the file.", sender=RHEA, date="2026-01-15T10:00:00Z", files=[("Book.xlsx", "xlsx", xlsx(
        sheet("Main", [["Name", "City"], ["Lena Moreau", "Austin"]]), _hidden("Old rates", [["Name", "Rate"], ["Zoé Quimby", "$99/hr"], ["Omar Haddad", "$98/hr"]])))])
    box = _box(mb, tmp_path, "rate of Zoé Quimby")
    said = box.run({"tool": "read_file", "ids": [1]})
    assert said.count('hidden sheet "Old rates" (') == 1 and "file_records WHERE file_id = 1 " in said        # named once
    got = box.run({"tool": "sql", "args": {"query": "SELECT cells FROM file_records WHERE file_id = 1 AND sheet = 'Old rates'"}})
    assert "$99/hr" in got
    box.run({"tool": "search", "query": "Zoé"})                 # its accent stands in the sheet's row only
    got = box.run({"tool": "sql", "args": {"query": "SELECT cells FROM sheet_records WHERE cell(cells, header, 'Name') LIKE '%Zoé%'"}})
    assert "$99/hr" in got and "stands in no email" not in got


def test_a_name_with_an_accent_is_not_said_to_be_missing_above_its_own_row(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Rates", "See the file.", sender=RHEA, files=[("Rates.xlsx", "xlsx", xlsx(sheet("Main", [["Name", "Rate"], ["José Álvarez", "$71/hr"], ["Lena Moreau", "$64/hr"]])))])
    said = _box(mb, tmp_path, "rate of Jose Alvarez").run({"tool": "search", "query": "Jose Alvarez"})
    assert "$71/hr" in said and "none of them holds" not in said


@pytest.mark.parametrize("filled, whole", [(3, True), (40, False)])
def test_a_row_that_is_cut_is_not_called_whole(tmp_path, filled, whole):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", *(f"Remark on item {k}" for k in range(filled))]
    mb.mail("Remarks", "See the file.", sender=RHEA, files=[("Remarks.xlsx", "xlsx", xlsx(sheet("Main", [
        head, ["Lena Moreau", *(f"a remark of some words, number {k}" for k in range(filled))], ["Omar Haddad", *(f"other words {k}" for k in range(filled))]])))])
    box = _box(mb, tmp_path, "remarks on Lena Moreau")
    said = box.run({"tool": "search", "query": "Lena Moreau"})
    notes = " ".join(box.app)
    assert "a remark of some words, number 0" in said
    assert ("They are whole rows" in notes) == whole and ("is not whole" in notes) == (not whole) and ("not shown" in said) == (not whole)


def test_a_whole_file_says_nothing_of_the_kind(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Book", "See the file.", sender=RHEA, files=[("Book.xlsx", "xlsx", xlsx(sheet("Main", [["Name", "City"], ["Lena Moreau", "Austin"]])))])
    assert "not in this text" not in _box(mb, tmp_path).run({"tool": "read_file", "ids": [1]})


def test_notes_that_end_otherwise_are_not_the_same_words(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for day, left in (("03", "4,000.00"), ("04", "2,500.00"), ("05", "0.00")):
        mb.mail("Account balance", OPENING + f"The balance still open today is {left}.\nRhea", sender=RHEA, date=f"2026-{day}-05T10:00:00Z")
    mb.mail("Account balance", OPENING + "The balance still open today is 0.00.\nRhea", sender=RHEA, date="2026-05-09T10:00:00Z")
    said = _box(mb, tmp_path).run({"tool": "search", "query": "regular note", "order": "newest"})
    assert said.count("the same words as #") == 1 and "the same words as #4" in said


def test_an_old_list_forwarded_again_is_still_the_old_one(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    head = ["Name", "Rate"]
    old = ("Roster_Jan.xlsx", "xlsx", xlsx(sheet("Main", [head, ["Lena Moreau", "$60/hr"]])))
    mb.mail("Roster January", "See the file.", sender=RHEA, date="2026-01-31T10:00:00Z", files=[old])
    mb.mail("Roster May", "New rates.", sender=RHEA, date="2026-05-31T10:00:00Z", files=[("Roster_May.xlsx", "xlsx", xlsx(sheet("Main", [head, ["Lena Moreau", "$75/hr"]])))])
    mb.mail("FW: Roster January", "For the auditor, the old one.", sender=RHEA, date="2026-06-10T10:00:00Z", files=[old])
    got = _box(mb, tmp_path).run({"tool": "sql", "args": {"query": "SELECT cell(cells, header, 'Rate') AS rate, file_date FROM sheet_records ORDER BY file_date DESC LIMIT 1"}})
    assert "$75/hr" in got and "2026-05-31" in got


def test_a_new_months_document_under_the_old_name_is_new(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for day, text in (("2026-01-05", "Statement of January balance 4000"), ("2026-02-05", "Statement of February balance 2500"), ("2026-02-20", "Statement of  February balance 2500")):
        mb.mail(f"Statement {day}", "Attached.", sender=RHEA, date=f"{day}T10:00:00Z", files=[("Statement_1001.pdf", "pdf", make_pdf([[text]]) + b"\n%" + day.encode())])
    box = _box(mb, tmp_path)
    lines = [ln for ln in box.run({"tool": "search", "query": "from:rhea"}).split("\n") if "Statement_1001.pdf" in ln]
    marked = [ln for ln in lines if "first came" in ln]
    assert len(lines) == 3 and len(marked) == 1 and "2026-02-20" in marked[0] and "not new: it first came 2026-02-05" in marked[0]

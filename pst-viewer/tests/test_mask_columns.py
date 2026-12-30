"""SEC-3 (final review): ID numbers in spreadsheet columns (SSN, DOB, passport written without dashes or labels next
to them) reached the AI through SQL previews, the files view, collect's mapping request and Python's printed dicts,
because the masker needs the label right before the value and these layouts part them. Every value is made up."""

from __future__ import annotations

import sys

import pytest

import ws_mailbox as mb
from pstviewer import agentadapters
from pstviewer import collect as C
from pstviewer import workspace as W
from pstviewer.mask import Masker, cell_token, column_token

IDS = ("512487730", "623591842", "01/02/1980", "03/04/1975", "X1234567", "Y7654321")
CSV = b"Name;SSN;DOB;Passport\nPat Doe;512487730;01/02/1980;X1234567\nLee Roe;623591842;03/04/1975;Y7654321\n"


@pytest.mark.parametrize("text", [
    "{'SSN': '512487730'}", '{"ssn": "512487730"}', "{'dob': '01/02/1980'}", "{'passport': 'X1234567'}",
    "SSN: '512487730'", "Name | SSN | DOB\nPat Doe | 512487730 | 01/02/1980",
    "Name;SSN;DOB;Passport\nPat Doe;512487730;01/02/1980;X1234567", "Name,SSN\nPat Doe,512487730",
    "Name\tPassport\nPat\tX1234567", "   Name        SSN\n0  Pat Doe   512487730", "SSN | 512487730",
])
def test_ids_apart_from_their_label_are_masked(text):
    out = Masker().mask(text)
    assert not any(v in out for v in IDS), out


@pytest.mark.parametrize("text", [
    "DOB: n/a, start date 3/11/2024", "Name | Phone\nPat | (201) 555-0111", "Account | Rate\nNorthwind | $68/hr",
    "Passport expiry | Name\n2027-01-01 | Pat", "Invoice 12345 for 2,400.00",
])
def test_other_values_stay(text):
    assert Masker().mask(text) == text


def test_column_names():
    assert [column_token(c) for c in ("SSN", "Employee SSN", "Date of birth", "Passport No", "Account Number",
                                      "Routing #", "IBAN")] == ["SSN", "SSN", "DOB", "PASSPORT", "BANK", "BANK",
                                                                 "BANK"]
    assert [column_token(c) for c in ("Account", "Passport expiry", "Visa type", "Name", "Rate", "Count")] == \
        [None] * 6
    assert cell_token("DOB: n/a") is None and cell_token("SSN:") == "SSN"


def test_sql_previews_and_the_files_view_mask_id_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(mb, "CSV", CSV)
    root = tmp_path / "session"
    mb.build(root)
    mb.index(root)
    ws = W.Workspace.open(root, "chatmask01")
    try:
        mask = Masker().mask
        for q in ("SELECT * FROM sheet_rows", "SELECT * FROM sheet_cells", "SELECT text FROM files",
                  "SELECT cell(cells, header, 'SSN') AS ssn, cell(cells, header, 'DOB') AS dob FROM sheet_rows "
                  "WHERE role = 'data'"):
            r = W.run_sql(ws, q, mask=mask)
            assert r.ok, r.error
            leaked = [v for v in IDS if v in r.text]
            assert not leaked, (q, leaked)
        # the stored result keeps the real values (only what the AI sees is masked)
        r = W.run_sql(ws, "SELECT cell(cells, header, 'SSN') AS ssn FROM sheet_rows WHERE role = 'data' "
                          "AND cell(cells, header, 'SSN') IS NOT NULL", save_as="ssns", mask=mask)
        assert sorted(row.values[0] for row in ws.iter_rows("ssns")) == ["512487730", "623591842"]
        # Python printing the rows as dicts
        out = agentadapters.run_python(ws, "print(table('ssns'))", ["ssns"], mask=mask)
        assert (out.ok or sys.platform == "win32") and not any(v in out.text for v in IDS), out.text        # no Python for the AI on Windows
    finally:
        ws.close()


def test_collect_s_mapping_request_masks_sample_cells_by_column():
    spec = C.Spec(what="employees", fields=["Name", "SSN", "DOB"])
    t = C.Table(sid="t:b:0:0", blob="b", tab=0, seg=0, header=["Name", "SSN", "DOB", "Passport"], title="",
                name="Roster", hidden=False, n_rows=2, sig="S")
    s = C.SigInfo(sig="S", header=t.header, tables=[t])
    user, _ = C._map_payload(spec, [s], {"S": [["Pat Doe", "512487730", "01/02/1980", "X1234567"]]}, Masker())
    assert "Pat Doe" in user and not any(v in user for v in IDS), user


def test_lines_masked_together_keep_one_line_each():
    m = Masker()
    assert m.mask_lines(["Name | SSN", "Pat | 512487730", "Lee | 623591842"]) == \
        ["Name | SSN", "Pat | [SSN]", "Lee | [SSN]"]
    assert m.mask_lines([]) == []

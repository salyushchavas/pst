"""mask (spec 4.2.4): every SENSITIVE kind is masked irreversibly; phones, emails, rates and dates stay."""
import re
import sqlite3

import pytest

from pstviewer.mask import SENSITIVE, Masker

M = Masker()

CASES = {
    "SSN": ["SSN: 512-48-7730", "Social Security Number 512 48 7730", "ssn# 512487730", "SSN: XXX-XX-7730"],
    "DOB": ["DOB: 04/09/1991", "Date of birth: April 9, 1991", "D.O.B. 1991-04-09", "Birth date (MM/DD/YYYY): 04/09/1991"],
    "PASSPORT": ["Passport No: K1234567", "passport number: 123456789"],
    "DL": ["Driver's License: D1234-56789-01234", "DL# S53012345"],
    "BANK": ["Routing: 021000021", "Account number: 123456789012", "IBAN GB29NWBK60161331926819"],
    "CARD": ["Card 4111 1111 1111 1111", "4111-1111-1111-1111", "378282246310005"],
    "ITIN": ["ITIN: 912-70-1234"],
    "A_NUMBER": ["A-Number: A123-456-789", "Alien Registration Number 123456789"],
    "I94": ["I-94 number: 12345678901"],
    "VISA_NO": ["Visa number: 12345678", "EAD card number: IOE0912345678", "Receipt number: EAC2190012345"],
}


def test_every_sensitive_kind_has_cases():
    assert set(CASES) == set(SENSITIVE)


@pytest.mark.parametrize("kind,text", [(k, t) for k, ts in CASES.items() for t in ts])
def test_masked(kind, text):
    out = M.mask(text)
    assert f"[{kind}]" in out, out
    rest = out.replace(f"[{kind}]", "")
    assert max((len(run) for run in re.findall(r"\d+", rest)), default=0) <= 2, out   # only a label's "94" stays


@pytest.mark.parametrize("text", [
    "Call (201) 555-0111 or +1 732 555 0131",
    "Phone: 201.555.0111",
    "Email: nikhil.varmaan@freemail.test",
    "Rate: $68/hr C2C",
    "Start date: 03/11/2024",
    "DOJ 11-Mar",
    "Job ID: CH-4471; req 2024-03-11",
    "Zip 07302-1234",
    "Passport holder, phone (201) 555-0111",
    "DOB: n/a, start date 3/11/2024",
    "4111 1111 1111 1112",                 # fails Luhn: not a card
])
def test_left_alone(text):
    assert M.mask(text) == text


def test_irreversible_and_idempotent():
    text = "SSN 512-48-7730, DOB 04/09/1991, Passport K1234567. Rate $68/hr, phone (201) 555-0111."
    once = M.mask(text)
    assert M.mask(once) == once
    for secret in ("512-48-7730", "04/09/1991", "K1234567"):
        assert secret not in once
    assert "$68/hr" in once and "(201) 555-0111" in once
    assert not hasattr(M, "tokens") and not any(isinstance(v, dict) and v for v in vars(M).values())


def test_c01_values_masked_in_synthetic_email(synth_small):
    case = synth_small.truth["cases"]["C01"]
    con = sqlite3.connect(synth_small.db_path)
    try:
        body = con.execute("SELECT body_text FROM items WHERE id=?", (case["item"],)).fetchone()[0]
    finally:
        con.close()
    assert all(v in body for v in case["values"])
    out = M.mask(body)
    for v in case["values"]:
        assert v not in out
    assert "[SSN]" in out and "[DOB]" in out and "[PASSPORT]" in out


def test_large_text_is_fast():
    import time
    text = ("Rate $70/hr, phone (201) 555-0111, start 3/11/2024. " * 4000)[:200_000]
    t = time.perf_counter()
    M.mask(text)
    assert time.perf_counter() - t < 1.0

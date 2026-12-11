"""textutil (spec 4.1.2): names, quoted text, phones and emails, dates relative to the email, money, packing."""
from datetime import date

import pytest

from pstviewer import textutil as tu


# ---------------------------------------------------------------------------------------------- names
@pytest.mark.parametrize("a,b", [
    ("Nikhil Varmaan", "Varmaan, Nikhil"),
    ("Nikhil Varmaan", "NIKHIL VARMAAN"),
    ("Nikhil Varmaan", "nikhil  varmaan"),
    ("Nikhil K. Varmaan", "Varmaan, Nikhil"),        # a 1-letter initial is dropped when 2 long tokens remain
    ("Priya Kandaswamy", "Kandaswamy Priya"),
])
def test_name_key_matches_variants(a, b):
    assert tu.name_key(a) == tu.name_key(b) != ""


def test_name_key_rules():
    assert tu.name_key("Varmaan, Nikhil") == "nikhil varmaan"
    assert tu.name_key("J. R.") == ""                  # no token of 2 letters or more
    assert tu.name_key("Ravi Kumar") != tu.name_key("Ravi Kumaran")
    assert tu.name_tokens("Varmaan, Nikhil") == ["varmaan", "nikhil"] or \
        sorted(tu.name_tokens("Varmaan, Nikhil")) == ["nikhil", "varmaan"]


def test_norm_and_loose():
    assert tu.norm("  Café   Déjà-Vu!! ") == "cafe deja-vu"
    assert tu.loose("$68/hr, C2C") == "68hrc2c"
    assert tu.loose("Northwind  Bank, N.A.") == tu.loose("northwind bank na")


def test_title_case_caps():
    assert tu.title_case_caps("RAVI KUMAR") == "Ravi Kumar"
    assert tu.title_case_caps("McDonald Smith") == "McDonald Smith"


def test_clean_text():
    assert tu.clean_text("a\r\nb\x00c\x07d\ud800e") == "a\nbcde"
    assert "\t" in tu.clean_text("a\tb")


# ---------------------------------------------------------------------------------------------- quoted text
OUTLOOK = """Thanks Rhea, confirmed for Monday.

Dana

From: Rhea Castellan <rhea@bluepeak.test>
Sent: Friday, March 8, 2024 10:02 AM
To: Dana Whitfield <dana@acmetalent.test>
Subject: RE: Submission - Nikhil Varmaan - Java

Nikhil will start on 03/11/2024 at Northwind Bank."""

GMAIL = """Sounds good, see you then.

On Mon, Mar 4, 2024 at 9:15 AM Rhea Castellan <rhea@bluepeak.test> wrote:
> Interview is scheduled for Tuesday.
> Thanks"""

ANGLES = """Please see below.
> line one of the older message
> line two
> line three"""

FORWARD = """FYI - see the confirmation below.

---------- Forwarded message ---------
From: Ben Achterberg <ben@contosohealth.test>
Date: Tue, Apr 2, 2024
Subject: Greta Solberg has joined

Greta Solberg has joined Contoso Health as a Java developer."""

ORIGINAL = """Short reply here.
-----Original Message-----
From: someone
older text"""


@pytest.mark.parametrize("text,own_end,quoted_start", [
    (OUTLOOK, "Dana", "From: Rhea Castellan"),
    (GMAIL, "see you then.", "On Mon, Mar 4"),
    (ANGLES, "Please see below.", "> line one"),
    (FORWARD, "confirmation below.", "---------- Forwarded message"),
    (ORIGINAL, "Short reply here.", "-----Original Message-----"),
])
def test_split_quoted(text, own_end, quoted_start):
    own, quoted = tu.split_quoted(text)
    assert own.rstrip().endswith(own_end)
    assert quoted.lstrip().startswith(quoted_start)
    assert own_end in own and quoted_start not in own


def test_split_quoted_two_angle_lines_are_not_a_quote():
    own, quoted = tu.split_quoted("Hi\n> one\n> two\nBye")
    assert quoted == "" and "Bye" in own


def test_split_quoted_without_quote():
    own, quoted = tu.split_quoted("Just one message.\nRegards")
    assert quoted == "" and own.startswith("Just one")


def test_signature_lines_and_boilerplate():
    own = ("Please find attached resume of Nikhil.\n\nRegards,\nRhea Castellan\nAccount Manager, Bluepeak Systems\n"
           "(201) 555-0111 | rhea@bluepeak.test")
    sig = tu.signature_lines(own)
    assert "Rhea Castellan" in sig and any("555-0111" in s for s in sig)
    assert not any("Please find" in s for s in sig)
    text = ("Nikhil starts Monday.\n\nCONFIDENTIALITY NOTICE: This e-mail and any attachments are confidential and "
            "intended solely for the addressee.")
    assert "CONFIDENTIALITY" not in tu.strip_boilerplate(text)
    assert "Nikhil starts Monday." in tu.strip_boilerplate(text)


def test_norm_subject():
    assert tu.norm_subject("RE: FW: [EXT] Submission - Nikhil Varmaan") == "submission - nikhil varmaan"
    assert tu.norm_subject("Fwd: re: Hello") == "hello"
    assert "hello" in tu.GENERIC_SUBJECT_WORDS and "resume" in tu.GENERIC_SUBJECT_WORDS


# ---------------------------------------------------------------------------------------------- phones and emails
def test_emails_in_lowercase_unique_in_order():
    s = "Write to Rhea@Bluepeak.test or rhea@bluepeak.test, cc owen@bluepeak.test."
    assert tu.emails_in(s) == ["rhea@bluepeak.test", "owen@bluepeak.test"]


@pytest.mark.parametrize("raw,want", [
    ("(201) 555-0111", "+12015550111"),
    ("201.555.0111", "+12015550111"),
    ("+1 201 555 0111", "+12015550111"),
    ("1-201-555-0111", "+12015550111"),
])
def test_norm_phone(raw, want):
    assert tu.norm_phone(raw) == want


def test_phones_in_ignores_dates_and_zip():
    s = "Call (732) 555-0131. Start 03/11/2024; zip 07302-1234; rate $68/hr; req 2024-03-11."
    assert tu.phones_in(s) == ["+17325550131"]


# ---------------------------------------------------------------------------------------------- dates
@pytest.mark.parametrize("s", ["2024-03-11", "03/11/2024", "3/11/24", "Mar 11 2024", "11 March 2024",
                               "March 11, 2024", "Monday 3/11"])
def test_parse_date_forms(s):
    assert tu.parse_date(s, date(2024, 3, 5)) == date(2024, 3, 11)


def test_year_less_dates_use_the_email_date():
    """T01: "3/13" in a 2023 email is 2023-03-13, never this year."""
    ref = date(2023, 3, 6)
    for s in ("3/13", "13-Mar", "March 13th"):
        assert tu.parse_date(s, ref) == date(2023, 3, 13), s
    # near a year end: December text in a January email belongs to the previous year
    assert tu.parse_date("12/28", date(2024, 1, 3)) == date(2023, 12, 28)


def test_email_date():
    assert tu.email_date("2024-03-08T10:02:00Z") == date(2024, 3, 8)


def test_dates_in_spans():
    s = "Interview on 03/05/2024, start 3/11"
    found = tu.dates_in(s, date(2024, 3, 1))
    assert [d for _, _, d in found] == [date(2024, 3, 5), date(2024, 3, 11)]
    a, b, _ = found[0]
    assert s[a:b] == "03/05/2024"


# ---------------------------------------------------------------------------------------------- money
@pytest.mark.parametrize("s,amount", [
    ("Rate: $68/hr C2C", "$68/hr"),
    ("at 65 per hour", "65 per hour"),
    ("salary $120k", "$120k"),
    ("85 $/hr C2C", "85 $/hr"),
])
def test_money_in(s, amount):
    found = tu.money_in(s)
    assert found, s
    a, b, _ = found[0]
    assert amount in s[a:b] or s[a:b] in amount


def test_money_in_ignores_phone_and_dates():
    assert tu.money_in("Call (201) 555-0111 on 03/11/2024") == []


# ---------------------------------------------------------------------------------------------- packing
def test_pack_lines_packs_short_lines_and_splits_long_paragraphs():
    short = "\n".join(f"Line {i}" for i in range(30))          # Outlook HTML: one paragraph per line
    packed = tu.pack_lines(short, max_chars=100)
    assert all(len(p) <= 100 for p in packed)
    assert len(packed) < 30
    assert "".join(packed).replace("\n", "").replace(" ", "") == short.replace("\n", "").replace(" ", "")
    long = ". ".join(f"Sentence number {i} is here" for i in range(60)) + "."
    parts = tu.pack_lines(long, max_chars=200)
    assert len(parts) > 1 and all(len(p) <= 200 for p in parts)


def test_pack_lines_keeps_paragraph_breaks():
    parts = tu.pack_lines("First paragraph.\n\nSecond paragraph.", max_chars=600)
    assert len(parts) >= 1
    assert "First paragraph." in parts[0]

"""Amounts read as they are written (values.py), the money and id checks of a saved table (tablecheck.py) and decimals the ID-number
masker leaves alone (mask.py). Every name and number is made up."""

from __future__ import annotations

import pytest

from pstviewer import collect, mask, tablecheck, values


# ------------------------------------------------------------------------------------------------ credit and debit marks, crore
@pytest.mark.parametrize("text, want", [
    ("1,200.00 CR", 1200), ("1,200.00CR", 1200), ("$1,200.00 CR", 1200), ("1,200.00 USD CR", 1200),
    ("1,200.00 DR", 1200), ("1,200 Dr", 1200), ("45.50 Cr.", 45.5),
    ("₹1.2 cr", 12_000_000), ("Rs 5 cr", 50_000_000), ("INR 3.5 Cr", 35_000_000), ("1.2 cr INR", 12_000_000),
    ("1.2 crore", 12_000_000), ("5 lakh", 500_000), ("₹4,50,000", 450_000),
])
def test_cr_after_an_amount_is_a_credit_mark_and_crore_only_with_rupees(text, want):
    """A ledger's "1,200.00 CR" was read as 12 billion."""
    assert values.to_number(text) == want


@pytest.mark.parametrize("text", ["500 cr", "1.2 cr", "1,200 cr", "$500 cr", "₹1,200.00 CR", "₹1,200 CR", "Rs 500.00 Cr", "5 lakh cr"])
def test_a_cr_that_can_be_either_is_left_unread(text):
    assert values.to_number(text) is None


def test_a_credit_and_a_debit_are_told_apart():
    assert [values.ledger_mark(x) for x in ("1,200.00 CR", "$5.00 dr.", "₹1.2 cr", "1,200.00", "CR", None, 5)] == ["CR", "DR", None, None, None, None, None]
    assert values.compare("1,200.00 CR", "1,200.00 DR") == "other"
    assert values.compare("1,200.00 CR", "1,200.00") == "form" and values.compare("1,200.00 CR", "1200.00 Cr") == "same"
    assert collect.canon("1,200.00 CR") != collect.canon("1,200.00 DR") != collect.canon("1,200.00")


# ------------------------------------------------------------------------------------------------ a sign and a code
@pytest.mark.parametrize("text, code, number", [
    ("$1,500.00 CAD", "CAD", 1500), ("CAD $500", "CAD", 500), ("CAD$500", "CAD", 500), ("CA$500", "CAD", 500), ("C$ 500", "CAD", 500),
    ("A$500", "AUD", 500), ("AU$500", "AUD", 500), ("US$500", "USD", 500), ("US $500", "USD", 500), ("NZ$500", "NZD", 500), ("$500", "$", 500),
    ("HK$1.5m", "HKD", 1_500_000), ("$1.5M CAD", "CAD", 1_500_000), ("$(500.00) AUD", "AUD", -500), ("$60 CAD/hr", "CAD", 60), ("INR ₹500", "INR", 500),
    ("R$ 500", "BRL", 500),
])
def test_a_code_beats_a_bare_dollar_sign(text, code, number):
    assert (values.currency(text), values.to_number(text)) == (code, number)


@pytest.mark.parametrize("text", ["J$500", "XY$500", "US$500 CAD", "€500 USD", "J$500 due"])
def test_an_unknown_or_contradicted_currency_is_unknown_never_another_one(text):
    assert values.currency(text) is None and values.to_number(text) is None


def test_the_currency_of_an_amount_inside_words():
    said = ("due $500 now", "due $1,500.00 CAD by Friday", "pay CAD $500 now", "Total 5 GBP due", "pays US$ 500 today", "$500 and 300 CAD")
    assert [values.currency(x) for x in said] == ["$", "CAD", "CAD", "GBP", "USD", "$"]


def test_dollars_of_two_countries_are_two_values():
    assert values.compare("$60.00 USD", "$60.00 CAD") == "other" and values.compare("$60.00 CAD", "CA$60") == "same"
    assert values.compare("$60", "$60.00 USD") == "same" and values.compare("$60", "$60.00 CAD") == "form"
    assert collect.canon("$60.00 USD") != collect.canon("$60.00 CAD") == collect.canon("60 CAD") == collect.canon("CAD $60")


# ------------------------------------------------------------------------------------------------ other written forms
@pytest.mark.parametrize("text, want", [
    ("₹1,20,000.50", 120000.5), ("12,34,567.89", 1234567.89), ("$(1,200.00)", -1200), ("$ (1,200)", -1200), ("Rs. 1,200/-", 1200), ("₹500/-", 500),
    ("Rs 1,200/- per month", 1200), ("0,125", 0.125), ("€0,125", 0.125), ("1,000", 1000), ("1,234.50", 1234.5), ("€1.200,00", 1200), ("€ 1,200", 1200),
    ("40 hrs", 40), ("8.5 hours", 8.5), ("8 h", 8), ("1 Hour", 1), ("$1.239", 1.239), ("1.200", 1.2), ("€ 1.20", 1.2),
])
def test_forms_that_were_unread_or_read_wrong(text, want):
    assert values.to_number(text) == want


@pytest.mark.parametrize("text", ["€ 1.200", "1.200 EUR", "R$ 12.500", "5 days", "2 months", "$40 hrs", "1 hr 30 min", "0,125,000", "0.125.000",
                                  "$(1,200.00", "(1,200.00", "1,200/5"])
def test_a_form_with_two_readings_is_left_unread(text):
    """"€ 1.200" is 1200 where a dot groups thousands and 1.2 elsewhere: 1.2 was said without a word."""
    assert values.to_number(text) is None


@pytest.mark.parametrize("text, want", [
    ("(1,200.00)", -1200), ("-$1,200 refunded", -1200), ("refund of -1,200.50 made", -1200.5), ("$-40", -40), ("INV-001", 1), ("Fee - $1,200", 1200),
    ("Total due: $4,200 by Friday", 4200), ("about ₹1.2 crore due", 12_000_000), ("the 5 lakh fee", 500_000), ("due 4,200 now", 4200), ("500 cr", 500),
])
def test_the_first_number_in_words_keeps_its_sign_and_size(text, want):
    assert values.find_number(text) == want


# ------------------------------------------------------------------------------------------------ numbers as they are shown
@pytest.mark.parametrize("number, shown", [
    (27.189999999999998, "27.19"), (0.1 + 0.2, "0.3"), (1 / 3, "0.333333"), (31 / 3, "10.333333"), (-31 / 3, "-10.333333"), (0.333333, "0.333333"),
    (1679.1499999999942, "1679.15"), (51.50735091, "51.50735091"), (1200.0, "1200"), (1200, "1200"), (1 / 81000, "0.0000123457"),
    (123456789012.34567, "123456789012.346"), (1e-7, "0.0000001"), (0.0, "0"), (-0.0, "0"), (12345678901234567, "12345678901234567"), (1234567.89, "1234567.89"),
])
def test_a_computed_decimal_is_rounded_once_and_a_written_one_is_kept(number, shown):
    assert values.plain_number(number) == shown


def test_what_is_no_number_is_shown_as_it_is():
    assert values.plain_number(None) == "" and values.plain_number("1.10") == "1.10" and values.plain_number(float("nan")) == "nan"


# ------------------------------------------------------------------------------------------------ rows that total the others
def _totals(*rows):
    t = values.TotalRows()
    for *texts, number in rows:
        t.add([number], texts)
    return t.done()


def test_a_total_is_found_by_its_sum_wherever_it_stands():
    parts = [("Northwind", 100.25), ("Bluepeak", 200.5), ("Contoso", 300.1)]
    assert _totals(*parts, ("Total", 600.85)) == {3: "total"} and _totals(("Total", 600.85), *parts) == {0: "total"}
    assert _totals(*parts, ("Gesamt", 600.85)) == {3: "total"} and _totals(*parts, ("Net payable", 600.85)) == {3: "total"}
    assert _totals(*parts, ("", 600.85)) == {3: "total"} and _totals(*parts, ("Average", 200.28)) == {3: "total"}
    groups = [("Northwind", 100), ("Northwind", 50), ("Northwind Total", 150), ("Bluepeak", 40), ("Bluepeak", 60), ("Bluepeak Total", 100), ("Grand total", 250)]
    assert _totals(*groups) == {2: "total", 5: "total", 6: "total"}


def test_a_word_or_a_sum_alone_is_no_proof():
    assert _totals(("Northwind", 100), ("Bluepeak", 200), ("Contoso", 300)) == {2: "equal"}          # a round sum may be chance: said, not left out
    assert _totals(("Northwind", 100), ("Total", 999), ("Bluepeak", 200)) == {1: "named"}            # called a total, and adds up to nothing here
    assert _totals(("Total Logistics", 500), ("Bluepeak", 200), ("Contoso", 90)) == {}               # a company's name
    assert _totals(("Contoso", 500), ("Total Logistics", 500), ("Bluepeak", 90)) == {}
    assert _totals(("Contoso", "Total", 5), ("Bluepeak", "Total", 7), ("Fabrikam", "Total", 90)) == {}          # every row says it: a kind of row, no total
    assert _totals(("2024-01", 100.25), ("2024-02", 200.5), ("2024-03", 0.1), ("2024-04", 300.85)) == {}      # a month is a record
    assert _totals(("A", 1), ("B", 2), ("C", 3)) == {} and _totals(("A", 0), ("B", 0), ("C", 0)) == {} and _totals() == {}


def test_a_total_is_named_by_the_cell_that_says_so():
    t = values.TotalRows()
    for number, texts in ((105, ["Northwind", "INV-1"]), (212, ["Northwind", "INV-2"]), (317, ["Northwind", "Total"])):
        t.add([number], texts)
    assert t.done() == {2: "total"} and t.names[2] == "Total"


def test_a_row_that_leaves_blank_what_the_others_fill_and_sums_them_is_a_total():
    assert _totals(("Northwind", "INV-1", 105), ("Bluepeak", "INV-2", 212), ("Balance", "", 317)) == {2: "total"}
    assert _totals(("Northwind", "INV-1", 100), ("Bluepeak", "INV-2", 200), ("Contoso", "", 300)) == {2: "equal"}      # three round amounts: only said
    assert _totals(("Northwind", "INV-1", 1), ("Bluepeak", "INV-2", 2), ("Contoso", "", 3)) == {}


# ------------------------------------------------------------------------------------------------ money cells
SHEET = "Ledger March\nSee the sheet.\n[Sheet: L]\nClient | Hours | Amount\nContoso | 40 | 3600\nBluepeak | 32 | 2880\nTotal | 72 | 6480"


def _wrong(value, text, head="Amount"):
    mc = tablecheck.money_findings([head], [(1, [value], [1])], lambda i: text)
    return [f.value for f in mc.wrong]


def test_plain_numbers_of_a_sheet_are_not_doubted():
    """3 of 3 right amounts were called "only a number naming something, never money"."""
    assert not _wrong(3600, SHEET) and not _wrong("2880", SHEET) and not _wrong(6480, SHEET, "Total")
    assert not _wrong(3600, "Contoso 40 3600\nBluepeak 32 2880") and not _wrong("900.00", "Payment for invoice: 900.00")


def test_a_number_that_names_something_else_is_still_found():
    assert _wrong(2207, "Invoice Number: 2207 | Invoice Amount: $900") == ["2207"]
    assert _wrong(2207, "Invoice No | Client | Amount\n2207 | Contoso | 900\n2208 | Bluepeak | 950") == ["2207"]
    assert _wrong(5550142, "Name | Phone | Fee\nRavi Kumar | 5550142 | 900") == ["5550142"]
    assert not _wrong(900, "Invoice No | Client | Amount\n2207 | Contoso | 900\n900 | Bluepeak | 950")          # an amount of one row, a number of another
    assert not _wrong(160, "Name | Number of hours\nRavi Kumar | 160", "Total")


# ------------------------------------------------------------------------------------------------ the app's own numbers
def test_a_count_named_number_is_never_hidden():
    def on(n):
        return True
    counts = [(["Bluepeak", 5], []), (["Contoso", 7], []), (["Fabrikam", 1], [])]
    for head in ("Number", "No", "#", "Num", "id", "item no"):
        assert tablecheck.ref_columns(["company", head], counts, on) == []
    # counts that happen to be among the emails they count
    many = [(["Bluepeak", 3], ["e:1", "e:2", "e:3"]), (["Contoso", 2], ["e:2", "e:4"]), (["Fabrikam", 5], ["e:5", "e:6"])]
    for head in ("Number", "n", "emails"):
        assert tablecheck.ref_columns(["company", head], many, on) == []
    assert tablecheck.ref_columns(["company", "Number"], [(["Contoso", 1], ["e:1"])], on) == []
    # and the emails' own numbers still are
    own = [(["a", 12], ["e:12"]), (["b", 13], ["e:13"]), (["c", 14], ["e:14", "e:15"])]
    assert tablecheck.ref_columns(["who", "email_id"], own, on) == [1] and tablecheck.ref_columns(["who", "No"], own[:2], on) == [1]


# ------------------------------------------------------------------------------------------------ the masker
def test_digits_after_a_decimal_point_are_no_card():
    m = mask.Masker().mask
    for k in range(3000):
        shown = f"Contoso | {(100 + k) / 97}"
        assert m(shown) == shown
    assert m("0.4111111111111111") == "0.4111111111111111"
    for card in ("4111111111111111", "card 4111 1111 1111 1111", "4111.1111.1111.1111", "4111111111111111.", "No.4111111111111111", "5,4111111111111111",
                 "1. 4111 1111 1111 1111"):
        assert "[CARD]" in m(card), card


def test_a_total_said_of_someone_is_one_after_a_single_row_and_with_a_long_name():
    """An aging report's "Total for <customer>:<project>" stands under one invoice as often as under five; read as a record, its amount
    was added up twice."""
    long = "Total for Northwind International Consulting Group Incorporated:Rhea Lakshmi Castellan"
    t = values.TotalRows()
    for amount, name in ((800, "Invoice"), (800, long), (300, "Invoice"), (200, "Invoice"), (500, "Total for Bluepeak Inc:Omar Haddad"), (1300, "TOTAL")):
        t.add([amount], [name])
    assert t.done() == {1: "total", 4: "total", 5: "total"}

"""Computed columns (formulas.py): a template refers only to cells of its own row and whitelisted functions, is
written as Excel text, and gives the value Excel would. Anything else is refused with a message for the AI."""

from __future__ import annotations

from datetime import date

import pytest

from pstviewer import formulas
from pstviewer.formulas import FormulaError, compile_formula

COLS = ["S.No", "Item", "Qty", "Price", "Note", "When"]


def run(template: str, row: list, own: int | None = None):
    f = compile_formula(template, COLS, own)
    return f, f.evaluate(lambda i: row[i] if row[i] != "" else None)


ROW = [1, "Widget", 4, 2.5, "  mixed Case  ", date(2024, 6, 17)]


@pytest.mark.parametrize("template,excel,value", [
    ("=C{row}*D{row}", "C7*D7", 10),
    ("=ROUND(D{row}/3, 2)", "ROUND(D7/3,2)", 0.83),
    ("=[Qty] * [Price]", "C7*D7", 10),
    ("=[Qty]{row}+1", "C7+1", 5),
    ("=$C{row}^2", "$C7^2", 16),
    ("=-C{row}^2", "-C7^2", 16),                   # Excel: negation binds before ^
    ('=IF(C{row}>3,"Large "&UPPER(B{row}),"Small")', 'IF(C7>3,"Large "&UPPER(B7),"Small")', "Large WIDGET"),
    ("=SUM(C{row}:D{row})", "SUM(C7:D7)", 6.5),
    ("=TRIM(E{row})", "TRIM(E7)", "mixed Case"),
    ("=YEAR(F{row})", "YEAR(F7)", 2024),
    ("=DATE(2024,14,1)", "DATE(2024,14,1)", 45689),  # month 14 runs into the next year
    ("=IFERROR(C{row}/0,\"none\")", 'IFERROR(C7/0,"none")', "none"),
    ("=C{row}/0", "C7/0", "#DIV/0!"),
    ("=B{row}*2", "B7*2", "#VALUE!"),
    ("=ROUND(2.675,2)", "ROUND(2.675,2)", 2.68),     # half away from zero, as Excel
    ("=C{row}%", "C7%", 0.04),
    ("=LEN(B{row})&\" letters\"", 'LEN(B7)&" letters"', "6 letters"),
])
def test_templates_become_excel_text_and_the_value_excel_shows(template, excel, value):
    f, got = run(template, ROW)
    assert f.excel(7) == excel
    assert got == (pytest.approx(value) if isinstance(value, float) else value)


def test_text_that_reads_as_a_number_is_coerced_in_arithmetic_but_skipped_in_sum():
    _, v = run("=C{row}+1", [1, "x", "12", 0, "", None])
    assert v == 13
    _, v = run("=SUM(C{row}:D{row})", [1, "x", "12", 3, "", None])
    assert v == 3


@pytest.mark.parametrize("template,message", [
    ("=C5*2", "'C5' is a fixed cell"),
    ("=C{row-1}", "refers to another row"),
    ("=C{row+1}*2", "refers to another row"),
    ("=Sheet2!C{row}", "own sheet"),
    ("='Other sheet'!C{row}", "own sheet"),
    ("=EXEC(C{row})", "The function EXEC is not allowed"),
    ("=HYPERLINK(\"http://example.test\")", "HYPERLINK is not allowed"),
    ("=INDIRECT(\"A1\")", "INDIRECT is not allowed"),
    ("=WEBSERVICE(\"x\")", "WEBSERVICE is not allowed"),
    ("=Z{row}", "outside this table"),
    ("=[Discount]", "no column named [Discount]"),
    ("=C{row}*", "ends too soon"),
    ("=C{row}*)", "Unexpected ')'"),
    ("=ROUND(C{row})+ROUND()", "ROUND takes 1 to 2 values"),
    ("=ABS(C{row}:D{row})", "does not take a range"),
    ("=CONCATENATE(B{row}:E{row})", "CONCATENATE does not take a range"),   # Excel gives #VALUE! or spills
    ("=C{row}:D{row}", "can only be given to SUM"),                           # a bare range spills
    ("=C{row}:D{row}*2", "can only be given to SUM"),
    ("=IF(C{row}>1,C{row}:D{row},0)", "IF does not take a range"),
    ("=C{row}*D{row}#", "not allowed in a formula"),
    ("=" + "x" * 1001, "at most 1,000"),
    ("", "empty"),
    ('="' + "y" * 300 + '"', "at most 255 characters"),
])
def test_bad_templates_are_refused_with_a_message(template, message):
    with pytest.raises(FormulaError) as e:
        compile_formula(template, COLS)
    assert message in str(e.value)


def test_a_formula_may_not_refer_to_itself_or_loop():
    with pytest.raises(FormulaError, match="refers to itself"):
        compile_formula("=E{row}+1", COLS, own=4)
    a = compile_formula("=F{row}+1", COLS, own=4)
    b = compile_formula("=E{row}+1", COLS, own=5)
    with pytest.raises(FormulaError, match="loop"):
        formulas.order({4: a, 5: b})
    c = compile_formula("=C{row}*2", COLS, own=5)
    assert formulas.order({4: a, 5: c}) == [5, 4]      # E reads F, so F first


def test_columns_and_serials():
    assert [formulas.col_letter(i) for i in (0, 25, 26, 701, 702, 16_383)] == ["A", "Z", "AA", "ZZ", "AAA", "XFD"]
    assert formulas.col_index("XFD") == 16_383
    assert formulas.serial(date(2024, 6, 17)) == 45460
    assert formulas.from_serial(45460) == date(2024, 6, 17)
    assert formulas.general(0.1 + 0.2) == "0.3" and formulas.general(1e20) == "1E+20"


@pytest.mark.parametrize("text,value", [
    ("$40.00", 40), ("($40.00)", -40), ("-$1,250.50", -1250.5), ("12%", 0.12), (" 1,250 ", 1250),
    ("2024-06-17", 45460), ("6/17/2024", 45460), ("Jun 17, 2024", 45460), ("17-Jun-2024", 45460),
    ("2024-06-17 13:45", 45460 + (13 * 60 + 45) / 1440), ("1:45 PM", (13 * 60 + 45) / 1440),
])
def test_text_is_coerced_in_arithmetic_as_excel_en_us_does(text, value):
    """Excel reads currency, percent and day text as numbers in arithmetic: the cached value (shown in the PDF
    and Word files) is that number, not #VALUE!."""
    f = compile_formula("=[Note]*1", COLS)
    assert f.evaluate(lambda i: text if i == 4 else None) == pytest.approx(value)
    assert formulas.FUNCTIONS["VALUE"][2]([text]) == pytest.approx(value)


@pytest.mark.parametrize("text", ["Widget", "$", "%", "(5", "--5", "2/30/2024", "17/06/2024", "Junk 1, 2024",
                                  "25:00"])
def test_text_excel_cannot_read_as_a_number_is_value_error(text):
    f = compile_formula("=[Note]*1", COLS)
    assert f.evaluate(lambda i: text if i == 4 else None) == "#VALUE!"


def test_day_functions_read_day_text():
    for template, value in (("=YEAR([Note])", 2024), ("=MONTH([Note])", 6), ("=DAY([Note])", 17)):
        f = compile_formula(template, COLS)
        assert f.evaluate(lambda i: "2024-06-17" if i == 4 else None) == value


@pytest.mark.parametrize("template,a,b", [
    ("=YEAR([Qty])", 1.7e12, None), ("=MONTH([Qty])", 2_958_466, None), ("=DAY([Qty])", 1e20, None),
    ("=SUM([Qty],[Price])", 1e308, 1e308), ("=AVERAGE([Qty],[Price])", 1e308, 1e308),
    ("=MOD([Qty],[Price])", 1e308, 0.12), ("=DATE([Qty],1,1)", 1e300, None), ("=[Qty]+[Price]", 10 ** 400, 1),
    ("=MID([Item],[Qty],2)", float("nan"), None), ("=LEFT([Item],[Qty])", float("inf"), None),
    ("=INT([Qty])", float("inf"), None), ("=ROUND([Qty],2)", float("nan"), None),
])
def test_arithmetic_past_what_excel_holds_is_num_in_its_cell(template, a, b):
    """A day past December 31, 9999, a sum past a float, NaN or infinity: #NUM! in that one cell, as Excel shows
    it (never an exception that would fail the whole file), and IFERROR sees it."""
    row = [1, "abc", a, b, None, None]
    assert run(template, row)[1] == "#NUM!"
    assert run(f"=IFERROR({template[1:]},\"x\")", row)[1] == "x"
    assert run("=YEAR([Qty])", [1, "", 2_958_465, None, None, None])[1] == 9999        # Excel's last day
    with pytest.raises(ValueError):
        formulas.from_serial(2_958_466)


@pytest.mark.parametrize("inner", ["({})", "ABS({})", "-{}"])
def test_nesting_past_excels_64_levels_is_refused_with_a_message(inner):
    def nest(depth: int) -> str:
        out = "1"
        for _ in range(depth):
            out = inner.format(out)
        return "=" + out

    assert run(nest(64), [None] * 6)[1] in (1, -1)
    for depth in (65, 150, 450):
        if len(nest(depth)) <= formulas.MAX_TEMPLATE:
            with pytest.raises(FormulaError, match="nested too deeply: Excel allows 64 levels"):
                compile_formula(nest(depth), COLS)
    # a long chain of operators is not nesting: it is evaluated
    assert run("=" + "+".join(["1"] * 499), [None] * 6)[1] == 499

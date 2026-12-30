"""values.py: deterministic parsing of numbers, money, dates, names and regular expressions (stage 2), used by the SQL
helpers now and the Python sandbox later. Every case is made up."""

from __future__ import annotations

import sys
import time

import pytest

from pstviewer import values as v


@pytest.mark.parametrize("text, want", [
    ("$1,234.50", 1234.5), ("1234", 1234), ("40.00", 40), ("0.5", 0.5), (".5", 0.5), ("-$40.00", -40),
    ("$-40", -40), ("(1,200)", -1200), ("1,200-", -1200), ("( 1,200 )", -1200), ("1.234,5", 1234.5),
    ("1.234.567", 1234567), ("€ 12,50", 12.5), ("12,34,567", 1234567), ("1 234", 1234), ("12%", 12),
    ("120k", 120_000), ("2.5m", 2_500_000), ("2.5 million", 2_500_000), ("1bn", 1_000_000_000),
    ("USD 1,200", 1200), ("1,200 EUR", 1200), ("Rs. 5000", 5000), ("₹4,50,000", 450_000), ("1.2E+5", 120_000),
    ("$65/hr", 65), ("$65 per hour", 65), ("+7", 7), ("−5", -5), (" 7 ", 7), (7, 7), (2.5, 2.5),
])
def test_num_reads_numbers_as_people_write_them(text, want):
    got = v.to_number(text)
    assert got == want and type(got) is type(want)


@pytest.mark.parametrize("text", ["12 13", "1,2,3", "about 12", "abc 12", "12 kms", "[3]", "(3", "nan", "inf",
                                  "", None, True, b"12", "1" * 200, "12 or 13", "Total"])
def test_num_is_none_for_anything_that_is_not_one_number(text):
    assert v.to_number(text) is None


def test_currency_percent_and_find_number():
    assert [v.currency(x) for x in ("$5", "USD 5", "5 EUR", "€5", "Rs. 5", "₹5", "5", "Total 5 GBP due")] == \
        ["$", "USD", "EUR", "EUR", "INR", "INR", None, "GBP"]
    assert v.percent("12%") == pytest.approx(0.12) and v.percent(0.3) == 0.3 and v.percent("x") is None
    assert v.find_number("Total due: $4,200 by Friday") == 4200
    assert v.find_number("due 4,200 now") == 4200          # a word before a number is not a currency
    assert v.find_number("no numbers") is None


@pytest.mark.parametrize("text, want", [
    ("2024-03-11", "2024-03-11"), ("2024-03-11T23:10:00Z", "2024-03-11"), ("2024/3/1", "2024-03-01"),
    ("20240311", "2024-03-11"), (20240311, "2024-03-11"), ("03/11/2024", "2024-03-11"), ("13/11/2024", "2024-11-13"),
    ("11.03.2024", "2024-03-11"), ("3/11/24", "2024-03-11"), ("Mar 11, 2024", "2024-03-11"),
    ("March 11th, 2024 10:00 AM", "2024-03-11"), ("11 March 2024", "2024-03-11"), ("11-Mar-24", "2024-03-11"),
    ("Mon, 11 Mar 2024 10:00:00 +0000", "2024-03-11"), ("Monday, March 11, 2024", "2024-03-11"),
    ("Sept 5 2024", "2024-09-05"), ("5 sep 2024", "2024-09-05"),
])
def test_iso_date_reads_many_formats(text, want):
    assert v.to_date(text) == want


@pytest.mark.parametrize("text", ["2024-02-30", "March 2024", "13/13/2024", "Mar 11", "45362", 45362, "soon", None,
                                  "2024-03-11 25:00"])
def test_iso_date_never_guesses(text):
    """A day needs a year and must exist; a bare number is not a date (excel_date reads serials on purpose)."""
    assert v.to_date(text) is None


def test_day_first_order_months_and_times():
    assert v.to_date("03/11/2024", "dmy") == "2024-11-03" and v.to_date("13/11/2024", "mdy") is None
    assert v.to_month("March 2024") == "2024-03" and v.to_month("2024-03") == "2024-03"
    assert v.to_month("03/2024") == "2024-03" and v.to_month("Mar-24") == "2024-03"
    assert v.to_year("Q1 of 2024") is None and v.to_year("2024") == 2024 and v.to_year("3/11/2024") == 2024
    assert v.to_datetime("March 11th, 2024 1:05 PM") == "2024-03-11T13:05:00"
    assert v.to_datetime("2024-03-11") == "2024-03-11T00:00:00"
    assert v.excel_date(45362) == "2024-03-11" and v.excel_date("x") is None
    assert v.days_between("2024-01-01", "March 1, 2024") == 60


def test_names_addresses_and_text_keys():
    assert v.name_key("KUMAR, Ravi K.") == v.name_key("Ravi Kumar") == "kumar ravi"
    assert v.name_key("12345") is None
    assert v.email_of("Ravi <RAVI@Bluepeak.test>") == "ravi@bluepeak.test"
    assert v.domain_of("write to kavya@northwind.test") == "northwind.test"
    assert v.phone_key("(214) 555-0142") == "+12145550142"
    assert v.norm("  Contoso,  Inc. ") == "contoso, inc" and v.loose("Contoso, Inc.") == "contosoinc"


@pytest.mark.parametrize("pattern", ["(a+)+$", "(a|ab)*", r"(\w+\s?)*", r"(a)\1", "a*b*c*d*e*f*", "[", "",
                                     "x" * 600])
def test_unsafe_or_bad_patterns_are_refused(pattern):
    with pytest.raises(v.PatternError):
        v.compile_pattern(pattern)


def test_refused_pattern_fails_fast_where_python_would_hang():
    t = time.perf_counter()
    with pytest.raises(v.PatternError):
        v.regexp("(a+)+$", "a" * 40 + "b")
    assert time.perf_counter() - t < 0.5


def test_safe_patterns_work():
    assert v.regexp(r"inv(oice)?\s*#?\d+", "see Invoice #12") == 0
    assert v.regexp(r"inv(oice)?\s*#?\d+", "see Invoice #12", "i") == 1
    assert v.regexp(r"(?:\d{3},){0,5}\d", "1") == 1 and v.regexp("(?>a+)+b", "aab") == 1
    assert v.regex_find("Invoice #12 and #13", r"#(\d+)", 1) == "12"
    assert v.regex_count("a1 b2 c3", r"\d") == 3 and v.regexp("x", None) is None


def test_cell_by_column_name():
    header = '["Name", "Client ", "Start Date"]'
    assert v.cell('["Kavya Raghunathan", "Northwind", "2024-05-20"]', header, "client") == "Northwind"
    assert v.cell('["Kavya Raghunathan", "Northwind", "2024-05-20"]', header, "start_date") == "2024-05-20"
    assert v.cell('["Ravi Kumar"]', header, "Client") is None          # a short row
    assert v.cell('["Ravi Kumar"]', header, "Rate") is None            # no such column
    assert v.cell("not json", header, "Name") is None


# ---------------------------------------------------------------------------------------------- verifier fixes (F1)
@pytest.mark.parametrize("pattern", [
    r"^(\w+\s?){1,10}:",                          # a bounded outer repeat is as bad as an open-ended one
    "^((a|aa){0,10}){0,10}c",
    "(((a{0,10}){0,10}){0,10}){0,10}c",
    "(ab?){2,5}",                                 # an optional part inside a repeat
    "(?:jan|feb){1,3}",                           # alternatives inside a bounded repeat
    "a?" * 13 + "a" * 13,                         # a long run of optional parts is exponential too
])
def test_patterns_that_backtrack_exponentially_are_refused_whatever_the_bound(pattern):
    with pytest.raises(v.PatternError):
        v.compile_pattern(pattern)


def test_fixed_counts_and_single_optional_parts_stay_allowed():
    for p in (r"(?:\d{3},){0,5}\d", r"(?:,\d{3})*", r"inv(oice)?\s*#?\d+", "(?>a+)+b", r"(\d+)\s*-\s*(\d+)",
              r"(?:Mr|Ms)\.?\s\w+"):
        v.compile_pattern(p)


def _slow_search(seconds: float) -> tuple[float, str]:
    """A pattern the checks allow but that is polynomial (a*a*a*a*c: about n**5 steps): it would run for minutes."""
    t = time.monotonic()
    with v.RegexClock(time.monotonic() + seconds) as clock:
        with pytest.raises(v.RegexTimeout):
            v.regexp("a*a*a*a*c", "a" * 400)
        with pytest.raises(v.RegexTimeout):            # once fired, every later search stops at once
            v.regex_count("abc", "b")
    return time.monotonic() - t, clock.mode


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such alarm")
def test_a_clock_stops_a_running_search_on_the_main_thread():
    import signal
    before = signal.getsignal(signal.SIGALRM)
    took, mode = _slow_search(0.5)
    assert mode == "signal" and took < 3
    assert signal.getsignal(signal.SIGALRM) == before and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_a_clock_stops_a_running_search_off_the_main_thread():
    import threading
    out: dict = {}

    def run():
        try:
            out["took"], out["mode"] = _slow_search(1.0)
        except BaseException as exc:          # reported below
            out["error"] = exc
    th = threading.Thread(target=run)
    th.start()
    th.join(60)
    assert not th.is_alive() and "error" not in out, out
    assert out["mode"] == "process" and out["took"] < 15          # the helper process is killed at the deadline


def test_quick_searches_off_the_main_thread_need_no_helper():
    import threading
    out: dict = {}

    def run():
        with v.RegexClock(time.monotonic() + 30) as clock:
            out["n"] = sum(v.regexp(r"\d+", f"row {i}") for i in range(500))
            out["found"] = v.regex_find("Invoice #12", r"#(\d+)", 1)
            out["worker"] = clock._worker
    th = threading.Thread(target=run)
    th.start()
    th.join(30)
    assert out == {"n": 500, "found": "12", "worker": None}


def test_without_a_clock_searches_run_as_before():
    assert v.regexp(r"\d+", "row 7") == 1 and v.regex_count("a1 b2", r"\d") == 2


# ---------------------------------------------------------------------------------------------- verifier fixes, round 2
def test_a_search_looks_at_the_whole_text():
    """V6: regexp / regex_find / regex_count / find_num searched only the first 2,000,000 characters, while the AI is
    told they search anywhere: a match past the cut was reported as not there."""
    text = "x" * 2_000_001 + " NEEDLE 4,200"
    assert v.regexp("NEEDLE", text) == 1 and v.regex_count(text, "NEEDLE") == 1
    assert v.regex_find(text, r"NEEDLE (\S+)", 1) == "4,200" and v.find_number(text) == 4200


@pytest.mark.parametrize("pattern", [
    "(?>(a+)+b)",                                 # an atomic group does not stop what is inside it backtracking
    "(?>(?:a|aa)+)c",
    "(?:(a+)+b)++",                               # nor does a possessive repeat
    "(?:a+b?){2,}+",                              # a possessive minimum over one retries its iterations
])
def test_exponential_patterns_inside_atomic_groups_and_possessive_repeats_are_refused(pattern):
    """V6: the static check skipped the inside of atomic groups and possessive repeats; '(?>(a+)+b)' took 2.4 s on
    22 characters with no clock (doubling with each one)."""
    with pytest.raises(v.PatternError):
        v.compile_pattern(pattern)
    t = time.perf_counter()
    with pytest.raises(v.PatternError):
        v.regexp(pattern, "a" * 40)
    assert time.perf_counter() - t < 0.5


def test_atomic_groups_and_possessive_repeats_that_cannot_backtrack_stay_allowed():
    for p in ("(?>a+)+b", r"(?>\w+)@", "(a+)++b", r"(?:\d{3},)++\d"):
        v.compile_pattern(p)
    assert v.regexp("(?>a+)+b", "aab") == 1 and v.regexp("(a+)++b", "aaab") == 1


def test_cell_keeps_no_big_header_or_row_in_memory():
    """V1: cell() cached up to 4,096 headers of any size (40 headers of 5 MB held 784 MB after the query) and the
    last row parsed, whatever its size."""
    before = v._header_map_cached.cache_info().currsize
    for i in range(5):
        header = '["Name", "' + ("y" * 1_000_000) + str(i) + '", "Amount"]'
        assert v.cell('["Ravi Kumar", "x", "1,200"]', header, "Amount") == "1,200"
    assert v._header_map_cached.cache_info().currsize == before          # big headers are mapped, never kept
    assert v.cell('["Rhea Castellan", "900"]', '["Name", "Amount"]', "amount") == "900"
    assert v._header_map_cached.cache_info().currsize == before + 1      # short ones are still cached
    assert v.cell('["' + "z" * 200_000 + '", "5"]', '["Name", "Amount"]', "Amount") == "5"
    assert v._last_cells == ("", [])                                    # a huge row is not kept between calls
    assert v._header_map_cached.cache_info().maxsize * v.MAX_CACHED_HEADER <= 16 * 1024 ** 2


# ---------------------------------------------------------------------------------------------- per()
@pytest.mark.parametrize("text, period", [
    ("$90/hr", "hour"), ("85 per hr", "hour"), ("$85 hourly", "hour"), ("$70 an hour", "hour"),
    ("12 per day", "day"), ("$2,000/wk", "week"), ("Rs 50,000 per month", "month"), ("USD 4,000 monthly", "month"),
    ("100/m", "month"), ("$120,000/yr", "year"), ("$110K/PA", "year"), ("$95K per annum", "year"),
    ("5000", None), ("", None), (None, None), (90, None), ("Rate: TBD", None),
])
def test_per_reads_the_period_a_rate_is_written_per(text, period):
    assert v.per(text) == period


def test_a_trailing_period_word_does_not_hide_the_number():
    assert v.to_number("$85 hourly") == 85 and v.to_number("USD 4,000 monthly") == 4000
    assert v.to_number("$90/hr") == 90 and v.to_number("$120,000/yr") == 120000


def test_rates_of_two_periods_are_told_apart_before_they_are_compared():
    rates = {"Lena Moreau": "$90/hr", "Ravi Kumar": "$120,000/yr", "Rhea Castellan": "$85 hourly",
             "Dana Whitfield": "$75/hr"}
    above = sorted(n for n, r in rates.items() if v.per(r) == "hour" and v.to_number(r) > 80)
    assert above == ["Lena Moreau", "Rhea Castellan"]             # the salary is not "above $80"

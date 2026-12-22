"""Charts (charts.py): a checked spec, the chart the chat draws, and the same chart for files. The palette's
colour-blind separation and contrast are computed here, not eyeballed; one value axis; fixed-order colours with
"Other" past the palette; thin marks; a data table always there. Made-up data only."""

from __future__ import annotations

import io
import json
import re
from xml.etree import ElementTree as ET

import pypdf
import pytest

from pstviewer import charts
from pstviewer.charts import NumberFormat, SpecError, build

C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
COMPANIES = ["Northwind", "Bluepeak", "Contoso", "Fabrikam"]


def table(columns, rows):
    return {"columns": columns, "rows": rows}


MONTHLY = table(["Month", "Client", "Amount"],
                [[f"2024-{m:02d}-01", c, 100 * m + 10 * k] for m in range(1, 7) for k, c in enumerate(COMPANIES)])


# ------------------------------------------------------------------------------------------------ the palette

def test_the_palette_passes_its_computed_checks_in_light_and_dark():
    light = charts.palette_report(charts.PALETTE, "light")
    assert light["ok"] and light["band"] and light["chroma"]
    assert light["cvd"] == "pass" and light["cvd_worst"] >= charts.CVD_TARGET      # neighbours, protan/deutan
    assert light["normal"] and light["normal_worst"] >= charts.NORMAL_FLOOR
    # the colours under 3:1 on white need relief: every chart here has its data table and a legend
    assert set(light["relief_needed"]) <= set(charts.PALETTE)
    dark = charts.palette_report(charts.PALETTE_DARK, "dark")
    assert dark["ok"] and dark["cvd_worst"] >= charts.CVD_TARGET and dark["normal"]
    # a scatter compares every pair of its colours: its first MAX_SCATTER_SERIES pass that too
    scatter = charts.palette_report(charts.PALETTE[:charts.MAX_SCATTER_SERIES], "light", pairs="all")
    assert scatter["ok"] and scatter["cvd_worst"] >= charts.CVD_TARGET
    # ... where all eight together would not (so a scatter folds past three)
    assert charts.palette_report(charts.PALETTE, "light", pairs="all")["cvd_worst"] < charts.CVD_TARGET


def test_text_colours_and_the_sequential_scale_are_readable_and_one_hue():
    assert charts.contrast(charts.INK, charts.SURFACE) >= 7.0
    assert charts.contrast(charts.SUBTLE, charts.SURFACE) >= 4.5
    for fill in charts.SCALE_FILLS:                        # a colour-scale cell keeps its INK text readable
        assert charts.contrast(charts.INK, fill) >= 4.5
    lightness = [charts.oklch(c)[0] for c in charts.SEQUENTIAL]
    assert lightness == sorted(lightness, reverse=True)    # light to dark, one way
    hues = [charts._oklab(charts._linear(c)) for c in charts.SEQUENTIAL]
    angles = [__import__("math").degrees(__import__("math").atan2(b, a)) for _, a, b in hues]
    assert max(angles) - min(angles) < 25                  # one hue (blue)


# ------------------------------------------------------------------------------------------------ the spec

def test_series_take_the_palette_in_fixed_order_and_past_eight_fold_into_other():
    rows = [[f"S{k:02d}", "A", k + 1] for k in range(11)] + [[f"S{k:02d}", "B", k + 2] for k in range(11)]
    chart = build({"type": "column", "x": "X", "y": "V", "series": "S"}, table(["S", "X", "V"],
                                                                                [[r[0], r[1], r[2]] for r in rows]))
    names = [s.name for s in chart.series]
    assert len(chart.series) == charts.MAX_SERIES + 1 and names[-1] == "Other"
    assert [s.color for s in chart.series[:-1]] == charts.PALETTE
    assert chart.series[-1].color == charts.OTHER_COLOR and chart.series[-1].other
    assert any("Other" in n and "3" in n for n in chart.notes)
    # nothing dropped: Other holds the rest
    total = sum(v for s in chart.series for v in s.values if v)
    assert total == pytest.approx(sum(r[2] for r in rows))


def test_one_series_is_one_hue_and_a_legend_only_for_two_or_more():
    one = build({"type": "bar", "x": "Client", "y": "Amount", "agg": "sum"}, MONTHLY)
    assert {s.color for s in one.series} == {charts.PALETTE[0]}
    _, prims = charts.scene(one)
    swatches = [p for p in prims if p[0] == "rect" and p[3] == p[4] == 7.0]
    assert not swatches
    many = build({"type": "line", "x": "Month", "y": "Amount", "series": "Client"}, MONTHLY)
    _, prims = charts.scene(many)
    names = {p[3] for p in prims if p[0] == "text"}
    assert set(COMPANIES) <= names
    # text wears text colours, never a series colour
    assert {p[5] for p in prims if p[0] == "text"} <= {charts.INK, charts.SUBTLE}


def test_marks_are_thin():
    chart = build({"type": "column", "x": "Client", "y": "Amount", "agg": "sum"}, MONTHLY)
    _, prims = charts.scene(chart, 468)
    bars = [p for p in prims if p[0] == "rect" and p[5] == charts.PALETTE[0]]
    assert bars and max(b[3] for b in bars) <= charts.BAR_MAX
    line = build({"type": "line", "x": "Month", "y": "Amount", "series": "Client"}, MONTHLY)
    _, prims = charts.scene(line, 468)
    assert {p[4] for p in prims if p[0] == "poly" and p[3] not in (None, charts.SURFACE)} == {charts.LINE_W}


def test_aggregates_sort_and_top():
    chart = build({"type": "bar", "x": "Client", "y": "Amount", "agg": "sum", "sort": "-y", "top": 2}, MONTHLY)
    sums = {c: sum(r[2] for r in MONTHLY["rows"] if r[1] == c) for c in COMPANIES}
    best = sorted(sums, key=sums.get, reverse=True)
    assert chart.labels[:2] == best[:2] and chart.labels[-1] == "Other"
    assert chart.series[0].values[-1] == pytest.approx(sum(sums[c] for c in best[2:]))
    count = build({"type": "column", "x": "Client", "agg": "count"}, MONTHLY)
    assert count.series[0].values == [6, 6, 6, 6]
    mean = build({"type": "column", "x": "Client", "y": "Amount", "agg": "mean", "sort": "x"}, MONTHLY)
    assert mean.labels == sorted(COMPANIES)


def test_dates_along_x_are_in_order_and_read_as_months():
    chart = build({"type": "line", "x": "Month", "y": "Amount", "agg": "sum"}, MONTHLY)
    assert chart.labels == ["Jan 2024", "Feb 2024", "Mar 2024", "Apr 2024", "May 2024", "Jun 2024"]
    assert chart.x_kind == "date"


def test_pie_is_for_few_parts_and_whole_numbers_only():
    rows = [[f"Part {k}", 10 - k] for k in range(9)]
    pie = build({"type": "pie", "x": "Part", "y": "N"}, table(["Part", "N"], rows))
    assert len(pie.parts) <= charts.MAX_PIE_PARTS and pie.parts[-1].name == "Other"
    assert sum(p.values[0] for p in pie.parts) == sum(r[1] for r in rows)
    with pytest.raises(SpecError, match="negative"):
        build({"type": "pie", "x": "Part", "y": "N"}, table(["Part", "N"], [["a", 3], ["b", -1]]))
    with pytest.raises(SpecError, match="one series"):
        build({"type": "pie", "x": "Month", "y": "Amount", "series": "Client"}, MONTHLY)


def test_scatter_folds_past_three_series_into_grey_other():
    rows = [[c, k, k * 2 + i] for i, c in enumerate(COMPANIES + ["Rhea Castellan"]) for k in range(5)]
    chart = build({"type": "scatter", "x": "X", "y": "Y", "series": "Who"}, table(["Who", "X", "Y"], rows))
    named = [s for s in chart.series if not s.other]
    assert len(named) == charts.MAX_SCATTER_SERIES
    other = [s for s in chart.series if s.other]
    assert other and other[0].color == charts.OTHER_COLOR and len(other[0].values) == 10
    cols, data, _ = chart.table()
    assert cols == ["Series", "X", "Y"] and len(data) == len(rows) and data[-1][0] == "Other"


@pytest.mark.parametrize("spec,message", [
    ({"type": "radar", "x": "Month", "y": "Amount"}, "is not one of: bar, column, line, area, scatter, pie"),
    ({"type": "line", "x": "Mnth", "y": "Amount"}, "Mnth"),
    ({"type": "line", "x": "Month", "y": "Amount", "y2": "Client"}, "unknown field(s) y2"),
    ({"type": "line", "x": "Month", "y": ["Amount", "Client"], "series": "Client"}, "one value axis"),
    ({"type": "column", "x": "Month", "y": "Amount", "agg": "median"}, "agg 'median'"),
    ({"type": "column", "x": "Month", "y": "Amount", "format": "date"}, "value axis shows numbers"),
    ({"type": "column", "x": "Month", "y": "Amount", "sort": "sideways"}, "sort must be one of"),
    ({"type": "column", "x": "Month", "y": "Amount", "format": "bitcoin"}, "'bitcoin' is not one of"),
    ({"type": "scatter", "x": "Month", "y": "Amount", "agg": "sum"}, "agg must be \"none\""),
])
def test_a_bad_chart_spec_says_what_is_wrong(spec, message):
    with pytest.raises(SpecError) as e:
        build(spec, MONTHLY)
    assert message in str(e.value)


def test_number_formats():
    assert charts.parse_format("currency").text(1250.5) == "$1,250.50"
    assert charts.parse_format("EUR").text(-3) == "-€3.00"
    assert charts.parse_format({"type": "currency", "symbol": "£", "decimals": 0}).excel() == '"£"#,##0;-"£"#,##0'
    assert charts.parse_format("percent").text(0.256) == "25.6%"
    assert charts.parse_format("integer").text(1234.4) == "1,234"
    assert charts.parse_format("date") == "date"
    f = NumberFormat("currency")
    assert [f.compact(v, 5000, 20000) for v in (0, 5000, 20000)] == ["$0", "$5K", "$20K"]
    assert charts.to_number("$1,250.50") == 1250.5 and charts.to_number("12%") == 0.12
    assert charts.to_number("Northwind") is None


# ------------------------------------------------------------------------------------------------ outputs

ALL = [
    {"type": "bar", "x": "Client", "y": "Amount", "agg": "sum"},
    {"type": "column", "x": "Month", "y": "Amount", "series": "Client"},
    {"type": "stacked_column", "x": "Month", "y": "Amount", "series": "Client"},
    {"type": "stacked_bar", "x": "Client", "y": "Amount", "series": "Month"},
    {"type": "line", "x": "Month", "y": "Amount", "series": "Client", "format": "currency"},
    {"type": "area", "x": "Month", "y": "Amount", "agg": "sum"},
    {"type": "pie", "x": "Client", "y": "Amount", "agg": "sum"},
    {"type": "scatter", "x": "Month", "y": "Amount", "series": "Client"},
]


@pytest.mark.parametrize("spec", ALL, ids=[s["type"] for s in ALL])
def test_every_type_gives_chat_data_svg_a_native_part_and_a_drawing(spec):
    chart = build(spec, MONTHLY)
    data = chart.as_dict()
    json.dumps(data)                                         # the chat gets plain JSON
    assert data["kind"] == "chart" and data["series"]
    svg = ET.fromstring(charts.svg(chart))
    assert svg.get("role") == "img" and svg.find("{http://www.w3.org/2000/svg}title").text == chart.title
    xml = ET.fromstring(charts.chart_xml(chart, "Data", 2))
    assert len(xml.findall(f".//{{{C}}}valAx")) <= 2 if chart.type == "scatter" else \
        len(xml.findall(f".//{{{C}}}valAx")) <= 1
    if chart.type != "pie":
        assert len(xml.findall(f".//{{{C}}}valAx")) >= 1
    legend = xml.find(f".//{{{C}}}legend")
    assert (legend is not None) == (len(chart.series) > 1 or chart.type == "pie")
    height, prims = charts.scene(chart, 468)
    assert height > 100 and prims
    cols, rows, fmts = chart.table()                           # the data table, always
    assert len(cols) == len(fmts) and rows


def test_the_pdf_draws_a_chart_as_vector_paths_with_no_image():
    from pstviewer import pdfdoc
    chart = build({"type": "pie", "x": "Client", "y": "Amount", "agg": "sum", "title": "Share by client"}, MONTHLY)
    height, prims = charts.scene(chart, 468)
    data = pdfdoc.render("Charts", [pdfdoc.Figure(468, height, prims, chart.title, chart)])
    reader = pypdf.PdfReader(io.BytesIO(data))
    page = reader.pages[0]
    content = page.get_contents().get_data()
    assert re.search(rb" c\n", content)                            # Bezier curves: the wedges
    assert re.search(rb" (re|l)\n", content) and re.search(rb"\nf\n|\sf\n", content)    # filled paths
    resources = page["/Resources"]
    assert "/XObject" not in resources                                # no image anywhere
    text = page.extract_text()
    assert "Share by client" in text and "Northwind" in text


def test_a_y_column_with_no_numbers_is_refused_so_another_can_be_chosen():
    src = table(["Cat", "Txt", "N"], [["a", "x", 1], ["b", "y", 2], ["c", "", 3]])
    with pytest.raises(SpecError, match="Column 'Txt' holds no numbers.*agg \"count\""):
        build({"type": "column", "x": "Cat", "y": "Txt"}, src)
    with pytest.raises(SpecError, match="'Txt'"):
        build({"type": "column", "x": "Cat", "y": ["N", "Txt"]}, src)
    assert build({"type": "column", "x": "Cat", "y": "Txt", "agg": "count"}, src).series[0].values == [1, 1, 1]
    assert build({"type": "column", "x": "Cat", "y": "N"}, src).series[0].values == [1, 2, 3]

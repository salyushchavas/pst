"""Charts over a table: a checked chart spec, the normalized chart the chat draws, and the same chart for files (a
native Excel or Word chart part, and vector drawing for the PDF).

The data is grouped and summed upstream (by SQL or Python); a chart only optionally sums, counts or averages its
rows per x value (agg). It follows one data-viz method, the same in every medium:

- One value axis, never two y scales: several y columns share it.
- Categorical colours in one fixed order (PALETTE), assigned in sequence and never cycled. More series than the
  palette has (MAX_SERIES; MAX_SCATTER_SERIES for scatter, where any two marks can touch) fold into "Other", drawn in
  grey, with a note saying which; none is dropped. A pie holds at most MAX_PIE_PARTS parts (the smallest fold into
  "Other").
- One series is one hue (slot 1) for every bar: bar length already shows magnitude. Where colour itself shows
  magnitude (a colour-scale highlight in a file) it is one sequential hue, light to dark (SEQUENTIAL).
- Thin marks (bars at most BAR_MAX points thick with a small rounded data end, 1.5 pt lines, small dots ringed in
  the surface colour, a surface gap between touching fills), a legend for two or more series, a hairline grid, all
  text in text colours (never the series colour), and the data table always available beside the chart.

The palette is the validated reference palette of that method; palette_report() computes its checks (OKLab
distance between neighbours under simulated protanopia and deuteranopia, Machado 2009 at severity 1, the
normal-vision floor, contrast against the surface), and the tests run it, so it is measured, not eyeballed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Sequence

from . import values


def escape(data: str, entities: dict | None = None) -> str:
    """xml.sax.saxutils.escape, the same replacements in the same order. Kept here because importing xml.sax.saxutils
    imports urllib.request and with it the socket and http modules: the Python sandbox loads this module, and it
    should not carry the network stack in."""
    data = data.replace("&", "&amp;").replace(">", "&gt;").replace("<", "&lt;")
    for key, value in (entities or {}).items():
        data = data.replace(key, value)
    return data

# ------------------------------------------------------------------------------------------------ colours

SURFACE = "#FFFFFF"
PALETTE = ["#257DE0", "#F47230", "#00B894", "#F2A600", "#EE7FAC", "#008A17", "#6A4CE2", "#EC4647"]
PALETTE_DARK = ["#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23", "#9887EF", "#EB6263"]
SURFACE_DARK = "#191919"
OTHER_COLOR = "#8C8C8C"            # "Other": grey, outside the categorical slots (it is context, not identity)
OTHER_COLOR_DARK = "#7A7A7A"
# one hue, light to dark: magnitude (colour-scale highlights); the light steps are fills behind INK text
SEQUENTIAL = ["#CCE3FD", "#B6D5F8", "#9DC8F7", "#84B9F3", "#6AABF1", "#519CED", "#338CED", "#257DE0", "#2370CD",
              "#1B64BE", "#1757AC", "#0F4A96", "#0E3D7E"]
SCALE_FILLS = SEQUENTIAL[:5]       # cell fills of a colour scale: INK text stays readable on each
INK = "#1C232E"                    # text: titles, values, legend names (the documents' own ink)
SUBTLE = "#5F6975"                 # text: axis ticks, notes
GRID = "#E7E7E7"                   # hairline gridlines
BASELINE = "#C2C2C2"               # the zero line and axes
LABEL_ON_FILL = {"#F2A600": "#0B0B0B"}     # a value printed inside a fill: white, near-black on yellow

# ------------------------------------------------------------------------------------------------ limits

TYPES = ("bar", "column", "line", "area", "scatter", "pie")
_ALIASES = {"horizontal_bar": ("bar", None), "hbar": ("bar", None), "grouped_bar": ("bar", False),
            "stacked_bar": ("bar", True), "vertical_bar": ("column", None), "grouped_column": ("column", False),
            "stacked_column": ("column", True), "stacked_area": ("area", True), "donut": ("pie", None),
            "doughnut": ("pie", None), "points": ("scatter", None), "dot": ("scatter", None),
            "time_series": ("line", None), "timeseries": ("line", None)}
AGGS = ("none", "sum", "count", "mean")
_AGG_ALIASES = {"avg": "mean", "average": "mean", "total": "sum", "": "none", "raw": "none"}
FORMATS = ("number", "currency", "percent", "date")
CURRENCIES = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥", "CAD": "CA$", "AUD": "A$",
              "CHF": "CHF ",
              "CNY": "CN¥", "SGD": "S$", "AED": "AED "}
_ONE_EACH = "Keep one kind with sql (currency(x), per(x) and num(x) read a value), or draw one chart for each."
MAX_SERIES = 8                     # categorical slots; more series fold into "Other"
MAX_SCATTER_SERIES = 3             # scatter: any two marks can sit side by side, so fewer hues
MAX_PIE_PARTS = 6
MAX_CATEGORIES = 100               # bars or columns; past it, "top" folds the rest into "Other"
MAX_X_POINTS = 5_000               # points along a line or area chart
MAX_SCATTER_POINTS = 20_000
BAR_MAX = 18.0                     # a bar's thickness, points (24 px)
LINE_W = 1.5                       # points (2 px)
DOT_R = 3.0                        # points (8 px across)
GAP = 1.5                          # the surface gap between touching fills, points (2 px)
RADIUS = 2.5                       # a bar's rounded data end, points


class SpecError(ValueError):
    """A spec that cannot be drawn, with a message written for the AI that wrote it."""


# ------------------------------------------------------------------------------------------------ palette checks
# the validator of the data-viz method, ported: OKLab distance (x100) under Machado-Oliveira-Fernandes 2009 CVD
# simulation at severity 1.0

_MACHADO = {
    "protan": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
    "deutan": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "tritan": ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602), (0.004733, 0.691367, 0.303900)),
}
BAND = {"light": (0.43, 0.78), "dark": (0.48, 0.70)}
CHROMA_FLOOR, CVD_TARGET, CVD_FLOOR, NORMAL_FLOOR, CONTRAST_MIN = 0.10, 8.0, 6.0, 15.0, 3.0


def _srgb(h: str) -> tuple[float, float, float]:
    h = h.strip().lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear(h: str) -> tuple[float, float, float]:
    return tuple(_lin(c) for c in _srgb(h))


def luminance(h: str) -> float:
    r, g, b = _linear(h)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG 2 contrast ratio of two colours."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _oklab(rgb: Sequence[float]) -> tuple[float, float, float]:
    r, g, b = rgb
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def oklch(h: str) -> tuple[float, float]:
    L, a, b = _oklab(_linear(h))
    return L, math.hypot(a, b)


def _simulate(h: str, kind: str) -> tuple[float, float, float]:
    r, g, b = _linear(h)
    m = _MACHADO[kind]
    return tuple(max(0.0, min(1.0, row[0] * r + row[1] * g + row[2] * b)) for row in m)


def delta_e(a: str, b: str, kind: str | None = None) -> float:
    """OKLab distance x100 between two colours, as seen with a colour-vision deficiency (kind) or normally."""
    pa = _oklab(_simulate(a, kind) if kind else _linear(a))
    pb = _oklab(_simulate(b, kind) if kind else _linear(b))
    return 100 * math.dist(pa, pb)


def palette_report(colors: Sequence[str], mode: str = "light", surface: str | None = None,
                   pairs: str = "adjacent") -> dict:
    """The computable checks of a categorical palette: lightness band, chroma floor, the worst neighbour distance
    under protanopia/deuteranopia (target >= 8) and with normal vision (floor >= 15), and contrast against the
    surface (below 3:1 needs labels or a table view, which every chart here has). ok: no check fails."""
    surface = surface or (SURFACE if mode == "light" else SURFACE_DARK)
    lo, hi = BAND[mode]
    n = len(colors)
    plist = ([(i, j) for i in range(n) for j in range(i + 1, n)] if pairs == "all"
             else [(i, i + 1) for i in range(n - 1)])
    lch = [oklch(c) for c in colors]
    cvd = min((delta_e(colors[i], colors[j], k) for k in ("protan", "deutan") for i, j in plist), default=99.0)
    normal = min((delta_e(colors[i], colors[j]) for i, j in plist), default=99.0)
    contrasts = [contrast(c, surface) for c in colors]
    out = {
        "band": all(lo <= L <= hi for L, _ in lch),
        "chroma": all(C >= CHROMA_FLOOR for _, C in lch),
        "cvd_worst": round(cvd, 2),
        "cvd": "pass" if cvd >= CVD_TARGET else "floor" if cvd >= CVD_FLOOR else "fail",
        "normal_worst": round(normal, 2),
        "normal": normal >= NORMAL_FLOOR,
        "contrast": [round(c, 2) for c in contrasts],
        "relief_needed": [colors[i] for i, c in enumerate(contrasts) if c < CONTRAST_MIN],
    }
    out["ok"] = out["band"] and out["chroma"] and out["cvd"] != "fail" and out["normal"]
    return out


def mix(color: str, alpha: float, over: str = SURFACE) -> str:
    """A colour at `alpha` opacity over a surface, as one solid colour (a wash on a static page)."""
    a, b = _srgb(color), _srgb(over)
    return "#" + "".join(f"{round((alpha * x + (1 - alpha) * y) * 255):02X}" for x, y in zip(a, b, strict=True))


def rgb(h: str) -> tuple[float, float, float]:
    """A hex colour as 0-1 floats (PDF colour operands)."""
    return _srgb(h)


# ------------------------------------------------------------------------------------------------ number formats

@dataclass
class NumberFormat:
    """How a value axis and its values read: kind "number", "currency" or "percent" (a fraction: 0.25 is 25%),
    decimals (None: 0 for whole numbers, else 2; 1 for percent) and the currency symbol."""
    kind: str = "number"
    decimals: int | None = None
    symbol: str = "$"

    def places(self, values: Iterable = ()) -> int:
        if self.decimals is not None:
            return self.decimals
        if self.kind == "percent":
            return 1
        if self.kind == "currency":
            return 2
        vals = [v for v in values if isinstance(v, (int, float)) and v is not None]
        return 0 if all(float(v).is_integer() for v in vals) else 2

    def text(self, v, places: int | None = None) -> str:
        """A value as written in a label or a cell of a file: "1,250", "$1,250.00", "25.0%"."""
        if v is None:
            return ""
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return str(v)
        p = self.places([v]) if places is None else places
        if self.kind == "percent":
            return f"{v * 100:,.{p}f}%"
        s = f"{abs(v):,.{p}f}"
        if self.kind == "currency":
            return ("-" if v < 0 else "") + self.symbol + s
        return ("-" if v < 0 else "") + s

    def compact(self, v: float, step: float = 0.0, top: float = 0.0) -> str:
        """An axis tick, one style per axis: in full when the axis stays under 10,000, else 10K / 1.2M / 3B (top:
        the largest value on the axis; step: the distance between ticks, which sets the decimals)."""
        if self.kind == "percent":
            return f"{v * 100:,.{_decimals(step * 100)}f}%"
        top = max(abs(top), abs(v))
        sign = "-" if v < 0 else ""
        sym = self.symbol if self.kind == "currency" else ""
        if v == 0:
            return f"{sym}0"                # zero reads 0 on any axis, never "0K"
        for div, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
            if top >= 10_000 and top >= div:
                return f"{sign}{sym}{abs(v) / div:,.{_decimals(step / div)}f}{unit}"
        return f"{sign}{sym}{abs(v):,.{_decimals(step)}f}"

    def excel(self, places: int | None = None) -> str:
        """The Excel number format code: "#,##0.00", "\"$\"#,##0.00", "0.0%"."""
        p = self.places() if places is None else places
        dec = ("." + "0" * p) if p else ""
        if self.kind == "percent":
            return "0" + dec + "%"
        if self.kind == "currency":
            sym = self.symbol.replace('"', "")
            return f'"{sym}"#,##0{dec};-"{sym}"#,##0{dec}'
        return "#,##0" + dec

    def as_dict(self) -> dict:
        return {"type": self.kind, "decimals": self.decimals, "symbol": self.symbol if self.kind == "currency" else ""}


def _decimals(step: float) -> int:
    """Decimals that tell ticks `step` apart: 0 for whole steps, else as many as the step needs (at most 4)."""
    if not step or float(step).is_integer():
        return 0
    return max(0, min(4, -math.floor(math.log10(abs(step)) + 1e-9) + (0 if (step * 10 ** -math.floor(
        math.log10(abs(step)))).is_integer() else 1)))


def parse_format(spec, what: str = "format") -> NumberFormat | str | None:
    """A format as the AI wrote it: "currency", "percent", "number", "integer", "date", "$", or
    {"type": "currency", "symbol": "€" or "currency": "EUR", "decimals": 0}. "date" comes back as the string."""
    if spec is None or spec == "":
        return None
    if isinstance(spec, str):
        s = spec.strip().lower()
        if s in ("number", "numeric", "decimal", "float"):
            return NumberFormat("number")
        if s in ("integer", "int", "whole", "count"):
            return NumberFormat("number", 0)
        if s in ("currency", "money", "amount"):
            return NumberFormat("currency")
        if s.upper() in CURRENCIES:
            return NumberFormat("currency", symbol=CURRENCIES[s.upper()])
        if spec.strip() in CURRENCIES.values():
            return NumberFormat("currency", symbol=spec.strip())
        if s in ("percent", "percentage", "%", "pct"):
            return NumberFormat("percent")
        if s in ("date", "day", "month", "year", "datetime"):
            return "date"
        if s in ("text", "string", "general", "none"):
            return None
        raise SpecError(f"{what} '{spec}' is not one of: number, integer, currency, percent, date.")
    if isinstance(spec, dict):
        kind = str(spec.get("type") or spec.get("kind") or "number").strip().lower()
        base = parse_format(kind, what)
        if base == "date" or base is None:
            return base
        dec = spec.get("decimals", spec.get("places"))
        if dec is not None:
            try:
                dec = int(dec)
            except (TypeError, ValueError) as e:
                raise SpecError(f"{what} decimals must be a whole number from 0 to 6.") from e
            if not 0 <= dec <= 6:
                raise SpecError(f"{what} decimals must be from 0 to 6.")
            base.decimals = dec
        code = spec.get("currency")
        sym = spec.get("symbol")
        if code:
            if str(code).upper() not in CURRENCIES:
                raise SpecError(f"{what} currency '{code}' is not known; give its symbol instead "
                                "(\"symbol\": \"€\").")
            base.kind, base.symbol = "currency", CURRENCIES[str(code).upper()]
        if sym:
            sym = str(sym)
            if len(sym) > 4 or any(c in sym for c in '"\\;[]'):
                raise SpecError(f"{what} symbol must be at most 4 characters, without quotes or brackets.")
            base.kind, base.symbol = "currency", sym
        return base
    raise SpecError(f"{what} must be a word such as \"currency\" or an object such as {{\"type\": \"currency\"}}.")


# ------------------------------------------------------------------------------------------------ values

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?")
def money_in(v, seen: dict) -> None:
    """Counts what an amount is written in, by kind, in `seen`: its currency ("€800" -> EUR), the period of a rate ("$90/hr" ->
    hour) and a ledger's credit or debit mark; a plain number says none."""
    if not isinstance(v, str) or v.isdigit():
        return
    code, period = values.currency(v), values.per(v)
    if period and values.to_number(v) is None:
        period = None                                       # "paid per month" is no rate
    for kind, said in (("currency", "USD" if code == "$" else code), ("period", period), ("mark", values.ledger_mark(v))):
        if said:
            of = seen.setdefault(kind, {})
            of[said] = of.get(said, 0) + 1


def one_money(fmt, seen: dict, what: str, instead: str) -> str:
    """One column drawn or added up as numbers is of one currency and one period: two raise SpecError (800 euros under a dollar sign,
    added to dollars; $90 an hour added to $120,000 a year), and so do credits with debits. One currency gives a currency format its
    own sign. What was changed, for the notes, or ""."""
    for kind, words in (("currency", "different currencies"), ("period", "rates per different periods"), ("mark", "credits and debits")):
        of = seen.get(kind, {})
        if len(of) > 1:
            each = ", ".join(f"{c} {n:,}" for c, n in sorted(of.items(), key=lambda x: (-x[1], x[0]))[:6])
            raise SpecError(f"{what} holds amounts in {words} ({each}): as numbers they lose which is which, and no total or "
                            f"axis fits them all. {instead}")
    code = next(iter(seen.get("currency", {})), None)
    sign = CURRENCIES.get(code, f"{code} ") if code else None
    if sign and isinstance(fmt, NumberFormat) and fmt.kind == "currency" and fmt.symbol != sign and code != "USD":
        fmt.symbol = sign
        return f"{what} is in {code}, so it is shown with that sign."
    return ""


def per_heading(name: str, seen: dict) -> str:
    """A column's name with the one period its rates are per ("Rate (per hour)"), as numbers alone no longer say it; the name as it is when
    it says so itself ("Hourly rate") or the rates name none."""
    period = next(iter(seen.get("period", {})), None)
    return name if period is None or values.per(name) == period else f"{name} (per {period})"


def to_number(v):
    """A value as a number for a chart or a total: a number as it is, text as values reads an amount ("1,250", "$1,250.50",
    "(1,250)", "USD 1,250", "−5"), "12%" as 0.12; None when it is not a number (a chart counts those in its note, never
    a silent gap)."""
    if not isinstance(v, str):
        return float(v) if isinstance(v, Decimal) else values.to_number(v)
    parts = values._number_parts(v)
    if parts is None:
        return None
    return parts[0] / 100 if parts[2] else parts[0]


def to_date(v) -> date | None:
    """A value as a day: a date, a datetime, or text starting "2024-06-17"."""
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        m = _ISO.match(v.strip())
        if m and len(v.strip()) <= 30:
            try:
                if m.group(4):
                    return datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6] or 0))
                return date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                return None
    return None


def day_text(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _date_labels(days: list) -> list[str]:
    """Days as labels at the grain they share: every one the 1st of January -> "2024"; every one the 1st of a
    month -> "Jun 2024"; else "Jun 17, 2024"."""
    plain = [d.date() if isinstance(d, datetime) else d for d in days]
    if plain and all(d.month == 1 and d.day == 1 for d in plain):
        return [str(d.year) for d in plain]
    if plain and all(d.day == 1 for d in plain):
        return [f"{d:%b} {d.year}" for d in plain]
    return [day_text(d) for d in plain]


def _label(v) -> str:
    if v is None or (isinstance(v, str) and not v.strip()):
        return "(blank)"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return " ".join(str(v).split())


def _key(v):
    """Values that are the same category: text compared without case or extra spaces."""
    if isinstance(v, str):
        return ("s", " ".join(v.split()).casefold())
    if v is None:
        return ("s", "")
    if isinstance(v, float) and v.is_integer():
        return ("n", int(v))
    return ("n" if isinstance(v, (int, float)) else "o", v)


# ------------------------------------------------------------------------------------------------ the chart

@dataclass
class Series:
    name: str
    values: list                    # one per label (None: no value); scatter: y of each point
    color: str = PALETTE[0]
    color_dark: str = PALETTE_DARK[0]
    other: bool = False
    xs: list = field(default_factory=list)          # scatter: x of each point


@dataclass
class Chart:
    """A chart ready to draw: labels along x (bar, column, line, area, pie), its series, the format of its one
    value axis, and notes saying what was folded or left out (and why)."""
    type: str
    title: str
    x_label: str
    y_label: str
    labels: list[str]
    series: list[Series]
    y_format: NumberFormat
    stacked: bool = False
    x_kind: str = "category"        # category, date or number (positions along a line or scatter)
    x_values: list = field(default_factory=list)     # each label's x as a number (date serials), for spacing
    x_format: NumberFormat | str | None = None       # scatter: how x reads
    notes: list[str] = field(default_factory=list)
    rows: int = 0                   # the source rows the chart was made from
    agg: str = "none"
    data_table: bool = True         # files show the data under the chart
    parts: list = field(default_factory=list)       # a pie's parts, each with its own colour

    def as_dict(self) -> dict:
        """The chart for the chat: everything it needs to draw an accessible SVG with a table view."""
        out = {"kind": "chart", "type": self.type, "stacked": self.stacked, "title": self.title,
               "x": {"label": self.x_label, "kind": self.x_kind},
               "y": {"label": self.y_label, "format": self.y_format.as_dict()},
               "labels": list(self.labels), "notes": list(self.notes), "rows": self.rows, "agg": self.agg,
               "series": []}
        for s in self.series:
            item = {"name": s.name, "values": list(s.values), "color": s.color, "color_dark": s.color_dark,
                    "other": s.other}
            if self.type == "scatter":
                item["points"] = [[x, y] for x, y in zip(s.xs, s.values, strict=True)]
                item.pop("values")
            out["series"].append(item)
        if self.type == "scatter" and isinstance(self.x_format, NumberFormat):
            out["x"]["format"] = self.x_format.as_dict()
        if self.type == "pie":
            out["colors"] = [p.color for p in self.parts]
            out["colors_dark"] = [p.color_dark for p in self.parts]
        return out

    def table_series(self) -> list[Series]:
        """The series in the order the data table lists them: "Other" last (it is drawn first, under the rest)."""
        return sorted(self.series, key=lambda s: s.other)

    def table(self) -> tuple[list[str], list[list], list]:
        """The chart's data as a table (the files' data table and the source of an Excel chart): columns, rows
        and a format per column (a NumberFormat, "text" or None)."""
        if self.type == "scatter":
            many = len(self.series) > 1
            cols = (["Series"] if many else []) + [self.x_label or "X", self.y_label or "Y"]
            rows = []
            for s in self.table_series():
                for x, y in zip(s.xs, s.values, strict=True):
                    rows.append(([s.name] if many else []) + [x, y])
            xf = self.x_format if isinstance(self.x_format, NumberFormat) else NumberFormat()
            return cols, rows, (["text"] if many else []) + [xf, self.y_format]
        cols = [self.x_label or "Category"] + [s.name for s in self.series]
        rows = [[lab] + [s.values[i] for s in self.series] for i, lab in enumerate(self.labels)]
        return cols, rows, ["text"] + [self.y_format] * len(self.series)


def _col(columns: Sequence[str], name, what: str) -> int:
    """A column of the table by name (exact, else ignoring case and spaces)."""
    if name is None or (isinstance(name, str) and not name.strip()):
        raise SpecError(f"The chart needs {what}: the name of one of the table's columns ({_names(columns)}).")
    if isinstance(name, int) and not isinstance(name, bool) and 0 <= name < len(columns):
        return name
    s = str(name)
    for i, c in enumerate(columns):
        if str(c) == s:
            return i
    want = " ".join(s.split()).casefold()
    for i, c in enumerate(columns):
        if " ".join(str(c).split()).casefold() == want:
            return i
    raise SpecError(f"The chart's {what} '{s}' is not a column of the table. Its columns: {_names(columns)}.")


def _own_totals(source, xi: int, yis: list[int], si: int | None) -> dict[int, tuple[str, str]]:
    """The rows of the table that total its other rows (values.TotalRows, within each series; and a series that totals the
    others at an x value): {row number: (what was found, the row's name)}."""
    def text(c) -> str:
        return "" if c is None or isinstance(c, str) and not c.strip() else _label(c)

    def numbers(row) -> list:
        return [to_number(row[y]) if y < len(row) else None for y in yis]

    def words(row) -> list[str]:
        return [(c if c.strip() else "") if isinstance(c, str) else text(c) if i == xi or isinstance(c, date) else ""
                for i, c in enumerate(row) if i not in yis and i != si]
    if si is None:
        t = values.TotalRows()
        for row in _rows(source):
            t.add(numbers(row), words(row))
        return {k: (how, t.names[k]) for k, how in t.done().items()}
    per_series: dict = {}
    per_x: dict = {}
    for n, row in enumerate(_rows(source)):
        series = row[si] if si < len(row) else None
        nums = numbers(row)
        for to, key, said in ((per_series, _key(series), words(row)), (per_x, _key(row[xi] if xi < len(row) else None), [text(series)])):
            t, at = to.setdefault(key, (values.TotalRows(), []))
            t.add(nums, said)
            at.append(n)
    out = {at[k]: (how, t.names[k]) for t, at in per_series.values() for k, how in t.done().items()}
    out.update({at[k]: (how, t.names[k]) for t, at in per_x.values() for k, how in t.done().items() if how == "total"})
    return out


def total_note(found: dict[int, tuple[str, str]], left: str) -> list[str]:
    """What is said of the rows found to total the others; left: what was done with those that surely do."""
    out = []
    for how in ("total", "equal", "named"):
        names = list(dict.fromkeys(f"'{name}'" for h, name in found.values() if h == how))
        if not names:
            continue
        which = ", ".join(names[:6]) + (f" and {len(names) - 6:,} more" if len(names) > 6 else "")
        many = len(names) > 1
        out.append(f"{which} {'are totals' if many else 'is a total'} of the other rows: {left}." if how == "total" else
                   f"{which} is exactly the sum of the others: if it is their total, it is counted twice here; leave it out." if how == "equal" else
                   f"{which} {'read as totals but are' if many else 'reads as a total but is'} not the sum of the other rows: counted as a row like them.")
    return out


def _names(columns: Sequence[str]) -> str:
    shown = ", ".join(f"'{c}'" for c in list(columns)[:40])
    return shown + (", …" if len(columns) > 40 else "")


def _rows(source) -> Iterable[Sequence]:
    rows = source.rows() if hasattr(source, "rows") and callable(source.rows) else source.get("rows", [])
    return rows


def _columns(source) -> list[str]:
    cols = source.columns if hasattr(source, "columns") else source.get("columns", [])
    return [str(c) for c in cols]


def build(spec: dict, source) -> Chart:
    """A chart from its spec over a table (anything with columns and rows(), or {"columns", "rows"}). Raises
    SpecError with a message for the AI."""
    if not isinstance(spec, dict):
        raise SpecError("A chart spec must be an object such as {\"type\": \"column\", \"x\": \"Month\", "
                        "\"y\": \"Revenue\"}.")
    known = {"type", "title", "x", "y", "series", "agg", "format", "y_format", "x_format", "sort", "stacked",
             "mode", "top", "data_table", "x_label", "y_label", "source", "kind", "name", "note"}
    unknown = sorted(set(spec) - known)
    if unknown:
        takes = ", ".join(sorted(known - {"kind", "name", "note", "source"}))
        raise SpecError(f"The chart spec has unknown field(s) {', '.join(unknown)}; it takes: {takes}.")
    raw = str(spec.get("type") or "").strip().lower().replace(" ", "_").replace("-", "_")
    stacked = None
    if raw in _ALIASES:
        raw, stacked = _ALIASES[raw]
    if raw not in TYPES:
        raise SpecError(f"Chart type '{spec.get('type')}' is not one of: {', '.join(TYPES)} (bars, columns, "
                        "lines and areas can be stacked: \"stacked\": true).")
    kind = raw
    mode = spec.get("mode")
    if spec.get("stacked") is not None:
        stacked = bool(spec.get("stacked"))
    elif isinstance(mode, str) and mode.lower() in ("stacked", "grouped"):
        stacked = mode.lower() == "stacked"
    columns = _columns(source)
    if not columns:
        raise SpecError("The chart's table has no columns.")
    agg = str(spec.get("agg") or "none").strip().lower()
    agg = _AGG_ALIASES.get(agg, agg)
    if agg not in AGGS:
        raise SpecError(f"agg '{spec.get('agg')}' is not one of: none, sum, count, mean.")
    xi = _col(columns, spec.get("x"), "x")
    ys = spec.get("y")
    if ys is None or ys == [] or ys == "":
        if agg != "count":
            raise SpecError("The chart needs y: the column (or a list of columns) to plot, or agg \"count\" to "
                            "count rows per x.")
        yis = []
    else:
        yis = [_col(columns, y, "y") for y in (ys if isinstance(ys, list) else [ys])]
    if len(set(yis)) != len(yis):
        raise SpecError("The chart lists the same y column twice.")
    si = _col(columns, spec.get("series"), "series") if spec.get("series") not in (None, "") else None
    if si is not None and len(yis) > 1:
        raise SpecError("Give either several y columns or a series column, not both: a chart has one value axis.")
    if kind == "pie" and (si is not None or len(yis) > 1):
        raise SpecError("A pie shows one series (parts of one whole); for several, use a stacked bar.")
    if kind == "scatter" and agg != "none":
        raise SpecError("A scatter plots each row as a point; agg must be \"none\".")
    if kind == "scatter" and len(yis) != 1:
        raise SpecError("A scatter needs one numeric y column (and a numeric or date x).")
    fmt = parse_format(spec.get("format", spec.get("y_format")), "format")
    if fmt == "date":
        raise SpecError("The value axis shows numbers: format must be number, integer, currency or percent.")
    y_format = fmt or NumberFormat("number")
    if agg == "count" and fmt is None:
        y_format = NumberFormat("number", 0)
    x_fmt = parse_format(spec.get("x_format"), "x_format") if spec.get("x_format") else None
    sort = str(spec.get("sort") or "").strip().lower().replace(" ", "")
    sort = {"asc": "x", "ascending": "x", "desc": "-x", "descending": "-x", "value": "-y", "largest": "-y",
            "smallest": "y", "data": "none", "order": "none", "original": "none"}.get(sort, sort)
    if sort and sort not in ("x", "-x", "y", "-y", "none"):
        raise SpecError("sort must be one of: x, -x (by x, descending), y, -y (largest first), none (as the rows "
                        "come).")
    if not sort:
        sort = "x" if kind in ("line", "area", "scatter") else "-y" if kind == "pie" else "none"
    top = spec.get("top")
    if top is not None:
        try:
            top = int(top)
        except (TypeError, ValueError) as e:
            raise SpecError("top must be a whole number (the largest categories to show).") from e
        if top < 1:
            raise SpecError("top must be at least 1.")
    title = " ".join(str(spec.get("title") or "").split())
    x_label = str(spec.get("x_label") or columns[xi])
    y_label = str(spec.get("y_label") or (columns[yis[0]] if len(yis) == 1 else "Count" if not yis else "Value"))
    if not title:
        what = "Rows" if not yis else (columns[yis[0]] if len(yis) == 1 else " and ".join(columns[i] for i in yis))
        title = f"{what} by {columns[xi]}" + (f" and {columns[si]}" if si is not None else "")
    chart = Chart(kind, title[:300], x_label[:200], y_label[:200], [], [], y_format, bool(stacked), agg=agg,
                  data_table=spec.get("data_table", True) is not False)
    if kind == "scatter":
        return _scatter(chart, source, xi, yis[0], si, x_fmt, sort)
    return _categorical(chart, source, columns, xi, yis, si, x_fmt, sort, top, stacked)


def _categorical(chart: Chart, source, columns, xi, yis, si, x_fmt, sort, top, stacked) -> Chart:
    agg = chart.agg
    xkeys: dict = {}                 # x key -> index, in first-seen order
    xraw: list = []
    skeys: dict = {}
    snames: list[str] = []
    cells: dict[tuple[int, int], list] = {}        # (x, series) -> [sum, count, seen]
    bad = blank = 0
    numeric: dict[int, int] = dict.fromkeys(yis, 0)  # y column -> its values that are numbers
    money: dict[str, dict] = {}
    found = _own_totals(source, xi, yis, si) if yis and agg != "count" else {}
    totals = {k for k, (how, _name) in found.items() if how == "total"}
    n = 0
    for row in _rows(source):
        n += 1
        if n - 1 in totals:
            continue
        xv = row[xi] if xi < len(row) else None
        kx = _key(xv)
        if kx not in xkeys:
            xkeys[kx] = len(xraw)
            xraw.append(xv)
        x = xkeys[kx]
        if si is not None:
            sv = row[si] if si < len(row) else None
            ks = _key(sv)
            if ks not in skeys:
                skeys[ks] = len(snames)
                snames.append(_label(sv))
            pairs = [(skeys[ks], yis[0] if yis else None)]
        elif yis:
            pairs = list(enumerate(yis))
        else:
            pairs = [(0, None)]
        for s, yc in pairs:
            cell = cells.setdefault((x, s), [0.0, 0, 0])
            cell[2] += 1
            if agg == "count":
                cell[1] += 1
                continue
            v = row[yc] if yc is not None and yc < len(row) else None
            if v is None or (isinstance(v, str) and not v.strip()):
                blank += 1
                continue
            num = to_number(v)
            if num is None:
                bad += 1
                continue
            cell[0] += num
            cell[1] += 1
            numeric[yc] += 1
            money_in(v, money)
    chart.rows = n
    if not n:
        raise SpecError("The chart's table has no rows to draw.")
    empty = [columns[c] for c, k in numeric.items() if not k] if agg != "count" else []
    if empty:
        which = ", ".join(f"'{c}'" for c in empty)
        raise SpecError(f"Column{'s' if len(empty) > 1 else ''} {which} hold{'' if len(empty) > 1 else 's'} no "
                        "numbers, so there is nothing to plot; choose a number column for y, or use agg \"count\" "
                        "to count the rows of each x value.")
    if said := one_money(chart.y_format, money, "The chart's value column", _ONE_EACH):
        chart.notes.append(said)
    chart.y_label = per_heading(chart.y_label, money)
    chart.notes += total_note(found, "left out of the chart")
    if si is None:
        snames = [columns[i] for i in yis] if yis else ["Count"]
    if agg == "none":
        dup = next(((x, s) for (x, s), c in cells.items() if c[2] > 1), None)
        if dup is not None:
            raise SpecError(f"x value '{_label(xraw[dup[0]])}' appears in {cells[dup][2]} rows"
                            + (f" of series '{snames[dup[1]]}'" if si is not None else "")
                            + "; set agg to sum, mean or count, or group the rows first.")
    if bad:
        chart.notes.append(f"{bad:,} value{'s' if bad != 1 else ''} that {'are' if bad != 1 else 'is'} not a "
                           "number left out of the chart (they stay in the data).")
    if blank and agg != "none":
        chart.notes.append(f"{blank:,} row{'s' if blank != 1 else ''} with no value left out of the "
                           f"{'average' if agg == 'mean' else 'sum'}.")
    elif blank:
        chart.notes.append(f"{blank:,} row{'s' if blank != 1 else ''} with no value: a gap in the chart.")

    def value(c) -> float | None:
        if c is None:
            return None
        if agg == "count":
            return c[1]
        if not c[1]:
            return None
        return c[0] / c[1] if agg == "mean" else c[0]

    nx, ns = len(xraw), len(snames)
    # x: dates and numbers placed along the axis by value, every other value a category
    x_kind = "category"
    days = [to_date(v) for v in xraw]
    if (x_fmt == "date" or all(d is not None for d in days)) and all(d is not None for d in days):
        x_kind = "date"
    elif chart.type in ("line", "area") and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                                 for v in xraw):
        x_kind = "number"
    if x_fmt == "date" and x_kind != "date":
        raise SpecError(f"x_format is date but column '{columns[xi]}' holds values that are not days "
                        "(write them as 2024-06-17).")
    # fold series past the palette into "Other" (their rows summed, or averaged over all their rows)
    order = list(range(ns))
    folded: list[int] = []
    limit = MAX_SERIES
    if ns > limit:
        weight = {s: sum(abs(value(cells.get((x, s))) or 0) for x in range(nx)) for s in range(ns)}
        keep = sorted(sorted(range(ns), key=lambda s: -weight[s])[:limit])
        folded = [s for s in range(ns) if s not in keep]
        order = keep
    # fold categories past "top" into one "Other" category
    xorder = list(range(nx))
    if top is not None and nx > top:
        tot = {x: sum(abs(value(cells.get((x, s))) or 0) for s in range(ns)) for x in range(nx)}
        keepx = sorted(range(nx), key=lambda x: -tot[x])[:top]
        restx = [x for x in range(nx) if x not in keepx]
        xorder = [x for x in range(nx) if x in keepx]
        chart.notes.append(f"Other combines the {len(restx):,} smallest of {nx:,} {columns[xi]} values "
                           f"({'their average' if agg == 'mean' else 'their total'}).")
    else:
        restx = []
    if chart.type in ("bar", "column") and len(xorder) + (1 if restx else 0) > MAX_CATEGORIES:
        raise SpecError(f"The chart has {nx:,} {columns[xi]} values; a bar chart stays readable up to "
                        f"{MAX_CATEGORIES}. Set top (for example 20) to show the largest and fold the rest into "
                        "Other, or group the rows first.")
    if chart.type in ("line", "area") and nx > MAX_X_POINTS:
        raise SpecError(f"The chart has {nx:,} points along x; at most {MAX_X_POINTS:,} can be drawn. Group the "
                        "rows by week, month or year first.")
    if chart.type == "pie":
        vals = [value(cells.get((x, 0))) for x in range(nx)]
        if any(v is not None and v < 0 for v in vals):
            raise SpecError("A pie cannot show negative values; use a bar chart.")
        if not any(v for v in vals):
            raise SpecError("Every value of the pie is zero or blank; there is nothing to divide.")
        if top is None and nx > MAX_PIE_PARTS:
            keepx = sorted(range(nx), key=lambda x: -(vals[x] or 0))[:MAX_PIE_PARTS - 1]
            restx = [x for x in range(nx) if x not in keepx]
            xorder = [x for x in range(nx) if x in keepx]
            chart.notes.append(f"A pie stays readable with at most {MAX_PIE_PARTS} parts: Other combines the "
                               f"{len(restx):,} smallest of {nx:,}.")
        elif nx > MAX_PIE_PARTS and len(xorder) + 1 > MAX_PIE_PARTS:
            raise SpecError(f"A pie stays readable with at most {MAX_PIE_PARTS} parts; set top to "
                            f"{MAX_PIE_PARTS - 1} or less, or use a bar chart.")

    def cell_value(xs: list[int], ss: list[int]) -> float | None:
        cs = [cells.get((x, s)) for x in xs for s in ss]
        cs = [c for c in cs if c is not None]
        if not cs:
            return None
        if agg == "count":
            return sum(c[1] for c in cs)
        if not sum(c[1] for c in cs):
            return None
        total = sum(c[0] for c in cs)
        return total / sum(c[1] for c in cs) if agg == "mean" else total

    # labels and x positions
    if x_kind == "date":
        labels = _date_labels([days[x] for x in xorder])
        positions = [_serial_of(days[x]) for x in xorder]
    else:
        labels = [_label(xraw[x]) for x in xorder]
        positions = [float(xraw[x]) if x_kind == "number" else float(i) for i, x in enumerate(xorder)]
    groups = [[x] for x in xorder] + ([restx] if restx else [])
    if restx:
        labels.append("Other")
        positions.append(positions[-1] + 1 if positions else 0.0)
    series: list[Series] = []
    for k, s in enumerate(order):
        series.append(Series(snames[s], [cell_value(g, [s]) for g in groups], PALETTE[k], PALETTE_DARK[k]))
    if folded:
        series.append(Series("Other", [cell_value(g, folded) for g in groups], OTHER_COLOR, OTHER_COLOR_DARK, True))
        how = "their average" if agg == "mean" else "their total" if agg in ("sum", "count") else "their sum"
        names = ", ".join(snames[s] for s in folded[:12]) + (", …" if len(folded) > 12 else "")
        chart.notes.append(f"Other combines {len(folded):,} more series ({how}): {names}.")
    # sort (an "Other" category stays last)
    idx = list(range(len(xorder)))
    if sort in ("x", "-x"):
        if x_kind in ("date", "number"):
            idx.sort(key=lambda i: positions[i], reverse=sort == "-x")
        else:
            idx.sort(key=lambda i: _natural(labels[i]), reverse=sort == "-x")
    elif sort in ("y", "-y"):
        idx.sort(key=lambda i: sum(abs(s.values[i] or 0) for s in series), reverse=sort == "-y")
    if restx:
        idx.append(len(xorder))
    chart.labels = [labels[i] for i in idx]
    chart.x_values = [positions[i] for i in idx]
    for s in series:
        s.values = [_tidy(s.values[i]) for i in idx]
    chart.series = series
    chart.x_kind = x_kind if chart.type in ("line", "area") else "category" if x_kind != "date" else "date"
    if stacked is None:
        chart.stacked = chart.type == "area" and len(series) > 1
    if len(series) < 2:
        chart.stacked = False
    if chart.type == "pie":
        # each part takes its own slot
        vals = chart.series[0].values
        chart.series[0].color = PALETTE[0]
        parts = [Series(lab, [v], OTHER_COLOR if lab == "Other" and restx and i == len(vals) - 1 else PALETTE[i],
                        OTHER_COLOR_DARK if lab == "Other" and restx and i == len(vals) - 1 else PALETTE_DARK[i],
                        lab == "Other" and bool(restx) and i == len(vals) - 1)
                 for i, (lab, v) in enumerate(zip(chart.labels, vals, strict=True))]
        chart.parts = parts
    return chart


def _tidy(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    if isinstance(v, float):
        return float(f"{v:.12g}")
    return v


def _natural(s: str):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", s)]


def _serial_of(d) -> float:
    from .formulas import serial
    return serial(d)


def _scatter(chart: Chart, source, xi, yi, si, x_fmt, sort) -> Chart:
    pts: dict = {}
    money: dict[str, dict] = {}
    names: list[str] = []
    bad = 0
    n = 0
    x_dates = True
    for row in _rows(source):
        n += 1
        xv = row[xi] if xi < len(row) else None
        yv = to_number(row[yi] if yi < len(row) else None)
        d = to_date(xv) if not isinstance(xv, (int, float)) else None
        xn = to_number(xv) if d is None else _serial_of(d)
        if d is None:
            x_dates = False
        if xn is None or yv is None:
            bad += 1
            continue
        key = _key(row[si]) if si is not None and si < len(row) else ("s", "")
        if key not in pts:
            pts[key] = ([], [])
            names.append(_label(row[si]) if si is not None and si < len(row) else chart.y_label)
        pts[key][0].append(xn)
        pts[key][1].append(yv)
        money_in(row[yi], money)
    chart.rows = n
    total = sum(len(v[0]) for v in pts.values())
    if not total:
        raise SpecError("No row has a number (or a day) for both x and y; a scatter has nothing to plot.")
    if said := one_money(chart.y_format, money, "The chart's value column", _ONE_EACH):
        chart.notes.append(said)
    chart.y_label = per_heading(chart.y_label, money)
    if total > MAX_SCATTER_POINTS:
        raise SpecError(f"The scatter has {total:,} points; at most {MAX_SCATTER_POINTS:,} can be drawn. Filter or "
                        "sample the rows first.")
    if bad:
        chart.notes.append(f"{bad:,} row{'s' if bad != 1 else ''} without a number for both x and y left out.")
    keys = list(pts)
    order = keys
    folded: list = []
    if len(keys) > MAX_SCATTER_SERIES:
        order = sorted(sorted(keys, key=lambda k: -len(pts[k][0]))[:MAX_SCATTER_SERIES], key=keys.index)
        folded = [k for k in keys if k not in order]
    chart.x_kind = "date" if x_dates else "number"
    chart.x_format = x_fmt if isinstance(x_fmt, NumberFormat) else ("date" if x_dates else NumberFormat())
    series = []
    for k, key in enumerate(order):
        xs, ys = pts[key]
        series.append(Series(names[keys.index(key)], [_tidy(y) for y in ys], PALETTE[k], PALETTE_DARK[k],
                             xs=[_tidy(x) for x in xs]))
    if folded:
        xs = [x for key in folded for x in pts[key][0]]
        ys = [y for key in folded for y in pts[key][1]]
        # Other is drawn first, under the named series
        series.insert(0, Series("Other", [_tidy(y) for y in ys], OTHER_COLOR, OTHER_COLOR_DARK, True,
                                [_tidy(x) for x in xs]))
        shown = ", ".join(names[keys.index(k)] for k in folded[:12]) + (", …" if len(folded) > 12 else "")
        chart.notes.append(f"A scatter tells at most {MAX_SCATTER_SERIES} series apart by colour: Other (grey) "
                           f"holds the points of {len(folded):,} more: {shown}.")
    chart.series = series
    return chart


# ------------------------------------------------------------------------------------------------ layout (a scene)
# a chart as drawing primitives in points, origin at the top left: drawn by pdfdoc (vector PDF) and as SVG

def _nice(lo: float, hi: float, n: int = 5) -> tuple[float, float, float]:
    """Round axis bounds and step covering lo..hi with about n steps."""
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        if hi == 0:
            return 0.0, 1.0, 0.25
        pad = abs(hi) * 0.1
        lo, hi = lo - pad, hi + pad
    span = hi - lo
    raw = span / max(1, n)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return math.floor(lo / step + 1e-9) * step, math.ceil(hi / step - 1e-9) * step, step


def _ticks(lo: float, hi: float, step: float) -> list[float]:
    out, v = [], lo
    while v <= hi + step * 1e-6 and len(out) < 50:
        out.append(round(v, 10))
        v += step
    return out


def _width(text: str, size: float, bold: bool = False) -> float:
    from . import pdfdoc
    return pdfdoc.text_width(text, "F2" if bold else "F1", size)


def _fit_text(text: str, room: float, size: float) -> str:
    """A label cut with "…" to fit `room` points (the data table keeps it whole)."""
    if _width(text, size) <= room:
        return text
    while text and _width(text + "…", size) > room:
        text = text[:-1]
    return text.rstrip() + "…" if text else "…"


def _wrap(text: str, room: float, size: float, bold: bool = False) -> list[str]:
    from . import pdfdoc
    return pdfdoc.wrap(text, room, "F2" if bold else "F1", size)


def scene(chart: Chart, width: float = 468.0, height: float = 0.0) -> tuple[float, list[tuple]]:
    """(height, primitives) of a chart `width` points wide (height 0: as tall as it needs). Primitives:
    ("rect", x, y, w, h, fill, rounded_end), ("line", x1, y1, x2, y2, color, width), ("poly", points, fill,
    stroke, width, closed), ("circle", cx, cy, r, fill, ring, ring_width), ("wedge", cx, cy, r, a0, a1, fill)
    with angles in degrees clockwise from 12 o'clock, and ("text", x, baseline, text, size, color, anchor, bold,
    angle)."""
    out: list[tuple] = []
    y = 0.0
    for ln in _wrap(chart.title, width, 10.5, True):
        y += 13.0
        out.append(("text", 0.0, y - 3.0, ln, 10.5, INK, "start", True, 0))
    y += 4.0
    parts = chart.parts if chart.type == "pie" else None
    legend_items = [] if chart.type == "pie" else [s for s in chart.series] if len(chart.series) > 1 else []
    if legend_items:
        y = _legend(out, legend_items, y, width, line=chart.type in ("line",))
    notes: list[str] = []
    for note in chart.notes:
        notes += _wrap(note, width, 7.0)
    notes_h = len(notes) * 9.0 + (4.0 if notes else 0.0)
    if chart.type == "pie":
        plot_h = height - y - notes_h if height else 200.0
        h = _pie(out, chart, parts or [], y, width, max(120.0, plot_h))
    elif chart.type == "bar":
        h = _hbar(out, chart, y, width, height - y - notes_h if height else 0.0)
    elif chart.type == "scatter":
        plot_h = height - y - notes_h if height else 220.0
        h = _scatter_plot(out, chart, y, width, max(110.0, plot_h))
    else:
        plot_h = height - y - notes_h if height else 210.0
        h = _xy(out, chart, y, width, max(110.0, plot_h))
    y += h + 4.0
    for ln in notes:
        y += 9.0
        out.append(("text", 0.0, y - 2.0, ln, 7.0, SUBTLE, "start", False, 0))
    return (max(height, y) if height else y), out


def _legend(out: list, items: list[Series], y: float, width: float, line: bool = False) -> float:
    x, row_h = 0.0, 11.0
    y += 2.0
    for s in items:
        w = 12.0 + _width(s.name, 8.0) + 12.0
        if x and x + w > width:
            x, y = 0.0, y + row_h
        if line:
            out.append(("line", x, y + 4.5, x + 9.0, y + 4.5, s.color, 2.0))
        else:
            out.append(("rect", x, y + 1.0, 7.0, 7.0, s.color, None))
        out.append(("text", x + 11.0, y + 7.5, _fit_text(s.name, width - x - 12.0, 8.0), 8.0, INK, "start", False, 0))
        x += w
    return y + row_h + 4.0


def _value_range(chart: Chart) -> tuple[float, float]:
    vals: list[float] = []
    if chart.stacked:
        for i in range(len(chart.labels)):
            pos = sum(max(0.0, s.values[i] or 0) for s in chart.series)
            neg = sum(min(0.0, s.values[i] or 0) for s in chart.series)
            vals += [pos, neg]
    else:
        vals = [v for s in chart.series for v in s.values if v is not None]
    if not vals:
        return 0.0, 1.0
    lo, hi = min(vals), max(vals)
    if chart.type in ("bar", "column", "area") or chart.stacked:
        return min(0.0, lo), max(0.0, hi)
    # a line: from zero unless the values sit far from it
    if lo >= 0 and lo <= hi * 0.5:
        lo = 0.0
    if hi <= 0 and hi >= lo * 0.5:
        hi = 0.0
    return lo, hi


def _axis_labels(chart: Chart, ticks: list[float], step: float) -> list[str]:
    top = max((abs(t) for t in ticks), default=0.0)
    return [chart.y_format.compact(t, step, top) for t in ticks]


def _xy(out: list, chart: Chart, top: float, width: float, height: float) -> float:
    """Columns, lines and areas over x (categories, days or numbers), one value axis on the left."""
    lo, hi = _value_range(chart)
    lo, hi, step = _nice(lo, hi)
    ticks = _ticks(lo, hi, step)
    tick_text = _axis_labels(chart, ticks, step)
    left = max(_width(t, 7.5) for t in tick_text) + 6.0
    n = len(chart.labels)
    plot_w = width - left - 4.0
    # x labels: straight when they fit their band, else turned 45 degrees (cut to fit the band under the plot)
    even = chart.type == "column" or chart.x_kind == "category"
    band = plot_w / max(1, n)
    lab_w = [_width(lab, 7.5) for lab in chart.labels]
    widest = max(lab_w) if lab_w else 0.0
    every = 1
    turned = chart.type == "column" and bool(lab_w) and widest > band - 2.0
    if turned:
        every = max(1, math.ceil(10.0 / max(0.1, band)))          # turned labels need about 10 pt apart
    elif chart.type != "column" and n > 1:
        # a line's labels: as many as fit side by side
        spacing = band if even else plot_w / max(1, n - 1)
        every = max(1, math.ceil((widest + 8.0) / max(0.1, spacing)))
    label_h = 12.0
    room_turned = 0.0
    if turned:
        room_turned = min(90.0, max(lab_w)) if lab_w else 0.0
        label_h = room_turned * 0.71 + 10.0
    plot_h = max(60.0, height - label_h)
    y1 = top + plot_h

    def ypos(v: float) -> float:
        return y1 - (v - lo) / (hi - lo) * plot_h if hi > lo else y1

    for t, txt in zip(ticks, tick_text, strict=True):
        yy = ypos(t)
        out.append(("line", left, yy, left + plot_w, yy, BASELINE if t == 0 else GRID, 0.75 if t == 0 else 0.5))
        out.append(("text", left - 4.0, yy + 2.6, txt, 7.5, SUBTLE, "end", False, 0))
    if lo < 0 < hi or lo == 0 or hi == 0:
        zero = ypos(0.0)
    else:
        zero = y1
        out.append(("line", left, y1, left + plot_w, y1, BASELINE, 0.75))
    # x positions
    if even or n < 2:
        xs = [left + band * (i + 0.5) for i in range(n)]
    else:
        a, b = min(chart.x_values), max(chart.x_values)
        span = (b - a) or 1.0
        pad = plot_w * 0.03
        xs = [left + pad + (v - a) / span * (plot_w - 2 * pad) for v in chart.x_values]
    for i, lab in enumerate(chart.labels):
        if i % every:
            continue
        if turned:
            txt = _fit_text(lab, room_turned, 7.5)
            out.append(("text", xs[i] + 2.0, y1 + 9.0, txt, 7.5, SUBTLE, "end", False, -45))
        else:
            txt = _fit_text(lab, max(band, 30.0) * every - 2.0 if even else 200.0, 7.5)
            out.append(("text", xs[i], y1 + 10.0, txt, 7.5, SUBTLE, "middle", False, 0))
    k = len(chart.series)
    if chart.type == "column":
        if chart.stacked:
            bw = min(BAR_MAX, band * 0.62)
            for i in range(n):
                up = down = 0.0
                segs = [(s, s.values[i]) for s in chart.series if s.values[i]]
                last_pos = max((j for j, (_, v) in enumerate(segs) if v > 0), default=-1)
                last_neg = max((j for j, (_, v) in enumerate(segs) if v < 0), default=-1)
                for j, (s, v) in enumerate(segs):
                    # each segment leaves a surface gap on its far side when another segment follows it
                    if v > 0:
                        a, b = ypos(up + v), ypos(up)
                        up += v
                        end = "top" if j == last_pos else None
                        top_y = a + (GAP if end is None else 0.0)
                    else:
                        a, b = ypos(down), ypos(down + v)
                        down += v
                        end = "bottom" if j == last_neg else None
                        top_y = a
                    hgt = b - a - (GAP if end is None else 0.0)
                    if hgt > 0.2:
                        out.append(("rect", xs[i] - bw / 2, top_y, bw, hgt, s.color, end))
        else:
            group = min(band * 0.72, k * BAR_MAX + (k - 1) * GAP)
            bw = (group - (k - 1) * GAP) / k
            for i in range(n):
                for j, s in enumerate(chart.series):
                    v = s.values[i]
                    if v is None or v == 0:
                        continue
                    x = xs[i] - group / 2 + j * (bw + GAP)
                    a, b = sorted((ypos(v), zero))
                    out.append(("rect", x, a, bw, b - a, s.color, "top" if v > 0 else "bottom"))
                    if k == 1 and n <= 12:
                        txt = chart.y_format.text(v, _places(chart))
                        if _width(txt, 7.0) <= band:
                            ty = a - 3.0 if v > 0 else b + 8.0
                            out.append(("text", xs[i], ty, txt, 7.0, INK, "middle", False, 0))
        return plot_h + label_h
    # lines and areas
    if chart.type == "area" and chart.stacked:
        base = [0.0] * n
        for s in chart.series:
            tops = [base[i] + (s.values[i] or 0) for i in range(n)]
            pts = [(xs[i], ypos(tops[i])) for i in range(n)] + [(xs[i], ypos(base[i])) for i in reversed(range(n))]
            out.append(("poly", pts, mix(s.color, 0.85), None, 0.0, True))
            out.append(("poly", [(xs[i], ypos(tops[i])) for i in range(n)], None, SURFACE, GAP, False))
            base = tops
        return plot_h + label_h
    for s in chart.series:
        runs: list[list[tuple[float, float]]] = [[]]
        for i, v in enumerate(s.values):
            if v is None:
                if runs[-1]:
                    runs.append([])
                continue
            runs[-1].append((xs[i], ypos(v)))
        for run in runs:
            if not run:
                continue
            if chart.type == "area":
                poly = run + [(run[-1][0], zero), (run[0][0], zero)]
                out.append(("poly", poly, mix(s.color, 0.12), None, 0.0, True))
            if len(run) > 1:
                out.append(("poly", run, None, s.color, LINE_W, False))
        pts = [(xs[i], ypos(v)) for i, v in enumerate(s.values) if v is not None]
        if len(pts) <= 24:
            for px, py in pts:
                out.append(("circle", px, py, DOT_R - 0.5, s.color, SURFACE, 1.0))
        elif pts:
            out.append(("circle", pts[-1][0], pts[-1][1], DOT_R, s.color, SURFACE, 1.5))
    if len(chart.series) <= 4 and n > 1:
        # the last value of each line, set apart so no two overlap (a label that cannot be is left out: the
        # data table holds every value)
        ends = sorted(((ypos(s.values[-1]) - 5.0, chart.y_format.text(s.values[-1], _places(chart)))
                       for s in chart.series if s.values[-1] is not None), key=lambda e: e[0])
        placed: list[float] = []
        for y, txt in ends:
            y = max(y, placed[-1] + 9.0, top + 6.0) if placed else max(y, top + 6.0)
            if y > y1 - 2.0:
                continue
            placed.append(y)
            out.append(("text", xs[-1] - 4.0, y, txt, 7.0, INK, "end", False, 0))
    return plot_h + label_h


def _scatter_plot(out: list, chart: Chart, top: float, width: float, height: float) -> float:
    """Points on two numeric axes (x may be days); the named series drawn over the grey "Other"."""
    xs_all = [x for s in chart.series for x in s.xs]
    ys_all = [y for s in chart.series for y in s.values]
    ylo, yhi, ystep = _nice(min(ys_all), max(ys_all))
    xlo, xhi, xstep = _nice(min(xs_all), max(xs_all))
    yticks, xticks = _ticks(ylo, yhi, ystep), _ticks(xlo, xhi, xstep)
    ytext = _axis_labels(chart, yticks, ystep)
    if chart.x_format == "date":
        from .formulas import from_serial
        xtext = [day_text(from_serial(t)) for t in xticks]
    else:
        xf = chart.x_format if isinstance(chart.x_format, NumberFormat) else NumberFormat()
        top_x = max((abs(t) for t in xticks), default=0.0)
        xtext = [xf.compact(t, xstep, top_x) for t in xticks]
    left = max(_width(t, 7.5) for t in ytext) + 6.0
    plot_w = width - left - max(_width(xtext[-1], 7.5) / 2, 4.0)
    plot_h = height - 14.0
    y1 = top + plot_h

    def px(v: float) -> float:
        return left + (v - xlo) / (xhi - xlo) * plot_w if xhi > xlo else left

    def py(v: float) -> float:
        return y1 - (v - ylo) / (yhi - ylo) * plot_h if yhi > ylo else y1

    for t, txt in zip(yticks, ytext, strict=True):
        out.append(("line", left, py(t), left + plot_w, py(t), BASELINE if t == 0 else GRID, 0.5))
        out.append(("text", left - 4.0, py(t) + 2.6, txt, 7.5, SUBTLE, "end", False, 0))
    out.append(("line", left, y1, left + plot_w, y1, BASELINE, 0.75))
    every = max(1, math.ceil((max(_width(t, 7.5) for t in xtext) + 8.0) / max(1.0, plot_w / max(1, len(xtext)))))
    for i, (t, txt) in enumerate(zip(xticks, xtext, strict=True)):
        if i % every == 0:
            out.append(("text", px(t), y1 + 10.0, txt, 7.5, SUBTLE, "middle", False, 0))
    for s in chart.series:
        for x, y in zip(s.xs, s.values, strict=True):
            out.append(("circle", px(x), py(y), DOT_R, s.color, SURFACE, 1.0))
    return plot_h + 14.0


def _places(chart: Chart) -> int:
    return chart.y_format.places([v for s in chart.series for v in s.values if v is not None])


def _hbar(out: list, chart: Chart, top: float, width: float, height: float) -> float:
    """Horizontal bars: names on the left (the first at the top), one value axis along the bottom."""
    n, k = len(chart.labels), len(chart.series)
    lo, hi = _value_range(chart)
    lo, hi, step = _nice(lo, hi)
    ticks = _ticks(lo, hi, step)
    tick_text = _axis_labels(chart, ticks, step)
    name_w = min(width * 0.32, max((_width(lab, 7.5) for lab in chart.labels), default=20.0) + 6.0)
    left = name_w + 4.0
    plot_w = width - left - 8.0 - max(_width(tick_text[-1], 7.5) / 2, 0)
    per = (k * BAR_MAX + (k - 1) * GAP) if not chart.stacked else BAR_MAX
    ideal = max(per / 0.72, 14.0)
    room = (height - 14.0) if height else 560.0
    band = min(ideal, max(6.0, room / max(1, n)))
    plot_h = band * n
    name_size = min(7.5, band * 0.85)

    def xpos(v: float) -> float:
        return left + (v - lo) / (hi - lo) * plot_w if hi > lo else left

    zero = xpos(0.0) if lo <= 0 <= hi else left
    for t, txt in zip(ticks, tick_text, strict=True):
        xx = xpos(t)
        out.append(("line", xx, top, xx, top + plot_h, BASELINE if t == 0 else GRID, 0.75 if t == 0 else 0.5))
        out.append(("text", xx, top + plot_h + 10.0, txt, 7.5, SUBTLE, "middle", False, 0))
    for i, lab in enumerate(chart.labels):
        cy = top + band * (i + 0.5)
        out.append(("text", name_w, cy + name_size * 0.35, _fit_text(lab, name_w - 2.0, name_size), name_size, INK,
                    "end", False, 0))
        if chart.stacked:
            right = left_neg = 0.0
            segs = [(s, s.values[i]) for s in chart.series if s.values[i]]
            last_pos = max((j for j, (_, v) in enumerate(segs) if v > 0), default=-1)
            last_neg = max((j for j, (_, v) in enumerate(segs) if v < 0), default=-1)
            bh = min(BAR_MAX, band * 0.72)
            for j, (s, v) in enumerate(segs):
                if v > 0:
                    a, b = xpos(right), xpos(right + v)
                    right += v
                    end = "right" if j == last_pos else None
                    x0 = a
                else:
                    a, b = xpos(left_neg + v), xpos(left_neg)
                    left_neg += v
                    end = "left" if j == last_neg else None
                    x0 = a + (GAP if end is None else 0.0)
                w = b - a - (GAP if end is None else 0.0)
                if w > 0.2:
                    out.append(("rect", x0, cy - bh / 2, w, bh, s.color, end))
            continue
        group = min(band * 0.72, per)
        bh = (group - (k - 1) * GAP) / k
        for j, s in enumerate(chart.series):
            v = s.values[i]
            if v is None or v == 0:
                continue
            yy = cy - group / 2 + j * (bh + GAP)
            a, b = sorted((xpos(v), zero))
            out.append(("rect", a, yy, b - a, bh, s.color, "right" if v > 0 else "left"))
            if k == 1 and n <= 30:
                txt = chart.y_format.text(v, _places(chart))
                if v > 0 and b + 3 + _width(txt, 7.0) <= width:
                    out.append(("text", b + 3.0, yy + bh / 2 + 2.5, txt, 7.0, INK, "start", False, 0))
    return plot_h + 14.0


def _pie(out: list, chart: Chart, parts: list[Series], top: float, width: float, height: float) -> float:
    vals = [max(0.0, p.values[0] or 0) for p in parts]
    total = sum(vals) or 1.0
    r = min(height, width * 0.45) / 2 - 2
    cx, cy = r + 2, top + r + 2
    a = 0.0
    for p, v in zip(parts, vals, strict=True):
        if v <= 0:
            continue
        b = a + v / total * 360.0
        out.append(("wedge", cx, cy, r, a, b, p.color))
        a = b
    # surface gaps between parts
    a = 0.0
    if sum(1 for v in vals if v > 0) > 1:
        for v in vals:
            if v <= 0:
                continue
            rad = math.radians(a)
            out.append(("line", cx, cy, cx + r * math.sin(rad), cy - r * math.cos(rad), SURFACE, GAP))
            a += v / total * 360.0
    # shares inside the parts that have room
    a = 0.0
    for p, v in zip(parts, vals, strict=True):
        if v <= 0:
            continue
        span = v / total * 360.0
        share = f"{v / total * 100:.0f}%"
        mid = math.radians(a + span / 2)
        if span >= 24 and _width(share, 7.5) < r * 0.6:
            tx, ty = cx + r * 0.62 * math.sin(mid), cy - r * 0.62 * math.cos(mid)
            ink = LABEL_ON_FILL.get(p.color.upper(), "#FFFFFF")
            out.append(("text", tx, ty + 2.6, share, 7.5, ink, "middle", True, 0))
        a += span
    # the legend beside it: name, amount and share
    # (the details in a column of their own just past the longest name, not at the far edge of the box)
    lx = cx + r + 16.0
    ly = top + max(0.0, r - len(parts) * 7.0)
    details = [f"{chart.y_format.text(p.values[0], _places(chart))} ({v / total * 100:.1f}%)"
               for p, v in zip(parts, vals, strict=True)]
    room = width - lx - 11.0 - max(_width(d, 8.0) for d in details) - 16.0
    names = [_fit_text(p.name, room, 8.0) for p in parts]
    dx = lx + 11.0 + max(_width(n, 8.0) for n in names) + 16.0
    for p, name, detail in zip(parts, names, details, strict=True):
        ly += 14.0
        out.append(("rect", lx, ly - 7.0, 7.0, 7.0, p.color, None))
        out.append(("text", lx + 11.0, ly, name, 8.0, INK, "start", False, 0))
        out.append(("text", dx, ly, detail, 8.0, SUBTLE, "start", False, 0))
    return max(2 * r + 4, ly - top + 6)


# ------------------------------------------------------------------------------------------------ SVG

def svg(chart: Chart, width: float = 640.0) -> str:
    """The chart as an accessible SVG (role img, its title and a description of what it shows)."""
    height, prims = scene(chart, width)
    desc = f"{chart.type} chart, {len(chart.labels) or sum(len(s.values) for s in chart.series)} points, " \
           f"{len(chart.series)} series: {', '.join(s.name for s in chart.series[:8])}"
    body = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" width="{width:.0f}" '
            f'height="{height:.0f}" role="img" aria-label="{escape(chart.title, {chr(34): "&quot;"})}">',
            f"<title>{escape(chart.title)}</title><desc>{escape(desc)}</desc>",
            '<g font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif">']
    for p in prims:
        body.append(_svg_prim(p))
    body.append("</g></svg>")
    return "".join(body)


def _svg_prim(p: tuple) -> str:
    k = p[0]
    if k == "rect":
        _, x, y, w, h, fill, end = p
        return f'<path d="{_rect_path(x, y, w, h, end)}" fill="{fill}"/>'
    if k == "line":
        _, x1, y1, x2, y2, color, w = p
        return (f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{color}" '
                f'stroke-width="{w:.2f}" stroke-linecap="round"/>')
    if k == "poly":
        _, pts, fill, stroke, w, closed = p
        d = "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in pts) + (" Z" if closed else "")
        return (f'<path d="{d}" fill="{fill or "none"}"' + (f' stroke="{stroke}" stroke-width="{w:.2f}" '
                'stroke-linejoin="round" stroke-linecap="round"' if stroke else "") + "/>")
    if k == "circle":
        _, cx, cy, r, fill, ring, rw = p
        return (f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}" stroke="{ring}" '
                f'stroke-width="{rw:.2f}"/>')
    if k == "wedge":
        _, cx, cy, r, a0, a1, fill = p
        if a1 - a0 >= 359.99:
            return f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}"/>'
        x0, y0 = cx + r * math.sin(math.radians(a0)), cy - r * math.cos(math.radians(a0))
        x1, y1 = cx + r * math.sin(math.radians(a1)), cy - r * math.cos(math.radians(a1))
        large = 1 if a1 - a0 > 180 else 0
        return (f'<path d="M{cx:.2f} {cy:.2f} L{x0:.2f} {y0:.2f} A{r:.2f} {r:.2f} 0 {large} 1 {x1:.2f} {y1:.2f} Z" '
                f'fill="{fill}"/>')
    if k == "text":
        _, x, y, s, size, color, anchor, bold, angle = p
        rot = f' transform="rotate({angle} {x:.2f} {y:.2f})"' if angle else ""
        return (f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size:.1f}" fill="{color}" text-anchor="{anchor}"'
                f'{" font-weight=" + chr(34) + "600" + chr(34) if bold else ""}{rot}>{escape(s)}</text>')
    return ""


def _rect_path(x: float, y: float, w: float, h: float, end: str | None) -> str:
    """A bar's outline as an SVG path: square at the baseline, its data end rounded."""
    r = min(RADIUS, w / 2, h / 2) if end else 0.0
    if not r:
        return f"M{x:.2f} {y:.2f} h{w:.2f} v{h:.2f} h{-w:.2f} Z"
    if end == "top":
        return (f"M{x:.2f} {y + h:.2f} V{y + r:.2f} Q{x:.2f} {y:.2f} {x + r:.2f} {y:.2f} H{x + w - r:.2f} "
                f"Q{x + w:.2f} {y:.2f} {x + w:.2f} {y + r:.2f} V{y + h:.2f} Z")
    if end == "bottom":
        return (f"M{x:.2f} {y:.2f} V{y + h - r:.2f} Q{x:.2f} {y + h:.2f} {x + r:.2f} {y + h:.2f} H{x + w - r:.2f} "
                f"Q{x + w:.2f} {y + h:.2f} {x + w:.2f} {y + h - r:.2f} V{y:.2f} Z")
    if end == "right":
        return (f"M{x:.2f} {y:.2f} H{x + w - r:.2f} Q{x + w:.2f} {y:.2f} {x + w:.2f} {y + r:.2f} V{y + h - r:.2f} "
                f"Q{x + w:.2f} {y + h:.2f} {x + w - r:.2f} {y + h:.2f} H{x:.2f} Z")
    return (f"M{x + w:.2f} {y:.2f} H{x + r:.2f} Q{x:.2f} {y:.2f} {x:.2f} {y + r:.2f} V{y + h - r:.2f} "
            f"Q{x:.2f} {y + h:.2f} {x + r:.2f} {y + h:.2f} H{x + w:.2f} Z")


# ---------------------------------------------------------------------------------------- DrawingML (Excel, Word)

C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CHART_TYPE = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
CHART_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
EMU = 12_700                        # per point


def _hex(c: str) -> str:
    return c.lstrip("#").upper()


def _fill(c: str) -> str:
    return f'<a:solidFill><a:srgbClr val="{_hex(c)}"/></a:solidFill>'


def _line(c: str | None, w: float = 0.75, *, rnd: bool = False) -> str:
    if c is None:
        return "<a:ln><a:noFill/></a:ln>"
    cap = ' cap="rnd"' if rnd else ""
    return f'<a:ln w="{int(w * EMU)}"{cap}>{_fill(c)}{"<a:round/>" if rnd else ""}</a:ln>'


def _txpr(size: float, color: str, bold: bool = False, rot: int | None = None) -> str:
    body = f'<a:bodyPr{f" rot={chr(34)}{rot}{chr(34)} vert={chr(34)}horz{chr(34)}" if rot is not None else ""}/>'
    return (f"<c:txPr>{body}<a:lstStyle/><a:p><a:pPr><a:defRPr sz=\"{int(size * 100)}\" b=\"{1 if bold else 0}\">"
            f"{_fill(color)}<a:latin typeface=\"Calibri\"/></a:defRPr></a:pPr><a:endParaRPr lang=\"en-US\"/></a:p>"
            "</c:txPr>")


def _ref(sheet: str, col: int, r1: int, r2: int) -> str:
    from .formulas import col_letter
    q = "'" + sheet.replace("'", "''") + "'"
    c = col_letter(col)
    return escape(f"{q}!${c}${r1}:${c}${r2}")


def _str_cache(values: list[str]) -> str:
    pts = "".join(f'<c:pt idx="{i}"><c:v>{escape(_clean(v))}</c:v></c:pt>' for i, v in enumerate(values))
    return f'<c:strCache><c:ptCount val="{len(values)}"/>{pts}</c:strCache>'


def _num_cache(values: list, code: str) -> str:
    pts = "".join(f'<c:pt idx="{i}"><c:v>{_numtext(v)}</c:v></c:pt>' for i, v in enumerate(values)
                  if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
    return (f"<c:numCache><c:formatCode>{escape(code)}</c:formatCode><c:ptCount val=\"{len(values)}\"/>{pts}"
            "</c:numCache>")


def _numtext(v) -> str:
    return repr(float(v)) if isinstance(v, float) else str(v)


_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]|[\ud800-\udfff]")


def _clean(s) -> str:
    return _BAD_XML.sub("", str(s))


def _title(text: str, size: float = 11.0) -> str:
    return (f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{int(size * 100)}" b="1">'
            f'{_fill(INK)}</a:defRPr></a:pPr><a:r><a:rPr lang="en-US" sz="{int(size * 100)}" b="1">{_fill(INK)}'
            f'</a:rPr><a:t>{escape(_clean(text))}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>')


def _axis_code(fmt: NumberFormat, step: float) -> str:
    """An axis's number format: the decimals its step needs ("$0", "$0.50"), not every value's."""
    dec = _decimals(step * 100 if fmt.kind == "percent" else step)
    return NumberFormat(fmt.kind, dec, fmt.symbol).excel(dec)


def _gap_width(chart: Chart) -> int:
    """The gap between bar groups, as Excel sets it (percent of a bar group's width), so that a bar is about as
    thin as the drawn chart's (BAR_MAX), however few the bars."""
    extent = 210.0 if chart.type == "bar" else 400.0          # the plot's length along the categories, points
    band = extent / max(1, len(chart.labels))
    bars = 1 if chart.stacked else max(1, len(chart.series))
    gap = (band / (bars * BAR_MAX * 1.2) - 1.0) * 100.0
    return int(max(60 if bars > 1 else 80, min(500, gap)))


def chart_xml(chart: Chart, sheet: str, first_row: int, col0: int = 0, *, external: str | None = None) -> str:
    """The chart as a DrawingML chart part (Excel and Word draw it natively): its data is the table chart.table()
    gives, with its header on row first_row - 1 and its first value on row first_row of `sheet`, starting in
    column col0; the caches carry every value, so it draws without the sheet. external: the relationship id of an
    embedded workbook holding that table (Word)."""
    cols, rows, _ = chart.table()
    n = len(rows)
    last = first_row + n - 1
    code = chart.y_format.excel(_places(chart))
    out = [f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><c:chartSpace xmlns:c="{C_NS}" '
           f'xmlns:a="{A_NS}" xmlns:r="{R_NS}"><c:date1904 val="0"/><c:lang val="en-US"/>'
           '<c:roundedCorners val="0"/><c:chart>', _title(chart.title), '<c:autoTitleDeleted val="0"/>',
           "<c:plotArea><c:layout/>"]
    ax_cat, ax_val = 500100, 500200
    sers = []
    if chart.type == "scatter":
        many = len(chart.series) > 1
        xc, yc = col0 + (1 if many else 0), col0 + (2 if many else 1)
        xcode = chart.x_format.excel() if isinstance(chart.x_format, NumberFormat) else "mmm d, yyyy"
        starts, at = {}, first_row          # each series' first row in the data table (Other's rows come last)
        for s in chart.table_series():
            starts[id(s)] = at
            at += len(s.values)
        for k, s in enumerate(chart.series):
            m = len(s.values)
            r1, r2 = starts[id(s)], starts[id(s)] + m - 1
            tx = f'<c:tx><c:v>{escape(_clean(s.name))}</c:v></c:tx>'
            sers.append(
                f'<c:ser><c:idx val="{k}"/><c:order val="{k}"/>{tx}<c:spPr>{_line(None)}</c:spPr>'
                f'<c:marker><c:symbol val="circle"/><c:size val="6"/><c:spPr>{_fill(s.color)}'
                f'{_line(SURFACE, 0.75)}</c:spPr></c:marker>'
                f'<c:xVal><c:numRef><c:f>{_ref(sheet, xc, r1, r2)}</c:f>{_num_cache(s.xs, xcode)}</c:numRef></c:xVal>'
                f'<c:yVal><c:numRef><c:f>{_ref(sheet, yc, r1, r2)}</c:f>{_num_cache(s.values, code)}</c:numRef>'
                f'</c:yVal><c:smooth val="0"/></c:ser>')
        out.append(f'<c:scatterChart><c:scatterStyle val="lineMarker"/><c:varyColors val="0"/>{"".join(sers)}'
                   f'<c:axId val="{ax_cat}"/><c:axId val="{ax_val}"/></c:scatterChart>')
        ys = [y for s in chart.series for y in s.values]
        scale = _nice(min(ys), max(ys)) if ys else None
        out.append(_val_axis(ax_cat, ax_val, "b", xcode, chart.x_label, grid=False))
        out.append(_val_axis(ax_val, ax_cat, "l", _axis_code(chart.y_format, scale[2]) if scale else code,
                             chart.y_label, grid=True, scale=scale))
    elif chart.type == "pie":
        parts = chart.parts
        dpts = "".join(f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/><c:spPr>{_fill(p.color)}{_line(SURFACE, 1.5)}'
                       f'</c:spPr></c:dPt>' for i, p in enumerate(parts))
        s = chart.series[0]
        out.append(
            f'<c:pieChart><c:varyColors val="1"/><c:ser><c:idx val="0"/><c:order val="0"/>'
            f'<c:tx><c:strRef><c:f>{_ref(sheet, col0 + 1, first_row - 1, first_row - 1)}</c:f>'
            f'{_str_cache([s.name])}</c:strRef></c:tx>{dpts}'
            '<c:dLbls><c:numFmt formatCode="0%" sourceLinked="0"/><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>'
            f'{_txpr(9, "#FFFFFF", True)}<c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
            '<c:showSerName val="0"/><c:showPercent val="1"/><c:showBubbleSize val="0"/><c:showLeaderLines val="0"/>'
            '</c:dLbls>'
            f'<c:cat><c:strRef><c:f>{_ref(sheet, col0, first_row, last)}</c:f>{_str_cache(chart.labels)}</c:strRef>'
            f'</c:cat><c:val><c:numRef><c:f>{_ref(sheet, col0 + 1, first_row, last)}</c:f>'
            f'{_num_cache(s.values, code)}</c:numRef></c:val></c:ser><c:firstSliceAng val="0"/></c:pieChart>')
    else:
        cat = (f'<c:cat><c:strRef><c:f>{_ref(sheet, col0, first_row, last)}</c:f>{_str_cache(chart.labels)}'
               '</c:strRef></c:cat>')
        for k, s in enumerate(chart.series):
            tx = (f'<c:tx><c:strRef><c:f>{_ref(sheet, col0 + 1 + k, first_row - 1, first_row - 1)}</c:f>'
                  f'{_str_cache([s.name])}</c:strRef></c:tx>')
            val = (f'<c:val><c:numRef><c:f>{_ref(sheet, col0 + 1 + k, first_row, last)}</c:f>'
                   f'{_num_cache(s.values, code)}</c:numRef></c:val>')
            if chart.type in ("bar", "column"):
                sp = f"<c:spPr>{_fill(s.color)}{_line(SURFACE, 0.75) if chart.stacked else _line(None)}</c:spPr>"
                sers.append(f'<c:ser><c:idx val="{k}"/><c:order val="{k}"/>{tx}{sp}<c:invertIfNegative val="0"/>'
                            f"{cat}{val}</c:ser>")
            elif chart.type == "line":
                dots = len(chart.labels) <= 24
                marker = (f'<c:marker><c:symbol val="circle"/><c:size val="5"/><c:spPr>{_fill(s.color)}'
                          f'{_line(SURFACE, 0.75)}</c:spPr></c:marker>' if dots else
                          '<c:marker><c:symbol val="none"/></c:marker>')
                sers.append(f'<c:ser><c:idx val="{k}"/><c:order val="{k}"/>{tx}<c:spPr>'
                            f'{_line(s.color, LINE_W, rnd=True)}</c:spPr>{marker}{cat}{val}<c:smooth val="0"/>'
                            "</c:ser>")
            else:
                fill = mix(s.color, 0.85) if chart.stacked else mix(s.color, 0.12)
                sers.append(f'<c:ser><c:idx val="{k}"/><c:order val="{k}"/>{tx}<c:spPr>{_fill(fill)}'
                            f'{_line(SURFACE if chart.stacked else s.color, GAP if chart.stacked else LINE_W)}'
                            f"</c:spPr>{cat}{val}</c:ser>")
        grouping = "stacked" if chart.stacked else ("clustered" if chart.type in ("bar", "column") else "standard")
        if chart.type in ("bar", "column"):
            overlap = 100 if chart.stacked else -12
            out.append(f'<c:barChart><c:barDir val="{"bar" if chart.type == "bar" else "col"}"/>'
                       f'<c:grouping val="{grouping}"/><c:varyColors val="0"/>{"".join(sers)}'
                       f'<c:gapWidth val="{_gap_width(chart)}"/><c:overlap val="{overlap}"/>'
                       f'<c:axId val="{ax_cat}"/><c:axId val="{ax_val}"/></c:barChart>')
        elif chart.type == "line":
            out.append(f'<c:lineChart><c:grouping val="{grouping}"/><c:varyColors val="0"/>{"".join(sers)}'
                       f'<c:marker val="1"/><c:axId val="{ax_cat}"/><c:axId val="{ax_val}"/></c:lineChart>')
        else:
            out.append(f'<c:areaChart><c:grouping val="{grouping}"/><c:varyColors val="0"/>{"".join(sers)}'
                       f'<c:axId val="{ax_cat}"/><c:axId val="{ax_val}"/></c:areaChart>')
        horizontal = chart.type == "bar"
        scale = _nice(*_value_range(chart))       # the drawn chart's axis: from zero for bars and areas
        out.append(_cat_axis(ax_cat, ax_val, "l" if horizontal else "b", chart.x_label, reverse=horizontal))
        out.append(_val_axis(ax_val, ax_cat, "b" if horizontal else "l", _axis_code(chart.y_format, scale[2]),
                             chart.y_label, grid=True, crosses_max=horizontal, scale=scale))
    out.append(f"<c:spPr>{_fill(SURFACE)}{_line(None)}</c:spPr></c:plotArea>")
    many = len(chart.series) > 1 or chart.type == "pie"
    if many:
        pos = "r" if chart.type == "pie" else "t"
        out.append(f'<c:legend><c:legendPos val="{pos}"/><c:overlay val="0"/>{_txpr(9, INK)}</c:legend>')
    out.append('<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>')
    out.append(f"<c:spPr>{_fill(SURFACE)}{_line(None)}</c:spPr>{_txpr(9, SUBTLE)}")
    if external:
        out.append(f'<c:externalData r:id="{external}"><c:autoUpdate val="0"/></c:externalData>')
    out.append("</c:chartSpace>")
    return "".join(out)


def _axis_title(text: str) -> str:
    if not text:
        return ""
    return (f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900" b="0">{_fill(SUBTLE)}'
            f'</a:defRPr></a:pPr><a:r><a:rPr lang="en-US" sz="900" b="0">{_fill(SUBTLE)}</a:rPr>'
            f'<a:t>{escape(_clean(text))}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>')


def _cat_axis(ax: int, cross: int, pos: str, title: str, reverse: bool = False) -> str:
    orient = "maxMin" if reverse else "minMax"
    return (f'<c:catAx><c:axId val="{ax}"/><c:scaling><c:orientation val="{orient}"/></c:scaling>'
            f'<c:delete val="0"/><c:axPos val="{pos}"/>{_axis_title(title)}'
            '<c:numFmt formatCode="General" sourceLinked="0"/><c:majorTickMark val="none"/>'
            f'<c:minorTickMark val="none"/><c:tickLblPos val="low"/><c:spPr>{_line(BASELINE, 0.75)}</c:spPr>'
            f'{_txpr(8, SUBTLE)}<c:crossAx val="{cross}"/><c:crosses val="autoZero"/><c:auto val="1"/>'
            '<c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/></c:catAx>')


def _val_axis(ax: int, cross: int, pos: str, code: str, title: str, *, grid: bool, crosses_max: bool = False,
              scale: tuple[float, float, float] | None = None) -> str:
    """A value axis; scale: its (lowest, highest, step), as the drawn chart's (else Excel picks)."""
    gl = f"<c:majorGridlines><c:spPr>{_line(GRID, 0.5)}</c:spPr></c:majorGridlines>" if grid else ""
    bounds = f'<c:max val="{_numtext(scale[1])}"/><c:min val="{_numtext(scale[0])}"/>' if scale else ""
    unit = f'<c:majorUnit val="{_numtext(scale[2])}"/>' if scale else ""
    return (f'<c:valAx><c:axId val="{ax}"/><c:scaling><c:orientation val="minMax"/>{bounds}</c:scaling>'
            f'<c:delete val="0"/><c:axPos val="{pos}"/>{gl}{_axis_title(title)}'
            f'<c:numFmt formatCode="{escape(code, {chr(34): "&quot;"})}" sourceLinked="0"/>'
            '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
            f'<c:spPr>{_line(None)}</c:spPr>{_txpr(8, SUBTLE)}<c:crossAx val="{cross}"/>'
            f'<c:crosses val="{"max" if crosses_max else "autoZero"}"/><c:crossBetween val="between"/>{unit}'
            '</c:valAx>')

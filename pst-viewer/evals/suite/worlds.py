"""Ten made-up mailboxes ("worlds") for the evaluation of Ask. Everybody and everything in them is invented.

WORLDS = {name: function}; WORLDS[name](folder) writes the mailbox into the folder and returns what Mailbox.build()
returns. Every world is the same at every run: no clock, and random only with a fixed seed. The facts a world is
made of stand in upper-case tables beside it; the emails and files are written from these tables, and the truth of
the tasks was taken from the same tables (check_tasks.py proves it again from the written emails and files)."""
from __future__ import annotations

import random
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import collect_mailbox
import format_files
from collect_mailbox import Mailbox, sheet, xlsx

_LOCK = threading.Lock()


# ------------------------------------------------------------------------------------------------ building a mailbox
@dataclass
class Msg:
    when: str                       # "2025-03-04 09:12"
    sender: tuple[str, str]
    to: list[tuple[str, str]]
    subject: str
    body: str
    files: list = field(default_factory=list)
    thread: str = ""


class Box:
    """The emails of one world, in any order; build() files them by date."""

    def __init__(self, path, owner: tuple[str, str]):
        self.path, self.owner, self.msgs, self.cards = Path(path), owner, [], []

    def mail(self, when, sender, subject, body, files=(), to=None, thread="") -> Msg:
        m = Msg(when if " " in when else f"{when} 10:00", sender, list(to or [self.owner]), subject, body.strip("\n"),
                list(files), thread or f"t:{len(self.msgs) + 1}")
        self.msgs.append(m)
        return m

    def reply(self, m: Msg, when, sender, body, files=(), to=None, quote="", subject=None) -> Msg:
        """quote: "" none, ">" a quoted text under the reply, "o" the Outlook way (-----Original Message-----)."""
        text = body.strip("\n") + (quoted(m) if quote == ">" else original(m) if quote == "o" else "")
        if subject is None:
            subject = m.subject if m.subject.upper().startswith("RE:") else f"RE: {m.subject}"
        return self.mail(when, sender, subject, text, files, to or ([m.sender] if m.sender != sender else m.to), m.thread)

    def forward(self, m: Msg, when, sender, body, to=None, files=None) -> Msg:
        return self.mail(when, sender, f"FW: {m.subject}", body.strip("\n") + original(m),
                         m.files if files is None else files, to, m.thread)

    def card(self, name, emails=(), phones=None) -> None:
        self.cards.append((name, list(emails), dict(phones or {})))

    def build(self, index: bool = True) -> Path:
        mb = Mailbox(self.path)
        for m in sorted(self.msgs, key=lambda x: x.when):           # stable: written order within a minute
            mb.mail(m.subject, m.body, date=m.when.replace(" ", "T") + ":00Z", sender=m.sender, to=m.to,
                    files=m.files, thread=m.thread)
        for c in self.cards:
            mb.contact(*c)
        with _LOCK:                                                  # the helper takes the owner from its own module
            old, collect_mailbox.OWNER = collect_mailbox.OWNER, self.owner
            try:
                return mb.build(index=index)
            finally:
                collect_mailbox.OWNER = old


def _when(m: Msg) -> str:
    d = datetime.strptime(m.when, "%Y-%m-%d %H:%M")
    return f"{d:%A}, {d:%B} {d.day}, {d.year} {d:%H:%M}"


def original(m: Msg) -> str:
    to = "; ".join(f"{n} <{e}>" for n, e in m.to)
    return (f"\n\n-----Original Message-----\nFrom: {m.sender[0]} <{m.sender[1]}>\nSent: {_when(m)}\nTo: {to}\n"
            f"Subject: {m.subject}\n\n{m.body}")


def quoted(m: Msg) -> str:
    lines = "\n".join(f"> {x}".rstrip() for x in m.body.split("\n"))
    return f"\n\nOn {_when(m)}, {m.sender[0]} <{m.sender[1]}> wrote:\n{lines}"


def _still(data: bytes) -> bytes:
    """The same zip file without the time of its making, so that every build gives the same bytes."""
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            info = zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            new.writestr(info, old.read(name))
    return out.getvalue()


def book(name: str, *tabs) -> tuple[str, str, bytes]:
    """An Excel file; a tab is a list of rows, or (tab name, rows)."""
    made = [sheet(*t) if isinstance(t, tuple) else sheet(f"Sheet{i}", t) for i, t in enumerate(tabs, 1)]
    return name, "xlsx", _still(xlsx(*made))


def csv_file(name: str, rows: list) -> tuple[str, str, bytes]:
    def cell(v):
        s = "" if v is None else v.isoformat() if isinstance(v, date) else str(v)
        return '"' + s.replace('"', '""') + '"' if "," in s or '"' in s else s
    return name, "csv", ("\r\n".join(",".join(cell(v) for v in r) for r in rows) + "\r\n").encode()


def text_file(name: str, text: str) -> tuple[str, str, bytes]:
    return name, "txt", text.strip("\n").encode()


def pdf(name: str, *lines: str) -> tuple[str, str, bytes]:
    """A one-page PDF with a text layer (plain ASCII)."""
    safe = [x.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for x in lines]
    return name, "pdf", format_files.mixed_pdf([") Tj 0 -16 Td (".join(safe)])


def word(name: str, *paras: str) -> tuple[str, str, bytes]:
    xml = "".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paras)
    return name, "docx", _still(format_files.make_docx(xml))


def damaged(name: str, seed: int) -> tuple[str, str, bytes]:
    """A file that no program can open: only noise behind the right file name."""
    return name, name.rsplit(".", 1)[1], random.Random(seed).randbytes(2600)


def d(s: str) -> date:
    return date.fromisoformat(s)


def money(x: float) -> str:
    return f"{x:,.2f}"


def nice(day: str | date) -> str:
    """"2025-06-03" -> "3 June 2025"."""
    x = d(day) if isinstance(day, str) else day
    return f"{x.day} {x:%B} {x.year}"


def us(day: str | date) -> str:
    x = d(day) if isinstance(day, str) else day
    return f"{x:%B} {x.day}, {x.year}"


def days(start: str, end: str, n: int, rng: random.Random) -> list[str]:
    """n working moments between two days, in order."""
    a, span = d(start), (d(end) - d(start)).days
    out = []
    for _ in range(n):
        x = a + timedelta(days=rng.randint(0, span))
        while x.weekday() == 6:
            x = a + timedelta(days=rng.randint(0, span))
        out.append(f"{x.isoformat()} {rng.randint(7, 18):02d}:{rng.randint(0, 59):02d}")
    return sorted(out)


def fill(box: Box, seed: int, start: str, end: str, n: int, kinds: list) -> None:
    """n everyday emails which have nothing to do with the facts. A kind: (sender or None for the owner, [subjects],
    [openings], [middles], sign-off[, to]); {a} {b} in the texts are taken from the words given as a dict at its end."""
    rng = random.Random(seed)
    seen = {}
    for when in days(start, end, n, rng):
        sender, subjects, first, second, sign, *more = rng.choice(kinds)
        words = next((x for x in more if isinstance(x, dict)), {})
        to = next((x for x in more if isinstance(x, list)), None)
        w = {k: rng.choice(v) for k, v in words.items()}
        subj = rng.choice(subjects).format(**w)
        body = "\n\n".join(x for x in (rng.choice(first).format(**w), rng.choice(second).format(**w), sign) if x)
        old = seen.get(subj)
        if old is not None and rng.random() < 0.5:
            box.mail(when, sender or box.owner, f"RE: {subj}", body, to=to, thread=old)
        else:
            seen[subj] = box.mail(when, sender or box.owner, subj, body, to=to).thread


def talk(box: Box, first: Msg, people: dict, lines: list[str], slots: list[str], *, quote_every: int = 5) -> list[Msg]:
    """Goes on with a thread: one short everyday message per time slot, in the order of the lines (so that answers come
    after questions). A line is "M|text": people["M"] says it."""
    assert len(slots) <= len(lines), f"{len(slots)} messages, {len(lines)} lines"
    out, last = [], first
    for i, (when, line) in enumerate(zip(slots, lines)):
        key, body = line.split("|", 1)
        who = people[key]
        last = box.reply(last, when, who, f"{body}\n\n{who[0].split()[0]}", to=[p for p in people.values() if p != who],
                         quote=">" if i % quote_every == quote_every - 1 and len(last.body) < 900 else "")
        out.append(last)
    return out


# ================================================================================================ 1. a dental practice
MARISOL = ("Marisol Etcheverry", "marisol@larkspurdental.test")
VORHEES = ("Dr. Anselm Vorhees", "anselm@larkspurdental.test")
DUNMORE = ("Dr. Keiko Dunmore", "keiko@larkspurdental.test")
PIP = ("Pip Osgood", "pip@larkspurdental.test")
TOBIAS = ("Tobias Renn", "frontdesk@larkspurdental.test")
PELLWORTH = ("Gwen Adair", "billing@pellworth.test")
CASTREL = ("Castrel Dental Lab", "accounts@castrel-lab.test")
MERIDELL = ("Latoya Prentiss", "claims@meridell.test")
AIRDYNE = ("Rafe Colquhoun", "service@airdyne.test")
LARKSPUR_ALL = [VORHEES, DUNMORE, PIP, TOBIAS]

# number, invoice date, day it was emailed, amount, what
PELL_INV = [("PD-2281", "2025-01-28", "2025-02-03", 412.60, "Nitrile gloves, 20 boxes"),
            ("PD-2289", "2025-02-26", "2025-03-04", 958.00, "Composite refill kit"),
            ("PD-2298", "2025-03-31", "2025-04-02", 640.00, "Impression trays and alginate"),
            ("PD-2307", "2025-05-06", "2025-05-08", 1284.50, "Curing light and tips"),
            ("PD-2316", "2025-06-30", "2025-07-02", 733.25, "Burs, assorted, and suction tips"),
            ("PD-2324", "2025-08-12", "2025-08-13", 289.90, "Prophy paste and cups")]
PELL_REVISED = ("PD-2307", "2025-05-14", 1148.50)
PELL_CREDIT = ("CN-118", "PD-2298", "2025-04-15", 96.00)
PELL_PAID = [("PD-2281", "2025-02-20", 412.60), ("PD-2289", "2025-04-22", 958.00), ("PD-2298", "2025-04-30", 544.00),
             ("PD-2307", "2025-06-05", 1148.50), ("PD-2316", "2025-08-01", 400.00)]

BAL_HEAD = ["Account", "Patient", "Balance", "Last visit", "Status"]
# account, patient, balance in the June list, balance in the August list (None: not in that list), last visit, status Aug
BALANCES = [("00418", "Nora Bexley", 512.00, 412.00, "2025-05-22", "Plan"), ("00973", "Nora Bexley", 45.00, 90.00, "2025-07-11", "Open"),
            ("00127", "Gideon Marsh", 310.50, 310.50, "2025-02-14", "Overdue"), ("00203", "Lucille Tran", 88.00, None, "2025-04-02", ""),
            ("00266", "Orson Pike", 140.00, 365.00, "2025-07-21", "Open"), ("00301", "Yasmin Calloway", 720.25, 520.25, "2025-06-10", "Plan"),
            ("00344", "Bertram Lund", 64.00, 64.00, "2025-01-30", "Overdue"), ("00359", "Celeste Amaro", None, 275.00, "2025-07-15", "Open"),
            ("00402", "Franklin Osei", 199.99, 199.99, "2025-03-19", "Overdue"), ("00455", "Harriet Quill", 430.00, 480.00, "2025-07-02", "Open"),
            ("00508", "Ivo Petrakis", 25.00, None, "2025-05-05", ""), ("00531", "Jolene Whitaker", 305.00, 295.00, "2025-06-25", "Plan"),
            ("00577", "Kasper Nyland", None, 1040.00, "2025-07-28", "Open"), ("00612", "Lorna Fitch", 77.40, 77.40, "2025-02-27", "Overdue"),
            ("00648", "Mateo Brandl", 150.00, None, "2025-04-24", ""), ("00690", "Odile Sorrell", 260.00, 300.00, "2025-07-08", "Open")]

CLAIM_HEAD = ["Claim No", "Patient", "Submitted", "Billed", "Paid", "Status"]
CLAIMS = [("0000418220901", "Gideon Marsh", "2025-04-03", 420.00, 336.00, "Approved"), ("0000418220917", "Harriet Quill", "2025-04-07", 1180.00, 0.00, "Denied"),
          ("0000418220925", "Yasmin Calloway", "2025-04-15", 960.00, 480.00, "Approved"), ("0000418220933", "Bertram Lund", "2025-04-22", 145.00, 116.00, "Approved"),
          ("0000418220941", "Franklin Osei", "2025-04-29", 310.00, 0.00, "Denied"), ("0000418220958", "Lorna Fitch", "2025-05-06", 85.00, 68.00, "Approved"),
          ("0000418220966", "Jolene Whitaker", "2025-05-13", 640.00, 320.00, "Approved"), ("0000418220973", "Orson Pike", "2025-05-20", 390.00, 0.00, "Denied"),
          ("0000418220981", "Odile Sorrell", "2025-05-27", 275.00, 220.00, "Approved"), ("0000418220999", "Mateo Brandl", "2025-06-03", 150.00, 0.00, "Pending"),
          ("0000418221006", "Lucille Tran", "2025-06-10", 520.00, 0.00, "Denied"), ("0000418221014", "Celeste Amaro", "2025-06-17", 205.00, 164.00, "Approved"),
          ("0000418221022", "Kasper Nyland", "2025-06-24", 1340.00, 0.00, "Pending")]
CLAIM_OVERTURNED = ("0000418220973", 312.00, "2025-08-19")

# month -> [(case, work, amount)]; June was sent twice, the second time with two amounts put right
CASTREL_ST = {"2025-04": [("C-7101", "Crown, zirconia", 189.00), ("C-7104", "Night guard", 74.00), ("C-7109", "Crown, zirconia", 189.00), ("C-7112", "Partial denture", 310.00)],
              "2025-05": [("C-7120", "Crown, porcelain", 164.00), ("C-7123", "Night guard", 74.00), ("C-7125", "Bridge, 3 units", 486.00), ("C-7131", "Crown, zirconia", 189.00), ("C-7133", "Repair", 38.50)],
              "2025-06": [("C-7140", "Crown, zirconia", 189.00), ("C-7142", "Night guard", 74.00), ("C-7147", "Partial denture", 310.00), ("C-7151", "Crown, porcelain", 164.00), ("C-7156", "Repair", 38.50)],
              "2025-07": [("C-7163", "Bridge, 3 units", 486.00), ("C-7168", "Crown, zirconia", 189.00), ("C-7170", "Repair", 38.50)]}
CASTREL_JUNE_WRONG = {"C-7147": 410.00, "C-7156": 83.50}

LEAVE = [("Osgood, Philippa", "2025-02-17", "2025-02-21", 5, "Approved"), ("Renn, Tobias", "2025-03-10", "2025-03-12", 3, "Approved"),
         ("Osgood, Philippa", "2025-05-02", "2025-05-02", 1, "Approved"), ("Dunmore, Keiko", "2025-04-14", "2025-04-25", 10, "Approved"),
         ("Osgood, Philippa", "2025-06-09", "2025-06-10", 2, "Refused"), ("Renn, Tobias", "2025-07-21", "2025-08-01", 10, "Approved"),
         ("Osgood, Philippa", "2025-08-18", "2025-08-22", 5, "Approved"), ("Etcheverry, Marisol", "2025-09-08", "2025-09-12", 5, "Approved")]

# patients who wrote about an appointment: day, name, what they did (cancel / move / keep = took a cancellation back)
APPTS = [("2025-06-04", "Bertram Lund", "cancel"), ("2025-06-12", "Lucille Tran", "move"), ("2025-06-26", "Gideon Marsh", "cancel"),
         ("2025-07-01", "Ivo Petrakis", "cancel"), ("2025-07-03", "Franklin Osei", "move"), ("2025-07-07", "Lorna Fitch", "cancel"),
         ("2025-07-08", "Lorna Fitch", "again"), ("2025-07-10", "Jolene Whitaker", "cancel"), ("2025-07-14", "Mateo Brandl", "cancel"),
         ("2025-07-15", "Mateo Brandl", "keep"), ("2025-07-17", "Yasmin Calloway", "move"), ("2025-07-22", "Gideon Marsh", "cancel"),
         ("2025-07-29", "Odile Sorrell", "cancel"), ("2025-08-05", "Harriet Quill", "cancel"), ("2025-08-12", "Orson Pike", "move")]


def _addr(name: str, domain: str) -> tuple[str, str]:
    return name, ".".join(name.lower().replace("'", "").split()) + "@" + domain


def world_dental(path, index: bool = True) -> Path:
    """Supplier invoices with a revision, a credit note and reminders; two lists of balances; claims; a lab; leave."""
    b = Box(path, MARISOL)
    desc = {n: w for n, *_x, w in PELL_INV}

    def pell_file(no, dated, amount, tag=""):
        return pdf(f"{no}{tag}.pdf", "PELLWORTH DENTAL SUPPLY", f"Invoice {no}{tag.replace('_', ' ')}", f"Invoice date: {us(dated)}",
                   "Bill to: Larkspur Dental", f"{desc[no]}", f"Total due: ${money(amount)}", "Terms: 30 days net")
    inv = {}
    for no, dated, sent, amount, what in PELL_INV:
        inv[no] = b.mail(f"{sent} 08:40", PELLWORTH, f"Invoice {no}", f"Hi Marisol,\n\nPlease find invoice {no} attached ({what.lower()}). "
                         f"Terms are 30 days as always.\n\nGwen Adair\nAccounts, Pellworth Dental Supply", [pell_file(no, dated, amount)])
    b.reply(inv["PD-2307"], "2025-05-12 09:05", MARISOL, "Gwen, the curing light came at the show price, you promised me $136 off. Can you look?\n\nMarisol")
    b.reply(inv["PD-2307"], "2025-05-14 15:20", PELLWORTH, "Marisol, you are right, sorry. Attached is the corrected invoice. It cancels and replaces the one of "
            "8 May, please throw that one away.\n\nGwen", [pell_file("PD-2307", "2025-05-14", PELL_REVISED[2], "_revised")])
    b.reply(inv["PD-2298"], "2025-04-08 11:15", MARISOL, "Two cartons of trays arrived crushed. Photos to follow if you need them. Can we get a credit?")
    b.reply(inv["PD-2298"], "2025-04-15 10:30", PELLWORTH, "Credit note CN-118 attached for the crushed trays, $96.00, to set against PD-2298.\n\nGwen",
            [pdf("CN-118.pdf", "PELLWORTH DENTAL SUPPLY", "Credit note CN-118", "Date: April 15, 2025", "Against invoice PD-2298", "Credit: $96.00")], quote=">")
    for no, day in (("PD-2289", "2025-04-03"), ("PD-2289", "2025-04-17"), ("PD-2316", "2025-08-04"), ("PD-2316", "2025-08-18"), ("PD-2316", "2025-09-01")):
        b.mail(f"{day} 08:15", PELLWORTH, f"Reminder: invoice {no}", f"Hi Marisol,\n\nJust a nudge, {no} is past its terms. I attach it again for your convenience.\n\nGwen",
               inv[no].files, thread=inv[no].thread)
    for no, day, amount in PELL_PAID:
        part = " as a first part, the rest follows when the new fiscal quarter starts" if no == "PD-2316" else \
            " (invoice less credit note CN-118)" if no == "PD-2298" else ""
        b.mail(f"{day} 16:10", MARISOL, f"Payment for {no}", f"Hi Gwen,\n\nWe sent ${money(amount)} for {no} today by bank transfer{part}.\n\nMarisol Etcheverry\nPractice Manager, Larkspur Dental",
               to=[PELLWORTH], thread=inv[no].thread)

    def bal(col):
        got = [r for r in BALANCES if r[col] is not None]
        rows = [[r[0], r[1], r[col], d(r[4]) if r[4] <= ("2025-06-03" if col == 2 else "2025-08-01") else d("2025-05-19"),
                 r[5] if col == 3 else ("Overdue" if r[2] > 300 else "Open")] for r in got]
        return [BAL_HEAD, *rows, ["", "TOTAL", round(sum(r[2] for r in rows), 2), None, None]]
    b.mail("2025-06-03 12:10", TOBIAS, "Patient balances", "Hi, the list of what patients owe us as of today is attached.\n\nTobias", [book("Patient balances.xlsx", ("Balances", bal(2)))])
    b.mail("2025-08-01 12:20", TOBIAS, "Patient balances - August", "New list attached, the one from June is out of date now.\n\nTobias", [book("Patient balances.xlsx", ("Balances", bal(3)))])
    b.mail("2025-06-19 13:00", PIP, "Team lunch money", "So far these have paid into the kitty for Keiko's leaving-do... just kidding, her birthday.\n\nPip", to=[MARISOL, TOBIAS],
           files=[book("Lunch kitty.xlsx", [["Name", "Balance", "Status"], ["Tobias Renn", 15, "Open"], ["Gideon Marsh (courier)", 5, "Paid"], ["Nora B.", 20, "Open"], ["TOTAL", 40, ""]])])

    rows = [[c, p, d(s), bl, pd, st] for c, p, s, bl, pd, st in CLAIMS]
    total = ["TOTAL", None, None, sum(r[3] for r in rows), sum(r[4] for r in rows), None]
    cl = b.mail("2025-07-09 09:30", MERIDELL, "Larkspur Dental - Q2 claims summary", "Dear Ms Etcheverry,\n\nAttached is the summary of the claims you submitted in the second quarter.\n\n"
                "Latoya Prentiss\nProvider Relations, Meridell Insurance", [book("Q2 claims.xlsx", ("Claims", [CLAIM_HEAD, *rows, total]))])
    b.reply(cl, "2025-07-10 10:00", MARISOL, "Thank you. We will appeal 0000418220973 (Orson Pike), the x-rays were sent with it on day one.\n\nMarisol")
    b.reply(cl, "2025-08-19 14:45", MERIDELL, "Dear Ms Etcheverry,\n\nYour appeal for claim 0000418220973 has been accepted. The denial is overturned and $312.00 will be paid on this claim. "
            "All other decisions stand.\n\nLatoya Prentiss", quote="o")

    for month, cases in CASTREL_ST.items():
        def st(wrong):
            body = [[c, w, wrong.get(c, a)] for c, w, a in cases]
            crowns = sum(r[2] for r in body if r[1].startswith("Crown"))
            return [["Case", "Work", "Amount"], *body, ["Subtotal crowns", "", crowns], ["Subtotal other", "", sum(r[2] for r in body) - crowns], ["Grand total", "", sum(r[2] for r in body)]]
        name, label = f"Castrel statement {d(month + '-01'):%B}.xlsx", f"{d(month + '-01'):%B %Y}"
        nxt = d(month + "-28") + timedelta(days=7)
        first = b.mail(f"{nxt} 07:30", CASTREL, f"Statement {label}", "Dear customer,\n\nplease find your monthly statement attached.\n\nCastrel Dental Lab",
                       [book(name, ("Statement", st(CASTREL_JUNE_WRONG if month == "2025-06" else {})))])
        if month == "2025-06":
            b.reply(first, "2025-07-08 09:40", MARISOL, "C-7147 is a partial at $310 and the repair was $38.50, not $83.50. Please check.\n\nMarisol")
            b.reply(first, "2025-07-11 08:05", CASTREL, "Dear customer,\n\nwith apologies, the corrected June statement is attached. Please ignore the first one.\n\nCastrel Dental Lab", [book(name, ("Statement", st({})))])

    leave = [["Name", "From", "To", "Days", "Status"], *[[n, d(a), d(z), k, s] for n, a, z, k, s in LEAVE]]
    b.mail("2025-06-30 17:00", MARISOL, "Leave planner 2025", "All, the planner for the year as it stands is attached. Shout if something is off.\n\nMarisol", [book("Leave planner.xlsx", ("Leave", leave))], to=LARKSPUR_ALL)
    b.mail("2025-08-11 08:20", PIP, "August week off", "Hi Marisol,\n\nmy sister's visit fell through, so I don't need the week of 18 August after all. Please take it off the planner, I'll be in.\n\nPip")
    b.mail("2025-08-11 09:00", MARISOL, "RE: August week off", "Done, and thanks for telling me early. You are on the rota that week.\n\nMarisol", to=[PIP])

    rng = random.Random(11)
    text = {"cancel": ["I need to cancel my appointment on {day}. I'll call when I know my new work schedule.", "Please cancel my visit on {day}, I won't be able to make it.",
                       "Sorry, something came up. Can you take me off the book for {day}? No need for a new date yet."],
            "move": ["Could we move my appointment on {day} to the week after? Any morning is fine.", "I can't do {day}, but I still want to come. Do you have something the following Tuesday?"],
            "again": ["Just checking you got my note about cancelling {day}. Please confirm."], "keep": ["Forget my last email, I can make it on {day} after all! Please keep my slot if it's still free."]}
    slot = {}
    for day, who, what in APPTS:
        at = d(day) + timedelta(days=rng.randint(3, 6))
        while at.weekday() > 4:
            at += timedelta(days=1)
        when = slot.setdefault((who, day[:7]), nice(at))
        subj = {"cancel": rng.choice(["Appointment", "My visit", "Can't come"]), "move": rng.choice(["Appointment", "Different day?"]), "again": "Did you get my message?", "keep": "Keeping my appointment"}[what]
        b.mail(f"{day} {rng.randint(8, 17):02d}:{rng.randint(0, 59):02d}", _addr(who, "mailhaven.example"), subj, f"Hello,\n\n{rng.choice(text[what]).format(day=when)}\n\nThank you,\n{who}",
               to=[TOBIAS, MARISOL])

    c = b.mail("2025-06-06 08:05", TOBIAS, "Chair 3 compressor", "The compressor on chair 3 is dead again. It hums and then trips the breaker. I moved the morning patients to chair 1.\n\nTobias", to=[MARISOL, DUNMORE])
    c = b.reply(c, "2025-06-06 08:40", MARISOL, "Rafe, can somebody from Airdyne look at our chair 3 compressor? It trips the breaker as soon as it starts.\n\nMarisol", to=[AIRDYNE, TOBIAS])
    c = b.reply(c, "2025-06-06 13:15", AIRDYNE, "Hi Marisol, no problem. I will be with you on Thursday 12 June before noon and it will be running the same day, promised.\n\nRafe Colquhoun\nAirdyne Service", quote=">")
    c = b.reply(c, "2025-06-12 16:30", MARISOL, "Rafe, we waited all day and nobody came or called. Dr. Dunmore had to send four people home. When is it going to be fixed?\n\nMarisol", to=[AIRDYNE])
    c = b.reply(c, "2025-06-13 09:10", AIRDYNE, "Very sorry, van trouble. I can do Tuesday 17 June, first thing.\n\nRafe")
    c = b.reply(c, "2025-06-17 11:45", TOBIAS, "Rafe was here at 8. He brought the wrong start capacitor, so it is still down. He has ordered the right one.\n\nTobias", to=[MARISOL, DUNMORE])
    c = b.reply(c, "2025-06-18 08:30", DUNMORE, "I have two crown preps on Friday. Chair 2 then?\n\nKeiko", to=[MARISOL, TOBIAS])
    c = b.reply(c, "2025-06-18 08:52", MARISOL, "Yes, chair 2 is yours on Friday.\n\nMarisol", to=[DUNMORE, TOBIAS])
    c = b.reply(c, "2025-06-24 15:05", TOBIAS, "Good news: Ines Halloran from Airdyne fitted the capacitor and a new pressure switch this afternoon and chair 3 is running again. She let it run for an hour, no trips.\n\nTobias", to=[MARISOL, DUNMORE, VORHEES])
    c = b.reply(c, "2025-06-25 09:00", VORHEES, "At last. Marisol, please ask them for something off the bill.\n\nAnselm", to=[MARISOL])
    c = b.reply(c, "2025-06-30 10:20", AIRDYNE, "Marisol, we will not charge the call-out for the 17th. The invoice will only have the parts and Ines's two hours.\n\nRafe", quote="o")
    b.mail("2025-07-04 07:55", AIRDYNE, "Airdyne invoice 88213", "Hi Marisol,\n\nchair 3: capacitor $41.00, pressure switch $67.50, labour 2 hours at $95 per hour. Total $298.50, due in 14 days. No PDF this time, our system is down.\n\nRafe")

    b.mail("2025-07-24 10:40", ("Desmond Achterberg", "desmond@steriserve.test"), "Autoclave test 24 July", "Hello Marisol,\n\nthe full report of today's spore test and the temperature log are in the attached file. Please read page 2 before you use the big autoclave again.\n\nDesmond Achterberg\nSteriServe",
           [damaged("Autoclave report.pdf", 101)])
    b.mail("2025-09-03 11:00", VORHEES, "Radiation certificate", "Marisol, the inspector will bring the new radiation certificate by post next week, so nothing to attach yet. Please make sure it goes on the wall by reception.\n\nAnselm")
    b.mail("2025-09-15 09:20", DUNMORE, "New hygienist", "I spoke with Verity Sandoval on Friday. She would take 4 days a week at $52 an hour, the other one, Colm Brady, asks $49 but only 3 days. I would go for Verity, she has done perio for six years. Can you make her the offer for 1 November?\n\nKeiko", to=[MARISOL, VORHEES])
    b.mail("2025-09-16 08:10", VORHEES, "RE: New hygienist", "Agreed, Verity. But 13 October please, not November, Pip is drowning.\n\nAnselm", to=[MARISOL, DUNMORE])
    b.mail("2025-09-19 14:00", MARISOL, "RE: New hygienist", "Offer is out and Verity has said yes. She starts on 13 October, 4 days a week, $52 per hour.\n\nMarisol", to=[VORHEES, DUNMORE, PIP])

    fill(b, 12, "2025-01-06", "2025-10-01", 78, [
        (TOBIAS, ["Phones", "Waiting room", "Front desk supplies", "Late start on {a}", "Parking"], ["Morning all,", "Hi Marisol,"],
         ["the phones were down for ten minutes at lunch, all good again.", "we are out of {b}, can you order some?", "somebody parked in the ambulance bay again, I left a note.", "I will be 20 minutes late on {a}, Pip opens up."],
         "Tobias", {"a": ["Monday", "Tuesday", "Friday"], "b": ["coffee pods", "printer paper", "sick notes", "kids' stickers"]}),
        (("Molar Weekly", "news@molarweekly.test"), ["Molar Weekly: {a}", "This week: {a}"], ["Dear reader,"], ["our lead story is about {a}. Also inside: five tips for a calmer waiting room, and a quiz.", "read what 300 practices told us about {a}."],
         "You get this because you subscribed. Unsubscribe any time.", {"a": ["whitening myths", "digital impressions", "nervous patients", "gum health", "recall letters", "hiring in small towns"]}),
        (("Brightline Uniforms", "offers@brightline.test"), ["{a} off scrubs this week", "New colours: {b}"], ["Hello Larkspur Dental,"], ["our {b} scrubs are here and {a} cheaper until Sunday.", "order five, get one free. Ends soon."], "Brightline Uniforms",
         {"a": ["10%", "15%", "20%"], "b": ["sage", "navy", "plum"]}),
        (DUNMORE, ["Schedule {a}", "Sterilisation room", "Journal club"], ["Hi both,", "Marisol,"], ["can we block an hour on {a} for the journal club?", "the label printer in the sterilisation room jams again.", "I swapped my {a} afternoon with Anselm, please change the book."], "Keiko",
         {"a": ["Monday", "Wednesday", "Thursday"]}),
        (None, ["Staff meeting {a}", "Rota week {b}", "Deep clean"], ["Hi all,"], ["staff meeting on {a} at 12:30 in the kitchen, sandwiches on us.", "the rota for week {b} hangs in the kitchen. Tell me by Friday if you want to swap.", "the cleaners do the floors on {a} night, please leave nothing on the ground."],
         "Marisol Etcheverry\nPractice Manager", LARKSPUR_ALL, {"a": ["Tuesday", "Wednesday", "Thursday"], "b": ["12", "19", "23", "31", "38"]}),
        (("County Water", "notices@countywater.test"), ["Planned maintenance {a}", "Your water report"], ["Dear customer,"], ["there will be low pressure on {a} between 6 and 7 in the morning.", "your yearly water quality report is ready on our website."], "County Water", {"a": ["12 March", "2 May", "9 September"]})])
    return b.build(index)


# ================================================================================================ 2. a property manager
CALLUM = ("Callum Ferris", "callum@harrowlettings.test")
ODETTE = ("Odette Marsh", "accounts@harrowlettings.test")
PENNINGTON = ("Aldous Pennington", "a.pennington@pennington-estates.test")
MIRIAM = ("Miriam Falk", "miriam.falk@postbox.example")
ORDE = ("Hamish Orde", "hamish@drywellsurveys.test")
TOLLAND = ("Tolland Plumbing", "jobs@tollandplumbing.test")
COPE = ("Winston Cope", "office@copeandsons.test")
BRIGHTWELL = ("Saskia Brightwell", "saskia@brightwellelectrics.test")

ROLL_HEAD = ["Unit", "Tenant", "Rent", "Per", "Deposit", "Start", "End", "Status"]
ROLL_JAN = [("1A", "Agnes Tully", 895, "month", 895, "2023-03-01", "2026-02-28", "Let"), ("1B", "Dmitri Sava", 910, "month", 910, "2024-06-15", "2025-06-14", "Let"),
            ("2A", "James Okoro", 1050, "month", 1050, "2024-02-01", "2026-01-31", "Let"), ("2B", "Priya Raman", 1025, "month", 1025, "2024-09-01", "2025-08-31", "Let"),
            ("2C", "Hollis & Wren (shop)", 14400, "year", 3600, "2022-04-01", "2027-03-31", "Let"), ("3A", "Beatriz Lemos", 980, "month", 980, "2023-11-01", "2025-10-31", "Let"),
            ("3B", "Connor Tighe", 975, "month", 975, "2023-07-01", "2025-06-30", "Let"), ("3C", "Miriam Falk", 1010, "month", 1010, "2024-04-01", "2026-03-31", "Let"),
            ("4A", "", 940, "month", None, None, None, "Vacant"), ("4B", "Sunniva Dahl", 1150, "month", 1150, "2024-11-01", "2025-10-31", "Let"),
            ("5A", "Leon Achebe", 1120, "month", 1120, "2024-08-01", "2026-07-31", "Let"), ("5B", "Oksana Hrytsko", 1095, "month", 1095, "2024-05-01", "2026-04-30", "Let"),
            ("6A", "Rupert Vane", 310, "week", 1240, "2024-12-01", "2025-11-30", "Let"), ("6D", "Lionel Prewitt", 1060, "month", 1060, "2022-09-01", "2025-08-31", "Let"),
            ("7A", "Grace Adebayo", 1200, "month", 1200, "2024-03-01", "2026-02-28", "Let"), ("7C", "James Okoro", 1260, "month", 1260, "2024-10-01", "2025-09-30", "Let"),
            ("8A", "Tomasz Wilk", 1185, "month", 1185, "2023-05-01", "2025-04-30", "Let"), ("8B", "Fern Castellane", 1175, "month", 1175, "2024-07-01", "2026-06-30", "Let"),
            ("9A", "Ismail Barzani", 1240, "month", 1240, "2024-01-01", "2025-12-31", "Let"), ("9B", "Yvette Soames", 1215, "month", 1215, "2023-10-01", "2025-09-30", "Let")]
# what is different in the September list: unit -> the whole new row
ROLL_CHANGED = {"1B": ("1B", "Dmitri Sava", 940, "month", 910, "2024-06-15", "2026-06-14", "Let"), "2B": ("2B", "Priya Raman", 1060, "month", 1025, "2024-09-01", "2026-08-31", "Let"),
                "3B": ("3B", "Noor Halloway", 1030, "month", 1030, "2025-07-15", "2026-07-14", "Let"), "4A": ("4A", "Wilbur Thackeray", 960, "month", 960, "2025-05-01", "2026-04-30", "Let"),
                "4B": ("4B", "Sunniva Dahl", 1150, "month", None, "2024-11-01", "2026-10-31", "Let"), "6D": ("6D", "", 1080, "month", None, None, None, "Vacant"),
                "7C": ("7C", "James Okoro", 1290, "month", 1260, "2024-10-01", "2026-09-30", "Let"), "8A": ("8A", "Tomasz Wilk", 1215, "month", 1185, "2023-05-01", "2027-04-30", "Let"),
                "9B": ("9B", "Yvette Soames", 1240, "month", 1215, "2023-10-01", "2026-09-30", "Notice given")}
ROLL_SEP = [ROLL_CHANGED.get(r[0], r) for r in ROLL_JAN]

# the arrears list of each month: unit -> amount
ARREARS = {"2025-06": {"5A": 560, "8B": 1175, "1B": 120}, "2025-07": {"5A": 1120, "8B": 400, "3A": 980}, "2025-08": {"5A": 1680, "3A": 490},
           "2025-09": {"5A": 1680, "9A": 1240, "4A": 960}, "2025-10": {"5A": 860, "9A": 1240, "2A": 350}, "2025-11": {"5A": 300, "2A": 700, "7C": 1290, "1A": 95}}

JOB_HEAD = ["Ref", "Unit", "Issue", "Raised", "Closed", "Contractor", "Cost", "Status"]
JOBS = [("M-301", "2B", "Leaking kitchen tap", "2025-02-11", "2025-02-14", "Tolland Plumbing", 120.00, "Closed"), ("M-302", "5A", "Toilet will not flush", "2025-02-12", "2025-02-14", "Tolland Plumbing", 85.00, "Closed"),
        ("M-303", "9A", "Boiler pressure", "2025-02-13", "2025-02-20", "Tolland Plumbing", 240.00, "Closed"), ("M-304", "3C", "Damp on bedroom wall", "2025-02-17", "2025-05-16", "Cope & Sons", 1980.00, "Closed"),
        ("M-307", "7A", "No light in hall", "2025-03-19", "2025-03-21", "Brightwell Electrics", 95.00, "Closed"), ("M-311", "1A", "Oven trips the fuse", "2025-04-08", "2025-04-10", "Brightwell Electrics", 160.00, "Closed"),
        ("M-315", "8A", "Radiator cold", "2025-05-06", "2025-05-09", "Tolland Plumbing", 110.00, "Closed"), ("M-318", "3B", "Broken blind", "2025-07-02", "2025-07-08", "Cope & Sons", 65.00, "Closed"),
        ("M-322", "6D", "Repaint before letting", "2025-09-04", None, "Cope & Sons", None, "Open"), ("M-325", "9A", "Boiler pressure again", "2025-09-22", "2025-09-25", "Tolland Plumbing", 310.00, "Closed"),
        ("M-327", "2A", "Front door lock", "2025-10-01", None, "Cope & Sons", None, "Open"), ("M-329", "5B", "Extractor fan dead", "2025-10-06", None, "Brightwell Electrics", None, "Open"),
        ("M-330", "8B", "Shower drain slow", "2025-10-07", None, "Tolland Plumbing", None, "Open")]

# who asked about which flat: day, name, flat, (second mail?)
ASKED = [("2025-09-10", "Clement Rowe", "6D"), ("2025-09-10", "Imogen Tait", "6D"), ("2025-09-11", "Bashir Nouri", "6D"), ("2025-09-12", "Imogen Tait", "6D"), ("2025-09-13", "Delphine Orr", "6D"),
         ("2025-09-15", "Esme Vandeleur", "6D"), ("2025-09-16", "Jasper Coyle", "9B"), ("2025-09-17", "Tilda Moreno", "6D"), ("2025-09-18", "Clement Rowe", "6D"), ("2025-09-22", "Anton Birch", "9B"),
         ("2025-09-24", "Marguerite Sloan", "6D"), ("2025-10-02", "Owen Fairley", "6D"), ("2025-10-06", "Rosalind Keep", "9B")]

DAMP_TALK = ["M|The patch by the window is bigger than last week, I measured it.", "M|I have moved the bed to the other wall for now.", "C|Thanks, I have passed it on.", "M|Could somebody bring a dehumidifier?",
             "C|The dehumidifier is on its way, please empty it twice a day.", "M|Is there any news? I work from this room.", "C|I will chase them today.", "M|The smell is worse after rain.", "C|Noted, thank you for the photos.",
             "C|Could you please keep the window open for an hour each morning?", "M|I do that already, every single day.", "C|Understood. I have added it to the file.", "P|My building insurance needs the dates, can you send them again?",
             "C|The dates are in my mail of last week.", "M|I am away on Friday, the neighbour has a key.", "C|Good, I will tell them to ring next door.", "M|Please do not let anyone paint over it before it is dry.", "C|Nobody will paint before the wall is dry.",
             "M|There is black mould behind the wardrobe now.", "C|Please send me a picture of that.", "M|I sent the picture as a text message, the email would not take it.", "C|I got the picture, thank you.",
             "M|How long does such a wall need to dry?", "C|I was told weeks rather than days.", "M|I really cannot sleep in there.", "C|I am sorry that this takes so long.", "C|Mr. Pennington, any objection if they start early in the morning?",
             "P|None from me.", "M|The meter you left here reads high near the ceiling, lower at the floor.", "C|That is useful, thank you.", "M|Somebody blocked the bins with ladders, by the way.", "C|I asked them to move the ladders.",
             "M|Will I get the electricity for the dehumidifier back?", "C|Keep the meter readings and we will settle that at the end.", "M|All right, I am writing them down.", "M|Please confirm that you got this.", "P|Please keep me copied in.",
             "M|The dehumidifier took four litres out of the room yesterday.", "C|Four litres! I will write that down for the file.", "M|A man rang the bell and wanted to look at the roof, was that yours?", "C|Yes, he only measured for the scaffold.", "M|Will the scaffold stand in front of my window?",
             "C|For a few days, I am afraid.", "M|Fine, if it helps.", "M|The wall feels a little less cold today.", "C|That is good to hear.", "M|My sister says I should wash the wall with vinegar.", "C|Please leave the wall alone until it has been measured again.", "M|All right, no vinegar.",
             "P|Is there anything I have to sign?", "C|Not at the moment, thank you.", "M|The scaffold is gone, the bins are free again.", "C|Good, thank you for telling me.", "M|The black spots do not grow any more.", "C|That sounds right. Please go on airing the room.", "M|I would like the wall in white again, no other colour.",
             "C|White it will be."]


def world_property(path, index: bool = True) -> Path:
    """Two rent rolls, rents per month, week and year, monthly arrears, jobs, a thread about damp of more than sixty emails."""
    b = Box(path, CALLUM)

    def roll(rows):
        return [ROLL_HEAD, *[[u, t or None, r, p, dep, d(s) if s else None, d(e) if e else None, st] for u, t, r, p, dep, s, e, st in rows]]
    b.mail("2025-01-10 09:00", ODETTE, "Rent roll January", "Callum, the rent roll as of today for Harrow Court is attached.\n\nOdette", [book("Rent roll.xlsx", ("Harrow Court", roll(ROLL_JAN)))])
    b.mail("2025-09-08 09:15", ODETTE, "Rent roll September", "Callum, new rent roll for Harrow Court attached, with all renewals of the summer.\n\nOdette", [book("Rent roll.xlsx", ("Harrow Court", roll(ROLL_SEP)))])
    b.mail("2025-10-14 11:30", CALLUM, "Your rent from November", "Dear Sunniva,\n\nas we discussed on the phone, the rent for flat 4B goes from £1,150 to £1,225 a month from 1 November 2025. Everything else in the lease stays as it is.\n\nKind regards,\nCallum Ferris\nHarrow Lettings",
           to=[("Sunniva Dahl", "sunniva.dahl@postbox.example"), ODETTE])
    b.mail("2025-10-14 19:02", ("Sunniva Dahl", "sunniva.dahl@postbox.example"), "RE: Your rent from November", "Hi Callum,\n\nthat's fine, I will change my standing order.\n\nSunniva")

    names = {r[0]: r[1] for r in ROLL_SEP}
    names3b = {r[0]: r[1] for r in ROLL_JAN}
    for month, who in ARREARS.items():
        first = d(month + "-01")
        rows = [[names[u] or names3b[u], u, a, "Second letter" if a > 1000 else "Reminder sent"] for u, a in who.items()]
        b.mail(f"{month}-20 16:00", ODETTE, f"Arrears {first:%B}", f"Hi Callum, the arrears as of 20 {first:%B} are attached.\n\nOdette",
               [book(f"Arrears {first:%Y-%m}.xlsx", [["Name", "Unit", "Amount", "Status"], *rows, ["Total", None, sum(who.values()), None]])])
    b.mail("2025-11-25 10:10", ODETTE, "7C has paid", "Callum, James Okoro in 7C paid his full arrears this morning, £1,290. He had mixed up the sort code. The others on the November list are unchanged.\n\nOdette")
    b.mail("2025-11-05 09:40", CALLUM, "Boxing club subs", "Lads,\n\nsubs for the season, see the sheet. Leon, you owe me the most again!\n\nCallum", to=[("Leon Garrity", "leon.garrity@postbox.example"), ("Tom Wilkes", "tom.wilkes@postbox.example")],
           files=[book("Subs.xlsx", [["Name", "Amount", "Status"], ["Leon Garrity", 60, "Open"], ["Tom Wilkes", 25, "Open"], ["Callum Ferris", 25, "Paid"]])])

    b.mail("2025-02-24 08:30", TOLLAND, "3 invoices February", "Hello Callum,\n\nthree jobs done, three invoices:\n\nTP-611 flat 2B kitchen tap 120.00\nTP-612 flat 5A toilet 85.00\nTP-613 flat 9A boiler pressure 240.00\n\nAll dated 20 February 2025. Please pay within 14 days.\n\nTolland Plumbing")
    t2 = b.mail("2025-05-14 08:30", TOLLAND, "Invoice TP-640", "Hello Callum,\n\nTP-640 for flat 8A, radiator, 110.00, dated 12 May 2025.\n\nTolland Plumbing")
    b.forward(t2, "2025-05-14 09:10", CALLUM, "Odette, please pay.\n\nCallum", to=[ODETTE])
    t3 = b.mail("2025-09-29 08:45", TOLLAND, "Invoice TP-688", "Hello Callum,\n\nTP-688 for flat 9A, boiler again, new expansion vessel, 310.00, dated 26 September 2025. We also still wait for TP-640.\n\nTolland Plumbing")
    b.reply(t3, "2025-09-29 10:20", ODETTE, "TP-640 went out today, sorry, it sat in the wrong tray. TP-688 follows with the October run.\n\nOdette", to=[TOLLAND, CALLUM], quote=">")
    b.mail("2025-10-10 13:15", CALLUM, "Maintenance log", "Mr. Pennington, here is the log you asked for, all jobs since February.\n\nCallum Ferris", to=[PENNINGTON],
           files=[csv_file("maintenance_log.csv", [JOB_HEAD, *JOBS])])
    b.mail("2025-10-21 12:00", COPE, "Harrow Court 6D painted", "Callum, 6D is finished, two coats everywhere. That is M-322 for you. It comes to 640 pounds, the invoice is in the post.\n\nWinston Cope\nCope & Sons")

    t = b.mail("2025-07-03 10:00", CALLUM, "Your deposit for 3B", "Dear Connor,\n\nthank you for the keys. From your deposit of £975 we have to take £190 for cleaning and £65 for the broken blind. The rest goes to your account next week.\n\nCallum Ferris", to=[("Connor Tighe", "c.tighe@postbox.example")])
    t = b.reply(t, "2025-07-03 20:41", ("Connor Tighe", "c.tighe@postbox.example"), "190 for cleaning?? I had it done professionally, here is what it cost me: 90. The blind is fair enough.\n\nConnor", quote=">")
    t = b.reply(t, "2025-07-07 09:25", CALLUM, "Dear Connor,\n\nI looked at the photos again. The oven and the bath were not done, but I agree the rest was. We will take £140 for cleaning and not £190. The £65 for the blind stays.\n\nCallum", to=[("Connor Tighe", "c.tighe@postbox.example")])
    t = b.reply(t, "2025-07-07 12:12", ("Connor Tighe", "c.tighe@postbox.example"), "Ok, deal. Thanks for looking again.\n\nConnor")
    b.reply(t, "2025-07-10 15:30", ODETTE, "Dear Mr. Tighe,\n\nwe have sent you the rest of your deposit today.\n\nOdette Marsh", to=[("Connor Tighe", "c.tighe@postbox.example"), CALLUM])

    ask = random.Random(21)
    for i, (day, who, flat) in enumerate(ASKED):
        again = any(x[1] == who and x[0] < day for x in ASKED)
        body = (f"Hello again, is {flat} still free? I have not heard back and could come any evening." if again else
                ask.choice([f"Hello,\n\nI saw flat {flat} on your page. Is it still available and could I see it this week?", f"Hi, I'm interested in {flat} at Harrow Court. When could I have a look?",
                            f"Good morning,\n\nmy partner and I are looking for a two-bedroom flat and {flat} looks right for us. Are pets allowed?"]))
        b.mail(f"{day} {8 + i % 11:02d}:{(i * 13) % 60:02d}", _addr(who, "postbox.example"), ask.choice(["Flat at Harrow Court", f"Viewing {flat}", "Enquiry", "Is it still free?"]), f"{body}\n\n{who}")
    b.mail("2025-09-05 14:10", ("Ottoline Grey", "ottoline@greydrafting.test"), "Floor plan of 6D", "Hello Callum,\n\nthe floor plan with all measures is attached, so you can put it on your page.\n\nOttoline Grey", [damaged("Floor plan 6D.pdf", 201)])
    b.mail("2025-10-24 09:30", CALLUM, "6D is let", "Mr. Pennington,\n\n6D goes to Esme Vandeleur from 1 December 2025 at £1,080 a month, twelve months. Owen Fairley was second but he wanted a dog.\n\nCallum Ferris", to=[PENNINGTON, ODETTE])
    b.mail("2025-11-12 10:05", ("Ismail Barzani", "i.barzani@postbox.example"), "Gas certificate 9A", "Dear Callum,\n\nmy insurance asks for the gas safety certificate of the flat and until when it is valid. Can you send it to me?\n\nIsmail Barzani, 9A")
    b.mail("2025-11-12 11:50", CALLUM, "RE: Gas certificate 9A", "Dear Ismail,\n\nof course, I have to dig it out of the paper files. You will have it by next week.\n\nCallum Ferris", to=[("Ismail Barzani", "i.barzani@postbox.example")])

    # the thread about damp in 3C
    first = b.mail("2025-02-17 08:05", MIRIAM, "Damp in 3C", "Hello Callum,\n\nthere is a wet patch on the outside wall of my bedroom, about the size of a door. Can someone have a look?\n\nMiriam Falk, flat 3C")
    who = {"M": MIRIAM, "C": CALLUM, "P": PENNINGTON}
    rng = random.Random(22)
    talk(b, first, who, DAMP_TALK, days("2025-02-18", "2025-03-25", 24, rng))
    b.reply(first, "2025-02-19 10:00", CALLUM, "Dear Miriam,\n\nthis is most likely condensation from drying clothes indoors, we see that a lot in winter. Please air the room.\n\nCallum")
    b.reply(first, "2025-02-19 18:30", MIRIAM, "I don't dry clothes in the bedroom. It gets worse when it rains!\n\nMiriam", to=[CALLUM])
    b.reply(first, "2025-03-06 09:00", CALLUM, "I have asked Drywell Surveys to look at it. As a gesture we can take £100 off the rent for each month until it's sorted.\n\nCallum", to=[MIRIAM, PENNINGTON])
    b.reply(first, "2025-03-27 14:22", ORDE, "Dear all,\n\nI was in the flat and on the roof on Tuesday. It is not condensation. The joint of the gutter behind the parapet is open and the water runs down inside the wall. "
            "Seal the joint, replace 2 m of gutter, then let the wall dry before anyone paints. I would expect about £1,860 for the work.\n\nHamish Orde\nDrywell Surveys", to=[CALLUM, PENNINGTON, MIRIAM])
    b.reply(first, "2025-03-28 09:12", MIRIAM, "So it was the building all along. £100 is not enough for a bedroom I can't use. I would accept £150 a month from April.\n\nMiriam", to=[CALLUM, PENNINGTON])
    b.reply(first, "2025-03-28 16:45", PENNINGTON, "Agreed, £150 a month from 1 April until the wall is dry. And the gutter will be done by the end of April, you have my word.\n\nA. Pennington", to=[MIRIAM, CALLUM])
    talk(b, first, who, DAMP_TALK[24:], days("2025-03-29", "2025-04-29", 20, rng))
    b.reply(first, "2025-05-02 08:15", MIRIAM, "It is May and nobody has touched the gutter. You gave me your word, Mr. Pennington.\n\nMiriam", to=[CALLUM, PENNINGTON])
    b.reply(first, "2025-05-05 10:10", COPE, "Callum, we can do 3C on the 15th and 16th of May, the scaffold is free then. With the scaffold it comes to 1,980.\n\nWinston Cope", to=[CALLUM, PENNINGTON])
    b.reply(first, "2025-05-16 17:20", COPE, "Gutter at 3C is done, joint sealed, new piece in. Water test was dry.\n\nWinston Cope", to=[CALLUM, PENNINGTON, MIRIAM])
    talk(b, first, who, DAMP_TALK[46:], days("2025-05-17", "2025-06-10", 9, rng))
    b.reply(first, "2025-06-30 12:00", ORDE, "I measured again today. The wall in 3C is dry, you can paint.\n\nHamish Orde", to=[CALLUM, MIRIAM])
    b.reply(first, "2025-06-30 15:30", CALLUM, "Good news at last. So the reduction ends with June and from July the full rent of £1,010 is due again.\n\nCallum", to=[MIRIAM, ODETTE])

    fill(b, 26, "2025-01-07", "2025-11-26", 88, [
        (("HomeFinder Portal", "alerts@homefinder.test"), ["Your weekly listing report", "Listing views week {a}"], ["Dear Harrow Lettings,"], ["your listings were seen {b} times this week.", "you have two listings that could do with better photos."], "HomeFinder Portal", {"a": ["6", "14", "22", "35", "41"], "b": ["212", "340", "187", "405"]}),
        (ODETTE, ["Bank run {a}", "Post", "Printer"], ["Callum,", "Hi,"], ["the bank run for {a} is done, nothing odd.", "there is a parcel for you at my desk.", "the printer needs a new drum, I ordered one."], "Odette", {"a": ["Monday", "Friday", "month end"]}),
        (None, ["Key safe", "Stairwell cleaning {a}", "Bins at Harrow Court"], ["Hello all,", "Dear tenants,"], ["the stairwell will be cleaned on {a}. Please bring your shoes and prams inside.", "the new code of the bike shed hangs on the board by the lift.", "please flatten your boxes, the bins are full by Tuesday."], "Callum Ferris\nHarrow Lettings", [("All tenants", "tenants@harrowcourt.test")], {"a": ["Tuesday", "Wednesday", "Thursday"]}),
        (("Borough Council", "noreply@boroughcouncil.test"), ["Road works {a}", "Recycling calendar"], ["Dear resident,"], ["there will be road works in front of Harrow Court from {a}. Parking is limited.", "the new recycling calendar is online."], "Borough Council", {"a": ["3 March", "19 May", "1 September"]}),
        (BRIGHTWELL, ["Electrical checks", "PAT testing {a}"], ["Hi Callum,"], ["we have free days in {a} if you want the yearly checks done.", "our prices stay the same this year."], "Saskia Brightwell", {"a": ["March", "June", "October"]}),
        (("Lettings Gazette", "editor@lettingsgazette.test"), ["Lettings Gazette: {a}"], ["Good morning,"], ["today: {a}. What it means for small agents, in three minutes.", "our long read is about {a}."], "The Gazette team", {"a": ["new rules on notice periods", "energy ratings", "deposit schemes", "short lets", "licensing"]})])
    return b.build(index)


# ================================================================================================ 3. a small manufacturer
INGRID = ("Ingrid Solvang", "ingrid@quillon.test")
MAGNUS = ("Magnus Threlfall", "magnus@quillon.test")
STORES = ("Percy Aldington", "stores@quillon.test")
QUALITY = ("Noemi Castellanos", "quality@quillon.test")
OSTERMANN = ("Falk Ostermann", "falk@ostermann-fasteners.test")
BRISCO = ("Darlene Brisco", "sales@briscometals.test")
KALDWAY = ("Kaldway Coatings", "ar@kaldway.test")
PENROSE = ("Tess Penrose", "tess@penrosepackaging.test")
HETTIE = ("Hettie Blackwood", "h.blackwood@dunlinmarine.test")

PRICE_HEAD = ["Part No", "Description", "Unit price", "MOQ", "Currency"]
# part number, what, price in the January list, price in the July list ("" = left blank, None = not in that list), MOQ
PARTS = [("000741-08", "Hex bolt M8 x 40, zinc", 0.18, 0.19, 1000), ("000741-10", "Hex bolt M10 x 50, zinc", 0.27, 0.31, 1000), ("00741-08", "Hex bolt M8 x 40, stainless", 0.46, 0.46, 500),
         ("000752-01", "Lock nut M8", 0.06, 0.07, 2000), ("000752-02", "Lock nut M10", 0.09, 0.09, 2000), ("000760-15", "Threaded rod M12, 1 m", 2.40, 2.85, 100), ("000760-16", "Threaded rod M16, 1 m", 3.95, 4.10, 100),
         ("000781-00", "Spring washer M8", 0.03, 0.03, 5000), ("000790-22", "Anchor plate 90 x 90", 1.75, 1.60, 250), ("000790-24", "Anchor plate 120 x 120", 2.65, "", 250),
         ("000803-05", "Rivet 4.8 x 12", 0.04, None, 5000), ("000815-11", "Eye bolt M10", 1.20, 1.25, 200), ("000822-30", "Shoulder screw 10 mm", None, 0.88, 300)]

PO_HEAD = ["PO", "Supplier", "Ordered", "Promised", "Received", "Batch", "Status"]
POS = [("PO-000409", "Brisco Metals", "2025-01-06", "2025-01-17", "2025-01-17", "482900173355601177", "Received"), ("PO-000412", "Ostermann Fasteners", "2025-01-27", "2025-02-10", "2025-02-07", "482900173355604420", "Received"),
       ("PO-000415", "Brisco Metals", "2025-02-10", "2025-02-21", "2025-03-03", "482900173355607731", "Received"), ("PO-000418", "Ostermann Fasteners", "2025-03-03", "2025-03-21", "2025-03-20", "482900173355610294", "Received"),
       ("PO-000421", "Brisco Metals", "2025-03-24", "2025-04-04", "2025-04-15", "482900173355610318", "Received"), ("PO-000424", "Kaldway Coatings", "2025-04-22", "2025-05-02", "2025-05-02", "482900173355610402", "Received"),
       ("PO-000427", "Ostermann Fasteners", "2025-05-12", "2025-05-30", "2025-06-02", "482900173355610249", "Received"), ("PO-000431", "Halden Steel", "2025-05-19", "2025-06-06", "2025-06-05", "482900173355611006", "Received"),
       ("PO-000436", "Ostermann Fasteners", "2025-07-21", "2025-08-08", "2025-08-11", "482900173355612350", "Received"), ("PO-000440", "Halden Steel", "2025-08-25", "2025-09-12", None, None, "Open"), ("PO-000441", "Kaldway Coatings", "2025-09-01", "2025-09-15", None, None, "Open")]

# number, supplier, invoice date, emailed, amount, currency, PO
MAKER_INV = [("OF-90114", "O", "2025-02-10", "2025-02-11", 3240.00, "EUR", "PO-000412"), ("OF-90131", "O", "2025-03-21", "2025-03-24", 1875.50, "EUR", "PO-000418"),
             ("OF-90152", "O", "2025-05-30", "2025-06-04", 2410.00, "EUR", "PO-000427"), ("OF-90177", "O", "2025-08-08", "2025-08-12", 965.25, "EUR", "PO-000436"),
             ("4471", "B", "2025-01-17", "2025-01-20", 5600.00, "USD", "PO-000409"), ("4498", "B", "2025-02-28", "2025-03-04", 5880.00, "USD", "PO-000415"), ("4533", "B", "2025-04-11", "2025-04-16", 6215.00, "USD", "PO-000421")]
OF_REVISED = ("OF-90152", "2025-06-10", 2190.00)
OF_CREDIT = ("OC-015", "OF-90131", "2025-04-02", 240.00)
KALD_INV = [("KW-2025-018", "2025-02-14", 1140.00), ("KW-2025-023", "2025-03-28", 1310.00), ("KW-2025-031", "2025-05-05", 1095.00), ("KW-2025-040", "2025-07-18", 1420.00)]
KALD_PAID = {"KW-2025-018": 1140.00, "KW-2025-023": 1310.00, "KW-2025-031": 500.00}       # as on the statement of 1 August
KALD_LATER = ("KW-2025-031", "2025-08-14", 595.00)

NCR_HEAD = ["No", "Date", "Supplier", "Part", "Received", "Rejected", "Reason"]
NCRS = [("N-61", "2025-01-21", "Brisco Metals", "Sheet 3 mm", 200, 14, "Surface rust"), ("N-62", "2025-02-12", "Ostermann Fasteners", "000741-10", 4000, 40, "Thread damage"), ("N-63", "2025-03-05", "Brisco Metals", "Sheet 3 mm", 200, 200, "Wrong steel grade, S235 for S355"),
        ("N-64", "2025-03-25", "Ostermann Fasteners", "000790-22", 1000, 0, "Short delivery, 120 missing"), ("N-65", "2025-04-17", "Brisco Metals", "Sheet 4 mm", 160, 48, "Out of tolerance"), ("N-66", "2025-05-06", "Kaldway Coatings", "Bracket B12", 600, 18, "Coating too thin"),
        ("N-67", "2025-06-12", "Halden Steel", "Sheet 3 mm", 240, 0, "Paper missing"), ("N-68", "2025-07-22", "Kaldway Coatings", "Bracket B20", 400, 30, "Coating too thin"), ("N-69", "2025-08-13", "Ostermann Fasteners", "000760-15", 300, 6, "Bent")]

# Hettie Blackwood's orders: number, ordered, what, pieces, price each (USD), shipped
SALES = [("SO-3301", "2025-02-03", "B12 bracket", 800, 6.40, "2025-02-27"), ("SO-3318", "2025-05-15", "B20 bracket", 400, 9.10, "2025-06-20"), ("SO-3342", "2025-08-28", "B12 bracket", 1200, 6.25, None)]


def world_maker(path, index: bool = True) -> Path:
    """Two price lists, purchase orders with long batch numbers, invoices in two currencies, rejects, a supplier given up."""
    b = Box(path, INGRID)
    who = {"O": (OSTERMANN, "OSTERMANN FASTENERS"), "B": (BRISCO, "BRISCO METALS")}

    def prices(col):
        return [PRICE_HEAD, *[[p, w, x[col], q, "EUR"] for p, w, *x, q in PARTS if x[col] is not None]]
    b.mail("2025-01-08 08:30", OSTERMANN, "Price list 2025", "Dear Ingrid,\n\nplease find our price list for 2025 attached.\n\nFalk Ostermann", [book("Price list.xlsx", ("Prices", prices(0)))])
    b.mail("2025-06-26 08:30", OSTERMANN, "New prices from 1 July", "Dear Ingrid,\n\nsteel has gone up again, so here is our new list, valid from 1 July 2025. The big anchor plate is still being calculated, I left it open.\n\nFalk Ostermann", [book("Price list.xlsx", ("Prices", prices(1)))])
    b.mail("2025-09-04 16:00", STORES, "PO register", "Ingrid, register as of today with the batch numbers from the labels.\n\nPercy", [book("PO register.xlsx", ("POs", [PO_HEAD, *[[p, s, d(o), d(pr), d(r) if r else None, bt, st] for p, s, o, pr, r, bt, st in POS]]))])

    def inv_file(no, key, dated, amount, cur, po, tag=""):
        return pdf(f"{no}{tag}.pdf", who[key][1], f"Invoice {no}", f"Date: {us(dated)}", f"Your order: {po}", f"Amount due: {cur} {money(amount)}", "Quillon Brackets, Unit 7, Saltmarsh Road")
    sent = {}
    for no, key, dated, day, amount, cur, po in MAKER_INV:
        name = who[key][0]
        sent[no] = b.mail(f"{day} 09:20", name, f"Invoice {no}", f"Dear Ingrid,\n\nplease find our invoice {no} for your order {po} attached.\n\n{name[0]}", [inv_file(no, key, dated, amount, cur, po)])
    b.reply(sent["OF-90152"], "2025-06-05 10:30", INGRID, "Falk, you charged the small-quantity price for the bolts but we took 6,000. Please check.\n\nIngrid")
    b.reply(sent["OF-90152"], "2025-06-10 08:10", OSTERMANN, "Dear Ingrid,\n\nyou are right. Here is the invoice again with the right price, same number. Please destroy the first one.\n\nFalk", [inv_file("OF-90152", "O", "2025-06-10", 2190.00, "EUR", "PO-000427", " corrected")], quote="o")
    b.reply(sent["OF-90131"], "2025-04-02 08:05", OSTERMANN, "Dear Ingrid,\n\nfor the 120 missing anchor plates we credit you EUR 240.00 with note OC-015, attached.\n\nFalk", [pdf("OC-015.pdf", "OSTERMANN FASTENERS", "Credit note OC-015", "Date: April 2, 2025", "For invoice OF-90131", "Credit: EUR 240.00")])
    for day in ("2025-05-13", "2025-05-27", "2025-06-16"):
        b.mail(f"{day} 07:50", BRISCO, "Overdue: invoice 4533", "Ingrid, 4533 is still open on our side. See attached.\n\nDarlene Brisco", sent["4533"].files, thread=sent["4533"].thread)
    b.forward(sent["4498"], "2025-03-06 11:00", INGRID, "Magnus, please hold this one until Noemi has checked the sheets.\n\nIngrid", to=[MAGNUS])
    b.mail("2025-06-18 15:40", INGRID, "Invoice 4533", "Darlene,\n\nas agreed with Magnus we pay 4533 less the 48 rejected sheets. $4,350.50 left our bank today and that closes the matter for both sides.\n\nIngrid Solvang", to=[BRISCO], thread=sent["4533"].thread)
    b.mail("2025-06-19 09:15", BRISCO, "RE: Invoice 4533", "Received, and yes, that settles it. Sorry to lose you.\n\nDarlene", thread=sent["4533"].thread)

    for no, dated, amount in KALD_INV:
        b.mail(f"{dated} 12:00", KALDWAY, f"{no}", f"Invoice {no}\nDate {dated}\nPowder coating as per delivery note\nAmount USD {money(amount)}\nPayable in 30 days\n\nKaldway Coatings, accounts receivable")
    st = [[n, d(t), a, KALD_PAID.get(n, 0.0), a - KALD_PAID.get(n, 0.0)] for n, t, a in KALD_INV]
    b.mail("2025-08-01 07:00", KALDWAY, "Statement of account", "Dear customer,\n\nyour statement as of 1 August 2025 is attached.\n\nKaldway Coatings", [book("Statement Kaldway.xlsx", [["Invoice", "Date", "Amount", "Paid", "Balance"], *st, ["Total", None, *[sum(r[i] for r in st) for i in (2, 3, 4)]]])])
    b.mail("2025-08-14 10:10", INGRID, "Payment KW-2025-031", "Hello,\n\nthe rest of KW-2025-031, $595.00, went out this morning.\n\nIngrid Solvang", to=[KALDWAY])
    b.mail("2025-04-28 14:20", PENROSE, "Two invoices for boxes", "Hi Ingrid,\n\ntwo at once this time:\n\nPP-551, 400 cartons, $316.00, dated 10 April 2025\nPP-552, 2 rolls of film, $88.40, dated 24 April 2025\n\nBoth due end of May please.\n\nTess Penrose")

    b.mail("2025-08-20 13:30", QUALITY, "Rejects so far", "Ingrid, Magnus,\n\nthe log of all incoming rejects this year is attached.\n\nNoemi", [book("NCR log.xlsx", ("Log", [NCR_HEAD, *[[n, d(t), *x] for n, t, *x in NCRS]]))], to=[INGRID, MAGNUS])
    q = b.mail("2025-03-05 10:15", QUALITY, "Brisco sheets are the wrong steel", "Hi both,\n\nall 200 sheets from PO-000415 are S235. We ordered S355. The lab sheet that came with them says S355, so either the label or the paper is wrong. I have blocked the lot.\n\nNoemi", to=[INGRID, MAGNUS])
    q = b.reply(q, "2025-03-05 11:00", INGRID, "And they were ten days late on top. I will call Darlene.\n\nIngrid", to=[QUALITY, MAGNUS])
    q = b.reply(q, "2025-03-06 08:45", BRISCO, "Ingrid, our mill mixed up two coils. We will swap all 200 at our cost within a week. This will not happen again.\n\nDarlene", to=[INGRID])
    q = b.reply(q, "2025-04-17 09:30", QUALITY, "Next one: 48 of the 160 sheets from PO-000421 are out of tolerance.\n\nNoemi", to=[INGRID, MAGNUS])
    q = b.reply(q, "2025-05-06 17:10", MAGNUS, "I have had enough. Wrong grade in March, out of tolerance in April, both late, and their price went up 5% in between. No more orders to Brisco Metals. Ingrid, please move the sheets to Halden Steel, they quoted $29.80 a sheet with the mill paper for every coil.\n\nMagnus", to=[INGRID, QUALITY])
    b.reply(q, "2025-05-07 08:20", INGRID, "Understood. First order to Halden goes out on 19 May.\n\nIngrid", to=[MAGNUS], quote=">")

    for no, day, what, n, each, ship in SALES:
        o = b.mail(f"{day} 11:30", HETTIE, f"Order {what}s", f"Hello Ingrid,\n\nplease send us {n} x {what} at ${each:.2f} each, to the yard in the usual way.\n\nHettie Blackwood\nPurchasing, Dunlin Marine")
        b.reply(o, f"{day} 15:05", INGRID, f"Hi Hettie,\n\nthank you, booked as {no}.\n\nIngrid Solvang", quote=">")
        if ship:
            b.reply(o, f"{ship} 14:00", STORES, f"{no} left us today, {n} pieces on two pallets.\n\nPercy Aldington\nStores", to=[HETTIE, INGRID])
    b.mail("2025-09-10 09:40", HETTIE, "RE: Order B12 brackets", "Hi Ingrid,\n\ncan you make it 1,000 instead of 1,200 on SO-3342? Our refit slipped. Same price I hope. We need them by 10 October.\n\nHettie")
    b.mail("2025-09-10 13:10", INGRID, "RE: Order B12 brackets", "Hi Hettie,\n\nno problem, SO-3342 is now 1,000 pieces at $6.25. They will ship on 6 October.\n\nIngrid", to=[HETTIE])

    b.mail("2025-05-22 09:00", ("Vossberg Tooling", "offers@vossberg.test"), "Offer for the new press tool", "Dear Ms Solvang,\n\nour offer with the three variants and their prices is in the attached workbook. We hold the prices until 30 June.\n\nVossberg Tooling", [damaged("Tooling offer.xlsx", 301)])
    b.mail("2025-05-26 08:15", INGRID, "FW: Offer for the new press tool", "Magnus, have a look, I think variant B is enough for us.\n\nIngrid", to=[MAGNUS])
    b.mail("2025-06-27 12:00", STORES, "Golf day", "All,\n\nthe list for the golf day. Some of you still have to pay.\n\nPercy", to=[INGRID, MAGNUS, QUALITY], files=[book("Golf day.xlsx", [["Name", "Amount", "Paid", "Balance"], ["Magnus Threlfall", 45, 45, 0], ["Falk Ostermann", 45, 0, 45], ["Noemi Castellanos", 45, 20, 25], ["Total", 135, 65, 70]])])
    b.mail("2025-07-30 10:00", MAGNUS, "Drawing for B20", "Ingrid, engineering is working on revision D of the B20 drawing with the thicker flange. Until it is released we make everything to revision C.\n\nMagnus", to=[INGRID, QUALITY])

    fill(b, 31, "2025-01-06", "2025-09-24", 96, [
        (STORES, ["Forklift", "Stock count {a}", "Pallets"], ["Ingrid,", "Hi,"], ["the forklift is back from the service.", "we count the {b} on {a} evening, please book nothing out after four.", "we are short of euro pallets again."], "Percy", {"a": ["Thursday", "Friday"], "b": ["screws", "sheets", "cartons"]}),
        (MAGNUS, ["Board meeting", "Visitors on {a}", "Press 2"], ["Ingrid,", "All,"], ["the board meets on {a}. I need nothing from you this time.", "we have visitors on {a}, please keep the hall tidy.", "press 2 stands still until the seal arrives."], "Magnus", {"a": ["Monday", "Wednesday", "Thursday"]}),
        (("Metal Market Daily", "daily@metalmarket.test"), ["Metal Market Daily {a}"], ["Good morning,"], ["hot rolled coil moved {b} this week. Zinc was flat.", "the mills talk about {b} for the next quarter."], "Metal Market Daily", {"a": ["no. 12", "no. 40", "no. 77", "no. 103", "no. 151"], "b": ["up a little", "down a little", "sideways"]}),
        (("Northgate Tools", "promo@northgatetools.test"), ["Drill bits on offer", "Catalogue {a}"], ["Dear customer,"], ["this month all cobalt drills are cheaper.", "our {a} catalogue is ready to order."], "Northgate Tools", {"a": ["spring", "summer", "autumn"]}),
        (("Reliant Couriers", "no-reply@reliantcouriers.test"), ["Pickup confirmed {a}", "Your parcel is on its way"], ["Hello Quillon Brackets,"], ["we will pick up between {a}.", "a parcel for you is on its way and arrives tomorrow."], "Reliant Couriers", {"a": ["9 and 11", "13 and 15", "15 and 17"]}),
        (None, ["Week plan {a}", "Safety shoes"], ["Hi Percy,"], ["here is what comes in during week {a}: nothing big, two parcels.", "please order safety shoes for the two new people."], "Ingrid", [STORES], {"a": ["8", "15", "24", "33"]})])
    return b.build(index)


# ================================================================================================ 4. a school parents' association
RENATA = ("Renata Colley", "renata@fernhollowpa.test")
DESMOND = ("Desmond Achterlo", "desmond.achterlo@postbox.example")
LIZ = ("Liz Farrow", "liz.farrow@postbox.example")
PA_ALL = [("PA committee", "committee@fernhollowpa.test")]

# stall, run by, float, taken
WINTER = [("Cakes", "Liz Farrow", 40.00, 412.50), ("Tombola", "Desmond Achterlo", 30.00, 286.00), ("Hot drinks", "Anneke Visser", 50.00, 338.20), ("Second-hand books", "Rohan Pillai", 20.00, 141.75), ("Face painting", "Carmen Duval", 20.00, 165.00), ("Gift wrapping", "Greta Holloway", 10.00, 58.00)]
SPRING = [("Cakes", "Farrow, Elizabeth", 40.00, 389.40), ("Tombola", "Achterlo, Desmond", 30.00, 352.00), ("Hot drinks", "Visser, Anneke", 50.00, 264.10), ("Plants", "Holloway, Greta", 60.00, 447.00), ("Second-hand books", "Pillai, Rohan", 20.00, 118.25), ("Face painting", "Duval, Carmen", 20.00, 190.00), ("Bouncy castle", "Mbeki, Themba", 0.00, 305.00)]
CASTLE_HIRE = 145.00

# the sign-up thread of the spring fair: when, who, text, (stall, place) or None when somebody steps back
SIGNUPS = [("2025-04-22 19:10", "Liz Farrow", "Put me down for cakes, all day.", "Cakes"), ("2025-04-22 20:02", "Rohan Pillai", "Books again for me, please.", "Second-hand books"),
           ("2025-04-23 08:15", "Greta Holloway", "I'd love to do plants this time, my greenhouse is bursting.", "Plants"), ("2025-04-23 12:40", "Anneke Visser", "Hot drinks, as always.", "Hot drinks"),
           ("2025-04-24 07:55", "Themba Mbeki", "I can stand at the gate and take the money.", "Gate"), ("2025-04-24 21:12", "Carmen Duval", "Face painting! But I need a second person.", "Face painting"),
           ("2025-04-25 09:30", "Ottilie Banks", "I could help Carmen with the face painting.", "Face painting"), ("2025-04-26 10:05", "Desmond Achterlo", "Tombola. I still have the drum in my garage.", "Tombola"),
           ("2025-04-28 18:45", "Pascal Nwosu", "I'm in for the gate as well, two is better.", "Gate"), ("2025-04-29 13:20", "Hedwig Stahl", "Cakes with Liz, if she'll have me.", "Cakes"),
           ("2025-05-02 08:05", "Themba Mbeki", "Change of plan: if we do get the bouncy castle I'd rather watch that than the gate.", "Bouncy castle"), ("2025-05-05 20:30", "Ottilie Banks", "I'm so sorry, I have to work that Saturday. Please take me off.", None),
           ("2025-05-06 09:10", "Joaquin Beltran", "Then I'll help Carmen, my daughter says I'm good with tigers.", "Face painting"), ("2025-05-09 17:25", "Pascal Nwosu", "Gate is still me, right? Just checking.", "Gate"), ("2025-05-12 07:40", "Hedwig Stahl", "I sprained my wrist, no cakes for me. Sorry Liz!", None)]

REIMB = [("Farrow, Elizabeth", "Baking trays", 34.80, "Paid"), ("Achterlo, Desmond", "Tombola prizes", 61.25, "Paid"), ("Holloway, Greta", "Pots and soil", 48.60, "Open"), ("Visser, Anneke", "Paper cups", 22.15, "Paid"),
         ("Duval, Carmen", "Face paint", 39.90, "Open"), ("Farrow, Elizabeth", "Flour and sugar", 27.45, "Open"), ("Pillai, Rohan", "Table covers", 18.00, "Open")]
MEMBERS = ["Liz Farrow", "Desmond Achterlo", "Anneke Visser", "Rohan Pillai", "Carmen Duval", "Greta Holloway", "Themba Mbeki", "Ottilie Banks", "Pascal Nwosu", "Hedwig Stahl", "Joaquin Beltran", "Marisa Tolliver", "Bram Eklund", "Sunita Rao"]
FEES_OPEN = ["Rohan Pillai", "Themba Mbeki", "Hedwig Stahl", "Marisa Tolliver", "Bram Eklund"]        # in the sheet of 1 February
FEES_LATER = [("2025-02-04", "Hedwig Stahl"), ("2025-02-20", "Bram Eklund")]
PRIZES = [("2025-04-30", "Hazel Bakery", "a birthday cake for 20 people"), ("2025-05-01", "Corner Cycles", "a child's helmet and a bell"), ("2025-05-05", "Willow Spa", "two tickets for the sauna"), ("2025-05-06", "Paper Moon Books", "a book voucher for $30"),
          ("2025-05-08", "Tidy Garden Centre", "a lemon tree"), ("2025-05-13", "Pizzeria Fontana", "a family dinner for four")]
SLIPS = [("Ada Farrow", "4A", "Yes"), ("Bodhi Pillai", "4A", ""), ("Clara Duval", "4A", "Yes"), ("Dilan Mbeki", "4B", ""), ("Elsa Eklund", "4B", "Yes"), ("Finn Holloway", "4B", ""), ("Gitta Stahl", "4B", ""), ("Hugo Beltran", "4A", "Yes"), ("Ines Tolliver", "4A", ""), ("Jonah Rao", "4B", "Yes")]
SLIPS_LATER = [("2025-03-11", "Dilan Mbeki", ("Themba Mbeki", "themba.mbeki@postbox.example")), ("2025-03-12", "Ines Tolliver", ("Marisa Tolliver", "marisa.tolliver@postbox.example"))]

PICNIC_TALK = ["D|I can bring two tables and the big water tank.", "L|I'll do lemonade, the kind without too much sugar.", "R|Thank you! Please write it on the list as well.", "D|Do we need a permit for the barbecue?", "R|Not on our own ground, only in the park.",
               "L|Last year we had far too many sausages.", "D|True. We ate them for a week.", "L|My lot want sack races again.", "D|I have the sacks. And the spoons for the egg race.", "R|Who has the first-aid box?", "L|It's in the cupboard behind the stage.",
               "D|The caretaker asks who locks up afterwards.", "R|I will lock up.", "L|Could we ask the older kids to do the music?", "D|My nephew has a loudspeaker.", "L|Please not the same songs as at the disco.", "R|Let's keep the mails to one thread please.",
               "D|Sorry, will do.", "L|Is anybody allergic to nuts this year?", "R|Two children in the first year. I'll tell everyone to leave nuts at home.", "D|What about dogs?", "R|No dogs please, the school does not allow them.", "L|I can print name tags.", "D|Great idea, the new parents will like it.",
               "L|How many blankets do we have?", "R|Eleven, I counted them.", "D|The weather app says something else every hour.", "L|Fingers crossed then.", "R|I have asked the kitchen for the big bowls.", "L|Shall I make a poster?", "R|Yes please, but wait until everything is fixed.", "D|I can fetch the ice on the way.", "L|How much ice does one need for 150 people?", "D|Two big bags, three if it is hot.",
               "L|The poster is ready, shall I bring it to the office?", "R|Yes, the office hangs it up.", "D|The caretaker lends us the long extension cable.", "R|Wonderful, please thank him.", "L|I have thirty name tags too many now.", "D|Keep them for autumn.", "R|Who can come early to put up the tables?", "D|I can, with my nephew."]


def world_school(path, index: bool = True) -> Path:
    """Two fairs, a sign-up thread where people step back or swap, fees and slips that come in after the list, a picnic that moves."""
    b = Box(path, RENATA)
    by = {n: _addr(n, "postbox.example") for n in MEMBERS}

    def takings(rows):
        return [["Stall", "Run by", "Float", "Taken"], *[list(r) for r in rows], ["Total", None, sum(r[2] for r in rows), sum(r[3] for r in rows)]]
    b.mail("2024-12-09 20:15", RENATA, "Winter fair takings", "Dear all,\n\nthe count of Saturday's winter fair is attached. The money under 'Taken' still has the float in it.\n\nRenata", to=PA_ALL, files=[book("Winter fair 2024.xlsx", ("Takings", takings(WINTER)))])
    b.mail("2025-05-19 21:05", RENATA, "Spring fair takings", "Dear all,\n\nwhat a day! Here is the count for Saturday 17 May. As always 'Taken' includes the float. The hire of the bouncy castle ($145) is not in the sheet, I paid it by card.\n\nRenata", to=PA_ALL, files=[book("Spring fair 2025.xlsx", ("Takings", takings(SPRING)))])

    s = b.mail("2025-04-22 18:00", RENATA, "Spring fair 17 May - who does what?", "Dear all,\n\nthe spring fair is on Saturday 17 May. Please answer here and tell me which stall you take. We need people for cakes, hot drinks, books, tombola, plants, face painting and the gate.\n\nRenata", to=PA_ALL)
    for when, who, text, _stall in SIGNUPS:
        b.reply(s, when, by[who], f"{text}\n\n{who.split()[0]}", to=[RENATA, *PA_ALL], quote=">" if "Ottilie" in who else "")
    b.reply(s, "2025-05-01 09:00", RENATA, "Good news, we get the bouncy castle! $145 for the day. Who can watch it?\n\nRenata", to=PA_ALL)
    b.reply(s, "2025-05-12 08:30", RENATA, "Get well soon, Hedwig! Liz, do you manage the cakes alone?\n\nRenata", to=PA_ALL)
    b.reply(s, "2025-05-12 09:15", LIZ, "I do, don't worry.\n\nLiz", to=[RENATA])

    b.mail("2025-06-02 10:00", RENATA, "Money back to you", "Dear all,\n\nattached is what the PA owes or has paid back for things you bought.\n\nRenata", to=PA_ALL, files=[book("Reimbursements.xlsx", [["Name", "For", "Amount", "Status"], *[list(r) for r in REIMB], ["Total", None, sum(r[2] for r in REIMB), None]])])
    b.mail("2025-06-05 18:20", ("Greta Holloway", "greta.holloway@postbox.example"), "Pots and soil", "Hi Renata,\n\nthe $48.60 arrived today, thank you. I also bought ribbon for the pots, $6.40, receipt is in your letter box.\n\nGreta")
    b.mail("2025-06-05 21:00", RENATA, "RE: Pots and soil", "Got the receipt for the ribbon. You'll have the $6.40 next week.\n\nRenata", to=[("Greta Holloway", "greta.holloway@postbox.example")])

    b.mail("2025-02-01 11:00", RENATA, "Membership fees", "Dear all,\n\nthe fee is $15 for the school year. The list shows who has paid so far.\n\nRenata", to=PA_ALL, files=[csv_file("fees_2024_25.csv", [["Name", "Fee", "Paid"], *[[n, 15, "no" if n in FEES_OPEN else "yes"] for n in MEMBERS]])])
    for day, who in FEES_LATER:
        b.mail(f"{day} 19:30", by[who], "My fee", f"Hi Renata,\n\nI have sent you the $15 just now. Sorry it took so long.\n\n{who.split()[0]}")
        b.mail(f"{day} 21:10", RENATA, "RE: My fee", "It has arrived, thank you!\n\nRenata", to=[by[who]])
    b.mail("2025-02-06 08:00", by["Marisa Tolliver"], "RE: Membership fees", "I'll bring the money to the next meeting, promise!\n\nMarisa")

    b.mail("2025-03-10 15:30", ("Mrs. Adaeze Lindgren", "a.lindgren@fernhollowschool.test"), "Museum trip slips", "Dear Mrs. Colley,\n\nattached you see which children of year 4 have handed in the signed slip for the museum trip on 20 March. Could you remind the others?\n\nAdaeze Lindgren\nTeacher, year 4",
           [book("Museum trip.xlsx", ("Year 4", [["Child", "Class", "Slip"], *[list(x) for x in SLIPS]]))])
    for day, child, parent in SLIPS_LATER:
        b.mail(f"{day} 20:10", parent, f"Slip for {child.split()[0]}", f"Dear Renata, dear Mrs. Lindgren,\n\n{child}'s slip is signed and in the school bag tomorrow... in fact I just handed it to Mrs. Lindgren at the gate, so all done.\n\n{parent[0]}", to=[RENATA, ("Mrs. Adaeze Lindgren", "a.lindgren@fernhollowschool.test")])
    for day, shop, prize in PRIZES:
        b.mail(f"{day} 10:45", (shop, "hello@" + shop.lower().replace(" ", "").replace("'", "") + ".test"), "Prize for your fair", f"Dear Renata,\n\nof course we help again. You can pick up {prize} at our shop any day.\n\nGreetings from {shop}")
    b.mail("2025-05-07 12:30", ("Mirabel Toys", "hello@mirabeltoys.test"), "Prize for your fair", "Dear Renata,\n\nwe would have loved to, but we already gave our prizes for this season to the sports club. Perhaps next year.\n\nMirabel Toys")
    b.mail("2025-03-27 22:15", RENATA, "Committee meeting notes", "Dear all,\n\nthank you for coming tonight. In short: the spring fair is on 17 May, and the new climbing frame costs $4,800, we have $3,150 put aside for it. The full minutes follow as soon as Ottilie has typed them.\n\nRenata", to=PA_ALL)
    b.mail("2025-04-14 09:40", RENATA, "Magician for the picnic", "Dear Desmond,\n\nI spoke to the magician on the phone, he calls himself Zambrino. He wants $180 for 45 minutes, $50 of that in advance. I sent him the $50 today.\n\nRenata", to=[DESMOND])
    b.mail("2025-06-24 20:00", RENATA, "Magician", "Desmond, please give Zambrino the rest in cash on the day, the envelope is with Liz.\n\nRenata", to=[DESMOND])

    first = b.mail("2025-05-20 19:00", RENATA, "Summer picnic", "Dear all,\n\nlet's plan the summer picnic: Saturday 14 June at Alder Meadow, from 11.\n\nRenata", to=[DESMOND, LIZ])
    team = {"R": RENATA, "D": DESMOND, "L": LIZ}
    rng = random.Random(42)
    talk(b, first, team, PICNIC_TALK, days("2025-05-21", "2025-06-03", 17, rng))
    b.reply(first, "2025-05-27 08:20", LIZ, "The 14th is the swimming gala! Half the school will be there. Could we take the 21st?\n\nLiz", to=[RENATA, DESMOND])
    b.reply(first, "2025-05-27 13:00", RENATA, "Right, then Saturday 21 June. Same place.\n\nRenata", to=[DESMOND, LIZ])
    b.reply(first, "2025-06-04 17:45", RENATA, "The town has closed Alder Meadow until July because of the caterpillars, and the 21st does not work for the headmaster. So the final word is: Saturday 28 June, on the school field, from 12 o'clock. I have already told the caretaker.\n\nRenata", to=[DESMOND, LIZ])
    talk(b, first, team, PICNIC_TALK[17:], days("2025-06-05", "2025-06-26", 24, rng))
    b.mail("2025-06-30 20:30", RENATA, "Thank you", "Dear all,\n\n140 people came on Saturday and the rain waited until we had packed up. The lost jumpers are in the box by the school office.\n\nRenata", to=PA_ALL)

    fill(b, 45, "2024-09-02", "2025-06-27", 60, [
        (("Fernhollow School", "office@fernhollowschool.test"), ["Newsletter {a}", "Lunch menu {a}", "Lost property"], ["Dear parents,"], ["please remember that school starts at 8:10.", "the lunch menu for the next two weeks is on our page.", "the box of lost things is full again. Please have a look by {b}."], "The school office", {"a": ["autumn", "winter", "spring", "week 10", "week 21"], "b": ["Friday", "Monday"]}),
        (LIZ, ["Flour", "Car boot", "Coffee?"], ["Hi Renata,", "Hey,"], ["do you still have my cake box?", "are you free for a coffee on {a}?", "I found your scarf in my car."], "Liz", {"a": ["Tuesday", "Thursday"]}),
        (("Community Bank", "noreply@communitybank.test"), ["Your statement is ready", "New app version"], ["Dear customer,"], ["your monthly statement is ready in the app.", "please update our app by the end of the month."], "Community Bank"),
        (("Funfair Supplies", "shop@funfairsupplies.test"), ["Balloons, balloons", "{a} for your next party"], ["Hello,"], ["paper chains, balloons and buckets, now at our summer prices.", "order {a} before Friday."], "Funfair Supplies", {"a": ["bunting", "lanterns", "paper cups"]}),
        (None, ["Hall booking {a}", "Keys"], ["Dear Mrs. Lindgren,"], ["could we have the hall on {a} evening for an hour?", "I still have the key of the shed, you get it on {a}."], "Renata Colley", [("Mrs. Adaeze Lindgren", "a.lindgren@fernhollowschool.test")], {"a": ["Monday", "Wednesday"]})])
    return b.build(index)


# ================================================================================================ 5. a law office
BEATRIX = ("Beatrix Vane", "beatrix@thorncastlevane.test")
EDMUND = ("Edmund Thorncastle", "edmund@thorncastlevane.test")
SALOME = ("Salome Whitby", "salome@thorncastlevane.test")
JONAS = ("Jonas Pell", "jonas@thorncastlevane.test")
PREWITT = ("Gideon Prewitt", "g.prewitt@prewittstroud.test")
ASTRID = ("Astrid Halvorsen", "astrid.halvorsen@mailhaven.example")
COURT = ("Registry, County Court", "registry@countycourt.test")

MATTER_HEAD = ["Matter", "Client", "About", "Lead", "Rate per hour", "Opened", "Status"]
MATTERS = [("2023-00088", "Marlowe Dairy Ltd", "Lease of the Quay Street dairy", "Salome Whitby", 290, "2023-10-02", "Open"), ("2024-00117", "Astrid Halvorsen", "Injury claim against Pickering Mills", "Edmund Thorncastle", 380, "2024-09-16", "Open"),
           ("2024-00121", "Estate of Cedric Marlowe", "Probate", "Salome Whitby", 290, "2024-10-07", "Open"), ("2024-00134", "Kestrel Boats", "Trade mark", "Edmund Thorncastle", 380, "2024-11-18", "Closed"),
           ("2024-00140", "Kestrel Boats", "Claim of a former employee, R. Dunn", "Salome Whitby", 290, "2024-12-09", "Open"), ("2025-00009", "Thea Lindholm", "Divorce", "Salome Whitby", 290, "2025-01-20", "Open"),
           ("2025-00015", "Kestrel Boats", "Supply contract with Brandvik", "Edmund Thorncastle", 380, "2025-02-10", "Open"), ("2025-00021", "Nathaniel Crewe", "Boundary dispute", "Salome Whitby", 290, "2025-02-24", "Open"),
           ("2025-00027", "Astrid Halvorsen", "Sale of a house", "Jonas Pell", 145, "2025-03-31", "Closed"), ("2025-00030", "Harbour Theatre", "Bar licence", "Jonas Pell", 145, "2025-04-07", "Open")]
RATE_NEW = {"Salome Whitby": 310}                        # from 1 July 2025
TIME_HEAD = ["Date", "Who", "Matter", "Hours", "Rate", "Amount", "Note"]


def _time_entries() -> dict[str, list]:
    rng = random.Random(51)
    notes = ["Call with client", "Letter to the other side", "Reading the file", "Draft", "Research", "Meeting", "Review of documents", "Email with client"]
    who_on = {"2023-00088": ["Salome Whitby", "Jonas Pell"], "2024-00117": ["Edmund Thorncastle", "Jonas Pell"], "2024-00121": ["Salome Whitby"], "2024-00140": ["Salome Whitby", "Jonas Pell"],
              "2025-00009": ["Salome Whitby"], "2025-00015": ["Edmund Thorncastle"], "2025-00021": ["Salome Whitby", "Jonas Pell"], "2025-00030": ["Jonas Pell"]}
    rates = {"Salome Whitby": 290, "Edmund Thorncastle": 380, "Jonas Pell": 145}
    out = {}
    for month in ("2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09"):
        rows = []
        for _ in range(17):
            m = rng.choice(list(who_on))
            who = rng.choice(who_on[m])
            hours = rng.choice([0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0])
            day = f"{month}-{rng.randint(1, 28):02d}"
            rate = RATE_NEW.get(who, rates[who]) if month >= "2025-07" else rates[who]
            rows.append((day, who, m, hours, rate, hours * rate, rng.choice(notes)))
        out[month] = sorted(rows)
    return out


TIME = _time_entries()
# bill, client, matter, date, amount, paid so far, [(day, amount)]
BILLS = [("25-031", "Kestrel Boats", "2024-00140", "2025-04-30", 3190.00, [("2025-05-21", 3190.00)]), ("25-034", "Nathaniel Crewe", "2025-00021", "2025-05-12", 2465.00, [("2025-06-10", 1500.00), ("2025-07-15", 965.00)]),
         ("25-039", "Kestrel Boats", "2025-00015", "2025-06-30", 4940.00, [("2025-08-08", 2000.00)]), ("25-041", "Thea Lindholm", "2025-00009", "2025-07-04", 1860.00, []), ("25-046", "Kestrel Boats", "2024-00140", "2025-08-29", 2480.00, []),
         ("25-048", "Marlowe Dairy Ltd", "2023-00088", "2025-09-05", 1395.00, [("2025-09-26", 1395.00)]), ("25-050", "Harbour Theatre", "2025-00030", "2025-09-30", 652.50, [])]
OFFERS = [("2025-03-18", "P", 90000), ("2025-03-20", "H", 260000), ("2025-04-10", "P", 120000), ("2025-04-14", "H", 230000), ("2025-05-06", "P", 150000), ("2025-05-13", "H", 205000), ("2025-06-10", "P", 187500)]

SETTLE_TALK = ["E|I have read your letter and will answer in detail this week.", "G|No hurry on our side, my client's board only meets on Thursdays.", "B|The bundle is with the courier, tracking follows.", "G|Received the bundle, page 44 is missing.", "B|Page 44 is in the second envelope, sorry about that.",
               "E|Please do not contact my client directly again.", "G|That was the insurer, not us. I have told them.", "E|Thank you.", "J|I have numbered the exhibits, the list is on the shared drive.", "E|Good. Please check exhibit 12 against the originals.", "J|Exhibit 12 is fine, only the date stamp is faint.",
               "G|Would a call on Tuesday suit you?", "E|Tuesday at 3 works.", "G|Then I will ring your office at 3.", "B|I have put it in the diary.", "E|The payslips for last year are complete now.", "G|We still wait for the payslips of the second employer.", "J|I have asked the second employer again.",
               "J|The second employer has sent them, scanned upside down.", "G|My client disputes that the guard rail was missing.", "E|There are three witnesses for the guard rail.", "G|One of them left the company in anger.", "E|He left six months later, for another job.", "G|I take your point.",
               "B|Mr. Thorncastle is in court this morning, he will answer in the afternoon.", "G|Noted, thank you.", "E|Can we agree on the list of facts nobody disputes?", "G|Send me a draft and I will mark it up.", "J|The draft is ready for your eyes.", "G|I have three small changes, nothing dramatic.",
               "E|Two of them are fine. The third one changes the meaning.", "G|Then leave the third one out.", "B|The physiotherapist asks who pays for the copy of her notes.", "E|We do, for now.", "G|The insurer would like to see the photographs in colour.", "J|Colour prints go out today.",
               "G|I am on leave next week, my colleague covers for me.", "E|Have a good holiday.", "E|My client is getting tired of this, as you can imagine.", "G|So is mine, believe me.", "B|Please use the new fax number, the old line is gone.", "G|Nobody has faxed us since 2019.",
               "J|I updated the timeline with the two hospital visits.", "E|Please add the day she went back to work part time.", "J|Added.", "G|We may need a few more days.", "E|A few days are fine, a few weeks are not.", "G|Understood.", "E|I would rather settle this than spend two days in court.", "G|There we agree.", "J|The index of the file is up to date again.", "B|Thank you, Jonas."]
# after the two sides had agreed
DEED_TALK = ["B|The courier says tomorrow before noon.", "E|Good. Please make two copies of the deed.", "B|The deed is here, it has nine pages.", "J|Page 7 has the wrong first name, it says Astrud.", "E|Mr. Prewitt, please send page 7 again, the first name is misspelt.", "G|Corrected page is on its way, my apologies.", "B|The new page 7 has arrived.",
             "E|My client signs on Thursday.", "G|Then both signatures will be on it this week.", "J|Both copies are signed and scanned.", "G|Received the scan, thank you.", "E|Please tell the insurer to use the reference of our file.", "G|I have passed that on.", "B|I have written the reference on the cover sheet as well.",
             "E|I will write the closing letter to the client.", "J|Which box does the file go into?", "B|Box 212, the blue one.", "G|My client asks for the photographs back.", "E|They get them back, we keep the scans.", "J|Photographs are packed.", "G|They have arrived, thank you.", "B|There are two tracking slips left over, may I throw them away?", "E|Keep them for a year, please.",
             "G|It was a pleasure, in spite of everything.", "E|Likewise. Until the next one.", "J|The exhibits are back on the shelf.", "B|The file is with the archive now.", "E|Thank you both for the long evenings.", "J|I found one more payslip behind the cabinet.", "B|Then it goes into box 212 too.", "G|I retire next spring, by the way.", "E|I do not believe a word of it."]


def world_law(path, index: bool = True) -> Path:
    """Matters, six months of time entries, bills with part payments, a settlement thread of more than a hundred emails, a hearing that moves."""
    b = Box(path, BEATRIX)
    b.mail("2025-04-07 17:30", BEATRIX, "Matter list", "All,\n\nthe list of our matters as of today is attached. Please check your own lines.\n\nBeatrix", to=[EDMUND, SALOME, JONAS], files=[book("Matter list.xlsx", ("Matters", [MATTER_HEAD, *[[m, c, a, w, r, d(o), s] for m, c, a, w, r, o, s in MATTERS]]))])
    for month, rows in TIME.items():
        nxt = d(month + "-28") + timedelta(days=6)
        b.mail(f"{nxt} 08:50", JONAS, f"Time entries {d(month + '-01'):%B}", f"Beatrix, the hours of {d(month + '-01'):%B} from the clock program.\n\nJonas",
               [book(f"Time entries {month}.xlsx", ("Hours", [TIME_HEAD, *[[d(x[0]), *x[1:]] for x in rows], ["Total", None, None, sum(x[3] for x in rows), None, sum(x[5] for x in rows), None]]))])
    b.mail("2025-06-16 09:00", EDMUND, "Salome's rate", "Beatrix,\n\nfrom 1 July Salome's rate is $310 an hour on all her matters, it was $290. Mine and Jonas's stay. Please write to the clients.\n\nEdmund", to=[BEATRIX, SALOME])
    b.mail("2025-06-18 10:30", BEATRIX, "Our rates from July", "Dear Ms Lindholm,\n\nfrom 1 July 2025 the hourly rate of Salome Whitby will be $310. Work done before that date is billed at the old rate.\n\nBeatrix Vane\nOffice Manager, Thorncastle Vane LLP", to=[("Thea Lindholm", "thea.lindholm@mailhaven.example"), SALOME])
    b.mail("2025-01-21 11:00", SALOME, "Engagement letter Lindholm", "Beatrix, signed letter for the file.\n\nSalome", [word("Engagement letter Lindholm.docx", "Thorncastle Vane LLP", "Engagement letter", "Client: Thea Lindholm. Matter: divorce, 2025-00009.", "We charge $290 per hour for the work of Salome Whitby and $145 per hour for the work of Jonas Pell.",
                                                                                                                 "Before we start you pay a retainer of $2,500, which we set against our last bill.", "Either side may end this agreement in writing with 14 days' notice.", "Signed on January 20, 2025")])
    for no, client, m, day, amount, pays in BILLS:
        to = [(client + " (accounts)" if "Kestrel" in client else client, "accounts@" + client.lower().split()[0] + ".test")]
        bill = b.mail(f"{day} 16:00", BEATRIX, f"Bill {no}", f"Dear client,\n\nour bill {no} in matter {m} is attached. Please pay within 30 days.\n\nBeatrix Vane", to=to,
                      files=[pdf(f"Bill {no}.pdf", "THORNCASTLE VANE LLP", f"Bill {no}", f"Client: {client}", f"Matter: {m}", f"Date: {us(day)}", f"Amount: ${money(amount)}")])
        for pday, part in pays:
            b.mail(f"{pday} 09:35", ("Harbour Bank", "alerts@harbourbank.test"), "Money received", f"A payment of ${money(part)} from {client.upper()} has arrived in your office account.\nReference: bill {no}")
        if no in ("25-041", "25-039"):
            for k in (35, 56):
                x = d(day) + timedelta(days=k)
                b.mail(f"{x} 09:00", BEATRIX, f"Reminder: bill {no}", f"Dear client,\n\nbill {no} is still open, wholly or in part. A copy is attached.\n\nBeatrix Vane", to=to, files=bill.files, thread=bill.thread)

    c = b.mail("2025-03-04 08:00", COURT, "Crewe v. Bassett - notice of hearing", "The hearing in Crewe v. Bassett is fixed for 8 April 2025 at 10:00 in courtroom 3.\n\nThe Registry")
    c = b.reply(c, "2025-03-27 08:00", COURT, "The hearing in Crewe v. Bassett on 8 April 2025 is cancelled because the judge is ill. New date: 20 May 2025 at 10:00, courtroom 3.\n\nThe Registry", to=[BEATRIX])
    b.forward(c, "2025-03-27 09:15", BEATRIX, "Dear Mr. Crewe,\n\nplease note the new date below.\n\nBeatrix Vane", to=[("Nathaniel Crewe", "n.crewe@mailhaven.example"), SALOME])
    c = b.reply(c, "2025-05-14 08:00", COURT, "On the request of the defendant the hearing in Crewe v. Bassett is moved from 20 May 2025 to 16 September 2025 at 14:00. Please note the other room: courtroom 1.\n\nThe Registry", to=[BEATRIX])
    b.reply(c, "2025-05-14 11:20", ("Nathaniel Crewe", "n.crewe@mailhaven.example"), "September?! My neighbour has built half a garage by then.\n\nN. Crewe", to=[BEATRIX, SALOME])
    b.mail("2025-09-16 17:40", SALOME, "Crewe hearing today", "Went well. The judge has seen the plan from 1962 and will decide in writing in about three weeks.\n\nSalome", to=[BEATRIX, EDMUND])
    b.mail("2025-10-07 09:10", COURT, "Crewe v. Bassett - judgment", "Judgment for the claimant. The boundary runs as drawn on the plan of 1962. The defendant removes the foundation of the garage within 60 days and pays costs of $6,400.\n\nThe Registry")

    first = b.mail("2025-03-03 09:30", EDMUND, "Halvorsen v. Pickering Mills - settlement", "Dear Mr. Prewitt,\n\nmy client is ready to talk before we set this down for trial. Is yours?\n\nEdmund Thorncastle", to=[PREWITT, BEATRIX])
    team = {"E": EDMUND, "G": PREWITT, "B": BEATRIX, "J": JONAS}
    offer = {"2025-03-18": "My client offers $90,000 in full and final settlement.", "2025-03-20": "That does not even cover the lost wages. We ask for $260,000.", "2025-04-10": "I can go to $120,000, without any admission.", "2025-04-14": "My client would accept $230,000.",
             "2025-05-06": "New figure from the board: $150,000. They call it final.", "2025-05-13": "We will not go below $205,000.", "2025-06-10": "After a long meeting: $187,500, each side pays its own costs. This offer is open until Friday."}
    for day, side, _a in OFFERS:
        b.reply(first, f"{day} 16:20", PREWITT if side == "P" else EDMUND, f"{offer[day]}\n\n{'Gideon Prewitt' if side == 'P' else 'Edmund Thorncastle'}", to=[EDMUND, BEATRIX] if side == "P" else [PREWITT, BEATRIX])
    rng = random.Random(52)
    talk(b, first, team, SETTLE_TALK, days("2025-03-04", "2025-06-09", 52, rng))
    b.reply(first, "2025-06-11 10:05", ASTRID, "Dear Edmund,\n\nI have slept on it. I am tired and I want this behind me. Please say yes to the 187,500.\n\nAstrid", to=[EDMUND, BEATRIX])
    b.reply(first, "2025-06-12 09:20", EDMUND, "Dear Mr. Prewitt,\n\nmy client accepts. $187,500, each side bears its own costs, payment into our client account by 30 June 2025. Please send the deed.\n\nEdmund Thorncastle", to=[PREWITT, BEATRIX])
    b.reply(first, "2025-06-13 11:45", ("Orla Finnegan", "o.finnegan@prewittstroud.test"), "Dear Mr. Thorncastle,\n\nthe deed is on its way by courier. Mr. Prewitt confirms that the money will be with you by 30 June.\n\nOrla Finnegan\nAssistant to Gideon Prewitt\nDirect line 555-0148", to=[EDMUND, BEATRIX])
    talk(b, first, team, DEED_TALK, days("2025-06-14", "2025-07-01", 14, rng))
    b.reply(first, "2025-07-02 09:00", BEATRIX, "Nothing has arrived in the client account. The 30th was Monday.\n\nBeatrix", to=[EDMUND, PREWITT])
    b.reply(first, "2025-07-03 15:30", PREWITT, "I am embarrassed. The insurer needs one more signature. You will have it by 11 July at the latest.\n\nGideon Prewitt", to=[EDMUND, BEATRIX])
    b.reply(first, "2025-07-14 08:40", EDMUND, "The 11th has passed too. If the money is not here this week I go back to the court.\n\nEdmund Thorncastle", to=[PREWITT, BEATRIX])
    b.reply(first, "2025-07-18 14:10", BEATRIX, "It is here: $187,500 arrived in the client account at noon today.\n\nBeatrix", to=[EDMUND, ASTRID])
    talk(b, first, team, DEED_TALK[14:], days("2025-07-19", "2025-08-08", 18, rng))
    b.mail("2025-04-24 10:00", ("Dr. Valentin Aldous", "v.aldous@shoulderclinic.test"), "Report on Ms Halvorsen", "Dear Mr. Thorncastle, dear Ms Vane,\n\nI examined Ms Halvorsen on Tuesday. My report on her shoulder will follow by post in about ten days.\n\nDr. Valentin Aldous", to=[EDMUND, BEATRIX])
    b.mail("2025-07-22 11:30", SALOME, "Marlowe Dairy lease", "Beatrix,\n\nthe landlord has signed. New lease for Quay Street, five years from 1 September 2025, rent $3,150 a month. We can close it once the bill is paid.\n\nSalome", to=[BEATRIX])
    b.mail("2025-08-12 15:00", SALOME, "Marlowe estate", "Beatrix,\n\nthe tax office wants a new valuation of Cedric Marlowe's paintings before it lets the estate go. That will take until November at least.\n\nSalome", to=[BEATRIX])
    b.mail("2025-05-08 16:00", SALOME, "Dunn against Kestrel", "R. Dunn asks for $18,000. The boss of Kestrel, Mr. Fairweather, wants to offer nothing. I told him $6,000 would be wise. He will think about it.\n\nSalome", to=[BEATRIX, EDMUND])
    b.mail("2025-09-24 12:15", SALOME, "RE: Dunn against Kestrel", "Dunn has taken $7,500. Mr. Fairweather grumbled but signed.\n\nSalome", to=[BEATRIX, EDMUND])
    unseen = Msg("2025-07-09 10:10", ("Bryony Castell", "b.castell@brandvik.test"), [EDMUND, ("Torvald Enger", "t.enger@kestrelboats.test")], "Supply contract, our changes", "Dear Mr. Thorncastle,\n\nwe can live with clause 7. We need 45 days to pay, not 30, and the penalty for late delivery must not go above 5% of the order.\n\nBryony Castell\nBrandvik")
    b.forward(unseen, "2025-07-10 08:30", EDMUND, "Beatrix, please print. Kestrel says yes to 45 days, but the cap has to be 8%.\n\nEdmund", to=[BEATRIX])      # the first email itself is not in this mailbox
    b.mail("2025-07-16 09:25", ("Bryony Castell", "b.castell@brandvik.test"), "RE: Supply contract, our changes", "Dear Mr. Thorncastle,\n\n45 days and 8%, agreed. We sign on Monday.\n\nBryony Castell", to=[EDMUND, BEATRIX])

    fill(b, 56, "2025-01-07", "2025-10-24", 78, [
        (EDMUND, ["Lunch {a}", "Robe", "Library"], ["Beatrix,"], ["please book a table for four on {a}.", "has anybody seen my robe? It is not in the cupboard.", "the library wants its book back."], "Edmund", {"a": ["Tuesday", "Thursday", "Friday"]}),
        (JONAS, ["Copier", "Archive boxes {a}", "Half day"], ["Hi Beatrix,"], ["the copier shows error {a} again.", "I need ten archive boxes.", "I leave at one on Friday if that is fine with you."], "Jonas", {"a": ["31", "E4", "77"]}),
        (("Legal Bulletin", "bulletin@legalbulletin.test"), ["Legal Bulletin {a}"], ["Dear colleague,"], ["this week: {b}. With comments by two judges.", "a short guide to {b} is in this issue."], "Legal Bulletin", {"a": ["no. 3", "no. 9", "no. 14", "no. 27", "no. 33"], "b": ["service by email", "costs orders", "small claims", "expert evidence", "remote hearings"]}),
        (("Seminar Office", "seminars@barseminars.test"), ["Seminar on {a}"], ["Dear Ms Vane,"], ["there are places left for the seminar on {a}.", "early booking for {a} ends on Friday."], "Seminar Office", {"a": ["data protection", "client money", "family law", "file management"]}),
        (None, ["Office closed {a}", "Water cooler"], ["All,"], ["the office is closed on {a}.", "the new water cooler comes tomorrow."], "Beatrix", [EDMUND, SALOME, JONAS], {"a": ["Good Friday", "4 July", "Labor Day"]})])
    return b.build(index)


# ================================================================================================ 6. a travel agency
SORAYA = ("Soraya Penhallow", "soraya@bluelantern.test")
MILO = ("Milo Brandt", "milo@bluelantern.test")
SKYLARK = ("Skylark Air", "tickets@skylarkair.test")
MIRADOURO = ("Hotel Miradouro", "reservas@hotelmiradouro.test")
RENTO = ("Rento Cars", "booking@rentocars.test")
ELENA_L = ("Elena Marsh", "elena.marsh@leedsmail.example")
ELENA_C = ("Elena Marsh", "emarsh@corkpost.example")

# voucher, traveller, address, where, depart, back, price, currency, day of booking
TRIPS = [("8804136700551290", "Elena Marsh", "elena.marsh@leedsmail.example", "Porto", "2025-04-11", "2025-04-15", 742.00, "GBP", "2025-02-06"), ("8804136700551308", "Elena Marsh", "emarsh@corkpost.example", "Seville", "2025-05-02", "2025-05-09", 968.00, "EUR", "2025-02-19"),
         ("8804136700551316", "Conrad Yeo", "conrad.yeo@mailhaven.example", "Oslo", "2025-03-14", "2025-03-17", 611.50, "EUR", "2025-01-23"), ("8804136700551332", "Conrad Yeo", "conrad.yeo@mailhaven.example", "Madeira", "2025-06-20", "2025-06-30", 1890.00, "EUR", "2025-03-11"),
         ("8804136700551357", "Winona Adler", "winona.adler@mailhaven.example", "Kyoto", "2025-10-04", "2025-10-18", 3420.00, "USD", "2025-04-29"), ("8804136700551373", "Conrad Yeo", "conrad.yeo@mailhaven.example", "Tallinn", "2025-09-12", "2025-09-15", 540.00, "EUR", "2025-06-24"),
         ("8804136700551381", "Elena Marsh", "elena.marsh@leedsmail.example", "Split", "2025-08-01", "2025-08-08", 1105.00, "GBP", "2025-05-14"), ("8804136700551399", "Barnaby Ruiz", "barnaby.ruiz@mailhaven.example", "Reykjavik", "2025-11-21", "2025-11-26", 1675.00, "USD", "2025-07-08"),
         ("8804136700551407", "Fatou Keller", "fatou.keller@mailhaven.example", "Vienna", "2025-12-05", "2025-12-08", 598.00, "EUR", "2025-08-27"), ("8804136700551423", "Winona Adler", "winona.adler@mailhaven.example", "Quebec", "2025-07-17", "2025-07-24", 1980.00, "USD", "2025-03-27"),
         ("8804136700551431", "Barnaby Ruiz", "barnaby.ruiz@mailhaven.example", "Naples", "2025-05-23", "2025-05-27", 830.00, "EUR", "2025-04-02")]
QUEBEC_BACK = [("2025-07-02", "Skylark Air", 640.00), ("2025-07-09", "the hotel", 415.00)]                # refunds after the trip was called off

ROOM_HEAD = ["Traveller", "Room", "Arrival", "Diet", "Passport valid until", "Paid"]
# traveller: values in the list of 12 May, values in the list of 9 September (None = not in that list, "" = blank)
LISBON = [("Agatha Brill", ("Double", "2025-11-20", "", "2029-03-11", "yes"), ("Double", "2025-11-20", "", "2029-03-11", "yes")), ("Humphrey Brill", ("Double", "2025-11-20", "Gluten free", "2026-01-20", "yes"), ("Double", "2025-11-20", "Gluten free", "2035-08-19", "yes")),
          ("Corinna Vaz", ("Single", "2025-11-20", "Vegetarian", "2027-07-02", "no"), ("Single", "2025-11-21", "Vegetarian", "2027-07-02", "yes")), ("Dexter Lomax", ("Single", "2025-11-20", "", "2028-11-30", "no"), ("Single", "2025-11-20", "", "2028-11-30", "no")),
          ("Eunice Tarr", ("Twin", "2025-11-20", "No nuts", "2031-02-14", "yes"), ("Twin", "2025-11-20", "", "2031-02-14", "yes")), ("Fabian Tarr", ("Twin", "2025-11-20", "", "2025-12-29", "yes"), ("Twin", "2025-11-20", "", "2025-12-29", "yes")),
          ("Gudrun Ekholm", ("Single", "2025-11-19", "Vegan", "2030-05-05", "yes"), None), ("Hollis Penn", ("Double", "2025-11-20", "", "2026-02-08", "no"), ("Double", "2025-11-20", "", "2026-02-08", "no")),
          ("Imelda Penn", ("Double", "2025-11-20", "Vegetarian", "2029-09-23", "no"), ("Double", "2025-11-20", "Vegetarian", "2029-09-23", "yes")), ("Jarvis Oduya", None, ("Single", "2025-11-20", "Halal", "2032-12-01", "yes")),
          ("Katrin Moll", ("Single", "2025-11-20", "", "2027-04-17", "yes"), ("Single", "2025-11-22", "Vegetarian", "2027-04-17", "yes")), ("Lorcan Weir", None, ("Single", "2025-11-20", "", "2026-03-15", "no"))]
COMMISSION = {"Skylark Air": [("April", 412.00, "EUR"), ("May", 388.50, "EUR"), ("June", 297.25, "EUR"), ("July", 505.00, "EUR")], "Hotel Miradouro": [("April", 120.00, "EUR"), ("May", 0.00, "EUR"), ("June", 86.00, "EUR"), ("July", 143.50, "EUR")],
              "Rento Cars": [("April", 65.00, "USD"), ("May", 91.00, "USD"), ("June", 48.00, "USD"), ("July", 77.50, "USD")]}

HONEY_TALK = ["O|We both hate getting up early, please no flights before 9.", "S|Noted, nothing before 9.", "O|Is it very windy there in September?", "S|Some days, but the water is at its warmest.", "O|Tunde wants to learn how to sail.", "S|There is a school at the harbour, I will ask for their prices.",
              "O|Do we need a car on the island?", "S|Two days are enough, the bus goes everywhere else.", "O|My mother asks if there are doctors on the island.", "S|There is a clinic in the main town, tell her not to worry.", "O|We would like a sea view if it does not double the price.", "S|I will look for one with a small balcony.",
              "O|Can we bring the wedding dress as hand luggage?", "S|I will ask the airline.", "S|The airline says yes, if it is in one bag.", "O|Wonderful, thank you!", "O|Tunde has a new passport, do you need the number?", "S|Yes please, before we book the flights.", "O|Is breakfast included?", "S|Yes, until 11, so you can sleep.",
              "O|What do people wear there in the evening?", "S|Anything you like, bring a light jacket.", "O|How long is the ferry?", "S|About three and a half hours with the fast one.", "O|I get seasick, is there a pill for that?", "S|Your chemist will know, sit in the middle of the boat.", "O|We are so looking forward to this.", "S|It will be lovely, promise.",
              "O|Can we pay in two parts?", "S|Of course, half now and half in August.", "O|Do they have vegetarian food everywhere?", "S|More than enough, try the potatoes of the island.", "O|Tunde asks if we can rent bicycles.", "S|You can, but it is hilly. I would take the electric ones.", "O|What about tips, how much is normal?", "S|A few euros on the table are fine.",
              "O|Is there a beach for beginners with waves?", "S|The south-west side, there are schools as well.", "O|My cousin was there last year and still talks about the cheese.", "S|She is right about the cheese.", "O|Do we have to print anything?", "S|Only the voucher, the rest is on your phone.", "O|I have started packing. Is that too early?", "S|Never too early."]


def world_travel(path, index: bool = True) -> Path:
    """Bookings in three currencies with 16-digit vouchers, two travellers of one name, a rooming list in two versions, a honeymoon thread."""
    b = Box(path, SORAYA)
    for v, who, addr, where, out, back, price, cur, day in TRIPS:
        ask = b.mail(f"{day} 09:10", (who, addr), f"Trip to {where}", f"Hi Soraya,\n\nI'd like to go to {where} from {nice(out)} to {nice(back)}. Can you find me something nice?\n\n{who}")
        b.reply(ask, f"{day} 15:40", SORAYA, f"Dear {who.split()[0]},\n\nall booked: {where}, {nice(out)} to {nice(back)}, {cur} {money(price)} for flight and hotel together. Your voucher number is {v}, please have it with you.\n\nSoraya Penhallow\nBlue Lantern Travel", quote=">",
                files=[pdf(f"Voucher {v}.pdf", "BLUE LANTERN TRAVEL", f"Voucher {v}", f"Traveller: {who}", f"Destination: {where}", f"From {us(out)} to {us(back)}", f"Price: {cur} {money(price)}")])
        near = d(out) - timedelta(days=5)                        # the last two trips are still to come
        if near <= d("2025-11-05"):
            b.mail(f"{near} 06:30", SKYLARK, f"Check-in open: {where}", f"Dear agent,\n\ncheck-in for {who} to {where} is open.\nVoucher {v}\n\nSkylark Air")
    b.mail("2025-06-26 10:00", ("Winona Adler", "winona.adler@mailhaven.example"), "Quebec - I can't go", "Dear Soraya,\n\nI broke my ankle, so no Quebec for me. Please call it off and get back what you can. Kyoto stays of course.\n\nWinona")
    b.mail("2025-06-26 12:30", SORAYA, "RE: Quebec - I can't go", "Oh no, get well soon! I have cancelled Quebec. The travel insurance will not pay for it, but I will ask the airline and the hotel for as much as I can.\n\nSoraya", to=[("Winona Adler", "winona.adler@mailhaven.example")])
    b.mail("2025-07-02 07:15", SKYLARK, "Refund for voucher 8804136700551423", "Dear agent,\n\nwe refund USD 640.00 for the cancelled flight of Winona Adler.\n\nSkylark Air")
    b.mail("2025-07-09 11:20", ("Auberge du Vieux Port", "bonjour@aubergevieuxport.test"), "Adler, July", "Dear Soraya,\n\nwe give Ms Adler USD 415.00 back, the first night we have to keep.\n\nAuberge du Vieux Port")

    def rooms(i):
        return [ROOM_HEAD, *[[n, r[0], d(r[1]), r[2], d(r[3]), r[4]] for n, *v in LISBON if (r := v[i])]]
    b.mail("2025-05-12 14:00", MILO, "Lisbon group - rooming list", "Soraya, the list for Lisbon (20 to 25 November) as of today.\n\nMilo", [book("Lisbon rooming list.xlsx", ("Lisbon", rooms(0)))])
    b.mail("2025-09-09 14:00", MILO, "Lisbon group - rooming list NEW", "Soraya, new list, please use only this one. Mrs. Ekholm has cancelled, two others came in.\n\nMilo", [book("Lisbon rooming list.xlsx", ("Lisbon", rooms(1)))])
    b.mail("2025-09-10 09:20", ("Eunice Tarr", "eunice.tarr@mailhaven.example"), "My allergy", "Dear Mr. Brandt, dear Ms Penhallow,\n\nI hope the hotel knows about my nut allergy, I told you in spring. It is serious.\n\nEunice Tarr", to=[MILO, SORAYA])
    b.mail("2025-09-15 16:45", ("Dexter Lomax", "dexter.lomax@mailhaven.example"), "Lisbon paid", "Hello,\n\nI paid for Lisbon this morning at the bank, slip number 77120.\n\nDexter Lomax", to=[SORAYA, MILO])
    b.mail("2025-09-16 09:00", MILO, "RE: Lisbon paid", "Money from Dexter Lomax is in. Still open: the two others.\n\nMilo")
    b.mail("2025-09-23 08:10", MIRADOURO, "Group Blue Lantern 20-25 November", "Dear Ms Penhallow,\n\nwe confirm your group: EUR 89.00 per room and night, breakfast included, city tax of EUR 4.00 per person and night to be paid at the hotel. The conference room on the 5th floor is free for your welcome drink.\n\nHotel Miradouro, Lisbon")
    b.mail("2025-09-24 10:30", SKYLARK, "Group flights Lisbon", "Dear agent,\n\nseats, times and flight numbers of your Lisbon group are in the attached workbook.\n\nSkylark Air", [damaged("Group flights.xlsx", 601)])

    for name, rows in COMMISSION.items():
        mail = {"Skylark Air": SKYLARK, "Hotel Miradouro": MIRADOURO, "Rento Cars": RENTO}[name]
        b.mail("2025-08-05 07:00", mail, f"Commission April to July - {name}", f"Dear partner,\n\nyour commission is in the attached file.\n\n{name}", [book(f"Commission {name}.xlsx", [["Month", "Amount", "Currency"], *[list(r) for r in rows], ["Total", sum(r[1] for r in rows), rows[0][2]]])])
    b.mail("2025-08-07 08:30", RENTO, "Commission July - correction", "Dear partner,\n\nwe forgot one car in July. Your commission for July is USD 101.50 and not 77.50. The other months are right.\n\nRento Cars")

    couple = ("Ngozi Okafor", "ngozi.okafor@mailhaven.example")
    first = b.mail("2025-04-28 20:15", couple, "Our honeymoon!", "Hi Soraya,\n\nTunde and I get married on 6 September! We dream of Santorini, twelve nights or so, leaving on 8 September. Our budget is EUR 4,000 for both of us.\n\nNgozi")
    team = {"O": couple, "S": SORAYA}
    rng = random.Random(62)
    talk(b, first, team, HONEY_TALK, days("2025-04-29", "2025-05-21", 20, rng))
    b.reply(first, "2025-05-06 11:00", SORAYA, "Dear Ngozi,\n\nSantorini in early September: the two hotels you like are EUR 5,300 and EUR 5,650 for twelve nights. Have you thought about Naxos? It is quieter and half the price.\n\nSoraya", to=[couple])
    b.reply(first, "2025-05-22 21:30", couple, "We talked all evening. It's going to be Naxos, not Santorini, and only ten nights, we leave on 10 September so that we can sleep after the party. We can go up to EUR 4,200.\n\nNgozi", to=[SORAYA])
    b.reply(first, "2025-05-26 10:45", SORAYA, "Dear Ngozi,\n\nbooked! Naxos, Hotel Galini, 10 to 20 September 2025, with sea view, EUR 4,130.00 for both of you with flights and ferry.\n\nSoraya", to=[couple])
    talk(b, first, team, HONEY_TALK[20:], days("2025-05-27", "2025-09-08", 24, rng))
    b.reply(first, "2025-08-18 09:05", SORAYA, "Dear Ngozi,\n\nthe ferry on 10 September does not sail, there is a strike. I have put you on the ferry of 11 September at 07:30 and a night in Athens is on us. The rest stays the same.\n\nSoraya", to=[couple])
    b.mail("2025-09-22 19:00", couple, "We're back", "Dear Soraya,\n\nit was perfect. Tunde can sail now, sort of. We'll come by with baklava.\n\nNgozi")

    b.mail("2025-03-19 13:00", ("Rufus Dray", "rufus.dray@mailhaven.example"), "Complaint about Oslo", "Dear Ms Penhallow,\n\nmy friend Conrad Yeo and I shared a room in Oslo. The heating was broken for two of the three nights. The hotel manager, a Mrs. Aasen, promised us EUR 90 back. Can you help us get it?\n\nRufus Dray")
    b.mail("2025-04-01 09:30", SORAYA, "RE: Complaint about Oslo", "Dear Mr. Dray,\n\nMrs. Aasen has now sent EUR 90.00, I pass it on to Conrad's card today.\n\nSoraya", to=[("Rufus Dray", "rufus.dray@mailhaven.example")])
    b.mail("2025-10-20 17:20", ("Winona Adler", "winona.adler@mailhaven.example"), "Kyoto was a dream", "Dear Soraya,\n\nthank you, thank you. Next year I want to walk the old pilgrim path, can you send me something about it?\n\nWinona")
    b.mail("2025-10-21 09:00", SORAYA, "RE: Kyoto was a dream", "Dear Winona,\n\nI will send you the brochure of the pilgrim path with the prices as soon as the new one is printed.\n\nSoraya", to=[("Winona Adler", "winona.adler@mailhaven.example")])

    fill(b, 65, "2025-01-07", "2025-10-30", 70, [
        (("Travel Trade News", "news@traveltrade.test"), ["Travel Trade News {a}"], ["Good morning,"], ["today: {b}. And a look at winter bookings.", "why agents talk about {b}."], "Travel Trade News", {"a": ["Monday", "Wednesday", "Friday"], "b": ["night trains", "river cruises", "new airport slots", "rail passes", "strikes in summer"]}),
        (("Sunwise Tours", "offers@sunwisetours.test"), ["Last places: {a}", "Agents' prices {a}"], ["Dear partner,"], ["we still have rooms in {a} for the whole month.", "sell {a} this week and get a bonus point."], "Sunwise Tours", {"a": ["Malta", "Corfu", "Tenerife", "Djerba", "Cyprus"]}),
        (MILO, ["Shop window", "Late today", "Brochures {a}"], ["Hi Soraya,"], ["the poster in the window has come down again.", "I am late, the tram stands still.", "the {a} brochures are here, four boxes."], "Milo", {"a": ["winter", "summer", "cruise"]}),
        (None, ["Opening hours {a}", "Team breakfast"], ["Hi Milo,"], ["we close at one on {a}.", "breakfast is on me on {a}."], "Soraya", [MILO], {"a": ["Thursday", "Friday", "Saturday"]}),
        (RENTO, ["New cars in {a}", "Price list {a}"], ["Dear partner,"], ["we have small electric cars in {a} now.", "nothing changes in {a} this season."], "Rento Cars", {"a": ["Porto", "Palermo", "Malaga"]})])
    return b.build(index)


# ================================================================================================ 7. a non-profit with donors and grants
WINIFRED = ("Winifred Abernathy", "winifred@riverbanktrust.test")
KINDLY = ("Kindly Platform", "no-reply@kindlyplatform.test")
OSKAR_T = ("Oskar Lindgaard", "treasurer@riverbanktrust.test")
MEALS_BY = ("Philomena Drury", "kitchen@riverbanktrust.test")
FUNDS = ["General", "Winter meals", "Van appeal"]


def _donations() -> list[tuple]:
    """day, reference, donor, amount, fund: what the giving platform reported, one email each."""
    rng = random.Random(71)
    names = ["Alma Verhoeven", "Cosmo Reddy", "Delia Frost", "Ephraim Stone", "Florian Beck", "Gwendolyn Ash", "Hester Moy", "Ignatius Poole", "Jemima Larch", "Kwame Boateng", "Leonie Hurst", "Magda Orban", "Nestor Quiroga", "Ophelia Dunn", "Percival Yates"]
    rows = [(f"2025-{m:02d}-05", "Bob Tillerman", 40.0, "General") for m in range(1, 12)]
    rows += [("2025-04-17", "Robert Tillerman", 500.0, "Van appeal"), ("2025-06-11", "Cyprian Holt", 1000.0, "Van appeal"), ("2025-03-21", "Delia Frost", 1250.0, "Van appeal")]
    for _ in range(52):
        rows.append((f"2025-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}", rng.choice(names), float(rng.choice([10, 15, 20, 25, 30, 50, 60, 75, 100, 150, 200])), rng.choice(FUNDS)))
    rows.sort()
    return [(day, f"KP-2025-{1041 + 7 * i:06d}", who, a, f) for i, (day, who, a, f) in enumerate(rows)]


DONATIONS = _donations()
CHARGEBACK = next(x for x in DONATIONS if x[2] == "Cyprian Holt")
TWICE = [DONATIONS[9], DONATIONS[33]]                                                     # the platform sent these notices twice
CHEQUES = [("2025-02-10", "Tillerman, Robert", 250.00, "Winter meals"), ("2025-03-03", "Quarry Lane Church", 800.00, "General"), ("2025-05-22", "Moy, Hester", 120.00, "General"), ("2025-07-14", "Rotary friends of Alder Bay", 1500.00, "Van appeal"),
           ("2025-09-29", "Ash, Gwendolyn", 300.00, "Winter meals"), ("2025-10-20", "Quarry Lane Church", 650.00, "Winter meals")]
# donor, pledged at the gala, paid by the list of 12 May
PLEDGES = [("Orrin Pace", 2500, 0), ("Beatrice Lam", 1000, 1000), ("Harlan Voss", 500, 250), ("Sylvie Marchetti", 1500, 0), ("Tidewell Bakery", 750, 750), ("Ursula Finch", 300, 0), ("Victor Nakamura", 2000, 500), ("Wendeline Roos", 400, 400), ("Zachary Hume", 600, 0)]
PLEDGE_LATER = [("2025-06-03", "Orrin Pace", 1000), ("2025-06-20", "Sylvie Marchetti", 1500), ("2025-07-08", "Harlan Voss", 250), ("2025-09-02", "Orrin Pace", 700), ("2025-09-18", "Victor Nakamura", 900)]
PLEDGE_OFF = ("2025-08-11", "Zachary Hume")
GRANT_HEAD = ["Funder", "For", "Asked", "Awarded", "Status"]
GRANTS = [("Calloway Foundation", "Kitchen staff", 40000, None, "Waiting"), ("Hollin Trust", "Cold store", 22000, None, "Waiting"), ("City Food Fund", "Winter meals", 15000, 15000, "Awarded"), ("Emberley Family Fund", "Van", 9000, 6000, "Awarded"),
          ("Northmoor Bank", "Volunteers' training", 5000, 0, "Declined"), ("Saltmarsh Lottery", "New floor", 12500, None, "Waiting")]
MEALS = {"2025-01": 1840, "2025-02": 1795, "2025-03": 1610, "2025-04": 1420, "2025-05": 1385, "2025-06": 1290, "2025-07": 1175, "2025-08": 1230, "2025-09": 1480, "2025-10": 1705, "2025-11": 1960}
MEALS_WRONG = ("2025-06", 1920)                    # as first reported; put right a week later
VOL_HEAD = ["Name", "Day", "Hours", "Place"]
VOLUNTEERS = [("Kit Sorensen", "2025-07-05", 4, "Kitchen"), ("Sorensen, Christopher", "2025-07-19", 5, "Van"), ("Amina Yusuf", "2025-07-05", 3, "Kitchen"), ("Amina Yusuf", "2025-08-02", 6, "Kitchen"), ("Rudi Falk", "2025-07-12", 2.5, "Door"), ("Rudi Falk", "2025-08-23", 4, "Door"),
              ("Kit Sorensen", "2025-08-16", 3.5, "Kitchen"), ("Paloma Greer", "2025-08-09", 7, "Van"), ("Paloma Greer", "2025-09-06", 5, "Van"), ("Amina Yusuf", "2025-09-13", 4, "Kitchen"), ("Christopher Sorensen", "2025-09-20", 6, "Van"), ("Lubna Aziz", "2025-09-27", 3, "Kitchen"), ("Rudi Falk", "2025-09-27", 3, "Door")]


def world_charity(path, index: bool = True) -> Path:
    """Donation notices one by one, a gift taken back, notices sent twice, cheques, pledges paid in parts, grants decided later."""
    b = Box(path, WINIFRED)
    for day, ref, who, a, f in DONATIONS:
        text = f"Hello Riverbank Food Trust,\n\nyou have received a new donation.\n\nDonor: {who}\nAmount: ${money(a)}\nFor: {f}\nReference: {ref}\n\nKindly Platform"
        m = b.mail(f"{day} 13:{int(ref[-2:]) % 60:02d}", KINDLY, f"New donation from {who}", text)
        if (day, ref, who, a, f) in TWICE:
            b.mail(f"{d(day) + timedelta(days=1)} 06:00", KINDLY, f"New donation from {who}", text, thread=m.thread)
    b.mail(f"{d(CHARGEBACK[0]) + timedelta(days=6)} 09:00", KINDLY, f"Donation reversed: {CHARGEBACK[1]}", f"Hello Riverbank Food Trust,\n\nthe bank of the card holder has reversed the donation {CHARGEBACK[1]} of ${money(CHARGEBACK[3])}. The amount has been taken back from your balance.\n\nKindly Platform")
    b.mail("2025-06-18 10:10", ("Cyprian Holt", "cyprian.holt@mailhaven.example"), "My donation", "Dear Mrs. Abernathy,\n\nmy bank thought the donation was fraud, how silly. I will send it again in the new year when I have the new card.\n\nCyprian Holt")
    b.mail("2025-11-03 11:00", OSKAR_T, "Cheques this year", "Winifred, all cheques we banked so far this year.\n\nOskar", [book("Cheques 2025.xlsx", ("Cheques", [["Date", "Donor", "Amount", "For"], *[[d(x[0]), *x[1:]] for x in CHEQUES], ["Total", None, sum(x[2] for x in CHEQUES), None]]))])
    b.mail("2025-04-18 09:30", ("Bob Tillerman", "bob.tillerman@mailhaven.example"), "The $500 for the van", "Dear Winifred,\n\nin case you wonder: the donation for the van yesterday is from me too, my bank card says Robert. Same with the cheque in February.\n\nBob")
    b.mail("2025-05-12 09:00", OSKAR_T, "Gala pledges", "Winifred, what people pledged at the gala on Saturday and what has already come in.\n\nOskar", [book("Gala pledges.xlsx", ("Pledges", [["Donor", "Pledged", "Paid", "Status"], *[[n, p, q, "Paid" if p == q else "Part paid" if q else "Open"] for n, p, q in PLEDGES],
                                                                                                                                                                             ["Total", sum(x[1] for x in PLEDGES), sum(x[2] for x in PLEDGES), None]]))])
    for day, who, a in PLEDGE_LATER:
        b.mail(f"{day} 15:00", OSKAR_T, f"Gala money from {who}", f"Winifred,\n\n${money(a)} from {who} arrived today for the gala pledge.\n\nOskar")
    b.mail(f"{PLEDGE_OFF[0]} 18:30", ("Zachary Hume", "z.hume@mailhaven.example"), "My pledge", "Dear Winifred,\n\nI have lost my job and cannot keep the promise I made at the gala. I hope you understand.\n\nZachary Hume")
    b.mail("2025-08-12 08:45", WINIFRED, "RE: My pledge", "Dear Zachary,\n\nof course. Forget the $600, we have crossed it out. Come and eat with us any time.\n\nWinifred", to=[("Zachary Hume", "z.hume@mailhaven.example"), OSKAR_T])

    b.mail("2025-03-28 10:30", OSKAR_T, "Grant tracker", "Winifred, where we stand with the grants.\n\nOskar", [book("Grant tracker.xlsx", ("Grants", [GRANT_HEAD, *[list(g) for g in GRANTS]]))])
    c = b.mail("2025-05-30 14:00", ("Isolde Calloway", "grants@callowayfoundation.test"), "Your application for the kitchen staff", "Dear Mrs. Abernathy,\n\nour board has decided to support your kitchen staff with $25,000. We know that you asked for $40,000. You will receive $15,000 in July and $10,000 after we have read your interim report, which we expect by 31 January 2026.\n\nIsolde Calloway\nCalloway Foundation")
    b.forward(c, "2025-05-30 14:30", WINIFRED, "Oskar, not everything but wonderful!\n\nWinifred", to=[OSKAR_T])
    b.mail("2025-07-15 11:00", OSKAR_T, "Calloway money is here", "The first $15,000 from Calloway arrived today.\n\nOskar")
    b.mail("2025-06-24 09:20", ("Hollin Trust", "office@hollintrust.test"), "Your application for a cold store", "Dear Mrs. Abernathy,\n\nwe are sorry that we cannot support your cold store this year. Our rules ask for signed accounts of the last year, and the accounts for 2024 which you sent us were not signed by your auditor. You are welcome to apply again from January.\n\nHollin Trust")
    b.mail("2025-09-09 16:00", ("Saltmarsh Lottery", "awards@saltmarshlottery.test"), "Good news about your floor", "Dear Riverbank Food Trust,\n\nyour new floor will be paid in full: $12,500. The money comes within 30 days.\n\nSaltmarsh Lottery")
    b.mail("2025-10-14 10:05", ("Bernard Lisle", "b.lisle@lislelaw.test"), "Estate of Mrs. Quennell", "Dear Mrs. Abernathy,\n\nthe late Mrs. Dorothea Quennell has remembered your trust in her will. How much it will be depends on the sale of her house. I will write to you when the sale is done.\n\nBernard Lisle, solicitor")

    for month, n in MEALS.items():
        nxt = d(month + "-28") + timedelta(days=5)
        told = MEALS_WRONG[1] if month == MEALS_WRONG[0] else n
        b.mail(f"{nxt} 08:00", MEALS_BY, f"Kitchen report {d(month + '-01'):%B}", f"Dear Winifred,\n\nin {d(month + '-01'):%B} we served {told:,} meals. " + {"2025-02": "The big oven was out for three days.", "2025-07": "Many families are away.", "2025-10": "The queue is longer every week.", "2025-11": "We ran out of soup twice."}.get(month, "Everything went as usual.") + "\n\nPhilomena Drury")
    b.mail("2025-07-10 08:20", MEALS_BY, "June number was wrong", "Dear Winifred,\n\nI swapped two digits in my report for June: it was 1,290 meals, not 1,920. Sorry!\n\nPhilomena")
    b.mail("2025-10-02 12:00", ("Lubna Aziz", "lubna.aziz@mailhaven.example"), "Volunteer hours July to September", "Hi Winifred,\n\nthe hours from the paper sheets, typed as people wrote them. Kit signs with his full name when he is on the van :-)\n\nLubna", [csv_file("volunteer_hours_q3.csv", [VOL_HEAD, *VOLUNTEERS])])
    b.mail("2025-02-20 10:00", WINIFRED, "Van appeal", "Dear friends,\n\nour old van will not survive another winter. We need $18,000 for a used one with a cooling box. Please help!\n\nWinifred Abernathy\nRiverbank Food Trust", to=[("Friends of Riverbank", "friends@riverbanktrust.test")])
    b.mail("2025-09-05 17:00", OSKAR_T, "We have a van!", "Winifred,\n\nI signed today: $16,400 for the white one with 41,000 miles, cooling box included. The dealer, a Mr. Tobin Ashworth, throws in winter tyres.\n\nOskar")
    b.mail("2025-09-30 09:45", ("Fieldnote Research", "team@fieldnote.test"), "Results of the donor survey", "Dear Mrs. Abernathy,\n\nattached are all answers from your 212 donors with the scores per question.\n\nFieldnote Research", [damaged("Donor survey.xlsx", 701)])
    b.mail("2025-11-21 19:00", WINIFRED, "Christmas dinner", "Dear all,\n\nthe Christmas dinner is on 18 December at 17:00 in St. Brannock's hall, not in our kitchen, as we expect more than 200 guests. Helpers please come at 14:00.\n\nWinifred", to=[("Volunteers", "volunteers@riverbanktrust.test")])

    fill(b, 72, "2025-01-07", "2025-12-05", 52, [
        (MEALS_BY, ["Freezer", "Onions", "Helpers on {a}"], ["Dear Winifred,"], ["the freezer makes a strange noise again.", "a farmer brought a whole trailer of onions, any ideas?", "I need two more helpers on {a}."], "Philomena", {"a": ["Monday", "Wednesday", "Saturday"]}),
        (("Charity Forum", "digest@charityforum.test"), ["Digest {a}"], ["Hello,"], ["people talk about {b} this week.", "the best answer of the week is about {b}."], "Charity Forum", {"a": ["no. 5", "no. 18", "no. 22", "no. 37", "no. 44"], "b": ["thank-you letters", "volunteer insurance", "food safety", "gift tax rules", "bookkeeping"]}),
        (OSKAR_T, ["Bank", "Receipts please", "Away on {a}"], ["Winifred,"], ["the bank wants a new signature from you.", "please give me the receipts of last week.", "I am away on {a}."], "Oskar", {"a": ["Friday", "Monday and Tuesday"]}),
        (("Harvest Wholesale", "orders@harvestwholesale.test"), ["Delivery on {a}"], ["Dear customer,"], ["your delivery comes on {a} between 7 and 9.", "rice is short this month, we send pasta instead on {a}."], "Harvest Wholesale", {"a": ["Tuesday", "Thursday", "Friday"]}),
        (None, ["Rota {a}", "Hygiene training"], ["Dear all,"], ["the rota for week {a} hangs by the door.", "please bring your certificate to the hygiene training."], "Winifred", [("Volunteers", "volunteers@riverbanktrust.test")], {"a": ["4", "17", "29", "36", "48"]})])
    return b.build(index)


# ================================================================================================ 8. a freight company (the big one)
LUCIEN = ("Lucien Barragan", "lucien@tidewaterfreight.test")
TRACKER = ("Tidewater Tracking", "tracking@tidewaterfreight.test")
YARD = ("Harbor Terminal", "yard@harborterminal.test")
DELPHA = ("Delpha Mooney", "delpha@tidewaterfreight.test")
CASIMIR = ("Casimir Roth", "c.roth@halcyonpianos.test")
FREIGHT_CUSTOMERS = {"Pinnacle Tiles": ("Toledo", "R. Osgood"), "Oakhurst Cycles": ("Denver", "J. Marlin"), "Halcyon Pianos": ("Nashville", "C. Roth"), "Verdance Seeds": ("Boise", "T. Amsel"), "Mirrormere Glass": ("Reno", "P. Lacey"),
                     "Sable & Finch Furniture": ("Omaha", "G. Finch"), "Brightwater Pumps": ("Tulsa", "H. Oyelaran"), "Juniper Outdoor": ("Spokane", "W. Teague"), "Tamsin Ceramics": ("Dayton", "E. Tamsin")}
FREIGHT_PORTS = ["Valencia", "Izmir", "Busan", "Gdansk", "Santos", "Haiphong"]
DELAYS = ["port congestion", "customs hold", "a storm", "a truck breakdown", "missing papers"]


def _shipments() -> list[dict]:
    rng = random.Random(81)
    out = []
    day0 = d("2025-01-02")
    for i in range(132):
        booked = day0 + timedelta(days=int(i * 2.6) + rng.randint(0, 2))
        cust = rng.choice(list(FREIGHT_CUSTOMERS))
        promised = booked + timedelta(days=rng.randint(32, 44))
        late = rng.choice([0, 0, 0, 0, 0, 1, 2, 3, 5, 8, 12])
        done = promised + timedelta(days=late) if late else promised - timedelta(days=rng.randint(0, 2))
        reason = rng.choice(DELAYS) if late else ""
        out.append({"ref": f"TWF-{104200 + i * 3:07d}", "customer": cust, "container": f"TWLU {418000 + (i * 7919) % 90000:06d}-{(i * 5 + 3) % 10}", "origin": rng.choice(FREIGHT_PORTS), "to": FREIGHT_CUSTOMERS[cust][0],
                    "kg": rng.randint(38, 240) * 100, "charge": float(rng.randint(180, 640) * 10), "booked": booked, "promised": promised, "late": late, "reason": reason, "done": done if done <= d("2025-12-22") else None, "signed": FREIGHT_CUSTOMERS[cust][1]})
    return out


SHIPMENTS = _shipments()
LOST = next(s for s in SHIPMENTS if s["customer"] == "Halcyon Pianos" and s["booked"] >= d("2025-05-20") and s["done"])
LOST["reason"] = "a search for the container"
# fuel surcharge: from, percent
FUEL = [("2025-01-01", 11.0), ("2025-04-01", 12.5), ("2025-08-01", 10.5), ("2025-11-01", 13.0)]
# detention charges of the third quarter: container, days, rate, amount (a container may be charged twice, for two stays)
_Q3 = [s for s in SHIPMENTS if s["done"] and "2025-07-01" <= s["done"].isoformat() <= "2025-09-30"]
DETENTION = [(_Q3[i]["container"], _Q3[i]["ref"], n, 85.0, n * 85.0) for i, n in ((1, 3), (4, 2), (7, 6), (7, 1), (11, 4), (15, 2), (19, 5), (23, 3))]
DETENTION_OFF = DETENTION[2]

LOST_TALK = ["C|Any news from the yard?", "L|Not yet, they walk the rows now.", "Y|Night shift has not seen it.", "D|I called the ship's agent, it did come off the ship.", "C|I have a concert hall waiting for four grand pianos.", "L|I understand, this is on top of my list.", "Y|We checked the cameras of gate 2, nothing.",
             "D|Gate 3 has no camera since the storm.", "L|Can you check the empties too, please?", "Y|Empties are checked, not there.", "C|How can one lose a thing of twelve metres?", "L|I ask myself the same.", "D|Customs has it as released, so it is not with them.", "Y|The stacker driver of that day is on holiday, back on Monday.",
             "C|Please call me, not only write.", "L|I just tried, your line was busy.", "D|I sent the photos of the seal to the yard.", "Y|Photos received.", "C|The tuner costs me $400 for every day he waits.", "L|Please keep the bills of the tuner.", "Y|We go through the reefers this afternoon.", "D|Insurance asks for the packing list.",
             "C|Packing list was in my first mail.", "D|Found it, thanks.", "L|The terminal manager is involved now.", "Y|Rows 1 to 9 are done.", "Y|Rows 20 to 31 are done.", "C|Is somebody working on this at the weekend?", "L|Yes, Delpha is on call.", "D|Nothing new tonight, sorry."]


def world_freight(path, index: bool = True) -> Path:
    """About two thousand emails: a status notice for every step of 132 shipments, much noise, one lost container, waiting charges."""
    b = Box(path, LUCIEN)
    rng = random.Random(82)

    def at(day, lo=5, hi=20):
        return f"{day.isoformat()} {rng.randint(lo, hi):02d}:{rng.randint(0, 59):02d}"
    for s in SHIPMENTS:
        th = f"t:{s['ref']}"
        end = d("2025-12-23")
        length = (s["promised"] - s["booked"]).days
        steps = [(s["booked"], "Booked", f"Weight: {s['kg']:,} kg\nFreight charge: ${money(s['charge'])}\nPromised delivery: {us(s['promised'])}"), (s["booked"] + timedelta(days=2), "Container assigned", f"Container: {s['container']}"),
                 (s["booked"] + timedelta(days=4), "Gate in", f"The container {s['container']} is in the port of {s['origin']}."), (s["booked"] + timedelta(days=6), "Departed", f"The ship has left {s['origin']}."),
                 (s["booked"] + timedelta(days=length // 2), "On the water", "No change."), (s["booked"] + timedelta(days=length - 10), "Arrived in port", "Unloading has started."), (s["booked"] + timedelta(days=length - 7), "Customs", "Papers handed in."),
                 (s["booked"] + timedelta(days=length - 5), "Customs cleared", "Released.")]
        if s["late"]:
            steps.append((s["promised"] - timedelta(days=1), "Delay", f"The delivery will be late because of {s['reason']}. We will tell you the new date as soon as we have it."))
        if s["done"]:
            steps.append((s["done"], "Delivered", f"Delivered in {s['to']} on {us(s['done'])}.\nPromised delivery: {us(s['promised'])}\nSigned by: {s['signed']}"))
        for day, name, text in steps:
            if day <= end:
                b.mail(at(day), TRACKER, f"{s['ref']}: {name}", f"Shipment {s['ref']} for {s['customer']}, {s['origin']} to {s['to']}\nStatus: {name}\n{text}\n\nThis is an automatic message.", thread=th)

    for day, pct in FUEL[1:]:
        told = d(day) - timedelta(days=12)
        b.mail(f"{told} 09:00", ("Transcoast Carriers", "rates@transcoast.test"), "Fuel surcharge", f"Dear customer,\n\nfrom {us(day)} our fuel surcharge is {pct}%. This holds until further notice.\n\nTranscoast Carriers")
    b.mail("2025-01-03 09:00", ("Transcoast Carriers", "rates@transcoast.test"), "Terms for 2025", "Dear customer,\n\nhappy new year. Our rates stay the same. The fuel surcharge starts the year at 11.0%.\n\nTranscoast Carriers")
    rows = [list(x) for x in DETENTION]
    b.mail("2025-10-06 08:00", YARD, "Waiting charges July to September", "Dear Mr. Barragan,\n\nthe list of the containers that stood longer than the free days is attached, $85.00 per day.\n\nHarbor Terminal",
           [book("Waiting charges Q3.xlsx", ("Q3", [["Container", "Your ref", "Days", "Per day", "Amount"], *rows, ["Total", None, sum(r[2] for r in rows), None, sum(r[4] for r in rows)]]))])
    b.mail("2025-10-08 10:10", LUCIEN, "RE: Waiting charges July to September", f"Hello,\n\n{DETENTION_OFF[0]} stood six days because your crane was down. We do not pay for that.\n\nLucien Barragan", to=[YARD])
    b.mail("2025-10-15 13:30", YARD, "RE: Waiting charges July to September", f"Dear Mr. Barragan,\n\nyou are right about the crane. We take the six days for {DETENTION_OFF[0]} off. The other stay of that container was after the repair and stays on the bill, as does everything else.\n\nHarbor Terminal")

    x = LOST
    arrived = x["done"] - timedelta(days=x["late"])
    t0 = arrived - timedelta(days=1)
    first = b.mail(f"{t0} 08:10", CASIMIR, "Where is my container?", f"Dear Mr. Barragan,\n\nyour system says my shipment {x['ref']} is released, but the terminal tells my driver that it has no such container. In it are four grand pianos! What is going on?\n\nCasimir Roth\nHalcyon Pianos", to=[LUCIEN, DELPHA])
    team = {"C": CASIMIR, "L": LUCIEN, "Y": YARD, "D": DELPHA}
    r2 = random.Random(83)
    talk(b, first, team, LOST_TALK, days(t0.isoformat(), (t0 + timedelta(days=9)).isoformat(), 26, r2), quote_every=6)
    swapped = x["container"][:-4] + x["container"][-3] + x["container"][-4] + x["container"][-2:]
    b.reply(first, f"{t0 + timedelta(days=10)} 06:50", YARD, f"We have it. At gate 3 somebody typed {swapped} instead of {x['container']}. It stood in row 14 the whole time.\n\nHarbor Terminal", to=[LUCIEN, DELPHA, CASIMIR])
    b.reply(first, f"{t0 + timedelta(days=10)} 07:30", LUCIEN, "Dear Mr. Roth,\n\nyour pianos are found and unharmed. The truck leaves today. For the trouble we take $1,200 off your freight bill.\n\nLucien Barragan", to=[CASIMIR])
    b.reply(first, f"{t0 + timedelta(days=11)} 09:15", CASIMIR, "I am relieved, but $1,200 does not cover it: the tuner alone was $1,600 and I had to rent a piano for $250.\n\nCasimir Roth", to=[LUCIEN])
    b.reply(first, f"{t0 + timedelta(days=12)} 16:40", LUCIEN, "Dear Mr. Roth,\n\nthat is fair. We make it $1,850, the tuner and the rental. You will see it on your next bill.\n\nLucien Barragan", to=[CASIMIR, DELPHA])
    talk(b, first, team, ["C|Thank you, that is decent of you.", "D|Noted for the bill.", "Y|Gate 3 gets a new camera next month.", "L|Good to hear.", "C|The concert was a success, by the way."], days((t0 + timedelta(days=13)).isoformat(), (t0 + timedelta(days=20)).isoformat(), 5, r2))

    b.mail("2025-09-02 11:00", ("Tilda Amsel", "t.amsel@verdanceseeds.test"), "Temperature in the container", f"Dear Mr. Barragan,\n\nour seeds must never get warmer than 18 degrees. Can you put that on every booking of ours, please? It was 24 degrees in August and we had to throw away 300 kg.\n\nTilda Amsel\nVerdance Seeds")
    b.mail("2025-09-02 14:20", LUCIEN, "RE: Temperature in the container", "Dear Ms Amsel,\n\nI am sorry. From now on every Verdance booking carries the note 'max. 18 degrees', and we share the loss half and half.\n\nLucien Barragan", to=[("Tilda Amsel", "t.amsel@verdanceseeds.test"), DELPHA])
    b.mail("2025-11-18 10:00", DELPHA, "Drivers for the holidays", "Lucien,\n\nBram Oduya and Yolanda Pike drive between Christmas and New Year. Seth Corrigan can't, his licence is with the authorities until 9 January.\n\nDelpha")
    b.mail("2025-12-10 09:30", DELPHA, "New truck", "Lucien,\n\nthe papers of the new truck are not here yet, the dealer sends them with the number plates after New Year.\n\nDelpha")

    fill(b, 86, "2025-01-02", "2025-12-23", 700, [
        (("LoadBoard", "alerts@loadboard.test"), ["Spot rates {a} to {b}", "New loads {a} to {b}"], ["Hello,"], ["the spot rate {a} to {b} is ${c} a mile today.", "there are {n} new loads from {a} to {b}."], "LoadBoard", {"a": ["Savannah", "Houston", "Newark", "Oakland"], "b": ["Atlanta", "Memphis", "Chicago", "Dallas", "Phoenix"], "c": ["1.92", "2.04", "2.11", "2.27", "2.35"], "n": ["12", "27", "31", "44"]}),
        (("Port Authority", "notices@portauthority.test"), ["Port notice {a}"], ["Dear user,"], ["terminal {n} is closed for work on {b}.", "strong wind is expected on {b}. Cranes may stop."], "Port Authority", {"a": ["no. 14", "no. 52", "no. 77", "no. 101", "no. 138", "no. 160"], "n": ["1", "2", "4"], "b": ["Monday", "Tuesday", "Thursday", "Saturday"]}),
        (DELPHA, ["Driver hours {a}", "Truck {n}", "Tyres"], ["Lucien,"], ["truck {n} needs new wiper blades.", "the driver hours of {a} are all within the rules.", "truck {n} is back from the workshop."], "Delpha", {"a": ["Monday", "last week", "the week"], "n": ["3", "5", "8", "11"]}),
        (("Freight Insider", "news@freightinsider.test"), ["Freight Insider {a}"], ["Good morning,"], ["today: {b}.", "our readers ask about {b}."], "Freight Insider", {"a": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "b": ["driver shortage", "electric trucks", "container prices", "port strikes", "new customs codes", "pallet sizes"]}),
        (("Roadside Diner Club", "club@roadsidediner.test"), ["Free coffee on {a}"], ["Dear driver,"], ["show this email on {a} and get a coffee with every pie."], "Roadside Diner Club", {"a": ["Monday", "Wednesday", "Sunday"]}),
        (None, ["Yard plan {a}", "Week {n}"], ["Delpha,"], ["please tell the yard that we come with {n} trucks on {a}.", "nothing special in week {n}, thank you all."], "Lucien", [DELPHA], {"a": ["Monday", "Thursday", "Friday"], "n": ["2", "3", "4", "6"]}),
        (("Weighbridge Service", "tickets@weighbridge.test"), ["Weigh ticket {a}"], ["Ticket {a}"], ["Truck {n}, gross {b} kg, tare 14,200 kg.", "Truck {n}, axle load fine, gross {b} kg."], "Weighbridge Service", {"a": ["W-2210", "W-2248", "W-2291", "W-2307", "W-2355", "W-2390"], "n": ["3", "5", "8", "11"], "b": ["31,400", "28,950", "35,120", "33,700"]})])
    return b.build(index)


# ================================================================================================ 9. an ordinary personal mailbox
JOSIE = ("Josie Hartwell", "josie@hartwell.example")
THEO = ("Theo Hartwell", "theo@hartwell.example")
MAUD = ("Maud Hartwell-Lin", "maud.lin@postbox.example")
MUM = ("Rosalind Hartwell", "rosalind@hartwell.example")
WIRTH = ("Bogdan Wirth", "b.wirth@wirth-homes.test")
LUMA = ("Lumafilm", "billing@lumafilm.test")
STRIDE = ("Stridefit Gym", "members@stridefit.test")
CLOUDNOOK = ("Cloudnook", "receipts@cloudnook.test")
RADIOLOGY = ("Fairmont Radiology", "billing@fairmontradiology.test")
TESSERA = ("Tessera Health", "claims@tesserahealth.test")
ALDER = ("St. Alder Hospital", "accounts@stalderhospital.test")

LUMA_PRICE = [("2025-01", 11.99), ("2025-06", 13.99)]                    # from this month on
LUMA_DOUBLE = "2025-08"                                                   # charged twice, one of them paid back
STRIDE_FEE, STRIDE_MONTHS, STRIDE_END = 34.50, ["2025-01", "2025-02", "2025-03", "2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09", "2025-10"], "2025-09"      # October was charged by mistake and paid back
RENTS = [("2023-03-01", 1120), ("2024-03-01", 1180), ("2025-03-01", 1240)]
# what each of them paid for the trip to Crete: day, who, what, euros
CRETE_PAID = [("2025-03-22", "Josie", "the deposit for the house", 600.00), ("2025-04-15", "Theo", "the rental car", 412.00), ("2025-05-02", "Maud", "the ferry to Santorini and back", 268.00), ("2025-06-10", "Josie", "the rest for the house", 1380.00), ("2025-07-24", "Theo", "the last dinner", 146.50), ("2025-07-25", "Maud", "the boat day", 220.00)]
BOOKS = [("2025-01", "The Salt Road", "Nina"), ("2025-02", "A Winter Orchard", "Josie"), ("2025-03", "Seven Quiet Rooms", "Harriet"), ("2025-04", "The Cartographer's Aunt", "Nina"), ("2025-05", "Glass Harbour", "Dolores"), ("2025-06", "Small Gods of the Marsh", "Josie"), ("2025-09", "The Ninth Lantern", "Harriet"), ("2025-10", "Letters to Nobody", "Nina"), ("2025-11", "The Long Thaw", "Dolores")]
BOOK_SWAP = ("2025-05", "Glass Harbour", "The Beekeeper's Ledger")            # sold out, so they read another one
# order, day, shop, what, amount, sent back?
ORDERS = [("TT-88120", "2025-01-14", "Thistle & Thread", "wool, grey, 6 balls", 41.70, None), ("LB-40213", "2025-02-20", "Lampbarn", "desk lamp", 64.00, "2025-03-03"), ("TT-88957", "2025-03-29", "Thistle & Thread", "knitting needles", 18.50, None), ("KP-2207", "2025-04-08", "Kitchen Port", "cast-iron pan", 89.00, None),
          ("TT-90344", "2025-06-17", "Thistle & Thread", "linen fabric, 3 m", 57.00, "2025-06-28"), ("LB-41876", "2025-09-05", "Lampbarn", "night light", 22.90, None), ("TT-93015", "2025-10-11", "Thistle & Thread", "wool, green, 8 balls", 55.60, None), ("KP-2291", "2025-11-28", "Kitchen Port", "bread tin", 24.00, None)]

CRETE_TALK = ["T|I vote for a place with a pool.", "M|The kids vote for a place with a slide.", "J|I vote for a place with a washing machine.", "T|Who brings the snorkels?", "M|We have four, but one leaks.", "J|I'll buy a new one.", "T|Mum says she is not climbing any more mountains.", "M|Mum said that last time and was first at the top.",
              "J|Ha, true.", "M|Do we need plug adapters?", "J|No, same plugs as last year.", "T|I found a bakery with 4.9 stars next to the harbour.", "J|You and your bakeries.", "M|Lina has a loose tooth, I hope it's out before we fly.", "T|How many suitcases can the car take?", "J|Four and the pushchair, I asked.",
              "M|Can someone water Mum's tomatoes?", "T|The neighbour does it, I pay in beer.", "J|Please check your passports, all of you.", "T|Mine is good until 2031.", "M|Ours too, I looked.", "J|Weather there looks perfect.", "T|I can't wait.", "M|Counting the days!", "J|I made a packing list, it's on the fridge.",
              "T|You are such a big sister.", "M|She always was.", "J|Somebody has to be.", "T|Does the house have a grill?", "J|It has, and a stone oven.", "T|Then I'm the cook.", "M|Please bring the card game, the one with the cats.", "J|It's in my bag already.", "T|Mum asks if she needs a hat.", "J|Yes! And good shoes.", "M|Lina's tooth is out!", "T|Congratulations, big girl.",
              "J|Did everybody check in?", "M|Done.", "T|Done too."]


def world_personal(path, index: bool = True) -> Path:
    """A family trip planned in one long thread, a landlord who promises, subscriptions with a new price, medical bills sent again, two Ninas."""
    b = Box(path, JOSIE)

    def price(month):
        return next(p for m, p in reversed(LUMA_PRICE) if m <= month)
    for m in range(1, 13):
        month = f"2025-{m:02d}"
        b.mail(f"{month}-04 03:10", LUMA, "Your Lumafilm receipt", f"Hi Josie,\n\nthank you for watching. We charged ${price(month):.2f} for {d(month + '-01'):%B %Y} to your card.\nReceipt LF-{250100 + m}\n\nLumafilm")
    b.mail("2025-05-09 09:00", LUMA, "A small change to your plan", "Hi Josie,\n\nfrom June 2025 your plan costs $13.99 a month instead of $11.99. You don't need to do anything.\n\nLumafilm")
    b.mail("2025-08-04 03:12", LUMA, "Your Lumafilm receipt", "Hi Josie,\n\nthank you for watching. We charged $13.99 for August 2025 to your card.\nReceipt LF-250199\n\nLumafilm")
    b.mail("2025-08-06 10:20", JOSIE, "Charged twice", "Hello,\n\nyou took the money for August twice, see receipts LF-250108 and LF-250199. Please pay one back.\n\nJosie Hartwell", to=[LUMA])
    b.mail("2025-08-07 11:00", LUMA, "RE: Charged twice", "Hi Josie,\n\nsorry about that! We have paid back $13.99 (LF-250199).\n\nLumafilm")
    for month in STRIDE_MONTHS:
        b.mail(f"{month}-02 04:00", STRIDE, "Membership fee", f"Dear Josie,\n\nwe have collected ${STRIDE_FEE:.2f} for {d(month + '-01'):%B %Y}.\n\nStridefit Gym")
    b.mail("2025-08-25 19:00", JOSIE, "I want to leave", "Hello,\n\nplease end my membership as soon as possible.\n\nJosie Hartwell", to=[STRIDE])
    b.mail("2025-08-26 08:30", STRIDE, "RE: I want to leave", "Dear Josie,\n\nsad to see you go! Your membership ends on 30 September 2025.\n\nStridefit Gym")
    b.mail("2025-10-03 08:15", JOSIE, "October fee", "Hello,\n\nI am no longer a member, why did you collect October?\n\nJosie Hartwell", to=[STRIDE])
    b.mail("2025-10-06 09:45", STRIDE, "RE: October fee", "Dear Josie,\n\nour mistake. The $34.50 for October is on its way back to you.\n\nStridefit Gym")
    for y, p in ((2024, 24.00), (2025, 29.00)):
        b.mail(f"{y}-07-19 05:00", CLOUDNOOK, "Cloudnook receipt", f"Your storage plan was renewed for one year.\nAmount: ${p:.2f}\nNext renewal: 19 July {y + 1}\n\nCloudnook")

    b.mail("2024-01-22 10:00", WIRTH, "Rent from March", "Dear Ms Hartwell,\n\nfrom 1 March 2024 the rent goes from $1,120 to $1,180.\n\nBogdan Wirth")
    b.mail("2025-01-20 10:00", WIRTH, "Rent from March", "Dear Ms Hartwell,\n\nfrom 1 March 2025 the rent for the flat is $1,240 a month. The parking space stays at $45.\n\nBogdan Wirth")
    h = b.mail("2025-10-28 07:30", JOSIE, "No warm water", "Dear Mr. Wirth,\n\nthe boiler is dead, we have had no warm water since last night.\n\nJosie Hartwell", to=[WIRTH])
    h = b.reply(h, "2025-10-28 12:00", WIRTH, "Dear Ms Hartwell,\n\nmy plumber comes tomorrow.\n\nBogdan Wirth")
    h = b.reply(h, "2025-10-30 20:10", JOSIE, "He came and says it can't be repaired. We need a new boiler.\n\nJosie Hartwell")
    h = b.reply(h, "2025-10-31 09:00", WIRTH, "I have ordered one. It will be in by 15 November, you have my word. For November you pay $200 less.\n\nBogdan Wirth", quote=">")
    h = b.reply(h, "2025-11-17 08:00", JOSIE, "Mr. Wirth, it is the 17th and there is no boiler. We shower at my brother's place.\n\nJosie Hartwell")
    h = b.reply(h, "2025-11-18 10:30", WIRTH, "The factory is late. The first week of December, for sure. You can take $200 off December as well.\n\nBogdan Wirth")
    b.reply(h, "2025-12-02 18:45", JOSIE, "The new boiler went in today and the water is hot. Thank you.\n\nJosie Hartwell", quote="o")

    r = b.mail("2025-02-12 08:00", RADIOLOGY, "Your bill from Fairmont Radiology", "Dear Josie Hartwell,\n\nMRI of the left knee on 28 January 2025: $640.00.\nWe have sent this to your insurance as well.\nAccount 0071 2236 9905 1184\n\nFairmont Radiology", [pdf("Bill 118-204.pdf", "FAIRMONT RADIOLOGY", "Bill 118-204", "Patient: Josie Hartwell", "MRI left knee, January 28, 2025", "Total: $640.00")])
    b.mail("2025-03-05 08:00", TESSERA, "How we paid your claim", "Dear Josie Hartwell,\n\nMRI on 28 January 2025, Fairmont Radiology\nBilled: $640.00\nWe paid: $480.00\nYour part: $160.00\n\nThis is not a bill.\n\nTessera Health")
    b.mail("2025-03-20 08:00", RADIOLOGY, "Second notice", "Dear Josie Hartwell,\n\nour bill 118-204 is still open. A copy is attached. If your insurance has paid a part, please pay only the rest.\n\nFairmont Radiology", r.files, thread=r.thread)
    b.mail("2025-03-21 19:30", JOSIE, "RE: Second notice", "Hello,\n\nI paid my part today, $160.00. The rest came from Tessera.\n\nJosie Hartwell", to=[RADIOLOGY], thread=r.thread)
    b.mail("2025-05-19 08:00", ALDER, "Your stay on 2 May", "Dear Josie Hartwell,\n\nyour visit to the emergency room on 2 May 2025: $1,240.00.\n\nSt. Alder Hospital")
    b.mail("2025-06-11 08:00", TESSERA, "How we paid your claim", "Dear Josie Hartwell,\n\nemergency room on 2 May 2025, St. Alder Hospital\nBilled: $1,240.00\nWe paid: $930.00\nYour part: $310.00\n\nThis is not a bill.\n\nTessera Health")
    b.mail("2025-06-16 10:00", ALDER, "Your payment plan", "Dear Josie Hartwell,\n\nas agreed on the phone you pay your $310.00 in three parts: $110.00 on 1 July, $100.00 on 1 August and $100.00 on 1 September.\n\nSt. Alder Hospital")
    for day, a in (("2025-07-01", 110), ("2025-08-01", 100)):
        b.mail(f"{day} 12:00", ALDER, "Payment received", f"Dear Josie Hartwell,\n\nthank you, we have received ${a:.2f}.\n\nSt. Alder Hospital")
    b.mail("2025-09-15 08:00", ALDER, "Payment missing", "Dear Josie Hartwell,\n\nwe have not received your last part of $100.00 yet.\n\nSt. Alder Hospital")
    b.mail("2025-11-06 14:00", ("Dr. Ilse Brandner", "praxis@brandner.test"), "Your blood test", "Dear Ms Hartwell,\n\nthe values of your blood test are in the attached file. Please call me about the iron.\n\nDr. Ilse Brandner", [damaged("Blood test.pdf", 901)])

    first = b.mail("2025-02-23 18:00", JOSIE, "Crete!", "Hi you two,\n\nCrete this summer, all of us and Mum? I found a house in Chania, Villa Thalassa, EUR 2,300 for ten nights, 5 to 15 July.\n\nJosie", to=[THEO, MAUD])
    team = {"J": JOSIE, "T": THEO, "M": MAUD}
    rng = random.Random(92)
    talk(b, first, team, CRETE_TALK, days("2025-02-24", "2025-03-18", 15, rng))
    b.reply(first, "2025-03-02 21:00", MAUD, "School only ends on the 10th here. Can we go a week later?\n\nMaud", to=[JOSIE, THEO])
    b.reply(first, "2025-03-19 20:20", JOSIE, "Chania is gone for that week. New plan: Casa Levanda in Rethymno, 12 to 22 July, EUR 1,980 for all of us. It has a pool AND a washing machine. I say yes unless you scream by tomorrow.\n\nJosie", to=[THEO, MAUD])
    b.reply(first, "2025-03-20 07:10", THEO, "Yes!!\n\nTheo", to=[JOSIE, MAUD])
    b.reply(first, "2025-03-20 08:00", MAUD, "Yes from us four.\n\nMaud", to=[JOSIE, THEO])
    people = {"Josie": JOSIE, "Theo": THEO, "Maud": MAUD}
    for day, who, what, a in CRETE_PAID:
        b.reply(first, f"{day} 21:40", people[who], f"I paid {what}, EUR {money(a)}. Write it down for the end.\n\n{who}", to=[p for n, p in people.items() if n != who])
    talk(b, first, team, CRETE_TALK[15:], days("2025-03-23", "2025-07-10", 24, rng))
    b.reply(first, "2025-07-27 17:00", JOSIE, "Home again! So, everything we wrote down here gets split into three equal parts: you, you and me. Mum is our guest.\n\nJosie", to=[THEO, MAUD])

    for month, title, who in BOOKS:
        day = d(month + "-06")
        b.mail(f"{day} 18:00", ("Harriet Blom", "harriet.blom@postbox.example"), f"Book club in {day:%B}", f"Dear all,\n\nthis month we read '{title}'. {who} chose it. We meet on the last Thursday at my place.\n\nHarriet", to=[JOSIE, ("Nina Abrams", "nina.abrams@postbox.example"), ("Dolores Quint", "dolores.quint@postbox.example")])
    b.mail("2025-05-12 18:00", ("Dolores Quint", "dolores.quint@postbox.example"), "RE: Book club in May", "Dear all,\n\n'Glass Harbour' is sold out everywhere. I suggest we read 'The Beekeeper's Ledger' instead, my shop has ten of them.\n\nDolores", to=[JOSIE, ("Harriet Blom", "harriet.blom@postbox.example"), ("Nina Abrams", "nina.abrams@postbox.example")])
    b.mail("2025-05-12 20:30", ("Harriet Blom", "harriet.blom@postbox.example"), "RE: Book club in May", "Good idea, the Beekeeper it is.\n\nHarriet", to=[JOSIE, ("Dolores Quint", "dolores.quint@postbox.example"), ("Nina Abrams", "nina.abrams@postbox.example")])
    b.mail("2025-01-11 12:00", ("Nina Abrams", "nina.abrams@postbox.example"), "New number", "Hi Josie,\n\nI have a new phone: 555-0171. Please delete the old one.\n\nNina Abrams")
    b.mail("2025-04-02 17:00", ("Nina Roth", "nina@pawsandwalks.test"), "Walking Biscuit", "Hello Josie,\n\nI can walk Biscuit on Tuesdays and Thursdays at noon, $18 per walk. Call me any time: 555-0136.\n\nNina Roth\nPaws & Walks")
    b.mail("2025-09-01 17:00", ("Nina Roth", "nina@pawsandwalks.test"), "From September", "Hello Josie,\n\nfrom this month a walk is $20. Tuesdays stay, Thursdays move to one o'clock.\n\nNina Roth\nPaws & Walks")
    for no, day, shop, what, a, back in ORDERS:
        mail = (shop, "orders@" + "".join(ch for ch in shop.lower() if ch.isalnum()) + ".test")
        o = b.mail(f"{day} 14:00", mail, f"Your order {no}", f"Hi Josie,\n\nthank you for your order: {what}.\nTotal: ${a:.2f}\n\n{shop}")
        if back:
            b.mail(f"{back} 09:00", mail, f"Your return {no}", f"Hi Josie,\n\nwe have received your return and paid back ${a:.2f}.\n\n{shop}", thread=o.thread)
    b.mail("2025-11-22 10:00", MUM, "Christmas", "My dear,\n\nyou are all coming on the 24th, yes? Theo brings Annika, I am so curious. She is allergic to cats, so Mitzi will stay with Mrs. Pohl. Please bring your potato salad.\n\nLove, Mum")
    b.mail("2025-12-15 19:00", THEO, "Present for Mum", "Hey,\n\nI ordered the garden bench for Mum, $270. If we split it by three that is 90 each. You can give it to me at Christmas.\n\nTheo", to=[JOSIE, MAUD])
    b.mail("2025-09-18 16:00", ("Mr. Anselmo Vieira", "a.vieira@musicschool.test"), "Piano lessons for Lotte", "Dear Ms Hartwell,\n\nLotte's lessons are on Wednesdays at 15:30 this year, room 6. I will send the dates of the recital when the hall is booked.\n\nAnselmo Vieira")

    fill(b, 95, "2024-06-03", "2025-12-29", 96, [
        (("Greenleaf Market", "hello@greenleafmarket.test"), ["This week: {a}", "{a} from the region"], ["Hello Josie,"], ["{a} are fresh this week, try our recipe.", "two for one on {a} until Saturday."], "Greenleaf Market", {"a": ["apricots", "leeks", "pumpkins", "strawberries", "chestnuts"]}),
        (MUM, ["Hello from Mum", "Photo", "Sunday"], ["My dear,"], ["the tomatoes are coming along.", "do you still have my big pot?", "call me when you have a minute, nothing urgent."], "Mum"),
        (("Parcelo", "track@parcelo.test"), ["Your parcel comes {a}", "We missed you"], ["Hello,"], ["your parcel comes {a} between 9 and 12.", "your parcel is with your neighbour."], "Parcelo", {"a": ["today", "tomorrow", "on Monday"]}),
        (THEO, ["Football?", "Ha", "Your ladder"], ["Hey sis,"], ["do you have time on {a}?", "I still have your ladder.", "look at this, made me laugh all day."], "Theo", {"a": ["Friday", "Saturday", "Sunday"]}),
        (("City Library", "noreply@citylibrary.test"), ["Your books are due {a}"], ["Dear reader,"], ["two of your books are due {a}. You can renew them online."], "City Library", {"a": ["on Friday", "on Monday", "next week"]}),
        (("Neighbourhood App", "digest@neighbourhoodapp.test"), ["News from your street"], ["Hello Josie,"], ["somebody has found a blue scooter.", "a cat named Pepper is missing since {a}.", "the street party needs helpers on {a}."], "Neighbourhood App", {"a": ["Monday", "Thursday"]}),
        (None, ["Lotte is ill", "Late pickup"], ["Dear school office,"], ["Lotte has a fever and stays at home {a}.", "I will be ten minutes late {a}."], "Josie Hartwell", [("School office", "office@elmstreetschool.test")], {"a": ["today", "on Thursday"]})])
    return b.build(index)


# ================================================================================================ 10. a small staffing office
DOV = ("Dov Halpern", "dov@crestlinestaff.test")
IMANI = ("Imani Rourke", "imani@crestlinestaff.test")
PETRA = ("Petra Vance", "petra.vance@larkmoorbank.test")
TENNANT = ("Hugh Tennant", "h.tennant@solwayenergy.test")
MENON = ("Dr. Lata Menon", "l.menon@orchidhealth.test")

CAND_HEAD = ["Name", "Skill", "Asks for", "Per", "Free from", "Status"]
# name, skill, (asks, per, free from, status) in the list of 3 February, the same in the list of 9 June
CANDIDATES = [("Adaeze Okwu", "Java developer", (78, "hour", "2025-05-01", "Free"), (78, "hour", "2025-07-07", "Free")), ("Bertrand Salk", "Java developer", (145000, "year", "2025-03-01", "Free"), (151000, "year", "2025-08-01", "Free")),
              ("Callista Moreno", "Data analyst", (52, "hour", "2025-02-10", "Free"), (55, "hour", "2025-12-01", "Working")), ("Dmitri Vale", "Network engineer", (61, "hour", "2025-02-17", "Free"), (61, "hour", "2025-10-01", "Working")),
              ("Elspeth Corrie", "Java developer", (71, "hour", "2025-04-01", "Free"), (84, "hour", "2025-07-01", "Free")), ("Farouk Nadeem", "Data analyst", (98000, "year", "2025-03-15", "Free"), (98000, "year", "2025-07-15", "Free")),
              ("Greer Holloway", "Project manager", (118000, "year", "2025-02-03", "Free"), (118000, "year", "", "Not looking")), ("Hiram Stold", "Network engineer", (66, "hour", "2025-03-01", "Free"), ("", "", "2025-06-16", "Free")),
              ("Isaura Pinto", "Project manager", (72, "hour", "2025-03-10", "Free"), (72, "hour", "2026-01-05", "Working")), ("Jonty Reeve", "Java developer", (74, "hour", "2025-03-03", "Free"), (76, "hour", "2025-11-03", "Working")),
              ("Keziah Brand", "Data analyst", (49, "hour", "2025-02-24", "Free"), (49, "hour", "2025-11-17", "Working")), ("Lowell Finn", "Tester", (44, "hour", "2025-02-03", "Free"), (46, "hour", "2025-06-09", "Free"))]
PLACE_HEAD = ["Person", "Works at", "Since", "Client pays per hour", "Person gets per hour"]
PLACED = [("Jonty Reeve", "Larkmoor Bank", "2025-03-03", 96, 74), ("Callista Moreno", "Orchid Health", "2025-02-17", 70, 52), ("Dmitri Vale", "Solway Energy", "2025-02-24", 84, 61), ("Isaura Pinto", "Orchid Health", "2025-03-17", 98, 72), ("Keziah Brand", "Larkmoor Bank", "2025-03-10", 66, 49)]
PLACED_LATER = ("Adaeze Okwu", "Larkmoor Bank", "2025-07-14", 101, 78)
WEEKS = {"2025-09-07": {"Jonty Reeve": 40, "Callista Moreno": 32, "Dmitri Vale": 40, "Isaura Pinto": 24, "Keziah Brand": 40, "Adaeze Okwu": 32}, "2025-09-14": {"Jonty Reeve": 40, "Callista Moreno": 40, "Dmitri Vale": 38, "Isaura Pinto": 24, "Keziah Brand": 40, "Adaeze Okwu": 40},
         "2025-09-21": {"Jonty Reeve": 16, "Callista Moreno": 40, "Dmitri Vale": 40, "Isaura Pinto": 30, "Keziah Brand": 36, "Adaeze Okwu": 40}, "2025-09-28": {"Jonty Reeve": 40, "Callista Moreno": 24, "Dmitri Vale": 44, "Isaura Pinto": 24, "Keziah Brand": 40, "Adaeze Okwu": 36}}
HOURS_FIXED = ("Keziah Brand", "2025-09-14", 32)


def world_staffing(path, index: bool = True) -> Path:
    """Candidates who ask per hour or per year, two lists, placements with two rates, weekly hours with one correction."""
    b = Box(path, DOV)

    def cand(i):
        return [CAND_HEAD, *[[n, sk, v[i][0], v[i][1], d(v[i][2]) if v[i][2] else "", v[i][3]] for n, sk, *v in CANDIDATES]]
    b.mail("2025-02-03 09:00", IMANI, "Candidates February", "Dov, everybody we can offer at the moment.\n\nImani", [book("Candidates.xlsx", ("People", cand(0)))])
    b.mail("2025-06-09 09:00", IMANI, "Candidates June", "Dov, I called them all again last week, this is the new state. Hiram wants to think about his rate, so I left it empty.\n\nImani", [book("Candidates.xlsx", ("People", cand(1)))])
    b.mail("2025-03-21 12:00", IMANI, "Who works where", "Dov, all running placements.\n\nImani", [book("Placements.xlsx", ("Running", [PLACE_HEAD, *[[n, c, d(s), a, g] for n, c, s, a, g in PLACED]]))])
    client = {p[0]: p[1] for p in [*PLACED, PLACED_LATER]}
    for week, hours in WEEKS.items():
        b.mail(f"{d(week) + timedelta(days=1)} 10:00", IMANI, f"Hours, week to {nice(week)}", "Dov, the hours of last week.\n\nImani", [csv_file(f"hours_{week}.csv", [["Person", "Client", "Week to", "Hours"], *[[n, client[n], week, h] for n, h in hours.items()]])])
    b.mail("2025-09-24 08:30", ("Keziah Brand", "keziah.brand@mailhaven.example"), "My hours", "Hi Dov,\n\nin the week to 14 September I worked 32 hours and not 40, I was at the dentist on the Friday. Imani must have copied the week before.\n\nKeziah", to=[DOV, IMANI])
    b.mail("2025-09-24 09:10", IMANI, "RE: My hours", "Right, my mistake, 32 it is.\n\nImani", to=[("Keziah Brand", "keziah.brand@mailhaven.example"), DOV])
    b.mail("2025-06-12 14:30", IMANI, "CV of Adaeze", "Dov, her CV for Larkmoor.\n\nImani", [word("CV Adaeze Okwu.docx", "Adaeze Okwu", "Java developer, 9 years of experience", "Phone 555-0119, adaeze.okwu@mailhaven.example", "2019 to 2025: Tallgrass Insurance, lead developer of the claims system", "2016 to 2019: Fenwick Rail, timetable software", "Languages: English, Igbo, Portuguese", "Certificates: Cloud architect (2023)")])
    b.mail("2025-06-12 14:35", IMANI, "CV of Elspeth", "And this is Elspeth's.\n\nImani", [word("CV Elspeth Corrie.docx", "Elspeth Corrie", "Java developer, 12 years of experience", "Phone 555-0163, elspeth.corrie@mailhaven.example", "2020 to 2025: Quayside Payments, payment gateway", "2013 to 2020: Mossgate Telecom, billing", "Languages: English, French")])

    j = b.mail("2025-06-10 09:20", PETRA, "Second Java developer", "Dear Dov,\n\nwe need another Java developer from the middle of July, for a year at least. We would pay up to $98 an hour. Experience with payments is a plus.\n\nPetra Vance\nLarkmoor Bank")
    j = b.reply(j, "2025-06-10 11:00", DOV, "Dear Petra,\n\nI have two very good people in mind, Elspeth Corrie and Adaeze Okwu. You'll have their CVs on Thursday.\n\nDov Halpern", quote=">")
    j = b.reply(j, "2025-06-17 15:15", PETRA, "Dear Dov,\n\nwe talked to both today. Elspeth is our first choice, she knows payments inside out. Adaeze was strong too, but a bit quiet.\n\nPetra Vance")
    j = b.reply(j, "2025-06-18 09:30", DOV, "Wonderful. I make Elspeth the offer today, start 14 July.\n\nDov", to=[PETRA, IMANI])
    j = b.reply(j, "2025-06-20 17:50", ("Elspeth Corrie", "elspeth.corrie@mailhaven.example"), "Hi Dov,\n\nI am sorry, my employer has made me a counter-offer and I stay where I am.\n\nElspeth", to=[DOV])
    j = b.reply(j, "2025-06-23 09:00", PETRA, "What a pity. Then we would like Adaeze. Can she still start on the 14th?\n\nPetra Vance", to=[DOV])
    j = b.reply(j, "2025-06-24 13:40", DOV, "Dear Petra,\n\nshe can. Since the search took you both rounds of interviews anyway, let me be open about the rate: she asks $78, so we need $101 from you.\n\nDov Halpern", to=[PETRA])
    j = b.reply(j, "2025-06-25 10:10", PETRA, "More than I wanted to pay, but fine: $101 an hour, start 14 July, twelve months.\n\nPetra Vance", to=[DOV])
    b.reply(j, "2025-06-25 10:30", DOV, "Imani, please add Adaeze to the placements: Larkmoor, 14 July, 101 / 78.\n\nDov", to=[IMANI])
    s = b.mail("2025-08-27 16:20", TENNANT, "Dmitri's contract", "Dear Dov,\n\nwe are very happy with Dmitri and would like to keep him until the end of March 2026. The rate stays. Our Marguerite Dunne signs the paper, I have put her in copy.\n\nHugh Tennant\nSolway Energy", to=[DOV, ("Marguerite Dunne", "m.dunne@solwayenergy.test")])
    b.forward(s, "2025-08-27 17:00", DOV, "Imani, please prepare the extension for Dmitri.\n\nDov", to=[IMANI])
    b.mail("2025-09-30 11:45", MENON, "Isaura", "Dear Dov,\n\nour project is on hold, so Isaura's last day with us will be 31 October and not the end of the year. She has done excellent work. Could she come back in spring?\n\nDr. Lata Menon\nOrchid Health")
    b.mail("2025-05-06 10:00", TENNANT, "Tester", "Dear Dov,\n\ndo you have a tester for six weeks in the autumn? I will send the job description when it is written.\n\nHugh Tennant")
    b.mail("2025-05-06 15:00", DOV, "RE: Tester", "Dear Hugh,\n\nyes, Lowell Finn. I wait for your description.\n\nDov Halpern", to=[TENNANT])

    fill(b, 1002, "2025-01-07", "2025-10-14", 74, [
        (("Jobboard Plus", "alerts@jobboardplus.test"), ["{n} new profiles for {a}", "Your advert: {a}"], ["Hello Crestline Staffing,"], ["{n} people looked at your advert for {a} this week.", "there are {n} new profiles for {a}."], "Jobboard Plus", {"n": ["6", "11", "19", "23"], "a": ["Java developer", "tester", "nurse", "data analyst", "welder"]}),
        (IMANI, ["Coffee machine", "Calls on {a}", "Office plants"], ["Dov,"], ["I do calls the whole {a} morning.", "the coffee machine wants to be cleaned.", "who waters the plants while I am away?"], "Imani", {"a": ["Monday", "Wednesday", "Friday"]}),
        (("Payroll Partner", "service@payrollpartner.test"), ["Payroll run {a}", "Maintenance on {b}"], ["Dear customer,"], ["your payroll run {a} is finished without errors.", "our service is down on {b} from 22:00 to 23:00."], "Payroll Partner", {"a": ["no. 4", "no. 9", "no. 15", "no. 21"], "b": ["Sunday", "Saturday"]}),
        (("Hiring Weekly", "news@hiringweekly.test"), ["Hiring Weekly {a}"], ["Good morning,"], ["this week: {b}.", "our readers' question: {b}."], "Hiring Weekly", {"a": ["no. 7", "no. 16", "no. 25", "no. 34"], "b": ["how to read a CV in a minute", "references", "salary bands", "remote first days"]}),
        (None, ["Friday drinks", "Meeting room {a}"], ["Imani,"], ["drinks at five on Friday?", "I have the meeting room on {a} from two."], "Dov", [IMANI], {"a": ["Tuesday", "Thursday"]})])
    return b.build(index)


WORLDS = {"dental": world_dental, "property": world_property, "maker": world_maker, "school": world_school, "law": world_law, "travel": world_travel, "charity": world_charity, "freight": world_freight,
          "personal": world_personal, "staffing": world_staffing}

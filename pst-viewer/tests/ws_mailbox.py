"""A small made-up mailbox for the workspace and SQL tests: a few emails between four people, two spreadsheets (one
with two stacked tables and a hidden sheet), a csv, an attached email, a duplicate copy, an address-book card and
an email whose whole body is only in body_full. build(dir) writes mail.db and blobs/; index(dir) adds index.db."""

from __future__ import annotations

import hashlib
import json
import zlib
from datetime import date
from pathlib import Path

from pstviewer import store

OWNER = ("Dana Whitfield", "dana@fabrikam.test")
KAVYA = ("Kavya Raghunathan", "kavya@northwind.test")
RAVI = ("Ravi Kumar", "ravi@bluepeak.test")
RHEA = ("Rhea Castellan", "rhea@contoso.test")

LONG_BODY = "Meeting notes. " + "Line of the agenda. " * 50 + "The end of the long body: Bluepeak."

ORDERS_V1 = [["Customer", "Amount", "Date"], ["Northwind", "$1,200.50", date(2024, 1, 15)],
             ["Contoso", 950, date(2024, 1, 20)], None,
             ["Region", "Manager"], ["North", "Kavya Raghunathan"], ["South", "Ravi Kumar"]]
ORDERS_V2 = [["Customer", "Amount", "Date"], ["Northwind", "$1,200.50", date(2024, 1, 15)],
             ["Contoso", 975, date(2024, 1, 20)], ["Bluepeak", "2,000", date(2024, 3, 1)]]
ARCHIVE = [["Customer", "Amount"], ["Fabrikam", 300]]
CSV = b"Item;Qty\nWidget;4\nGadget;7\n"

# (id, date, sender, to, cc, subject, body, folder, attachments [(filename, ext, key)], extra)
EMAILS = [
    (1, "2024-01-15T10:00:00Z", KAVYA, [OWNER], [], "Q1 order", "Please find the order of $1,200.50 attached.",
     "Inbox", [("orders.xlsx", "xlsx", "v1")], {}),
    (2, "2024-01-20T09:30:00Z", OWNER, [KAVYA], [RAVI], "Re: Q1 order", "Thanks, received.", "Sent Items", [], {}),
    (3, "2024-02-03T15:00:00Z", RAVI, [OWNER], [], "Shipment", "Shipped on 3/2/2024. List attached.", "Inbox",
     [("list.csv", "csv", "csv")], {}),
    (4, "2024-02-28T23:30:00Z", RHEA, [OWNER], [], "Late note", "Sent late in the evening.", "Inbox", [], {}),
    (5, "2024-03-10T08:00:00Z", OWNER, [RHEA], [], "Plan", "short", "Sent Items", [], {"long": True}),
    (6, "2024-03-12T11:00:00Z", KAVYA, [OWNER], [], "Updated order", "The updated order is attached.", "Inbox",
     [("orders_v2.xlsx", "xlsx", "v2"), ("orders.xlsx", "xlsx", "v1")], {}),
    (7, "2024-03-12T11:00:00Z", KAVYA, [OWNER], [], "Updated order", "The updated order is attached.", "Inbox",
     [], {"dup_of": 6}),
    (8, "2024-03-11T07:00:00Z", RAVI, [KAVYA], [], "Forwarded quote", "Quote: 450 EUR.", "Inbox", [],
     {"parent": 6}),
]
CONTACT_ID = 9
APPOINTMENT_ID = 10              # a calendar item: in the items view only (not an email, not a contact)
FOLDERS = ("Inbox", "Sent Items", "Contacts", "Calendar")


def _blob(root: Path, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    p = root / "blobs" / digest[:2] / digest
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return digest


def files() -> dict[str, bytes]:
    from test_sheets import make_xlsx
    return {"v1": make_xlsx([{"name": "Orders", "rows": ORDERS_V1}, {"name": "Archive", "rows": ARCHIVE,
                                                                     "state": "hidden"}]),
            "v2": make_xlsx([{"name": "Orders", "rows": ORDERS_V2}]),
            "csv": CSV}


def build(root: Path) -> dict:
    """Write the mailbox; returns {"blobs": {key: digest}}."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    data = files()
    blobs = {k: _blob(root, v) for k, v in data.items()}
    db = store.create(root / "mail.db")
    for i, name in enumerate(FOLDERS, 1):
        db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(?,?,?,?,1,?,?)",
                   (i, None, name, name, {"Contacts": "contact", "Calendar": "calendar"}.get(name, "mail"), i))
    for (iid, at, frm, to, cc, subject, body, folder, atts, extra) in EMAILS:
        full = None
        if extra.get("long"):
            full = zlib.compress(LONG_BODY.encode())
            body = LONG_BODY[:40]
        direction = "sent" if frm == OWNER else "external"
        db.execute(
            "INSERT INTO items(id, folder_id, parent_item_id, item_type, subject, sender_name, sender_email, "
            "sender_domain, sender_text, to_text, cc_text, recipients_text, date, sent_at, att_count, att_names, "
            "thread_key, body_kind, body_text, body_full, direction, dup_of) "
            "VALUES(?,?,?,'mail',?,?,?,?,?,?,?,?,?,?,?,?,?,'text',?,?,?,?)",
            (iid, FOLDERS.index(folder) + 1, extra.get("parent"), subject, frm[0], frm[1], frm[1].split("@")[1],
             f"{frm[0]} {frm[1]}", "; ".join(f"{n} <{e}>" for n, e in to), "; ".join(f"{n} <{e}>" for n, e in cc),
             " ".join(f"{n} {e}" for n, e in to + cc), at, at, len(atts), " ".join(a[0] for a in atts),
             "t:" + subject.replace("Re: ", "").lower(), body, full, direction, extra.get("dup_of")))
        for kind, people in (("to", to), ("cc", cc)):
            for n, e in people:
                db.execute("INSERT INTO recipients(item_id, kind, name, email) VALUES(?,?,?,?)", (iid, kind, n, e))
        for pos, (fname, ext, key) in enumerate(atts):
            db.execute("INSERT INTO attachments(item_id, position, filename, ext, size, blob, method, kind) "
                       "VALUES(?,?,?,?,?,?,'file',?)", (iid, pos, fname, ext, len(data[key]), blobs[key],
                                                         "excel" if ext == "xlsx" else "text"))
    details = {"name": RAVI[0], "first_name": "Ravi", "last_name": "Kumar", "company": "Bluepeak",
               "emails": [RAVI[1]], "phones": {"Mobile": "(214) 555-0142"}}
    db.execute("INSERT INTO items(id, folder_id, item_type, subject, details, date) VALUES(?,?,?,?,?,?)",
               (CONTACT_ID, 3, "contact", RAVI[0], json.dumps(details), "2024-01-01T00:00:00Z"))
    db.execute("INSERT INTO items(id, folder_id, item_type, subject, date, start_at, end_at, location, recurrence, "
               "details, extra_text, body_text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (APPOINTMENT_ID, 4, "appointment", "Quarterly review with Northwind", "2024-04-02T09:00:00Z",
                "2024-04-02T09:00:00Z", "2024-04-02T10:30:00Z", "Room 4B", "Every 3 months",
                json.dumps({"show_as": "Busy"}), "Room 4B", "Agenda: orders and the Q2 plan."))
    db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    stats = {"owner_email": OWNER[1], "items": len(EMAILS) + 2}
    db.execute("INSERT INTO meta(key,value) VALUES('stats',?)", (json.dumps(stats),))
    db.commit()
    db.close()
    (root / "status.json").write_text(json.dumps({"status": "ready", "stats": stats}))
    return {"blobs": blobs}


def index(root: Path) -> None:
    import fake_ai
    assert fake_ai.run_preindex(Path(root)) == 0

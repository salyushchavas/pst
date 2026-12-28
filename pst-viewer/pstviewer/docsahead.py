"""Read a mailbox's attached files while its emails are still being read (or uploaded).

Reading the PDFs, Word files and spreadsheets is nine tenths of the time a mailbox takes to be ready for questions, and each file is read
on its own. So a second process reads them as the reader finds them and keeps each result under index/ahead; preindex.build takes a result
that is there and reads only what is missing. A result is used only for the same file under the same name, read in the same way: what the
index holds is the same with and without it."""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as first_of
from pathlib import Path

from . import doctext, docworker, indexdb, ocr, pdftables, preindex

FOLDER = "ahead"


def _file(session_dir: Path, blob: str) -> Path:
    return indexdb.index_dir(session_dir) / FOLDER / (blob + ".json")


def _way(opts: "preindex.PreindexOptions") -> list:
    """All that changes what a file is read to."""
    return [indexdb.VERSION, opts.doc_seconds, opts.doc_memory_gb, opts.pdf_pages, opts.pdf_pages_max, opts.pdf_reread_max_bytes, opts.max_doc_chars, opts.ocr_seconds]


def keep(session_dir: Path, b, opts, text: doctext.DocResult, book: pdftables.Book | None) -> None:
    p = _file(session_dir, b.blob)
    part = p.with_suffix(".part")
    part.write_text(json.dumps({"way": _way(opts), "name": [b.ext, b.filename], "text": dataclasses.asdict(text), "book": pdftables.to_json(book) if book else None}))
    os.replace(part, p)


def kept(session_dir: Path, b, opts) -> tuple[doctext.DocResult | None, pdftables.Book | None]:
    """(its text, its tables) as they were read ahead, None for what was not."""
    try:
        d = json.loads(_file(session_dir, b.blob).read_text())
        if d["way"] != json.loads(json.dumps(_way(opts))) or d["name"] != [b.ext, b.filename]:
            return None, None
        return doctext.DocResult(**d["text"]), pdftables.from_json(d["book"]) if d["book"] else None
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None, None


def forget(session_dir: Path) -> None:
    shutil.rmtree(indexdb.index_dir(session_dir) / FOLDER, ignore_errors=True)


def _found(session_dir: Path, after: int) -> list[tuple]:
    """The attached files the reader has stored since: (row, blob, ext, file name, size, email), as preindex._attachments takes them."""
    try:
        c = sqlite3.connect(indexdb.ro_uri(session_dir / "mail.db"), uri=True, timeout=5)
    except sqlite3.Error:
        return []
    try:
        return c.execute(f"""SELECT a.id, a.blob, a.ext, a.filename, a.size, a.item_id FROM attachments a JOIN items i ON i.id = a.item_id
                             WHERE a.id > ? AND a.blob IS NOT NULL AND a.inline = 0 AND {indexdb.eligible_sql('i')} ORDER BY a.id LIMIT 500""", (after,)).fetchall()
    except sqlite3.Error:
        return []               # not made yet, or busy: asked again
    finally:
        c.close()


def run(session_dir: Path, opts: "preindex.PreindexOptions", on_pool=None, *, look: float = 1.0) -> int:
    """Read what is found until the mailbox is read whole and nothing is left (or until this process is stopped). How many files."""
    session_dir = Path(session_dir)
    ix = indexdb.index_dir(session_dir)
    (ix / FOLDER).mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = ix / "reading"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700)
    ocr_seconds = float(opts.ocr_seconds) if opts.ocr_seconds > 0 and ocr.binary() else 0.0
    n = opts.workers if opts.workers > 0 else min(2, os.cpu_count() or 1)
    pool = docworker.DocPool(n, opts.doc_seconds, opts.doc_memory_gb, lambda pgids: preindex._write_pgids(ix, pgids), tmp)
    if on_pool is not None:
        on_pool(pool)

    def one(b) -> None:
        text = preindex.read_blob(pool, b, opts, ocr_seconds, session_dir / "blobs")
        book = preindex.read_tables(pool, b, opts, session_dir / "blobs") if b.ext == "pdf" else None
        # one that ran out of time or failed while the computer was busy with the mailbox gets its second chance when the index is built
        again = {"failed", "too_slow"}
        if text.status not in again:
            keep(session_dir, b, opts, text, None if book is not None and book.status in again else book)
    seen: set[str] = set()
    after, done, out = 0, 0, set()
    try:
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="pstv-ahead") as ex:
            while True:
                whole = _state(session_dir) == "ready"          # asked before the look, so nothing stored between the two is missed
                rows = _found(session_dir, after) if len(out) < 4 * n else []
                for row, blob, ext, filename, size, item in rows:
                    after = row
                    if blob not in seen:
                        seen.add(blob)
                        out.add(ex.submit(one, preindex._Blob(blob, preindex.ext_of(ext, filename), filename or "", size or 0, [item])))
                if out:
                    ended, out = first_of(out, timeout=look, return_when=FIRST_COMPLETED)
                    for f in ended:
                        f.result()
                        done += 1
                elif whole and not rows:
                    return done
                else:
                    time.sleep(look)
    finally:
        pool.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _state(session_dir: Path) -> str:
    try:
        return json.loads((session_dir / "status.json").read_text()).get("status", "")
    except (OSError, ValueError):
        return ""

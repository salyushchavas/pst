"""Try a finished download the way a person uses it, on the system it is made for: Windows, Mac or Linux.

    python packaging/try_download.py dist/downloads/PST-Viewer-1.0-Windows.zip mailbox.pst --items 766

It unpacks the download into a folder with spaces and letters that are not English, starts it with its own starter, opens the
mailbox, reads, searches and saves emails, does what goes wrong in an office (a file that is no mailbox, one Outlook has
locked, a long folder name, a second start, a program that is killed), stops it, and looks whether anything is left behind.
Needs only Python itself. Exit code 1 when one of the checks fails.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import http.cookiejar
import io
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

WINDOWS = sys.platform == "win32"
FOLDER = "Zoë Müller 測試 – mail & files"       # a person's name, another script, a dash, an ampersand, spaces
failed: list[str] = []


def check(what: str, ok, seen="") -> bool:
    print(f"{'ok  ' if ok else 'FAIL'} {what}{f'  [{seen}]' if seen != '' else ''}", flush=True)
    if not ok:
        failed.append(what)
    return bool(ok)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def long_path(p: Path) -> str:
    """Windows opens a path of more than 260 characters only when it is written this way."""
    return "\\\\?\\" + str(p.resolve()) if WINDOWS else str(p)


def unpack(download: Path, to: Path) -> Path:
    if download.name.endswith(".tar.gz"):
        with tarfile.open(download) as t:
            t.extractall(to, filter="data")
    elif sys.platform == "darwin":          # as the Mac's own unzip does: links and permissions kept
        subprocess.run(["ditto", "-x", "-k", str(download), str(to)], check=True)
    else:
        with zipfile.ZipFile(download) as z:
            z.extractall(to)
    return next(p for p in to.iterdir() if p.is_dir())


class App:
    def __init__(self, folder: Path, work: Path, log: Path):
        self.work, self.logfile, self.port = work, log, free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PSTV_", "PYTHON")) and k != "GROQ_API_KEY"}
        env["PSTV_WORK_DIR"] = str(work)
        starter = next(p for p in folder.iterdir() if p.name.lower().startswith("start"))
        # on Windows in the words a double click uses: the whole line once more in quotes
        self.cmd = f'cmd.exe /d /s /c ""{starter}" --no-browser --port {self.port}"' if WINDOWS \
            else ["/bin/bash", str(starter), "--no-browser", "--port", str(self.port)]
        self.env = env
        began = time.time()
        self.p = self.start(self.logfile)
        link = None
        while time.time() - began < 180 and not link and self.p.poll() is None:
            time.sleep(0.2)
            m = re.search(r"http://localhost:(\d+)(/start\?t=\S+)", self.log())
            link = m and m[0]
        self.took = round(time.time() - began, 1)
        if not link:
            raise SystemExit(f"FAIL it did not start in {self.took} s:\n{self.log()[-3000:]}")
        self.base = re.match(r"http://localhost:\d+", link)[0]
        self.web = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                               urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        for _ in range(100):
            try:
                self.web.open(link, timeout=20).read()
                break
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.2)

    def start(self, log: Path) -> subprocess.Popen:
        with open(log, "wb") as out:
            return subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=self.env,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0)

    def log(self) -> str:
        return self.logfile.read_text(encoding="utf-8", errors="replace")

    def call(self, path: str, body=None, method: str | None = None, raw: bool = False):
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                   method=method or ("GET" if body is None else "POST"),
                                   headers={"Content-Type": "application/json", "Origin": self.base, "X-PSTV": "1",
                                            "Sec-Fetch-Site": "same-origin"})
        try:
            with self.web.open(r, timeout=120) as f:
                got = f.read()
                return got if raw else json.loads(got)
        except urllib.error.HTTPError as e:
            got = e.read()
            if raw:
                return b""
            try:
                return {"http": e.code, **json.loads(got)}
            except ValueError:
                return {"http": e.code, "error": got[:200].decode("utf-8", "replace")}

    def open(self, path) -> dict:
        r = self.call("/api/local/open", {"path": str(path)})
        if "id" not in r:
            return r
        end = time.time() + 300
        while time.time() < end:
            s = self.call("/api/sessions/" + r["id"])
            if s.get("state") in ("ready", "failed") or s.get("http"):
                return s
            time.sleep(0.2)
        return s

    def left(self) -> list[str]:
        """What it keeps in its work folder, apart from its own marks."""
        return [str(p.relative_to(self.work)) for p in self.work.rglob("*") if p.is_file() and not p.name.startswith(".pst-viewer")]

    def children(self) -> list[int]:
        """The program's own number, said by the file it writes for a second start."""
        out = []
        for p in self.work.rglob("*.json"):
            try:
                out.append(int(json.loads(p.read_text(encoding="utf-8")).get("pid") or 0))
            except (OSError, ValueError, AttributeError):
                pass
        return [x for x in out if x]

    def stop(self) -> float:
        began = time.time()
        if WINDOWS:
            self.p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            for pid in self.children() or [self.p.pid]:
                os.kill(pid, signal.SIGINT)
        try:
            self.p.wait(40)
        except subprocess.TimeoutExpired:
            check("it stops when asked", False)
            self.kill()
        return round(time.time() - began, 1)

    def kill(self) -> None:
        """As the task manager ends it: no time to clean up."""
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True)
        else:
            for pid in self.children():
                os.kill(pid, signal.SIGKILL)
        try:
            self.p.wait(20)
        except subprocess.TimeoutExpired:
            self.p.kill()


def locked(path: Path):
    """Holds the file as Outlook does while it is open: nobody else may read it. Windows only."""
    import ctypes
    from ctypes import wintypes
    make = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    make.restype = wintypes.HANDLE
    make.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = make(str(path), 0xC0000000, 0, None, 3, 0x80, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error())
    return lambda: ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(h))


def export(app: App, sid: str, kind: str) -> bytes:
    e = app.call(f"/api/sessions/{sid}/exports", {"format": kind, "params": {}})
    eid, end = e.get("id") or e.get("eid"), time.time() + 180
    while eid and time.time() < end:
        s = app.call(f"/api/sessions/{sid}/exports/{eid}")
        if s.get("status") in ("ready", "failed") or s.get("http"):
            break
        time.sleep(0.2)
    check(f"saving as {kind} does not take minutes", eid and time.time() < end)
    return app.call(f"/api/sessions/{sid}/exports/{eid}/download", raw=True) if eid else b""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("download", type=Path)
    ap.add_argument("mailbox", type=Path)
    ap.add_argument("--items", type=int, help="how many items the mailbox holds")
    ap.add_argument("--word", default="the", help="a word many of its emails have")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    names = zipfile.ZipFile(args.download).namelist() if args.download.suffix == ".zip" else []
    longest = max(map(len, names), default=0)
    # C:\Users\firstname.lastname\Downloads\PST-Viewer-1.0-Windows\ is about 62 characters
    check("its longest path fits into a Windows folder", longest + 80 < 260, longest)

    home = Path(tempfile.mkdtemp(prefix="try-")).resolve() / FOLDER
    home.mkdir()
    try:
        try_it(args, unpack(args.download, home), home)
    finally:
        shutil.rmtree(long_path(home.parent), ignore_errors=True)
    print(f"\n{'ALL WELL' if not failed else 'FAILED: ' + '; '.join(failed)}")
    return 1 if failed else 0


def knows_the_clock(folder: Path, env: dict) -> bool:
    """Does the download know by itself when it is summer in New York? Windows has no such table to lend it."""
    arm = platform.machine().lower() in ("arm64", "aarch64")
    python = next(p for p in folder.glob("**/python/python.exe" if WINDOWS else "**/python/bin/python3") if ("arm64" in str(p.relative_to(folder))) == arm)
    ask = "import datetime as d, zoneinfo as z; z.reset_tzpath(to=[]); print(d.datetime(2024,7,1,tzinfo=z.ZoneInfo('America/New_York')).utcoffset())"
    r = subprocess.run([long_path(python) if WINDOWS else str(python), "-I", "-c", ask], capture_output=True, text=True, env=env, timeout=120)
    return r.stdout.strip() == "-1 day, 20:00:00" or print(r.stdout, r.stderr[-300:])


def try_it(args, folder: Path, home: Path) -> None:
    box = home / "Größe – Archiv 2024.pst"
    shutil.copyfile(args.mailbox, box)
    before = hashlib.sha256(box.read_bytes()).hexdigest()
    work = home / "tmp ü"
    work.mkdir()

    app = App(folder, work, home / "log.txt")
    check("it starts from a folder with other letters", True, f"{app.took} s")
    check("it knows summer time by itself", knows_the_clock(folder, app.env))
    check("its page is there", b"<title" in app.call("/", raw=True).lower())

    s = app.open(box)
    stats = s.get("stats") or {}
    check("the mailbox opens", s.get("state") == "ready", s.get("message") or s.get("error") or "")
    if s.get("state") != "ready":
        print(app.log()[-3000:])
        app.stop()
        return
    sid = s["id"]
    listed = app.call(f"/api/sessions/{sid}/items")
    check("every item is there", args.items is None or listed.get("total") == args.items == stats.get("items"),
          f"{listed.get('total')} listed, {stats.get('unreadable')} could not be read")
    found = app.call(f"/api/sessions/{sid}/items?q={args.word}")
    check("a search finds some, not all", 0 < found.get("total", 0) < listed.get("total", 0), found.get("total"))
    rows = listed.get("items") or []
    one = app.call(f"/api/sessions/{sid}/items/{rows[0]['id']}") if rows else {}
    check("an email opens", bool(one.get("id") or one.get("item")), one.get("error", ""))
    check("and can be printed", rows and b"<html" in app.call(f"/api/sessions/{sid}/items/{rows[0]['id']}/print", raw=True).lower())

    table = export(app, sid, "csv")
    text = table
    if table[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(table))
        text = z.read(next(n for n in z.namelist() if n.lower().endswith(".csv")))
    lines = list(csv.reader(io.StringIO(text.decode("utf-8-sig", "replace"))))
    check("the list saved has every item", len(lines) - 1 == listed.get("total"), len(lines) - 1)
    mails = export(app, sid, "eml")
    n = sum(x.lower().endswith((".eml", ".ics", ".vcf")) for x in zipfile.ZipFile(io.BytesIO(mails)).namelist()) if mails[:2] == b"PK" else 0
    check("the emails can be saved as files", n >= stats.get("items", 1) * 0.9, n)

    # what goes wrong in an office
    fake = home / "letter.pst"
    fake.write_bytes(b"Dear Rhea, this is only a letter." * 200)
    check("a file that is no mailbox is refused in words", "not an Outlook data file" in str(app.open(fake)))
    short = home / "half.pst"
    short.write_bytes(box.read_bytes()[:3_000_000])
    r = app.open(short)
    check("half a mailbox is not shown as whole", r.get("state") == "failed" or (r.get("stats") or {}).get("unreadable")
          or (r.get("stats") or {}).get("damaged"), (r.get("message") or "")[:120])
    check("a file that is not there is refused in words", "could not be opened" in str(app.open(home / "nothing here.pst")))
    deep = home
    while len(str(deep)) < 280:
        deep = deep / ("a long folder name " * 3).strip()
    os.makedirs(long_path(deep), exist_ok=True)
    shutil.copyfile(box, long_path(deep / "deep.pst"))
    r = app.open(deep / "deep.pst")
    check("a mailbox deep down in long folders opens, or says why not", r.get("state") == "ready" or r.get("error"),
          r.get("state") or r.get("error"))
    if WINDOWS:
        other = home / "open in Outlook.pst"
        shutil.copyfile(box, other)
        release = locked(other)
        try:
            check("a mailbox Outlook has open is refused with Outlook named", "Outlook is closed" in str(app.open(other)))
        finally:
            release()
        check("and opens once Outlook is closed", app.open(other).get("state") == "ready")
    again = app.start(home / "second.txt")
    again.wait(120)
    said = (home / "second.txt").read_text(encoding="utf-8", errors="replace")
    check("a second start finds the first", "already running" in said, said.strip()[-200:] if "already running" not in said else "")

    check("a mailbox can be deleted", not app.call("/api/sessions/" + sid, method="DELETE").get("http"))
    check("the original can be moved while the program runs", os.replace(box, home / "moved.pst") is None)
    check("the original is as it was", hashlib.sha256((home / "moved.pst").read_bytes()).hexdigest() == before)
    took = app.stop()
    check("it stops, and leaves nothing behind", not app.left(), f"{took} s {app.left()[:3] or ''}")
    if app.left():
        print(app.log()[-3000:])

    # killed in the middle: the next start takes the rest away
    app = App(folder, work, home / "log2.txt")
    app.open(home / "moved.pst")
    had = len(app.left())
    app.kill()
    app = App(folder, work, home / "log3.txt")
    rest = [x for x in app.left() if x.endswith(("mail.db", ".blob"))]
    check("what a killed program left is taken away at the next start", had > 0 and not rest, f"{had} files before, now {rest[:3]}")
    app.stop()
    check("and nothing is left in the end", not app.left(), app.left()[:3] or "")


if __name__ == "__main__":
    sys.exit(main())

"""Build the ready-to-run downloads of PST Viewer for Windows, Mac and Linux, from any one computer.

Each download holds its own copy of Python (from python-build-standalone), the libraries the viewer needs
(prebuilt for that system), the viewer itself and a double-click starter. Nothing has to be installed on the
computer that runs it.

    python packaging/build_bundles.py                 # every system, written to dist/downloads
    python packaging/build_bundles.py windows mac     # only some
    python packaging/build_bundles.py --out /srv/pst-viewer/downloads

Needs: internet access and `uv` (https://docs.astral.sh/uv/) on the PATH. The office server lists whatever is in
dist/downloads (or PSTV_DOWNLOADS_DIR) on its home page, so building there is all it takes to offer the downloads.
The Docker image runs this while it is built, so a server started from the image (Railway, docker compose) offers
the downloads by itself.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_MINOR = "3.12"
# Exact versions, so every download contains what was tested (pyproject.toml allows compatible ranges).
REQUIREMENTS = [
    "fastapi==0.166.0", "starlette==1.10.0", "pydantic==2.14.4", "pydantic-core==2.50.5", "anyio==4.16.0",
    "annotated-types==0.8.0", "annotated-doc==0.0.7", "typing-extensions==4.16.0", "typing-inspection==0.4.5",
    "idna==3.21", "uvicorn==0.56.0", "h11==0.16.0", "click==8.5.1", "httptools==0.9.0",
    "libpff-python==20261030", "nh3==0.3.8", "striprtf==0.0.35", "compressed-rtf==1.0.7", "lark==1.3.1",
    "pypdf==7.3.1", "xlrd==2.0.2",
    "tzdata==2026.6",               # Windows gives Python no time zones: summer emails were filed by the winter's hour
]
# RTFDE only needs oletools' codepage table; their full dependency list drags in cryptography and other unused parts.
NO_DEPS = ["RTFDE==0.1.2.2", "oletools==0.60.2"]


def app_version() -> str:
    try:
        text = (ROOT / "pstviewer" / "__init__.py").read_text(encoding="utf-8")
    except FileNotFoundError:
        return "0"   # --prepare in the Docker build runs before the viewer's code is copied in
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "0"


VERSION = app_version()
RELEASES = "https://api.github.com/repos/astral-sh/python-build-standalone/releases?per_page=6"
# The exact Python build the downloads were tested with. Pinned, so a build (for example inside the Docker image on
# a hosting service) gives the same result and needs no GitHub API call, which is rate limited on shared machines.
# Set PSTV_PYTHON_RELEASE=latest to use the newest release that has Python {PY_MINOR} for every system instead.
PBS_TAG = "20261208"
PY_FULL = "3.12.16"
PBS_DOWNLOAD = "https://github.com/astral-sh/python-build-standalone/releases/download"

# name -> (python-build-standalone triple, uv --python-platform, python inside the runtime, site-packages inside it)
RUNTIMES = {
    "windows-x64": ("x86_64-pc-windows-msvc", "x86_64-pc-windows-msvc", "python/python.exe", "python/Lib/site-packages"),
    "mac-arm64": ("aarch64-apple-darwin", "aarch64-apple-darwin", "python/bin/python3", f"python/lib/python{PY_MINOR}/site-packages"),
    "mac-x64": ("x86_64-apple-darwin", "x86_64-apple-darwin", "python/bin/python3", f"python/lib/python{PY_MINOR}/site-packages"),
    "linux-x64": ("x86_64-unknown-linux-gnu", "x86_64-manylinux_2_17", "python/bin/python3", f"python/lib/python{PY_MINOR}/site-packages"),
}
# download -> (file name, folder inside it, runtimes)
BUNDLES = {
    "windows": (f"PST-Viewer-{VERSION}-Windows.zip", "PST Viewer", ["windows-x64"]),
    "mac": (f"PST-Viewer-{VERSION}-Mac.zip", "PST Viewer", ["mac-arm64", "mac-x64"]),
    "linux": (f"PST-Viewer-{VERSION}-Linux.tar.gz", "pst-viewer", ["linux-x64"]),
}
PRUNE = {"test", "tests", "idlelib", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "__phello__"}

START_BAT = r"""@echo off
title PST Viewer
cd /d "%~dp0"
set "PSTV_PY=%~dp0runtime\windows-x64\python\python.exe"
set "PSTV_UNATTENDED="
echo %* | findstr /i /c:"--server" >nul && set "PSTV_UNATTENDED=1"
if not exist "%PSTV_PY%" (
  echo PST Viewer cannot start: its files are missing.
  echo If you opened it from inside the zip file, extract the zip first:
  echo right-click the zip file, choose "Extract All", then start it from the extracted folder.
  if not defined PSTV_UNATTENDED pause
  exit /b 1
)
if not defined PSTV_UNATTENDED (
  echo Starting PST Viewer. Your browser opens in a moment. The very first time it can take up to a minute.
  echo.
  echo Keep this window open while you use it. Close it to stop the viewer.
  echo It also stops by itself a few minutes after you close the browser tab.
  echo If the page says "Start PST Viewer again", double-click "Start PST Viewer" again.
  echo.
)
"%PSTV_PY%" -I -X utf8 -m pstviewer %*
if errorlevel 1 (
  echo.
  echo PST Viewer stopped because of a problem. The message above says what happened.
  if not defined PSTV_UNATTENDED pause
  exit /b 1
)
"""

START_MAC = """#!/bin/bash
# Double-click to start PST Viewer. Your browser opens by itself.
DIR="$(cd "$(dirname "$0")" && pwd)"
# The download is marked as "from the internet"; clear that mark so macOS does not ask again for every part.
xattr -dr com.apple.quarantine "$DIR" 2>/dev/null
RT="$DIR/runtime/mac-x64"
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then RT="$DIR/runtime/mac-arm64"; fi
clear 2>/dev/null || true
echo "Starting PST Viewer. Your browser opens in a moment. The very first time it can take up to a minute."
echo
echo "Keep this window open while you use it. Close it to stop the viewer."
echo "It also stops by itself a few minutes after you close the browser tab."
echo "If the page says \u201cStart PST Viewer again\u201d, double-click \u201cStart PST Viewer\u201d again."
echo
exec "$RT/python/bin/python3" -I -X utf8 -m pstviewer "$@"
"""

START_LINUX = """#!/bin/sh
# Start PST Viewer. Your browser opens by itself; on a computer without a screen, open the link it prints.
DIR="$(cd "$(dirname "$0")" && pwd)"
echo "Starting PST Viewer. Your browser opens in a moment (if not, open the link printed below)."
echo "Keep this window open while you use it. Close it (or press Ctrl+C) to stop the viewer."
exec "$DIR/runtime/linux-x64/python/bin/python3" -I -X utf8 -m pstviewer "$@"
"""

README = {
    "windows": """PST Viewer for Windows
======================

1. Right-click the downloaded zip file and choose "Extract All", then open the extracted folder.
2. Double-click "Start PST Viewer".
   If Windows says "Windows protected your PC", click "More info" and then "Run anyway".
3. Your browser opens the viewer. Click "Choose file" and pick your .pst or .ost file.

The file is read where it is: it is not copied, uploaded or changed. What the viewer reads is deleted
when you close the black window, or a few minutes after you close the browser tab.
If the page ever says "Start PST Viewer again", double-click "Start PST Viewer" again.
""",
    "mac": """PST Viewer for Mac
==================

1. Double-click the downloaded zip file to unzip it, then open the "PST Viewer" folder.
2. Double-click "Start PST Viewer".
   The first time, macOS says it cannot check the app. Click "Done", open System Settings,
   choose "Privacy & Security", scroll down and click "Open Anyway" next to "Start PST Viewer".
   (On older macOS versions: right-click "Start PST Viewer", choose "Open", then "Open" again.)
3. Your browser opens the viewer. Click "Choose file" and pick your .pst or .ost file.

The file is read where it is: it is not copied, uploaded or changed. What the viewer reads is deleted
when you close the Terminal window, or a few minutes after you close the browser tab.
If the page ever says "Start PST Viewer again", double-click "Start PST Viewer" again.
Works on Macs with Apple chips (M1 and newer) and with Intel chips.
""",
    "linux": """PST Viewer for Linux (64-bit Intel/AMD)
=======================================

    tar xzf PST-Viewer-{version}-Linux.tar.gz
    ./pst-viewer/start-pst-viewer.sh

Your browser opens the viewer. Without a screen (or with --no-browser) it prints a one-time link to open instead.
Options: --no-browser, --port N, --server (office server mode), --help.
The file is read where it is: it is not copied, uploaded or changed.
""",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def fetch(url: str, dest: Path) -> Path:
    if dest.exists():
        return dest
    log(f"  downloading {url.rsplit('/', 1)[-1]}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "pst-viewer-build"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    tmp.rename(dest)
    return dest


def python_assets(cache: Path) -> dict[str, tuple[str, str]]:
    """The python-build-standalone files to use: triple -> (url, sha256 list url). The pinned release unless
    PSTV_PYTHON_RELEASE=latest, then the newest release that has a {PY_MINOR} build for every system."""
    tag = os.environ.get("PSTV_PYTHON_RELEASE", PBS_TAG)
    if tag != "latest":
        if tag != PBS_TAG:
            sys.exit("To pin another release, change PBS_TAG and PY_FULL in build_bundles.py.")
        log(f"  Python {PY_FULL} from python-build-standalone {tag}")
        base = f"{PBS_DOWNLOAD}/{tag}"
        return {t: (f"{base}/cpython-{PY_FULL}%2B{tag}-{t}-install_only_stripped.tar.gz", f"{base}/SHA256SUMS")
                for t, *_ in RUNTIMES.values()}
    req = urllib.request.Request(RELEASES, headers={"User-Agent": "pst-viewer-build", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        releases = json.load(r)
    wanted = {t for t, *_ in RUNTIMES.values()}
    for rel in releases:
        found = {}
        names = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
        for name, url in names.items():
            if not name.startswith(f"cpython-{PY_MINOR}.") or not name.endswith("-install_only_stripped.tar.gz"):
                continue
            for triple in wanted:
                if f"-{triple}-install_only_stripped" in name:
                    found[triple] = (url, names.get("SHA256SUMS", ""))
        if wanted <= set(found):
            log(f"  Python {PY_MINOR} from python-build-standalone {rel['tag_name']}")
            return found
    sys.exit(f"No python-build-standalone release with Python {PY_MINOR} for every system was found.")


def verify(path: Path, sums_url: str, cache: Path) -> None:
    if not sums_url:
        return
    sums = fetch(sums_url, cache / ("SHA256SUMS-" + hashlib.sha256(sums_url.encode()).hexdigest()[:12])).read_text()
    # The list names the file "cpython-3.12.x+tag-...", the saved copy is named after its URL ("%2B" for "+").
    name = urllib.parse.unquote(path.name)
    want = next((line.split()[0] for line in sums.splitlines() if line.split()[-1:] == [name]), None)
    if want is None:
        path.unlink()
        sys.exit(f"{name} is not in the release's checksum list; the download was deleted.")
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if got != want:
        path.unlink()
        sys.exit(f"Checksum mismatch for {path.name}; the download was deleted, run the build again.")


def prepare_runtime(name: str, assets, cache: Path, dest: Path) -> Path:
    """Python and the libraries for one system, without the viewer: the slow part of a build, and the same until
    the pinned versions in this file change (so the Docker build keeps it between builds)."""
    triple, uv_platform, _py, site = RUNTIMES[name]
    url, sums = assets[triple]
    archive = fetch(url, cache / url.rsplit("/", 1)[-1])
    verify(archive, sums, cache)
    log(f"  {name}: unpacking Python")
    def keep(member, path):
        # the terminal database is not needed, and its file names clash on case-insensitive disks (Mac, Windows)
        if "/share/terminfo/" in member.name:
            return None
        return tarfile.tar_filter(member, path)

    with tarfile.open(archive) as t:
        t.extractall(dest, filter=keep)
    for p in sorted(dest.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        if p.is_dir() and not p.is_symlink() and p.name in PRUNE and "site-packages" not in p.parts:
            shutil.rmtree(p, ignore_errors=True)
    log(f"  {name}: adding libraries")
    subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(dest / site), "--python-platform", uv_platform,
                    "--python-version", PY_MINOR, "--only-binary", ":all:", *REQUIREMENTS], check=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(dest / site), "--python-platform", uv_platform,
                    "--python-version", PY_MINOR, "--no-deps", *NO_DEPS], check=True)
    # pip comes with Python but the viewer never installs anything: leave it out
    for p in list((dest / site).glob("pip")) + list((dest / site).glob("pip-*.dist-info")) \
            + list(dest.glob("python/bin/pip*")) + list(dest.glob("python/Scripts/pip*")):
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True)
    _compile(dest / site)
    _compile(dest / site.rsplit("/", 1)[0], skip=r"site-packages|[/\\](test|idlelib|lib2to3|tkinter|turtledemo)[/\\]")   # Python itself
    return dest


def _compile(folder: Path, skip: str = "") -> None:
    # compile once so the first start is quick; "unchecked" because unzipping changes file times. Where the folder cannot be
    # written to (a shared drive), what is not compiled here is compiled again at every start.
    subprocess.run([sys.executable, "-W", "ignore", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash",
                    *(["-x", skip] if skip else []), str(folder)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def build_runtime(name: str, assets, cache: Path, stage: Path, prepared: Path | None = None) -> Path:
    """One system's runtime with the viewer in it: from a --prepare folder when given (quick), else from scratch."""
    dest = stage / name
    if prepared is not None:
        shutil.copytree(prepared / name, dest, symlinks=True)
    else:
        prepare_runtime(name, assets, cache, dest)
    site = RUNTIMES[name][3]
    shutil.copytree(ROOT / "pstviewer", dest / site / "pstviewer", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    _compile(dest / site / "pstviewer")
    return dest


def _meta(dist_info: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (dist_info / "METADATA").read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(": ")
        if key in ("Name", "Version", "License-Expression", "License", "Home-page") and key not in out:
            out[key] = value.strip()
        elif key == "Classifier" and value.startswith("License :: ") and "Classifier" not in out:
            out["Classifier"] = value.rsplit(" :: ", 1)[-1]
        elif key == "Project-URL" and ("Homepage" in value or "Source" in value or "Repository" in value) and "url" not in out:
            out["url"] = value.split(",", 1)[-1].strip()
    return out


def write_notices(folder: Path, runtime: Path, site: str) -> None:
    """THIRD-PARTY-NOTICES.txt: every bundled component, its licence and where the full licence text is."""
    rel = lambda p: p.relative_to(folder).as_posix()
    lines = [
        "PST Viewer: third-party software notices",
        "=========================================",
        "",
        "PST Viewer includes the open-source components below, unmodified. The full licence text of each one",
        "is in the folder named next to it. Source code: see the web address next to each component.",
        "",
        "LGPL components (libpff-python and RTFDE) are separate files inside the runtime folder; you may",
        "replace them with your own build of the same library. Their source code is available at the",
        "addresses given, and the LGPL-3.0 and GPL-3.0 texts are included with them.",
        "",
    ]
    py_licence = next(iter(runtime.glob("python/**/LICENSE.txt")), None)
    lines += [f"Python {PY_MINOR} (python-build-standalone)", "    Licence: PSF-2.0 and others",
              "    Source:  https://github.com/astral-sh/python-build-standalone",
              f"    Text:    {rel(py_licence) if py_licence else 'see https://docs.python.org/3/license.html'}", ""]
    for d in sorted((runtime / site).glob("*.dist-info"), key=lambda x: x.name.lower()):
        m = _meta(d)
        licence = m.get("License-Expression") or (m.get("License") if len(m.get("License", "")) < 60 else "") or m.get("Classifier", "see text")
        texts = sorted(x for x in d.rglob("*") if x.is_file() and x.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "AUTHORS")))
        lines += [f"{m.get('Name', d.name)} {m.get('Version', '')}", f"    Licence: {licence}",
                  f"    Source:  {m.get('url') or m.get('Home-page') or 'https://pypi.org/project/' + m.get('Name', '')}",
                  f"    Text:    {rel(texts[0].parent) if texts else rel(d)}", ""]
    (folder / "THIRD-PARTY-NOTICES.txt").write_text("\n".join(lines), encoding="utf-8")


def _anonymous(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """Do not record the builder's user name and ids in the download."""
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    return info


def write_zip(out: Path, folder: Path, top: str) -> None:
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(folder.rglob("*")):
            arc = f"{top}/{p.relative_to(folder).as_posix()}"
            if p.is_symlink():
                zi = zipfile.ZipInfo(arc)
                zi.create_system = 3
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(zi, os.readlink(p))
            elif p.is_dir():
                continue
            else:
                z.write(p, arc)


def build(target: str, assets, cache: Path, out_dir: Path, prepared: Path | None = None) -> Path:
    filename, top, runtimes = BUNDLES[target]
    log(f"{filename}")
    with tempfile.TemporaryDirectory(prefix="pstv-build-") as tmp:
        folder = Path(tmp) / "bundle"
        (folder / "runtime").mkdir(parents=True)
        for name in runtimes:
            build_runtime(name, assets, cache, folder / "runtime", prepared)
        starter = {"windows": ("Start PST Viewer.bat", START_BAT.replace("\n", "\r\n")),
                   "mac": ("Start PST Viewer.command", START_MAC),
                   "linux": ("start-pst-viewer.sh", START_LINUX)}[target]
        (folder / starter[0]).write_text(starter[1], encoding="utf-8", newline="")
        (folder / starter[0]).chmod(0o755)
        write_notices(folder, folder / "runtime" / runtimes[0], RUNTIMES[runtimes[0]][3])
        readme = README[target].replace("{version}", VERSION)
        readme = readme.replace("\n", "\r\n") if target == "windows" else readme
        (folder / ("How to use.txt" if target != "linux" else "README.txt")).write_text(readme, newline="")
        out = out_dir / filename
        tmp_out = out.with_name(out.name + ".part")
        if filename.endswith(".tar.gz"):
            with tarfile.open(tmp_out, "w:gz", compresslevel=6) as t:
                t.add(folder, arcname=top, filter=_anonymous)
        else:
            write_zip(tmp_out, folder, top)
        tmp_out.replace(out)
    log(f"  done: {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("systems", nargs="*", metavar="SYSTEM", help="windows, mac and/or linux (default: all)")
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("PSTV_DOWNLOADS_DIR") or ROOT / "dist" / "downloads"))
    ap.add_argument("--cache", type=Path, default=ROOT / "dist" / "build-cache")
    ap.add_argument("--prepare", type=Path, metavar="DIR",
                    help="only put Python and the libraries for each system in DIR (the slow part), then stop")
    ap.add_argument("--prepared", type=Path, metavar="DIR",
                    help="use the folder made by --prepare: add the viewer and pack the downloads (quick)")
    args = ap.parse_args()
    unknown = [x for x in args.systems if x not in BUNDLES]
    if unknown:
        ap.error(f"unknown system {unknown[0]!r}: choose from {', '.join(BUNDLES)}")
    if args.prepare and args.prepared:
        ap.error("use --prepare or --prepared, not both")
    targets = args.systems or list(BUNDLES)
    if args.prepare:
        if not shutil.which("uv"):
            sys.exit("This needs `uv` on the PATH: https://docs.astral.sh/uv/getting-started/installation/")
        args.cache.mkdir(parents=True, exist_ok=True)
        assets = python_assets(args.cache)
        for name in sorted({n for t in targets for n in BUNDLES[t][2]}):
            prepare_runtime(name, assets, args.cache, args.prepare / name)
        log(f"\nPrepared the runtimes in {args.prepare}")
        return
    args.out.mkdir(parents=True, exist_ok=True)
    if args.prepared:
        assets = None
        missing = sorted({n for t in targets for n in BUNDLES[t][2]} - {p.name for p in args.prepared.glob("*") if p.is_dir()})
        if missing:
            sys.exit(f"{args.prepared} has no {', '.join(missing)}: run with --prepare {args.prepared} first.")
    else:
        if not shutil.which("uv"):
            sys.exit("This needs `uv` on the PATH: https://docs.astral.sh/uv/getting-started/installation/")
        args.cache.mkdir(parents=True, exist_ok=True)
        assets = python_assets(args.cache)
    built = [build(t, assets, args.cache, args.out, args.prepared) for t in targets]
    # Downloads from an earlier version (or from before names carried the version) would still be offered.
    current = {name for name, _, _ in BUNDLES.values()}
    for p in args.out.glob("PST-Viewer-*"):
        if p.is_file() and p.name not in current:
            p.unlink()
            log(f"  removed the old download {p.name}")
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(args.out.iterdir())
                   if p.is_file() and not p.name.endswith((".part", ".txt")))
    (args.out / "SHA256SUMS.txt").write_text(sums)
    log(f"\nBuilt {len(built)} download(s) in {args.out}")


if __name__ == "__main__":
    main()

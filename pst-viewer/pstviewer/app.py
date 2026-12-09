"""The web portal: upload (resumable), status, viewer API, downloads."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
import zipfile
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import __version__, config, emlbuild, export, picker, search, store, triage
from .sessions import Session, SessionError, manager
from .worker import read_json

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
DOWNLOAD_EXTS = (".zip", ".exe", ".msi", ".dmg", ".pkg", ".tar.gz", ".appimage", ".deb", ".rpm")
_activity = {"last": time.monotonic()}


def last_activity() -> float:
    return _activity["last"]

OWNER_COOKIE = "pstv_owner"
ACCESS_COOKIE = "pstv_access"
TUS_VERSION = "1.0.0"

APP_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; "
           "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
BODY_CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; base-uri 'none'; "
            "form-action 'none'; sandbox allow-popups allow-popups-to-escape-sandbox")
PRINT_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
PREVIEW_CSP = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"

PREVIEW_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp",
    "webp": "image/webp", "pdf": "application/pdf", "txt": "text/plain; charset=utf-8",
    "log": "text/plain; charset=utf-8", "csv": "text/plain; charset=utf-8",
}

BODY_STYLE = """
html{color-scheme:light}
body{margin:0;padding:20px 24px;font:15px/1.55 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2433;
background:#fff;overflow-wrap:anywhere}
img{max-width:100%;height:auto}table{max-width:100%}
.pstv-plain{white-space:pre-wrap;font:inherit}
.pstv-empty{color:#667085;font-style:italic}
blockquote{margin:0 0 0 8px;padding-left:12px;border-left:3px solid #d0d5dd;color:#475467}
"""


@asynccontextmanager
async def lifespan(_app):
    manager.start()
    yield
    manager.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, title="PST Viewer")
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


# ---------------------------------------------------------------------- helpers
def _owner(request: Request) -> str | None:
    raw = request.cookies.get(OWNER_COOKIE)
    if not raw or len(raw) < 20:
        return None
    return hashlib.sha256(raw.encode()).hexdigest()


def _access_token() -> str:
    return hmac.new(config.SERVER_SECRET, b"access-ok", hashlib.sha256).hexdigest()


def _access_ok(request: Request) -> bool:
    if not config.ACCESS_CODE:
        return True
    return secrets.compare_digest(request.cookies.get(ACCESS_COOKIE, ""), _access_token())


def _err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _session(request: Request, sid: str) -> Session:
    return manager.get(sid, _owner(request))


@contextmanager
def _db(s: Session):
    if not s.db_path.exists() or s.state not in ("processing", "ready"):
        raise SessionError("This file is not ready to view yet.", 409)
    conn = store.connect(s.db_path, readonly=True)
    try:
        yield conn
    finally:
        conn.close()


def _disposition(kind: str, filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename).strip() or "download"
    return f'{kind}; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename, safe="")}'


def _status(s: Session, full: bool = False) -> dict:
    d = {
        "id": s.id, "filename": s.filename, "size": s.length, "uploaded": s.offset, "state": s.state,
        "message": s.message, "created": s.created, "expires_at": s.expires_at(),
        "idle_minutes": config.IDLE_MINUTES, "in_place": s.in_place,
    }
    if s.state in ("processing", "queued"):
        d["progress"] = read_json(s.dir / "progress.json")
        if s.state == "queued":
            with manager.lock:
                d["queue_position"] = list(manager.queue).index(s.id) + 1 if s.id in manager.queue else 0
    triage_info = read_json(s.dir / "triage.json")
    if triage_info:
        d["file"] = triage_info
    if s.state == "ready" or full:
        st = read_json(s.dir / "status.json")
        if st.get("stats"):
            d["stats"] = st["stats"]
    return d


_access_attempts: dict[str, list[float]] = {}


@app.exception_handler(SessionError)
async def _session_error(_request: Request, exc: SessionError):
    return _err(str(exc), exc.status)


@app.exception_handler(search.SearchError)
async def _search_error(_request: Request, exc: search.SearchError):
    return _err(str(exc), 400)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    _activity["last"] = time.monotonic()
    if config.LOCAL_FILES:
        # Local mode answers only to this computer's own address. This blocks "DNS rebinding",
        # where a web page uses its own domain name to reach programs running on 127.0.0.1.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
        if host not in LOOPBACK_HOSTS:
            return _err("This address is not allowed.", 403)
    if path.startswith("/api/"):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-pstv") != "1":
            return _err("This request is missing a required header.", 403)
        if path not in ("/api/config", "/api/access") and not _access_ok(request):
            return _err("access_code_required", 401)
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    if path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    if not request.cookies.get(OWNER_COOKIE):
        response.set_cookie(OWNER_COOKIE, secrets.token_urlsafe(32), httponly=True, samesite="lax",
                            secure=config.SECURE_COOKIES, path="/")
    return response


# ---------------------------------------------------------------------- pages
@app.get("/")
async def index():
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Content-Security-Policy": APP_CSP,
                                                                    "Cache-Control": "no-cache"})


@app.get("/healthz")
async def healthz():
    return {"ok": True, "app": "pst-viewer", "version": __version__}


@app.get("/manifest.webmanifest")
async def manifest():
    """Lets phones and browsers add the office site to the home screen like an app. Not offered by the
    desktop version, which runs on a different local address each time."""
    if config.MODE != "server":
        return _err("Not found.", 404)
    return JSONResponse({
        "name": "Outlook File Viewer", "short_name": "PST Viewer", "id": "/", "start_url": "/", "scope": "/",
        "display": "standalone", "background_color": "#f5f7fa", "theme_color": "#ffffff",
        "description": "Open old Outlook .pst and .ost files: read, search and download emails, calendar and contacts.",
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        ],
    }, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/config")
async def get_config(request: Request):
    return {
        "version": __version__,
        "idle_minutes": config.IDLE_MINUTES,
        "exit_minutes": config.EXIT_WHEN_IDLE_MINUTES if config.MODE == "local" else 0,
        "max_hours": config.MAX_HOURS,
        "max_file_bytes": config.max_file_bytes(),
        "free_bytes": max(0, manager.free_bytes() - int(config.DISK_RESERVE_GB * config.GB)),
        "chunk_bytes": config.CHUNK_MB * config.MB,
        "access_required": bool(config.ACCESS_CODE),
        "access_ok": _access_ok(request),
        "has_owner": _owner(request) is not None,
        "mode": config.MODE,
        "local_files": config.LOCAL_FILES,
        "import_enabled": config.IMPORT_DIR is not None and _access_ok(request),
        "max_now_bytes": _max_now(),
        "downloads": _downloads() if config.MODE == "server" else [],
    }


def _max_now() -> int:
    n = max(0, int(manager.available_bytes() / config.SPACE_FACTOR))
    limit = config.max_file_bytes()
    return min(n, limit) if limit else n


def _downloads() -> list[dict]:
    d = config.DOWNLOADS_DIR
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.iterdir()):
        name = f.name
        if not f.is_file() or name.startswith(".") or not name.lower().endswith(DOWNLOAD_EXTS):
            continue
        low = name.lower()
        system = ("windows" if "win" in low else "mac" if ("mac" in low or low.endswith((".dmg", ".pkg")))
                  else "linux" if "linux" in low else "any")
        out.append({"name": name, "size": f.stat().st_size, "system": system, "url": f"/downloads/{quote(name)}"})
    return out


@app.get("/downloads/{name}")
async def get_download(name: str):
    if config.MODE != "server" or "/" in name or "\\" in name or name.startswith("."):
        return _err("Not found.", 404)
    if name not in {d["name"] for d in _downloads()}:
        return _err("Not found.", 404)
    return FileResponse(config.DOWNLOADS_DIR / name, media_type="application/octet-stream",
                        headers={"Content-Disposition": _disposition("attachment", name)})


# ---------------------------------------------------------------------- local files and the IT import folder
def _require_local(request: Request) -> None:
    client = request.client.host if request.client else ""
    if not config.LOCAL_FILES or client not in ("127.0.0.1", "::1"):
        raise SessionError("Not available here.", 404)


@app.post("/api/local/pick")
async def local_pick(request: Request):
    _require_local(request)
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    try:
        chosen = await run_in_threadpool(picker.choose_file)
    except picker.PickerUnavailable as exc:
        return _err(str(exc) + " Drag the file onto the page instead.", 501)
    except Exception:
        return _err("The file chooser closed unexpectedly. Drag the file onto the page instead.", 500)
    if not chosen:
        return {"cancelled": True}
    s = await run_in_threadpool(manager.open_in_place, owner, Path(chosen))
    return {"id": s.id}


@app.post("/api/local/open")
async def local_open(request: Request):
    _require_local(request)
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    try:
        raw = str((await request.json()).get("path", "")).strip().strip('"').strip("'")
    except Exception:
        raw = ""
    if not raw:
        return _err("Please type the full location of the file.", 400)
    s = await run_in_threadpool(manager.open_in_place, owner, Path(raw))
    return {"id": s.id}


def _import_files() -> list[Path]:
    d = config.IMPORT_DIR
    if d is None or not d.is_dir():
        return []
    return sorted((f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".pst", ".ost")
                   and not f.name.startswith(".")), key=lambda f: f.name.lower())


@app.get("/api/imports")
def list_imports():
    if config.IMPORT_DIR is None:
        return {"files": []}
    return {"files": [{"name": f.name, "size": f.stat().st_size, "modified": f.stat().st_mtime}
                      for f in _import_files()]}


@app.post("/api/imports/open")
async def open_import(request: Request):
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    try:
        name = str((await request.json()).get("name", ""))
    except Exception:
        name = ""
    match = [f for f in _import_files() if f.name == name]
    if not match:
        return _err("That file is no longer in the shared folder.", 404)
    s = await run_in_threadpool(manager.open_in_place, owner, match[0])
    return {"id": s.id}


@app.post("/api/access")
async def post_access(request: Request):
    ip = request.client.host if request.client else "?"
    now = time.time()
    attempts = [t for t in _access_attempts.get(ip, []) if now - t < 300]
    if len(attempts) >= 10:
        return _err("Too many attempts. Please wait a few minutes.", 429)
    attempts.append(now)
    _access_attempts[ip] = attempts
    try:
        code = str((await request.json()).get("code", ""))
    except Exception:
        code = ""
    if not config.ACCESS_CODE or not secrets.compare_digest(code.encode(), config.ACCESS_CODE.encode()):
        return _err("That access code is not correct.", 403)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(ACCESS_COOKIE, _access_token(), httponly=True, samesite="lax", secure=config.SECURE_COOKIES,
                    path="/", max_age=config.MAX_HOURS * 3600)
    return resp


# ---------------------------------------------------------------------- upload (tus 1.0.0 core + creation + termination)
def _tus_headers(extra: dict | None = None) -> dict:
    h = {"Tus-Resumable": TUS_VERSION}
    if extra:
        h.update(extra)
    return h


@app.options("/api/uploads")
async def tus_options():
    h = _tus_headers({"Tus-Version": TUS_VERSION, "Tus-Extension": "creation,termination"})
    if config.max_file_bytes():
        h["Tus-Max-Size"] = str(config.max_file_bytes())
    return Response(status_code=204, headers=h)


def _metadata(header: str) -> dict:
    out = {}
    for part in (header or "").split(","):
        bits = part.strip().split(" ", 1)
        if not bits[0]:
            continue
        try:
            out[bits[0]] = base64.b64decode(bits[1]).decode("utf-8", "replace") if len(bits) > 1 else ""
        except Exception:
            out[bits[0]] = ""
    return out


@app.post("/api/uploads")
async def tus_create(request: Request):
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    try:
        length = int(request.headers.get("upload-length", ""))
    except ValueError:
        return _err("The file size is missing.", 400)
    meta = _metadata(request.headers.get("upload-metadata", ""))
    filename = (meta.get("filename") or "mailbox.pst").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename.lower().endswith((".pst", ".ost")):
        return _err("Please choose an Outlook data file ending in .pst or .ost.", 415)
    s = manager.create(owner, filename, length)
    return JSONResponse({"id": s.id}, status_code=201, headers=_tus_headers(
        {"Location": f"/api/uploads/{s.id}", "Upload-Offset": "0"}))


@app.head("/api/uploads/{sid}")
async def tus_head(request: Request, sid: str):
    try:
        s = _session(request, sid)
    except SessionError:
        return Response(status_code=404, headers=_tus_headers({"Cache-Control": "no-store"}))
    return Response(status_code=200, headers=_tus_headers({
        "Upload-Offset": str(s.offset), "Upload-Length": str(s.length), "Cache-Control": "no-store"}))


@app.patch("/api/uploads/{sid}")
async def tus_patch(request: Request, sid: str):
    s = _session(request, sid)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/offset+octet-stream":
        return _err("Wrong content type for an upload piece.", 415)
    if s.state != "uploading":
        return _err("This upload is already complete.", 409)
    try:
        offset = int(request.headers.get("upload-offset", "-1"))
    except ValueError:
        offset = -1
    if not s.lock.acquire(blocking=False):
        return _err("This file is already being uploaded in another window.", 409)
    try:
        if offset != s.offset:
            return Response(status_code=409, headers=_tus_headers({"Upload-Offset": str(s.offset)}))
        limit = min(s.length - s.offset, config.MAX_PATCH_MB * config.MB)
        received = 0
        buf = bytearray()
        head = b"" if s.offset == 0 else None   # first bytes of the file, checked before anything is kept
        rejected = False
        try:
            fh = open(s.source, "r+b")
        except OSError:
            return _err("This file is no longer available. It may have been deleted automatically.", 404)
        try:
            fh.seek(s.offset)

            def flush():
                nonlocal buf
                if buf and not rejected:
                    fh.write(buf)
                    fh.flush()
                    s.offset += len(buf)
                buf = bytearray()

            try:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    if received + len(chunk) > limit:
                        return _err("The upload piece is larger than expected.", 413)
                    if head is not None:
                        head += chunk[: 4 - len(head)]
                        if len(head) >= 4:
                            if not triage.looks_like_pst(head):
                                rejected = True
                                manager.fail(s, "This is not an Outlook data file (.pst or .ost).")
                                return _err("This is not an Outlook data file (.pst or .ost).", 415)
                            head = None
                    received += len(chunk)
                    buf += chunk
                    s.last_seen = time.time()
                    if len(buf) >= 8 * config.MB:
                        await run_in_threadpool(flush)
            except ClientDisconnect:
                pass
            finally:
                await run_in_threadpool(flush)
        finally:
            fh.close()
    finally:
        s.lock.release()

    if s.offset >= s.length:
        info = await run_in_threadpool(triage.inspect, s.source)
        (s.dir / "triage.json").write_text(json.dumps(info))
        if not info.get("ok"):
            manager.fail(s, info.get("message", "This file cannot be opened."))
        else:
            manager.upload_complete(s)
    return Response(status_code=204, headers=_tus_headers({"Upload-Offset": str(s.offset)}))


@app.delete("/api/uploads/{sid}")
async def tus_delete(request: Request, sid: str):
    s = _session(request, sid)
    await run_in_threadpool(manager.delete, s)
    return Response(status_code=204, headers=_tus_headers())


# ---------------------------------------------------------------------- sessions
@app.get("/api/sessions")
async def list_sessions(request: Request):
    owner = _owner(request)
    if owner is None:
        return {"sessions": []}
    return {"sessions": [_status(s) for s in manager.list_for(owner)]}


@app.get("/api/sessions/{sid}")
async def get_session(request: Request, sid: str):
    return _status(_session(request, sid), full=True)


@app.post("/api/sessions/{sid}/ping")
async def ping(request: Request, sid: str):
    s = _session(request, sid)
    return {"ok": True, "expires_at": s.expires_at()}


@app.delete("/api/sessions/{sid}")
async def delete_session(request: Request, sid: str):
    s = _session(request, sid)
    await run_in_threadpool(manager.delete, s)
    return {"ok": True}


# ---------------------------------------------------------------------- viewer data
_PARAM_KEYS = ("q", "folder", "type", "sender", "domain", "year", "month", "after", "before", "has_att",
               "att_kind", "unread", "flagged", "important", "recovered", "direction", "tag", "topic",
               "category", "hide_dups", "thread", "sort")


def _params(request: Request) -> dict:
    qp = request.query_params
    return {k: qp.get(k) for k in _PARAM_KEYS if qp.get(k) not in (None, "")}


@app.get("/api/sessions/{sid}/folders")
def folders(request: Request, sid: str):
    s = _session(request, sid)
    with _db(s) as db:
        rows = [dict(r) for r in db.execute(
            "SELECT id, parent_id, name, path, depth, kind, count, unread, total, done FROM folders ORDER BY position")]
        types = {r[0]: r[1] for r in db.execute(
            "SELECT item_type, COUNT(*) FROM items WHERE parent_item_id IS NULL GROUP BY item_type")}
    return {"folders": rows, "types": types, "state": s.state}


@app.get("/api/sessions/{sid}/items")
def items(request: Request, sid: str, offset: int = 0, limit: int = 100):
    s = _session(request, sid)
    with _db(s) as db:
        return search.list_items(db, _params(request), offset, limit)


@app.get("/api/sessions/{sid}/facets")
def facets(request: Request, sid: str):
    s = _session(request, sid)
    with _db(s) as db:
        return search.facets(db, _params(request))


@app.get("/api/sessions/{sid}/overview")
def overview(request: Request, sid: str):
    s = _session(request, sid)
    with _db(s) as db:
        data = search.overview(db)
    st = read_json(s.dir / "status.json")
    data["stats"] = st.get("stats", {})
    return data


def _item_row(db, iid: int):
    r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if r is None:
        raise SessionError("This item was not found.", 404)
    return r


@app.get("/api/sessions/{sid}/items/{iid}")
def item_detail(request: Request, sid: str, iid: int):
    s = _session(request, sid)
    with _db(s) as db:
        r = _item_row(db, iid)
        folder = db.execute("SELECT path, name FROM folders WHERE id=?", (r["folder_id"],)).fetchone()
        atts = []
        for a in db.execute("SELECT * FROM attachments WHERE item_id=? ORDER BY position", (iid,)):
            atts.append({
                "id": a["id"], "filename": a["filename"], "size": a["size"], "kind": a["kind"], "ext": a["ext"],
                "inline": bool(a["inline"]), "available": bool(a["blob"]), "note": a["note"],
                "previewable": bool(a["blob"]) and a["ext"] in PREVIEW_TYPES,
                "embedded_item_id": a["embedded_item_id"],
            })
        thread = []
        if r["thread_key"] and r["thread_size"] > 1:
            thread = [dict(t) for t in db.execute(
                """SELECT i.id, i.subject, i.sender_name, i.sender_email, i.date, i.att_count, f.name AS folder
                   FROM items i JOIN folders f ON f.id = i.folder_id
                   WHERE i.thread_key = ? AND i.parent_item_id IS NULL AND i.dup_of IS NULL
                   ORDER BY i.date LIMIT 100""", (r["thread_key"],))]
        recips = [dict(x) for x in db.execute("SELECT kind, name, email FROM recipients WHERE item_id=?", (iid,))]
        parent = None
        if r["parent_item_id"]:
            p = db.execute("SELECT id, subject FROM items WHERE id=?", (r["parent_item_id"],)).fetchone()
            parent = dict(p) if p else None
    return {
        "id": r["id"], "folder_id": r["folder_id"], "folder": (folder["path"] or folder["name"]) if folder else "",
        "item_type": r["item_type"], "message_class": r["message_class"], "subject": r["subject"],
        "sender_name": r["sender_name"], "sender_email": r["sender_email"], "recipients": recips,
        "sent_at": r["sent_at"], "received_at": r["received_at"], "date": r["date"], "size": r["size"],
        "importance": r["importance"], "sensitivity": r["sensitivity"], "is_read": bool(r["is_read"]),
        "is_flagged": bool(r["is_flagged"]), "categories": json.loads(r["categories"]),
        "tags": json.loads(r["tags"]), "topics": json.loads(r["topics"]), "direction": r["direction"],
        "crypto": r["crypto"], "crypto_note": export.CRYPTO_NOTES.get(r["crypto"]),
        "start_at": r["start_at"], "end_at": r["end_at"], "location": r["location"],
        "recurrence": r["recurrence"], "all_day": bool(r["all_day"]), "details": json.loads(r["details"]),
        "body_kind": r["body_kind"], "has_body": bool(r["body_html"]), "remote_images": r["remote_images"],
        "attachments": atts, "thread": thread, "parent": parent, "provenance": r["provenance"],
        "duplicate_of": r["dup_of"], "message_id": r["message_id"], "thread_key": r["thread_key"],
        "headers": (r["headers"] or "")[:100_000],
    }


@app.get("/api/sessions/{sid}/items/{iid}/body")
def item_body(request: Request, sid: str, iid: int):
    s = _session(request, sid)
    with _db(s) as db:
        r = _item_row(db, iid)
        body = r["body_html"] or ""
        body = export.inline_images(db, s.dir / "blobs", iid, body, mode="data")
    doc = ("<!doctype html><html><head><meta charset=\"utf-8\"><base target=\"_blank\">"
           f"<style>{BODY_STYLE}</style></head><body>"
           f"{body or '<p class=pstv-empty>This item has no text.</p>'}</body></html>")
    return Response(doc, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": BODY_CSP, "Cache-Control": "private, no-store"})


@app.get("/api/sessions/{sid}/items/{iid}/print")
def item_print(request: Request, sid: str, iid: int):
    s = _session(request, sid)
    with _db(s) as db:
        r = _item_row(db, iid)
        body = export.inline_images(db, s.dir / "blobs", iid, r["body_html"] or "", mode="data")
        atts = [a["filename"] for a in db.execute(
            "SELECT filename FROM attachments WHERE item_id=? AND inline=0 ORDER BY position", (iid,))]
    rows = []
    for label, value in (("From", f"{r['sender_name']} <{r['sender_email']}>" if r["sender_email"] else r["sender_name"]),
                         ("To", r["to_text"]), ("Cc", r["cc_text"]),
                         ("Date", (r["sent_at"] or r["date"] or "").replace("T", " ").rstrip("Z") + " UTC" if (r["sent_at"] or r["date"]) else ""),
                         ("Where", r["location"]), ("Attachments", ", ".join(atts))):
        if value:
            rows.append(f"<tr><th>{html.escape(label)}</th><td>{html.escape(value)}</td></tr>")
    doc = (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(r['subject'] or 'Email')}</title>"
           "<style>body{font:14px/1.5 -apple-system,'Segoe UI',Arial,sans-serif;margin:24px;color:#111}"
           "h1{font-size:20px}th{text-align:left;padding-right:12px;color:#444;vertical-align:top}"
           ".b{border-top:1px solid #ccc;margin-top:12px;padding-top:12px}.pstv-plain{white-space:pre-wrap}"
           ".tip{background:#eef4ff;padding:8px 12px;border-radius:6px;margin-bottom:16px}"
           "img{max-width:100%}@media print{.tip{display:none}}</style></head><body>"
           "<div class='tip'>To save as PDF: press Ctrl+P (Cmd+P on Mac) and choose \"Save as PDF\".</div>"
           f"<h1>{html.escape(r['subject'] or '(no subject)')}</h1><table>{''.join(rows)}</table>"
           f"<div class='b'>{body}</div></body></html>")
    return Response(doc, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": PRINT_CSP, "Cache-Control": "private, no-store"})


@app.get("/api/sessions/{sid}/items/{iid}/download")
def item_download(request: Request, sid: str, iid: int):
    s = _session(request, sid)
    with _db(s) as db:
        r = _item_row(db, iid)
        stem = export.safe_name(r["subject"] or "item", 80)
        if r["item_type"] == "appointment":
            data, name, ctype = emlbuild.build_ics(r), f"{stem}.ics", "text/calendar"
        elif r["item_type"] == "contact":
            data, name, ctype = emlbuild.build_vcf(r), f"{stem}.vcf", "text/vcard"
        else:
            data, name, ctype = emlbuild.build_eml(db, s.dir / "blobs", iid), f"{stem}.eml", "message/rfc822"
    return Response(data, media_type=ctype, headers={"Content-Disposition": _disposition("attachment", name)})


@app.get("/api/sessions/{sid}/attachments/{aid}")
def attachment(request: Request, sid: str, aid: int, inline: int = 0):
    s = _session(request, sid)
    with _db(s) as db:
        a = db.execute("SELECT * FROM attachments WHERE id=?", (aid,)).fetchone()
    if a is None:
        return _err("This attachment was not found.", 404)
    path = emlbuild.blob_path(s.dir / "blobs", a["blob"])
    if path is None:
        return _err("This attachment is not stored inside the mailbox.", 404)
    if inline and a["ext"] in PREVIEW_TYPES:
        ctype = PREVIEW_TYPES[a["ext"]]
        headers = {"Content-Disposition": _disposition("inline", a["filename"]), "Cache-Control": "private, no-store"}
        if a["ext"] != "pdf":
            headers["Content-Security-Policy"] = PREVIEW_CSP
        return FileResponse(path, media_type=ctype, headers=headers)
    return FileResponse(path, media_type="application/octet-stream",
                        headers={"Content-Disposition": _disposition("attachment", a["filename"]),
                                 "Cache-Control": "private, no-store"})


def _attachments_zip(s: Session, iid: int) -> tuple[Path, str]:
    """Write every attachment of one item (attached emails as .eml) into a temporary zip in the session folder."""
    with _db(s) as db:
        r = _item_row(db, iid)
        has_body = bool(r["body_html"])
        rows = [a for a in db.execute("SELECT * FROM attachments WHERE item_id=? ORDER BY position", (iid,))
                if not a["inline"] or not has_body]
        tmp = s.dir / f"attachments-{secrets.token_hex(6)}.zip"
        used: set[str] = set()
        added = 0
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for a in rows:
                    if a["embedded_item_id"]:
                        stem = (a["filename"] or "attached email").rsplit(".", 1)
                        base = stem[0] if len(stem) == 2 and stem[1].lower() in ("msg", "eml") else a["filename"] or "attached email"
                        name = export.safe_name(f"{base}.eml")
                        data, path = emlbuild.build_eml(db, s.dir / "blobs", a["embedded_item_id"]), None
                    else:
                        path = emlbuild.blob_path(s.dir / "blobs", a["blob"])
                        if path is None:
                            continue
                        name, data = export.safe_name(a["filename"] or f"attachment-{a['position'] + 1}"), None
                    stem, dot, ext = name.rpartition(".")
                    unique, n = name, 2
                    while unique.lower() in used:
                        unique = f"{stem} ({n}).{ext}" if dot else f"{name} ({n})"
                        n += 1
                    used.add(unique.lower())
                    if data is not None:
                        z.writestr(unique, data)
                    else:
                        z.write(path, unique)
                    added += 1
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    if not added:
        tmp.unlink(missing_ok=True)
        raise SessionError("This item has no attachments that can be downloaded.", 404)
    return tmp, export.safe_name(f"{r['subject'] or 'attachments'} - attachments", 90) + ".zip"


@app.get("/api/sessions/{sid}/items/{iid}/attachments.zip")
async def attachments_zip(request: Request, sid: str, iid: int):
    s = _session(request, sid)
    path, name = await run_in_threadpool(_attachments_zip, s, iid)
    return FileResponse(path, media_type="application/zip",
                        headers={"Content-Disposition": _disposition("attachment", name), "Cache-Control": "private, no-store"},
                        background=BackgroundTask(path.unlink, missing_ok=True))


# ---------------------------------------------------------------------- whole-file downloads
@app.post("/api/sessions/{sid}/exports")
async def create_export(request: Request, sid: str):
    s = _session(request, sid)
    try:
        body = await request.json()
    except Exception:
        body = {}
    fmt = body.get("format")
    if fmt not in ("html", "eml", "csv"):
        return _err("Unknown download format.", 400)
    raw = body.get("params") or {}
    params = {k: str(v) for k, v in raw.items() if k in _PARAM_KEYS and v not in (None, "")}
    eid = await run_in_threadpool(manager.start_export, s, fmt, params)
    return {"id": eid}


_EID = re.compile(r"^[A-Za-z0-9_-]{10,40}$")


@app.get("/api/sessions/{sid}/exports/{eid}")
def export_status(request: Request, sid: str, eid: str):
    s = _session(request, sid)
    if not _EID.match(eid) or eid not in s.exports:
        return _err("Not found.", 404)
    st = read_json(s.dir / "exports" / f"{eid}.json") or {"status": "running", "done": 0, "total": 0}
    if st.get("status") == "running" and s.exports[eid].get("proc") is None:
        st = {"status": "failed", "message": "The download could not be prepared."}
    return {**st, "format": s.exports[eid]["format"]}


@app.get("/api/sessions/{sid}/exports/{eid}/download")
def export_download(request: Request, sid: str, eid: str):
    s = _session(request, sid)
    if not _EID.match(eid) or eid not in s.exports:
        return _err("Not found.", 404)
    path = s.dir / "exports" / f"{eid}.zip"
    if not path.exists():
        return _err("This download is not ready yet.", 409)
    fmt = s.exports[eid]["format"]
    label = {"html": "readable-copy", "eml": "email-files", "csv": "list"}[fmt]
    stem = export.safe_name(s.filename.rsplit(".", 1)[0], 80)
    return FileResponse(path, media_type="application/zip",
                        headers={"Content-Disposition": _disposition("attachment", f"{stem}-{label}.zip")})

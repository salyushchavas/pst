"""The web portal: upload (resumable), status, viewer API, downloads."""

from __future__ import annotations

import base64
import hashlib
import hmac
import csv
import html
import io
import ipaddress
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import zipfile
import zlib
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, is_dataclass
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import (__version__, askagent, askchat, askexport, askjob, askplan, askstore, config, emlbuild, export, files,
               indexdb, mails, picker, ratelimit, refine, search, store, table, textutil, triage, workfolder)
from .sessions import (ASK_GONE, BROKEN_LABELS, FINAL_STATES, NOT_PST, Session, SessionError, index_failed_label,
                       index_label, index_stage_words, manager)
from .worker import read_json

log = logging.getLogger("pstviewer.web")
DOWNLOAD_EXTS = (".zip", ".exe", ".msi", ".dmg", ".pkg", ".tar.gz", ".appimage", ".deb", ".rpm")
_activity = {"last": time.monotonic()}


def last_activity() -> float:
    return _activity["last"]

# Cookie names. Over HTTPS (directly, or X-Forwarded-Proto: https from a trusted proxy) they get the
# "__Host-" prefix, which stops other sites on sibling subdomains from planting them.
OWNER_COOKIE = "pstv_owner"
ACCESS_COOKIE = "pstv_access"
LOCAL_COOKIE = "pstv_local"
TUS_VERSION = "1.0.0"

# Desktop app: every /api request needs the cookie set by the one-time start link the launcher opens.
START_AGAIN = "This page is no longer connected to PST Viewer. Start PST Viewer again from its icon."

APP_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; "
           "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# Email bodies: shown in a frame of the viewer page; no scripts, no network, links open in a new tab.
BODY_CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'self'; sandbox allow-popups allow-popups-to-escape-sandbox")
# The printable page opens in its own tab. Sandboxed like the body; "allow-modals" keeps printing possible.
PRINT_CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; base-uri 'none'; "
             "form-action 'none'; frame-ancestors 'self'; "
             "sandbox allow-popups allow-popups-to-escape-sandbox allow-modals")
PREVIEW_CSP = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'; sandbox"
PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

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
    if not config.ALLOWED_HOSTS:
        config.ALLOWED_HOSTS = config.compute_allowed_hosts()
    manager.start()
    yield
    manager.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, title="PST Viewer")
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


# ---------------------------------------------------------------------- reverse proxy
class ProxyHeaders:
    """Use X-Forwarded-For/-Proto (or one client-IP header such as X-Real-IP) only when the connection comes
    from a configured proxy address. The client is the rightmost address that is not a trusted proxy, so
    addresses a visitor adds to the left of the header are ignored."""

    def __init__(self, app_):
        self.app = app_
        self._key: tuple | None = None
        self._nets: list = []
        self._any = False

    def _trusted(self, host: str | None) -> bool:
        key = tuple(config.PROXY_IPS)
        if key != self._key:
            self._key, self._any, self._nets = key, "*" in key, config.ip_networks(list(key))
        if self._any:
            return True
        try:
            ip = ipaddress.ip_address(host or "")
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in n for n in self._nets)

    @staticmethod
    def _ip(value: str) -> str | None:
        v = value.strip()
        if v.startswith("["):
            v = v[1:v.find("]")] if "]" in v else ""
        elif v.count(":") == 1:
            v = v.rsplit(":", 1)[0]
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            return None

    def client_from(self, headers: dict[str, list[str]]) -> str | None:
        if config.CLIENT_IP_HEADER:
            values = headers.get(config.CLIENT_IP_HEADER, [])
            return self._ip(values[-1].split(",")[-1]) if values else None
        hops = [h for v in headers.get("x-forwarded-for", []) for h in v.split(",") if h.strip()]
        for hop in reversed(hops):
            ip = self._ip(hop)
            if ip is None:
                return None
            if self._any or not self._trusted(ip):
                return ip
        return self._ip(hops[0]) if hops else None

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and config.PROXY:
            peer = (scope.get("client") or (None,))[0]
            if self._trusted(peer):
                headers: dict[str, list[str]] = {}
                for k, v in scope["headers"]:
                    headers.setdefault(k.decode("latin-1").lower(), []).append(v.decode("latin-1"))
                scope = dict(scope)
                proto = (headers.get("x-forwarded-proto") or [""])[-1].split(",")[-1].strip().lower()
                if proto in ("http", "https"):
                    scope["scheme"] = proto
                client = self.client_from(headers)
                if client:
                    scope["client"] = (client, 0)
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------- helpers
def _https(request: Request) -> bool:
    return request.url.scheme == "https" or config.SECURE_COOKIES


def _cookie_name(request: Request, base: str) -> str:
    return f"__Host-{base}" if _https(request) else base


def _get_cookie(request: Request, base: str) -> str:
    return request.cookies.get(_cookie_name(request, base), "")


def _set_cookie(response: Response, request: Request, base: str, value: str, *, max_age: int | None = None,
                samesite: str = "lax") -> None:
    response.set_cookie(_cookie_name(request, base), value, max_age=max_age, path="/", secure=_https(request),
                        httponly=True, samesite=samesite)


def _sign(purpose: str, value: str) -> str:
    return hmac.new(config.SERVER_SECRET, f"{purpose}|{value}".encode(), hashlib.sha256).hexdigest()[:32]


def _new_owner_token() -> str:
    r = secrets.token_urlsafe(24)
    return f"{r}.{_sign('owner', r)}"


def _owner(request: Request) -> str | None:
    """The browser's private id. Only values this server signed are accepted, so a value planted from
    elsewhere (another port or subdomain) is ignored and replaced."""
    raw = _get_cookie(request, OWNER_COOKIE)
    r, _, mac = raw.partition(".")
    if len(r) < 20 or not hmac.compare_digest(mac, _sign("owner", r)):
        return None
    return hashlib.sha256(raw.encode()).hexdigest()


def _new_access_token() -> str:
    issued, nonce = str(int(time.time())), secrets.token_urlsafe(9)
    return f"{issued}.{nonce}.{_sign('access', issued + '.' + nonce)}"


def _access_ok(request: Request) -> bool:
    if not config.ACCESS_CODE:
        return True
    try:
        issued, nonce, mac = _get_cookie(request, ACCESS_COOKIE).split(".")
        age = time.time() - int(issued)
    except ValueError:
        return False
    if not hmac.compare_digest(mac, _sign("access", f"{issued}.{nonce}")):
        return False
    return -60 <= age <= config.ACCESS_HOURS * 3600


def _new_local_token() -> str:
    n = secrets.token_urlsafe(18)
    return f"{n}.{_sign('local', n)}"


def _local_ok(request: Request) -> bool:
    n, _, mac = request.cookies.get(LOCAL_COOKIE, "").partition(".")
    return bool(n) and hmac.compare_digest(mac, _sign("local", n))


def _client_key(request: Request) -> str:
    """The visitor's address for per-address limits. IPv6 addresses count per /64, because one
    connection usually has a whole /64 to pick from."""
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host or "?"
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _host_of(header: str) -> str:
    h = header.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end > 0 else ""
    if h.count(":") == 1:
        h = h.rsplit(":", 1)[0]
    return h.rstrip(".")


def host_allowed(header: str) -> bool:
    host = _host_of(header)
    if not host:
        return False
    if not config.ALLOWED_HOSTS:
        config.ALLOWED_HOSTS = config.compute_allowed_hosts()
    allowed = config.ALLOWED_HOSTS
    if host in allowed or "*" in allowed:
        return True
    if config.MODE == "local" and config.LOCAL_FILES:
        return False
    try:
        ipaddress.ip_address(host)
        return True     # typed as an IP address: cannot be a rebinding attack
    except ValueError:
        pass
    return any(p.startswith("*.") and host.endswith(p[1:]) for p in allowed)


_refused_hosts: set[str] = set()


def _refuse_host(request: Request) -> Response:
    name = _host_of(request.headers.get("host", ""))[:100]
    if name not in _refused_hosts and len(_refused_hosts) < 50:
        _refused_hosts.add(name)
        log.warning("Refused requests for the host name %r. If people really use this name, add it to "
                    "PSTV_ALLOWED_HOSTS.", name)
    return PlainTextResponse("This server does not answer to this address. If you reached it through your "
                             "office's usual link, ask IT to add the name to PSTV_ALLOWED_HOSTS.", 400)


async def _json(request: Request) -> dict:
    """Read a small JSON body. Larger bodies are refused before they are held in memory."""
    cl = request.headers.get("content-length")
    if cl is not None and (not cl.strip().isdigit() or int(cl) > config.MAX_JSON_BYTES):
        raise SessionError("This request is too large.", 413)
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > config.MAX_JSON_BYTES:
            raise SessionError("This request is too large.", 413)
    try:
        data = json.loads(buf or b"{}")
    except RecursionError:              # nested too deep to read
        raise SessionError(BAD_REQUEST, 400, "bad_request") from None
    except ValueError:
        return {}
    try:                                # a lone UTF-16 surrogate ("\\ud800") is valid JSON but no UTF-8 text
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, RecursionError):
        raise SessionError(BAD_REQUEST, 400, "bad_request") from None
    return data if isinstance(data, dict) else {}


def _err(message: str, status: int = 400, headers: dict | None = None, code: str | None = None) -> JSONResponse:
    body = {"error": message}
    if code:
        body["code"] = code
    return JSONResponse(body, status_code=status, headers=headers)


def _session(request: Request, sid: str) -> Session:
    return manager.get(sid, _owner(request))


@contextmanager
def _db(s: Session):
    if not s.db_path.exists() or s.state not in ("processing", "ready"):
        raise SessionError("This file is not ready to view yet.", 409)
    conn = store.connect(s.db_path, readonly=True)
    try:
        indexdb.attach(conn, s.dir)       # skill: and in:attachments search, once Ask has prepared this file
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


@app.exception_handler(SessionError)
async def _session_error(_request: Request, exc: SessionError):
    resp = _err(str(exc), exc.status, code=exc.code or None)
    if exc.extra:
        resp = JSONResponse({**exc.extra, **json.loads(resp.body)}, status_code=exc.status)
    return resp


@app.exception_handler(search.SearchError)
async def _search_error(_request: Request, exc: search.SearchError):
    return _err(str(exc), 400)


# Every other error answers in the same {"error", "code"} shape, never FastAPI's {"detail"} or a plain-text 500.
# Only the error's type is logged: its message could hold a value from the request or a mailbox.
BAD_REQUEST = "This request is not valid. Reload the page and try again."
BUSY = "The server is busy right now. Please try again in a moment."
INTERNAL = "Something went wrong on the server. Please try again."


@app.exception_handler(RequestValidationError)
async def _validation_error(_request: Request, _exc: RequestValidationError):
    return _err(BAD_REQUEST, 400, code="bad_request")


@app.exception_handler(OverflowError)
async def _overflow(_request: Request, _exc: OverflowError):
    """A number past SQLite's 64-bit range in a path, query or body (an id, offset or version): no such thing."""
    return _err(BAD_REQUEST, 400, code="bad_request")


@app.exception_handler(sqlite3.OperationalError)
async def _db_busy(request: Request, exc: sqlite3.OperationalError):
    log.warning("%s %s: database busy (%s)", request.method, _route_of(request), type(exc).__name__)
    return _err(BUSY, 503, headers={"Retry-After": "2"}, code="busy")


def _route_of(request: Request) -> str:
    """The route's pattern (/api/sessions/{sid}/...), not the path: no ids in the log."""
    route = request.scope.get("route")
    return getattr(route, "path", None) or "?"


async def _unexpected(request: Request, exc: Exception):
    """The last resort, for an error in a middleware itself (Starlette then raises it again to the server)."""
    log.error("%s %s: unexpected error (%s)", request.method, _route_of(request), type(exc).__name__)
    return _secure_headers(request, _err(INTERNAL, 500, code="internal"))


app.add_exception_handler(Exception, _unexpected)


class CatchAll:
    """Any other error in a route answers {"error", "code": "internal"} with status 500. It is caught here, inside
    the guard middleware (which adds its headers), rather than by an Exception handler: Starlette raises such an
    error again to the server, which would log its message, and the message may hold a value from a mailbox."""

    def __init__(self, app_):
        self.app = app_

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def sender(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, sender)
        except Exception as exc:
            route = getattr(scope.get("route"), "path", None) or "?"
            log.error("%s %s: unexpected error (%s)", scope.get("method"), route, type(exc).__name__)
            if not started:            # else the answer is already on its way: it just ends here
                await _err(INTERNAL, 500, code="internal")(scope, receive, send)


app.add_middleware(CatchAll)        # added before the guard, so it runs inside it


def _secure_headers(request: Request, response: Response) -> Response:
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    if request.url.path.startswith("/api/") or request.url.path == "/start":
        h.setdefault("Cache-Control", "no-store")
    if _https(request) and request.url.scheme == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    # Every route, static files included, answers only to known host names (blocks DNS rebinding).
    if not host_allowed(request.headers.get("host", "")):
        return _secure_headers(request, _refuse_host(request))
    if not (request.method == "PATCH" and path.startswith("/api/uploads/")):
        cl = request.headers.get("content-length")
        if cl is not None and (not cl.strip().isdigit() or int(cl) > config.MAX_JSON_BYTES):
            return _secure_headers(request, _err("This request is too large.", 413))
    if path.startswith("/api/"):
        if config.MODE == "local" and not _local_ok(request):
            return _secure_headers(request, _err(START_AGAIN, 401, code="start_again"))
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-pstv") != "1":
            return _secure_headers(request, _err("This request is missing a required header.", 403))
        if path not in ("/api/config", "/api/access") and not _access_ok(request):
            return _secure_headers(request, _err("access_code_required", 401, code="access_code_required"))
    if path != "/healthz":
        _activity["last"] = time.monotonic()
    response = await call_next(request)
    _secure_headers(request, response)
    if _owner(request) is None and path not in ("/healthz",):
        _set_cookie(response, request, OWNER_COOKIE, _new_owner_token())
    return response


app.add_middleware(ProxyHeaders)


# ---------------------------------------------------------------------- pages
@app.get("/")
async def index():
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Content-Security-Policy": APP_CSP,
                                                                    "Cache-Control": "no-cache"})


_START_EXPIRED = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>PST Viewer</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
body{font:16px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2433;background:#f5f7fa;margin:0;
display:flex;min-height:100vh;align-items:center;justify-content:center}
main{background:#fff;max-width:30rem;padding:2rem;border-radius:12px;box-shadow:0 1px 3px #0002}
h1{font-size:1.3rem;margin:0 0 .5rem}</style></head><body><main>
<h1>Start PST Viewer again</h1>
<p>This link has already been used, or it is too old. To open the viewer, start PST Viewer again from its icon
(double-click &ldquo;Start PST Viewer&rdquo;). If the viewer is already open in another tab, use that tab.</p>
</main></body></html>"""
_used_tickets: dict[str, float] = {}


@app.get("/start")
async def start_link(request: Request, t: str = ""):
    """Desktop app: the launcher opens /start?t=<one-time value>. This gives the browser the cookie that every
    /api request needs, so other programs and other users of this computer cannot use the viewer."""
    if config.MODE != "local":
        return _err("Not found.", 404)
    now = time.time()
    for k, ts in list(_used_tickets.items()):
        if now - ts > workfolder.TICKET_SECONDS + 120:
            del _used_tickets[k]
    nonce = workfolder.check_ticket(config.LAUNCH_KEY, t[:200])
    if nonce is None or nonce in _used_tickets:
        if _local_ok(request):
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(_START_EXPIRED, status_code=403, headers={"Content-Security-Policy": PAGE_CSP})
    _used_tickets[nonce] = now
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(LOCAL_COOKIE, _new_local_token(), path="/", httponly=True, samesite="strict")
    return resp


@app.get("/healthz")
async def healthz():
    """For monitoring. Answers 503 (server mode) when free disk space is below PSTV_DISK_RESERVE_GB. It is public, so
    it says whether disk space is low but not how much the server has."""
    free = manager.free_bytes()
    reserve = int(config.DISK_RESERVE_GB * config.GB)
    counts = manager.health_counts()        # no manager lock: answers even while a request holds it
    ok = free >= reserve or config.MODE == "local"
    body = {"ok": ok, "app": "pst-viewer", "version": __version__, "instance": config.INSTANCE_ID,
            "mode": config.MODE, "draining": manager.draining(), "files_open": counts["files_open"],
            "busy": counts["busy"], "queue": counts["queue"],
            "low_disk": free < reserve}
    if free < reserve:
        body["problem"] = "Free disk space is below PSTV_DISK_RESERVE_GB."
    return JSONResponse(body, status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})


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
        "chunk_bytes": config.CHUNK_MB * config.MB,
        "access_required": bool(config.ACCESS_CODE),
        "access_ok": _access_ok(request),
        "has_owner": _owner(request) is not None,
        "mode": config.MODE,
        "local_files": config.LOCAL_FILES,
        "import_enabled": config.IMPORT_DIR is not None and _access_ok(request),
        # Whether a file can be taken right now; never how much space there is (the site is public).
        "has_room": manager.capacity_for(1)[0],
        "draining": manager.draining(),
        "upload_gzip": True,
        "downloads": _downloads() if config.MODE == "server" else [],
        "ask": config.ask_info(),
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


_picker_busy = threading.Lock()


@app.post("/api/local/pick")
async def local_pick(request: Request):
    _require_local(request)
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    if not _picker_busy.acquire(blocking=False):
        return _err("A file chooser window is already open. It may be behind this window.", 409)
    try:
        chosen = await run_in_threadpool(picker.choose_file)
    except picker.PickerUnavailable as exc:
        return _err(str(exc) + " Drag the file onto the page instead.", 501)
    except Exception:
        return _err("The file chooser closed unexpectedly. Drag the file onto the page instead.", 500)
    finally:
        _picker_busy.release()
    if not chosen:
        return {"cancelled": True}
    s = await run_in_threadpool(manager.open_in_place, owner, chosen, _client_key(request))
    return {"id": s.id}


@app.post("/api/local/open")
async def local_open(request: Request):
    _require_local(request)
    owner = _owner(request)
    if owner is None:
        return _err("Please reload the page and try again.", 401)
    raw = str((await _json(request)).get("path", "")).strip().strip('"').strip("'")
    if not raw:
        return _err("Please type the full location of the file.", 400)
    s = await run_in_threadpool(manager.open_in_place, owner, raw[:4096], _client_key(request))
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
    name = str((await _json(request)).get("name", ""))
    match = [f for f in _import_files() if f.name == name]
    if not match:
        return _err("That file is no longer in the shared folder.", 404)
    s = await run_in_threadpool(manager.open_in_place, owner, match[0], _client_key(request))
    return {"id": s.id}


# ---------------------------------------------------------------------- access code
# Wrong codes are limited per address and for the whole site, inside a sliding 15-minute window. Only
# wrong codes count, and an address that is already blocked does not use up the site-wide allowance.
_MAX_TRACKED = 10_000


class _FailLimit:
    """Wrong codes of one kind. The site code and the Ask code each have their own, so guessing one can never
    lock anyone out of the other."""

    def __init__(self) -> None:
        self.by_ip: dict[str, deque] = {}
        self.all: deque = deque()
        self.state = {"last": 0.0}

    def prune(self, now: float) -> None:
        cutoff = now - config.ACCESS_WINDOW_SECONDS
        while self.all and self.all[0] < cutoff:
            self.all.popleft()
        if now - self.state["last"] < 30 and len(self.by_ip) < _MAX_TRACKED:
            return
        self.state["last"] = now
        for k in list(self.by_ip):
            q = self.by_ip[k]
            while q and q[0] < cutoff:
                q.popleft()
            if not q:
                del self.by_ip[k]
        if len(self.by_ip) >= _MAX_TRACKED:     # many addresses at once: forget the oldest
            for k in sorted(self.by_ip, key=lambda k: self.by_ip[k][-1])[:len(self.by_ip) - _MAX_TRACKED // 2]:
                del self.by_ip[k]

    def refusal(self, key: str, now: float) -> JSONResponse | None:
        """The answer to give instead of checking the code, when there were too many wrong ones."""
        self.prune(now)
        mine = self.by_ip.get(key)
        if mine is not None and len(mine) >= config.ACCESS_TRIES_PER_IP:
            wait = int(mine[0] + config.ACCESS_WINDOW_SECONDS - now) + 1
            return _err(f"Too many wrong codes. Please wait {max(1, round(wait / 60))} minutes and try again.", 429,
                        headers={"Retry-After": str(wait)}, code="too_many_tries")
        if len(self.all) >= config.ACCESS_TRIES_TOTAL:
            wait = int(self.all[0] + config.ACCESS_WINDOW_SECONDS - now) + 1
            return _err("Too many wrong codes have been tried on this site recently. Please wait a few minutes and "
                        "try again.", 429, headers={"Retry-After": str(wait)}, code="too_many_tries")
        return None

    def note(self, key: str, now: float) -> None:
        self.by_ip.setdefault(key, deque()).append(now)
        self.all.append(now)


_site_fails = _FailLimit()
_fails_by_ip, _fails_all, _prune_state = _site_fails.by_ip, _site_fails.all, _site_fails.state
_ask_fails = _FailLimit()
_ask_fails_by_ip, _ask_fails_all = _ask_fails.by_ip, _ask_fails.all


def _prune_fails(now: float) -> None:
    _site_fails.prune(now)


# Uploads refused for space, or cancelled before any data was sent, are limited per address. Trying many sizes
# that way would otherwise show how much space the server has; people choosing files never come near the limit.
_probes_by_ip: dict[str, deque] = {}


def _probes_over(key: str) -> bool:
    q = _probes_by_ip.get(key)
    if not q:
        return False
    cutoff = time.time() - config.ACCESS_WINDOW_SECONDS
    while q and q[0] < cutoff:
        q.popleft()
    if not q:
        del _probes_by_ip[key]
        return False
    return len(q) >= config.UPLOAD_PROBES_PER_IP


def _note_probe(key: str) -> None:
    if key not in _probes_by_ip and len(_probes_by_ip) >= _MAX_TRACKED:
        for k in sorted(_probes_by_ip, key=lambda k: _probes_by_ip[k][-1] if _probes_by_ip[k] else 0)[:_MAX_TRACKED // 2]:
            del _probes_by_ip[k]
    _probes_by_ip.setdefault(key, deque()).append(time.time())


def _code_matches(code: str) -> bool:
    want = hashlib.sha256(config.ACCESS_CODE.encode()).digest()
    return hmac.compare_digest(hashlib.sha256(code.encode()).digest(), want)


@app.post("/api/access")
async def post_access(request: Request):
    code = str((await _json(request)).get("code", ""))[:512]
    # No await between here and recording a failure, so parallel requests cannot slip past the limits.
    now = time.time()
    key = _client_key(request)
    refused = _site_fails.refusal(key, now)
    if refused is not None:
        return refused
    if not config.ACCESS_CODE or not _code_matches(code):
        _site_fails.note(key, now)
        return _err("That access code is not correct.", 403)
    resp = JSONResponse({"ok": True})
    _set_cookie(resp, request, ACCESS_COOKIE, _new_access_token(), max_age=config.ACCESS_HOURS * 3600)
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
    meta = _metadata(request.headers.get("upload-metadata", "")[:4096])
    filename = (meta.get("filename") or "mailbox.pst").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename.lower().endswith((".pst", ".ost")):
        return _err("Please choose an Outlook data file ending in .pst or .ost.", 415)
    key = _client_key(request)
    if _probes_over(key):
        return _err("Too many tries. Please wait a few minutes and try again.", 429, code="too_many_tries")
    try:
        s = manager.create(owner, filename, length, client=key)
    except SessionError as e:
        if e.status in (413, 507):
            _note_probe(key)
        raise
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


NO_ROOM = ("The server ran out of free space while receiving this file. What was sent so far is kept: "
           "try again later to continue, or ask IT.")
FLUSH_BYTES = 8 * 1024 * 1024
INFLATE_STEP = 1024 * 1024


def gzip_piece_max() -> int:
    """Most unpacked bytes one gzip-encoded upload piece may hold (guards against "zip bombs")."""
    return max(4 * config.CHUNK_MB * config.MB, 64 * config.MB)


class _Stop(Exception):
    def __init__(self, status: int, message: str, code: str, rollback: bool = False):
        super().__init__(message)
        self.status, self.message, self.code, self.rollback = status, message, code, rollback


@app.patch("/api/uploads/{sid}")
async def tus_patch(request: Request, sid: str):
    """Store one piece of an upload. The body is the file's bytes from Upload-Offset on, either as they are or,
    with "Content-Encoding: gzip", packed as one gzip member. Offsets and lengths always count unpacked bytes."""
    s = _session(request, sid)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/offset+octet-stream":
        return _err("Wrong content type for an upload piece.", 415)
    encoding = request.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity", "gzip"):
        return _err("This upload encoding is not supported. Send the piece as it is, or packed with gzip.", 415,
                    headers=_tus_headers({"Upload-Offset": str(s.offset)}), code="unsupported_encoding")
    packed = encoding == "gzip"
    if s.state != "uploading":
        return _err("This upload is already complete.", 409)
    try:
        offset = int(request.headers.get("upload-offset", "-1"))
    except ValueError:
        offset = -1
    if not s.lock.acquire(blocking=False):
        return _err("This file is already being uploaded in another window.", 409)
    stop: _Stop | None = None     # an error to answer with once the file is closed
    try:
        if offset != s.offset:
            return Response(status_code=409, headers=_tus_headers({"Upload-Offset": str(s.offset)}))
        start = s.offset
        wire_limit = config.MAX_PATCH_MB * config.MB                 # bytes on the wire, packed or not
        data_limit = min(s.length - start, gzip_piece_max() if packed else wire_limit)
        try:
            fh = open(s.source, "r+b")
        except OSError:
            return _err("This file is no longer available. It may have been deleted automatically.", 404)
        try:
            # The first 4 bytes of the file must be "!BDN". They are checked as soon as 4 bytes are known,
            # counting what earlier pieces stored, however small the pieces are (and after unpacking).
            head: bytes | None = None
            if start < 4:
                fh.seek(0)
                head = fh.read(start)
            fh.seek(start)
            buf = bytearray()
            wire = 0
            produced = 0
            inflater = zlib.decompressobj(wbits=31) if packed else None   # 31: gzip wrapper only

            def flush() -> None:
                nonlocal buf
                if buf:
                    fh.write(buf)
                    fh.flush()
                    s.offset += len(buf)
                    s.last_progress = time.time()
                buf = bytearray()

            def unpack(chunk: bytes):
                """Yield the unpacked bytes of one received chunk, at most INFLATE_STEP at a time."""
                try:
                    if inflater.eof:
                        raise zlib.error("data after the end of the gzip member")
                    out = inflater.decompress(chunk, INFLATE_STEP)
                    while True:
                        if out:
                            yield out
                        if not inflater.unconsumed_tail:
                            break
                        out = inflater.decompress(inflater.unconsumed_tail, INFLATE_STEP)
                    if inflater.unused_data:
                        raise zlib.error("data after the end of the gzip member")
                except zlib.error:
                    raise _Stop(400, "This upload piece was damaged on the way (it is not valid gzip data). "
                                     "Nothing from it was kept; it will be sent again.", "bad_gzip", rollback=True)

            try:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    wire += len(chunk)
                    if wire > wire_limit or (not packed and produced + len(chunk) > data_limit):
                        raise _Stop(413, "The upload piece is larger than expected.", "piece_too_large",
                                    rollback=packed)
                    for data in (unpack(chunk) if packed else (chunk,)):
                        if produced + len(data) > data_limit:
                            raise _Stop(413, "The upload piece holds more data than expected once unpacked "
                                             "(more than the file size, or too much for one piece). Nothing from "
                                             "it was kept.", "piece_too_large", rollback=True)
                        if head is not None:
                            head += data[: 4 - len(head)]
                            if len(head) >= 4:
                                if not triage.looks_like_pst(head):
                                    raise _Stop(415, NOT_PST, "not_pst")
                                head = None
                        produced += len(data)
                        buf += data
                        s.last_seen = time.time()
                        if len(buf) >= FLUSH_BYTES:
                            if not manager.has_room(len(buf)):
                                raise _Stop(507, NO_ROOM, "no_room")
                            await run_in_threadpool(flush)
                if packed and not inflater.eof:
                    stop = _Stop(400, "This upload piece was cut short. What arrived was kept; the rest will be "
                                      "sent from the offset given.", "gzip_truncated")
            except ClientDisconnect:
                pass      # like any dropped connection: keep what arrived, the browser resumes from the offset
            except _Stop as exc:
                stop = exc
            if stop is not None and (stop.rollback or stop.code in ("not_pst", "no_room")):
                buf = bytearray()
            if stop is not None and stop.rollback:
                s.offset = start          # nothing from this piece is kept
                fh.truncate(start)
            elif buf:
                if manager.has_room(len(buf)):
                    await run_in_threadpool(flush)
                else:
                    stop = _Stop(507, NO_ROOM, "no_room")
        finally:
            fh.close()
    finally:
        s.lock.release()

    if stop is not None:
        if stop.code == "not_pst":
            manager.fail(s, stop.message)     # only now: Windows cannot delete a file that is still open
        return _err(stop.message, stop.status, headers=_tus_headers({"Upload-Offset": str(s.offset)}), code=stop.code)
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
    if s.state == "uploading" and s.offset == 0:
        _note_probe(_client_key(request))   # started and cancelled before sending anything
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
               "category", "hide_dups", "thread", "sort",
               "tz", "tzname")     # the browser's time zone: dates are the user's days (search.zone_of)


def _params(request: Request) -> dict:
    qp = request.query_params
    return {k: qp.get(k) for k in _PARAM_KEYS if qp.get(k) not in (None, "")}


@app.get("/api/sessions/{sid}/folders")
def folders(request: Request, sid: str):
    s = _session(request, sid)
    with _db(s) as db:
        rows = [dict(r) for r in db.execute(
            "SELECT id, parent_id, name, path, depth, kind, count, unread, total, done, expected, skipped, errors "
            "FROM folders ORDER BY position")]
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
        data = search.overview(db, _params(request))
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
        body = export.body_html(r)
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
        body = export.inline_images(db, s.dir / "blobs", iid, export.body_html(r), mode="data")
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
    if a["embedded_item_id"] and not a["blob"]:
        # an attached email: the email itself, as an .eml file that any mail program opens
        with _db(s) as db:
            data = emlbuild.build_eml(db, s.dir / "blobs", a["embedded_item_id"])
        stem = (a["filename"] or "attached email").rsplit(".", 1)
        base = stem[0] if len(stem) == 2 and stem[1].lower() in ("msg", "eml") else (a["filename"] or "attached email")
        return Response(data, media_type="message/rfc822",
                        headers={"Content-Disposition": _disposition("attachment", export.safe_name(f"{base}.eml")),
                                 "Cache-Control": "private, no-store"})
    path = emlbuild.blob_path(s.dir / "blobs", a["blob"])
    if path is None:
        return _err("This attachment is not stored inside the mailbox.", 404)
    # The name comes from the mailbox: drop hidden direction marks and reserved names before the browser sees it.
    fname = export.safe_name(a["filename"] or f"attachment-{a['position'] + 1}")
    if inline and a["ext"] in PREVIEW_TYPES:
        ctype = PREVIEW_TYPES[a["ext"]]
        headers = {"Content-Disposition": _disposition("inline", fname), "Cache-Control": "private, no-store"}
        if a["ext"] != "pdf":
            headers["Content-Security-Policy"] = PREVIEW_CSP
        return FileResponse(path, media_type=ctype, headers=headers)
    return FileResponse(path, media_type="application/octet-stream",
                        headers={"Content-Disposition": _disposition("attachment", fname),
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
    body = await _json(request)
    fmt = body.get("format")
    if fmt not in ("html", "eml", "csv"):
        return _err("Unknown download format.", 400)
    raw = body.get("params") or {}
    if not isinstance(raw, dict):
        raw = {}
    params = {k: str(v)[:1000] for k, v in raw.items() if k in _PARAM_KEYS and v not in (None, "")}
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


# ---------------------------------------------------------------------- Ask the mailbox
# The web process never calls the AI and never writes an ask's state.json or events: it reads asks through
# AskStore and table, writes only versions (table.apply_local / undo) and tasks, and leaves the rest to the Manager.
ASK_COOKIE = "pstv_ask"
ASK_OFF = "Ask is not available on this server."
ASK_TABS = ("answer", "review", "outside", "unread")
NOT_READY = "Please wait until the first results appear, then try again."
NO_AI_HERE = ("This list is built from the mailbox without AI, so it cannot read more emails or add new kinds of "
              "information. Ask a new question for that.")
NOT_UNDERSTOOD = ("I did not understand that change. It can hide, show, sort, filter, rename or add columns; "
                  "say which column and how.")
# "everyone except acmetalent" while the AI is still narrowing it: a change or a file now would be of everyone
NARROWING = "The list is still being narrowed as your question asks; type this again when it is done."
NARROWING_OPS = "The list is still being narrowed as your question asks; try this again when it is done."
NOTHING_TO_UNDO = "Nothing to undo: this is the answer as it was found."
BEFORE_NARROWED = "Nothing to undo: this is the whole list, before it was narrowed as your question asks."
DOWNLOADS = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "csv": "text/csv; charset=utf-8", "pdf": "application/pdf",
             "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "json": "application/json; charset=utf-8", "txt": "text/plain; charset=utf-8",
             "html": "text/html; charset=utf-8", "md": "text/markdown; charset=utf-8",
             "emails": "application/zip", "attachments": "application/zip"}
DOWNLOAD_NAMES = {"xlsx": "an Excel file", "csv": "a CSV file", "pdf": "a PDF", "docx": "a Word file",
                  "json": "a JSON file", "txt": "a text file", "html": "a web page", "md": "a Markdown file",
                  "emails": "a zip of its emails (.eml files)", "attachments": "a zip of its attachments"}
ZIPS = ("emails", "attachments")
MAX_DOWNLOAD_ROWS = 50_000
MAX_ZIP_FILES = 5_000                 # emails or attachments in one zip; the rest are named in _left-out.txt
MAX_ZIP_BYTES = 1024 ** 3             # bytes of attachments in one zip (before it is compressed)
_ask_locks = [threading.Lock() for _ in range(64)]


def _new_ask_token() -> str:
    n = secrets.token_urlsafe(18)
    return f"{n}.{_sign('ask', n)}"


def _ask_unlocked(request: Request) -> bool:
    if not config.ASK_CODE:
        return True
    n, _, mac = _get_cookie(request, ASK_COOKIE).partition(".")
    return bool(n) and hmac.compare_digest(mac, _sign("ask", n))


def _ask_code_matches(code: str) -> bool:
    want = hashlib.sha256(config.ASK_CODE.encode()).digest()
    return hmac.compare_digest(hashlib.sha256(code.encode()).digest(), want)


def _ask_gate(request: Request, *, code: bool = True) -> None:
    if not config.ask_enabled():
        raise SessionError(ASK_OFF, 404, "ask_off")
    if code and not _ask_unlocked(request):
        raise SessionError("Enter the code for Ask first. Ask whoever runs this site if you do not have it.", 403,
                           "ask_code")


def _ask_session(request: Request, sid: str) -> Session:
    _ask_gate(request)
    return _session(request, sid)


def _ask_lock(aid: str) -> threading.Lock:
    """Changes to one ask's versions happen one at a time in this process."""
    return _ask_locks[int(hashlib.sha256(aid.encode()).hexdigest()[:4], 16) % len(_ask_locks)]


_message_locks = [threading.Lock() for _ in range(64)]


def _message_lock(aid: str, n: int) -> threading.Lock:
    """One chat message is asked as a new question once at a time. Held around ask locks taken one after the
    other, never inside one: two of the 64 ask locks are never held together (they may be the same lock)."""
    key = f"{aid}:{n}".encode()
    return _message_locks[int(hashlib.sha256(key).hexdigest()[:4], 16) % len(_message_locks)]


@contextmanager
def _ask_store(sid: str, aid: str):
    try:
        st = askstore.AskStore(manager.ask_dir(sid, aid))
    except (OSError, sqlite3.Error):
        raise SessionError(ASK_GONE, 404, "ask_gone") from None
    try:
        yield st
    finally:
        st.close()


def _jsonable(value):
    return asdict(value) if is_dataclass(value) and not isinstance(value, type) else value


def _int_arg(body: dict, key: str) -> int:
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SessionError("This request is missing the answer version. Reload the page and try again.", 400,
                           "bad_request")
    return value


def _plan_of(st: askstore.AskStore):
    """The ask's plan. A directory built straight from the index may have none stored: its rules plan is the
    no-AI directory route of its request."""
    plan = st.plan()
    if plan is None and st.get("kind") == "directory":
        plan = askplan.quick_route(st.get("request") or "") or askplan.quick_route("Everyone in this mailbox")
    return plan if plan is not None or st.get("kind") != "mails" else askplan.mails_plan(None)


def _no_ai(st: askstore.AskStore, plan) -> bool:
    """Tables of stored cells (a directory, a list of emails, a written answer's emails) take only the changes
    the program makes by itself; anything else is asked as a new question."""
    return askstore.is_static(st, plan)


def _ai_ready() -> None:
    if manager.ai_broken:
        raise SessionError(BROKEN_LABELS[manager.ai_broken], 503, "ai_broken")


def _allowance() -> dict:
    """What is left of the AI allowance (counts only) and the plan ("free" or "paid"), for the panel."""
    empty = {"requests_left": None, "tokens_left": None, "resume_at": None, "plan": "free"}
    try:
        ledger = ratelimit.Ledger(manager.ledger_path(), config.GROQ_MODEL)
        limiter = ratelimit.Limiter(ledger, tpm=config.GROQ_TOKENS_PER_MINUTE, rpd=config.GROQ_REQUESTS_PER_DAY,
                                    tpd=config.GROQ_TOKENS_PER_DAY, owner_set=config.GROQ_LIMITS_SET)
        return {**empty, **limiter.allowance()}
    except Exception as exc:        # display only: never fail the panel for it
        log.debug("allowance not available (%s)", type(exc).__name__)
        return empty


def _index_view(s: Session, status: dict) -> dict:
    state = status.get("state") or "missing"
    if state == "failed" and s.index_attempts < 2:
        state = "building"          # it is tried once more
    elif state == "missing" and s.index_wanted and s.index_attempts < 2:
        state = "building"          # asked for: it starts as soon as there is room, and the panel keeps watching
    if state == "failed":
        label = index_failed_label(status.get("error") or "internal")
    elif state == "ready":
        label = "Ready."
    else:
        label = index_label({**status, "state": "building"})
    return {"state": state, "stage": index_stage_words(status.get("stage")) if state == "building" else "",
            "done": int(status.get("done") or 0), "total": int(status.get("total") or 0), "label": label}


class _Sources:
    """Turns cell references ({"fact_id"} or {"item_id"}) into display objects with table.sources, each once per
    page, since many cells cite the same email."""

    def __init__(self, st: askstore.AskStore) -> None:
        self.st = st
        self.cache: dict[tuple, dict | None] = {}

    def one(self, ref: dict) -> dict | None:
        if ref.get("fact_id") is not None:
            key: tuple = ("f", ref["fact_id"])
        else:
            key = ("e",) if ref.get("edited") else ("i", ref.get("item_id"))
        if key not in self.cache:
            got = table.sources(self.st, [ref], limit=1)
            self.cache[key] = got[0] if got else None
        return self.cache[key]

    def many(self, refs: list) -> list[dict]:
        return [x for x in (self.one(r) for r in refs if isinstance(r, dict)) if x]

    def also(self, fact_ids: list) -> list[dict]:
        out = []
        for f in self.st.facts(ids=[int(i) for i in fact_ids[:5] if isinstance(i, int)]):
            out.append({**(self.one({"fact_id": f.fact_id}) or {}), "value": f.value})
        return out

    def cell(self, c) -> dict:
        if not isinstance(c, dict):
            return {"v": "" if c is None else str(c), "flag": "ok", "src": [], "src_total": 0, "also_total": 0}
        src, also = c.get("src") or [], c.get("also") or []
        out = {"v": c.get("v"), "flag": c.get("flag") or "ok", "src": self.many(src[:5]), "src_total": len(src),
               "also_total": len(also)}
        if also:
            out["also"] = self.also(also)
        if isinstance(c.get("att"), int) and not isinstance(c.get("att"), bool):
            out["att"] = c["att"]        # a list of attachments: this file, to download
        return out

    def rows(self, rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            r = dict(row)
            if isinstance(r.get("cells"), dict):
                r["cells"] = {k: self.cell(c) for k, c in r["cells"].items()}
            if isinstance(r.get("src"), list):
                refs = r["src"]
                r["src"], r["src_total"] = self.many(refs[:5]), len(refs)
            out.append(r)
        return out


def _summary(st: askstore.AskStore) -> list[dict] | None:
    """The person summary with each sentence's sources resolved for the source popover."""
    raw = st.get("summary")
    if not isinstance(raw, list):
        return None
    src = _Sources(st)
    out = []
    for line in raw:
        if isinstance(line, dict) and line.get("text"):
            refs = line.get("src") if isinstance(line.get("src"), list) else []
            out.append({"text": str(line["text"]), "src": src.many(refs[:5]), "src_total": len(refs)})
    return out


def _answer(st: askstore.AskStore) -> dict | None:
    """The written answer (a mail list's sentence, or the AI's answer with its facts' sources resolved)."""
    raw = st.get("answer")
    # an answer the AI looked up is shown even with no text (a table alone): its block says what was left out
    if not isinstance(raw, dict) or not (raw.get("text") or raw.get("agent")):
        return None
    src = _Sources(st)
    parts = []
    for p in raw.get("parts") or []:
        if isinstance(p, dict) and p.get("text"):
            refs = p.get("src") if isinstance(p.get("src"), list) else []
            parts.append({"text": str(p["text"]), "src": src.many(refs[:5]), "src_total": len(refs)})
    out = {"text": str(raw["text"]), "parts": parts, "convs": int(raw.get("convs") or 0),
           "emails": int(raw.get("emails") or 0), "count": raw.get("count"), "failed": bool(raw.get("failed"))}
    if raw.get("agent"):
        # looked up by the AI itself: [1] [2] in the text are these emails, in order; the table is shown only
        # when the answer is one (its own rows, or the emails it was asked to list)
        # every one: [61] in the text is the 61st (the files list them all too)
        refs = [r for r in (raw.get("sources") or []) if isinstance(r, dict)][:askagent.MAX_ROWS]
        # one entry per number, in order, even for an email that cannot be shown (so [3] stays the third)
        out.update(agent=True, sources=[src.one(r) or {"item_id": r.get("item_id")} for r in refs],
                   table=bool(raw.get("table")), dropped=int(raw.get("dropped") or 0),
                   file=raw.get("file") if raw.get("file") in askagent.FORMATS[1:] else None)
        if askjob.split_at_table(raw):
            out["table_at"] = raw["table_at"]       # its grid goes where it was written (askjob.table_place)
        matched = int(raw.get("matched") or 0)
        used = len({*(r.get("item_id") for r in refs), *(i for i in raw.get("items") or [] if isinstance(i, int))})
        if matched > used > 0 and not raw.get("listed"):
            # a summary of a few of the emails that match is never read as one of all of them
            out["read_note"] = f"Answered from {used:,} of the {matched:,} emails that match."
    if st.get("answer_total") is not None:
        # "Read the 9 most relevant of 143 matching conversations." and how many are left (read_more)
        more = _answer_more(st)
        # In depth, with any part left: "Read 250 of 268 parts of 142 conversations." (never "Read all")
        out.update(read_note=askjob.answer_read_note(st),
                   matched_convs=more["total"],
                   read_convs=more["read"], read_more=more["read_more"])
    # what the conversations read left out (emails of long ones, files that could not be read): counts only
    out["left_out"] = askjob.answer_left_out_note(st)     # In depth's parts not read: told by read_note
    return out


def _has_table(st: askstore.AskStore) -> bool:
    return st.plan() is not None or bool(st.get("columns"))


def _columns(st: askstore.AskStore, v: int) -> list[dict]:
    """The columns of one version (labels, hidden ones included), for checking and reading changes."""
    if not _has_table(st):
        raise SessionError(NOT_READY, 409, "not_ready")
    return table.columns(st, v)


STALE = ("This answer was changed in the meantime (perhaps in another tab). It has been refreshed; "
         "please try again.")


def _check_base(st: askstore.AskStore, base_v: int) -> int:
    cur = st.current_v()
    if base_v != cur:
        raise SessionError(STALE, 409, "stale")
    return cur


FOLLOWUP_KINDS = ("refine", "ops", "replan", "read_more")
MAX_PENDING_FOLLOWUPS = 5
STILL_WORKING = "Still working on your last change. Wait for it to finish, then type the next one."


def _can_queue(st: askstore.AskStore, sid: str, aid: str, *, refine_task: bool = False) -> None:
    """Refusals checked before a task is added: the Manager's own rules (one active question per browser, a
    bounded queue), then, while the ask's child is still busy with earlier changes, one typed change for the AI
    at a time and a few follow-ups at most. Tasks left behind with no child to run them never block: the next
    child runs them along with the new one."""
    if not manager.check_enqueue(sid, aid):
        return
    if refine_task and (st.tasks(status="pending", kinds=("refine",)) or st.tasks(status="running", kinds=("refine",))):
        raise SessionError(STILL_WORKING, 409, "busy")
    if st.pending_count(FOLLOWUP_KINDS) >= MAX_PENDING_FOLLOWUPS:
        raise SessionError(STILL_WORKING, 409, "busy")


def _apply_ops(st: askstore.AskStore, base_v: int, ops: list, label: str | None = None, *,
               queue_check: Callable[[], None] | None = None) -> tuple[dict, int]:
    """Validate and apply table changes. Local ones make a new version at once; the AI part becomes tasks for the
    ask's child (after `queue_check`, so a refused change changes nothing). Returns (response, number of tasks
    added). The caller holds the ask's lock."""
    cur = _check_base(st, base_v)
    columns = _columns(st, cur)
    plan = _plan_of(st)
    try:
        ops = table.validate_ops(ops, columns)
        local, _ai = table.split_ops(ops)
        tasks = refine.followup(ops, plan, st.get("searched") or {}) if plan is not None else []
    except table.OpError as exc:
        raise SessionError(str(exc), 400, "bad_op") from None
    if tasks:
        if _no_ai(st, plan):
            raise SessionError(NO_AI_HERE, 400, "bad_op")
        _ai_ready()
        if queue_check is not None:
            queue_check()
    v, text = cur, label or table.describe(ops, columns)
    if local:
        try:
            v = table.apply_local(st, cur, local, label=label, origin="user", expect_current=True)
        except askstore.VersionConflict:
            raise SessionError(STALE, 409, "stale") from None
        except table.ChainFull as exc:
            raise SessionError(str(exc), 409, "too_many_changes") from None
        except table.OpError as exc:
            raise SessionError(str(exc), 400, "bad_op") from None
        text = (st.version(v) or {}).get("label") or text
    for t in tasks:
        st.add_task(t["kind"], [], [], t.get("payload") or {}, int(t.get("priority") or 0))
    return {"v": v, "label": text, "queued": bool(tasks)}, len(tasks)


def _narrowing(st: askstore.AskStore, sid: str, aid: str) -> bool:
    """The question's own first narrowing of its list ("everyone except acmetalent") is still being made: the
    list shown is everyone, which is not the answer yet. A flag left behind on a finished ask never counts."""
    if not st.get("narrowing"):
        return False
    try:
        return manager.ask_state(sid, aid).get("state") not in FINAL_STATES
    except SessionError:
        return False


def _note_counts(sid: str, aid: str, st: askstore.AskStore, v: int) -> None:
    """After a change made here, the progress line and History count the rows of the table shown now."""
    try:
        counts = table.counts(st, v)
        plan = st.plan()
        # a list of emails: its label says how many are shown now ("Showing 3 of the 24 emails listed.")
        label = askjob.mails_list_label(st, v, counts) if plan is not None and plan.route in ("mails", "files") and \
            askjob.built_list(st) else None
        manager.note_counts(sid, aid, counts, label=label)
    except Exception as exc:        # the change itself is made; only the counts shown lag behind
        log.info("ask counts not refreshed (%s)", type(exc).__name__)


def _enqueue_after(sid: str, aid: str, result: dict) -> dict:
    """Tasks were added: let the Manager run the ask's child for them (the client then resumes polling)."""
    try:
        manager.enqueue_ask(sid, aid)
    except SessionError as exc:
        result = {**result, "queued": False, "note": str(exc)}
    return result


@app.post("/api/ask-access")
async def post_ask_access(request: Request):
    if not config.ask_enabled():
        return _err(ASK_OFF, 404, code="ask_off")
    code = str((await _json(request)).get("code", ""))[:200]
    # No await between here and recording a failure, so parallel requests cannot slip past the limits.
    now = time.time()
    key = _client_key(request)
    if not config.ASK_CODE:
        return {"ok": True}
    refused = _ask_fails.refusal(key, now)
    if refused is not None:
        return refused
    if not _ask_code_matches(code):
        _ask_fails.note(key, now)
        return _err("That code for Ask is not correct.", 403, code="ask_code")
    resp = JSONResponse({"ok": True})
    _set_cookie(resp, request, ASK_COOKIE, _new_ask_token(), samesite="strict")   # a session cookie (no Max-Age)
    return resp


@app.get("/api/sessions/{sid}/ask/status")
def ask_status(request: Request, sid: str):
    _ask_gate(request, code=False)
    s = _session(request, sid)
    unlocked = _ask_unlocked(request)
    index = {"state": "missing", "stage": "", "done": 0, "total": 0, "label": ""}
    asks: list[dict] = []
    if unlocked:     # the pre-index (a heavy job) starts only for people who may use Ask
        index = _index_view(s, manager.want_index(sid))
        asks = manager.list_asks(sid)
    ai = manager.ai_status()
    return {"enabled": True, "unlocked": unlocked,
            "ai_broken": BROKEN_LABELS.get(manager.ai_broken) if manager.ai_broken else None,
            "index": index, "asks": asks, "ai": {"busy": ai["busy"], "queued": ai["queued"]},
            "allowance": _allowance()}


@app.post("/api/sessions/{sid}/asks")
async def create_ask(request: Request, sid: str):
    s = _ask_session(request, sid)
    body = await _json(request)
    text, kind = body.get("request"), body.get("kind") or "question"
    if not isinstance(text, str) or not text.strip():
        return _err("Please type a question.", 400)
    if len(text) > 1000:
        return _err("Please keep the question under 1,000 characters.", 400)
    if kind not in ("question", "directory"):
        return _err("Unknown kind of question.", 400)
    depth = "deep" if body.get("depth") == "deep" else "moderate"
    tz = textutil.tz_minutes(body.get("tz")) if isinstance(body.get("tz"), int) else 0
    shown = body.get("shown") if isinstance(body.get("shown"), str) else ""
    shown = shown.strip()[:1000] if shown.strip() != text.strip() else ""
    # A message typed after another answer that turned out to be a new question: {"ask": aid, "n": message}
    origin = body.get("from") if isinstance(body.get("from"), dict) else None
    from_aid = origin.get("ask") if origin and isinstance(origin.get("ask"), str) else None
    from_n = origin.get("n") if origin and isinstance(origin.get("n"), int) and not isinstance(origin.get("n"), bool) \
        else None

    def start(given=None, within: list[int] | None = None) -> tuple[str, str]:
        """given: the plan a chat message was already read as (a changed list of emails); within: only these
        emails, the ones the list it was typed after showed."""
        k = kind
        if given is not None and given.route in askstore.STATIC_KINDS:
            k = given.route
        elif k == "question" and not (config.ASK_AI_FIRST and config.ask_enabled()):
            # without the AI the rules read the question: a list they can build needs no AI
            plan = askplan.quick_route(text)
            if plan is not None and plan.route in askstore.STATIC_KINDS and \
                    not (plan.route == "directory" and askplan.directory_narrows(text)):
                k = plan.route           # needs no AI: built at once instead of waiting for the AI service
        manager.want_index(sid)
        # a message that leans on an answer the AI looked up is looked up again with it (route "answer"), with
        # no PLAN of its own: kept before the ask is queued, so its child never plans it alone
        looked_up = given if given is not None and given.route == "answer" else None
        aid, state = manager.start_ask(sid, s.owner, text, k, tz_min=tz, shown=shown, depth=depth,
                                       earlier=from_aid if from_n is not None else None, plan=looked_up)
        if given is not None and k in askstore.STATIC_KINDS:
            with _ask_lock(aid), _ask_store(sid, aid) as b:
                b.save_plan(given)
                if within is not None and given.route == "mails":
                    b.put("within_items", within)
        if k in askstore.STATIC_KINDS and state == "searching":
            state = manager.build_static(sid, aid)
        return aid, state

    def work() -> tuple[str, str, bool]:
        if not (from_aid and from_n is not None):
            return (*start(), True)
        with _message_lock(from_aid, from_n):
            with _ask_lock(from_aid), _ask_store(sid, from_aid) as a:
                entry = a.chat_entry(from_n)
                if entry is None or entry["state"] not in ("new", "asked"):
                    raise SessionError("That message is not a question to ask.", 400, "bad_request")
                if entry["state"] == "asked" and entry.get("ask"):
                    return entry["ask"], manager.ask_state(sid, entry["ask"]).get("state") or "queued", False
                given = entry.get("plan")
                if given is None and ((refine.chat_notes(a).get(str(from_n)) or {}).get("lookup") or
                                      _reworks_lookup(a, str(entry.get("text") or ""))):
                    # "add their visa status" on a table the AI wrote: new information, looked up again with that
                    # answer (route "answer"), never planned alone into a table of its own
                    given = askplan.answer_plan(text)
                    given.extra_terms = askchat.search_terms(text, given.extra_terms)
            aid, state = start(given, entry.get("within"))   # takes the new ask's lock, not the other
            with _ask_lock(from_aid), _ask_store(sid, from_aid) as a:
                a.chat_asked(from_n, aid)
            return aid, state, True

    aid, state, created = await run_in_threadpool(work)
    return JSONResponse({"id": aid, "state": state}, status_code=201 if created else 200)


@app.get("/api/sessions/{sid}/asks/{aid}")
def get_ask(request: Request, sid: str, aid: str):
    s = _ask_session(request, sid)
    st = manager.ask_state(sid, aid)
    with _ask_store(sid, aid) as a:
        plan = a.plan()
        v = a.current_v()
        version = a.version(v) or {}
        usage = a.usage_totals() or {}
        filters = None
        if plan is not None and not askstore.is_static(a, plan):
            filters = _jsonable(table.effective_filters(a, v))
        chat = a.chat()
        if any(e["state"] == "working" for e in chat) and st.get("state") in FINAL_STATES \
                and not manager.ask_active(sid, aid):
            # the work on this answer ended without making a typed change (stopped, switched off, the session
            # ended, its process was lost): the message says so, instead of "Working on it…" for ever
            why = str(st.get("label") or "").strip()
            before = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 15))   # as chat times are
            with _ask_lock(aid):
                a.end_refines(f"That change was not made. {why}".strip() if why else
                              "That change was not made. Type it again to try once more.", before=before)
            chat = a.chat()
        return {
            "id": aid, "request": a.get("request") or "", "shown": a.get("shown") or "",
            "kind": a.get("kind") or "question",
            "route": plan.route if plan else a.get("route"), "row_kind": plan.row_kind if plan else a.get("row_kind"),
            "state": st.get("state") or "queued", "why": st.get("why"), "label": st.get("label") or "",
            "note": st.get("note"), "round": st.get("round") or 0, "resume_at": st.get("resume_at"),
            # what the question asked that its list could not do, kept with it (later changes keep it too)
            "not_narrowed": askexport.not_narrowed(a),
            "expires_at": s.expires_at(),
            "progress": {k: st.get(k) for k in ("matched", "convs", "done", "total", "rows", "review", "outside",
                                                "unread", "eta_s", "cap", "cap_hit", "plan", "daily_cap",
                                                "tokens", "set_aside", "narrowing")},
            "understood": askexport.understood(a, v), "assumptions": list(plan.assumptions) if plan else [],
            # a list the AI changed (a version it made is in this one's chain), not only one it was sent
            "ai_changed": askexport.ai_changed(a, v),
            "stages": a.stages(), "piles": a.piles(), "columns": a.get("columns") or [], "filters": filters,
            "current_v": v, "parent_v": version.get("parent"),
            "undo_label": version.get("label") if v > 1 else None, "rows_rev": a.get("rows_rev") or 0,
            "found": _found(a, v), "found_v": _found_v(a),
            "summary": _summary(a), "answer": _answer(a), "chat": _chat_view(a, chat, sid, aid),
            # "12 emails in long conversations were not read." (counts of what the conversations read left out)
            "left_out": askjob.answer_left_out_note(a),
            "timeline": a.get("timeline"),
            # a written answer: how many conversations matched, were read, and are left to read ("read more")
            "read_more": _answer_more(a)["read_more"] if plan is not None and plan.route == "answer" else 0,
            "also_found": a.get("also_found"),
            "partial": st.get("state") != "done", "stopped": bool(a.get("stopped")),
            # looked up by the AI itself (askagent): a Stop before its answer is continued, not "read" on
            "agent": bool(a.get("agent")),
            # waiting for Start: what the read will send and cost (askjob.estimate)
            "confirm": a.get("estimate") if a.get("stopped") and not a.get("confirmed") else None,
            "empty_label": a.get("empty_label"),
            # "how many placements, by client": the rows found, counted by that column (askjob.count_by)
            "count_by": a.get("count_by") if st.get("state") in FINAL_STATES else None,
            # what the two zips would hold: a zip with nothing in it is never offered
            "zips": _zips_offered(s, a, v) if st.get("state") in FINAL_STATES else None,
            # the state line naming what was searched for ("95 emails mention Java"), shown in place of "label"
            # while that is the same line with counts only ("95 emails matched"): state.json holds no such word
            "label_words": a.get("label_words"),
            "usage": {"requests": int(usage.get("requests") or 0), "tokens": int(usage.get("tokens") or 0)},
            "queue": {"ahead": st.get("ahead") or 0},
        }


def _found_v(a: askstore.AskStore) -> int:
    """The version the question itself ended at: 1, or the one its own narrowing made ("everyone except
    acmetalent"). The chat's first reply counts and downloads it once changes were typed after it."""
    try:
        return max(1, int(a.get("found_v") or 1))
    except (TypeError, ValueError):
        return 1


def _found(a: askstore.AskStore, v: int) -> int | None:
    """The rows the answer first had, once changes typed after it have changed them (the chat's first reply
    keeps saying what was found; each change says how many rows are left)."""
    base = _found_v(a)
    if v == base or not _has_table(a):
        return None
    try:
        # only a message that changed the rows counts: a file of the answer ("as excel") or a reply with no
        # change leaves the first reply as it is; the table's own buttons change the rows shown now
        if not any(e.get("state") == "done" for e in a.chat()):
            return None
        return int(table.counts(a, base).get("answer") or 0)
    except Exception:
        return None


@app.get("/api/sessions/{sid}/asks/{aid}/events")
def ask_events(request: Request, sid: str, aid: str, after: int = 0):
    _ask_session(request, sid)
    events, last = askstore.AskStore.events_after(manager.ask_dir(sid, aid), max(0, after), 200)
    return {"events": events, "last": last, "state": manager.ask_state(sid, aid)}


@app.get("/api/sessions/{sid}/asks/{aid}/table")
def ask_table(request: Request, sid: str, aid: str, v: int = 0, tab: str = "answer", offset: int = 0,
              limit: int = 100):
    _ask_session(request, sid)
    if tab not in ASK_TABS:
        return _err("Unknown tab.", 400)
    offset, limit = max(0, offset), max(1, min(200, limit))
    with _ask_store(sid, aid) as a:
        v = v or a.current_v()
        if a.version(v) is None:
            return _err("This version of the answer no longer exists.", 404)
        rows_rev = a.get("rows_rev") or 0
        if not _has_table(a):
            return {"columns": [], "rows": [], "total": 0, "v": v, "rows_rev": rows_rev, "tab": tab, "filters": None,
                    "counts": dict.fromkeys(ASK_TABS, 0), "note": None}
        page = table.materialize(a, v, tab, offset=offset, limit=limit)
        # The tab counts of this version (after the person's own changes); composed pages are cached, so cheap.
        return {"columns": page.get("columns") or [], "rows": _Sources(a).rows(page.get("rows") or []),
                "total": page.get("total") or 0, "v": v, "rows_rev": rows_rev, "tab": tab,
                "filters": _jsonable(page.get("filters")), "counts": table.counts(a, v), "note": page.get("note")}


ASK_SOURCES_ROWS = 5_000      # rows read for the Sources list of an answer
ASK_SOURCES_MAX = 300         # source emails listed (the Excel file's Sources sheet has every one)


@app.get("/api/sessions/{sid}/asks/{aid}/sources")
def ask_sources(request: Request, sid: str, aid: str, v: int = 0):
    """Every email the rows of the answer come from (newest first), for the chat's Sources list."""
    _ask_session(request, sid)
    with _ask_store(sid, aid) as a:
        v = v or a.current_v()
        if a.version(v) is None:
            return _err("This version of the answer no longer exists.", 404)
        if not _has_table(a):
            return {"sources": [], "total": 0, "rows": 0, "v": v}
        page = table.materialize(a, v, "answer", offset=0, limit=ASK_SOURCES_ROWS)
        rows = page.get("rows") or []
        refs: list[dict] = []
        for r in rows:
            refs += [x for x in r.get("src") or [] if isinstance(x, dict)]
            for cell in (r.get("cells") or {}).values():
                if isinstance(cell, dict):
                    refs += [x for x in cell.get("src") or [] if isinstance(x, dict)]
        seen: dict[int, dict] = {}
        for src in table.sources(a, refs, limit=None):
            item = src.get("item_id")
            if isinstance(item, int) and item not in seen:
                seen[item] = {"item_id": item, "date": src.get("date") or "", "sender": src.get("sender") or "",
                              "subject": src.get("subject") or ""}
        found = sorted(seen.values(), key=lambda x: str(x["date"]), reverse=True)
        return {"sources": found[:ASK_SOURCES_MAX], "total": len(found), "v": v,
                "rows": len(rows), "all_rows": int(page.get("total") or 0)}


@app.post("/api/sessions/{sid}/asks/{aid}/ops")
async def ask_ops(request: Request, sid: str, aid: str):
    _ask_session(request, sid)
    body = await _json(request)
    ops = body.get("ops")
    if not isinstance(ops, list) or not ops or len(ops) > 20 or not all(isinstance(o, dict) for o in ops):
        return _err("These changes cannot be applied (1 to 20 changes at a time).", 400, code="bad_op")
    base_v = _int_arg(body, "base_v")

    def work() -> dict:
        with _ask_lock(aid), _ask_store(sid, aid) as a:
            if _narrowing(a, sid, aid):
                raise SessionError(NARROWING_OPS, 409, "narrowing")
            result, tasks = _apply_ops(a, base_v, ops, queue_check=lambda: _can_queue(a, sid, aid))
            if not tasks:
                _note_counts(sid, aid, a, result["v"])
        return _enqueue_after(sid, aid, result) if tasks else result

    return await run_in_threadpool(work)


# "how many?", "how many are there", "count them", "what's the total": the rows shown, counted with no AI
# "with s.no", "serial numbers please", "as a single table", "in a list", "number them": the answer shown again,
# whole and numbered (every table starts with S.No), never a change for the AI to guess at
_AS_LIST = re.compile(
    r"(?i)\b(?:s\.?\s?no\.?|sr\.?\s?no\.?|sl\.?\s?no\.?|serial(?:\s+(?:no|nos|number|numbers))?|"
    r"numbered|number\s+(?:them|the\s+rows|each|it)|row\s+numbers?|"
    r"(?:in|as)\s+(?:a\s+|one\s+)?(?:single\s+|simple\s+|proper\s+|plain\s+|clean\s+)?(?:list|table)|"
    r"(?:single|one)\s+table|list\s+form|table\s+form|represent)\b")


_ROW_NOUNS = {"mails": ("email", "emails"), "directory": ("person", "people"), "files": ("attachment", "attachments")}

_HOW_MANY = re.compile(
    r"(?i)\s*(?:(?:and\s+|so\s+)?how\s+many(?:\s+(?:are\s+there|is\s+that|are\s+they|of\s+them|of\s+those|"
    r"in\s+total|total|rows|emails|people|is\s+it|now))?|count(?:\s+them|\s+those|\s+the\s+rows)?|"
    r"what(?:'|\u2019)?s\s+the\s+(?:total|count)|total)\s*[?.!]*\s*")


@app.post("/api/sessions/{sid}/asks/{aid}/refine")
async def ask_refine(request: Request, sid: str, aid: str):
    s = _ask_session(request, sid)
    body = await _json(request)
    text = body.get("text")
    # open: a chat message that may also be a file of this answer or another question (the program decides)
    open_ = body.get("open") is True
    longest = 1000 if open_ else 500
    if not isinstance(text, str) or not text.strip() or len(text) > longest:
        return _err(f"Please type a change of at most {longest} characters.", 400)
    text = text.strip()
    base_v = _int_arg(body, "base_v")

    def rows_now(a, v) -> int | None:
        try:
            return int(table.counts(a, v).get("answer") or 0)
        except Exception:
            return None

    def work() -> dict:
        with _ask_lock(aid), _ask_store(sid, aid) as a:
            cur = _check_base(a, base_v)
            plan = _plan_of(a)
            if plan is None:
                raise SessionError(NOT_READY, 409, "not_ready")
            narrowing = _narrowing(a, sid, aid)

            def not_while_narrowing() -> None:
                # "everyone except acmetalent" still being narrowed: a change or a file now would be of everyone
                if narrowing:
                    raise SessionError(NARROWING, 409, "narrowing")

            if open_ and _start_card(a):
                said = _said_at_start(text)
                if said == "yes":
                    # "yes go ahead", "start", "ok" typed at the Start card: Start reading, as its button does (the
                    # card above says what the read sends and costs). Never a second question with its own card.
                    try:
                        manager.continue_ask(sid, aid)
                        reply = STARTED
                    except SessionError as e:
                        reply = f"Nothing was read yet: {e}"
                    n = a.add_chat(text, reply, "said")
                    return {"kind": "said", "reply": reply, "n": n, "started": reply == STARTED}
                if said == "no":
                    n = a.add_chat(text, NOT_STARTED, "said")
                    return {"kind": "said", "reply": NOT_STARTED, "n": n}
            if open_ and not _start_card(a) and _says_start(text):
                # "yes go ahead" typed after another question was answered, while an earlier one still waits for
                # Start: that card's Start (r5-product-3), never a new question "yes go ahead" with a card of its
                # own. With no card waiting it is a reply to this answer, as before.
                waiting = _newest_waiting(sid, aid)
                if waiting is not None:
                    bid, asked = waiting
                    try:
                        manager.continue_ask(sid, bid)
                        reply = f"Started reading “{asked}”. Its answer shows under that question above once it is read."
                    except SessionError as e:
                        reply = f"Nothing was read yet: {e}"
                    n = a.add_chat(text, reply, "said")
                    started = reply.startswith("Started")
                    return {"kind": "said", "reply": reply, "n": n, "started": started, "ask": bid}
            running = open_ and _agent_running(a, plan)
            if open_ and (_agent_words(a, plan) or running):
                # an answer in words the AI looked up (or is still looking up): a message after it is a file of it
                # ("as a pdf") or the next question, looked up the same way with this answer given to it
                # (start_ask's earlier), asked once this one is answered. Never a change to the emails it cites,
                # which are not shown as a table ("how many?" is not "2 rows", "remove row 2" no hidden email).
                fmt = askchat.file_only(text)
                if fmt:
                    fmt = "emails" if fmt == "zip" else fmt
                    if running:
                        # its file is made once there is an answer: it downloads then, as one the question asked for
                        name = DOWNLOAD_NAMES.get(fmt, "a file")
                        if fmt in askagent.FORMATS[1:]:
                            a.put("want_format", fmt)
                            reply = f"The answer is still being looked up. It downloads as {name} once it is ready."
                        else:
                            reply = f"The answer is still being looked up. Once it is ready, {name} is under it."
                        n = a.add_chat(text, reply, "said")
                        return {"kind": "said", "reply": reply, "n": n}
                    empty = _nothing_to_zip(s, a, fmt, cur)
                    if empty:
                        n = a.add_chat(text, empty, "said")
                        return {"kind": "said", "reply": empty, "n": n}
                    n = a.add_chat(text, "", "file", fmt=fmt)
                    refine.note_chat(a, n, v=cur)
                    offer = _download_offer(sid, aid, a, fmt, cur)
                    return {"kind": "file", "fmt": fmt, "n": n, "download": offer, "reply": offer["reply"]}
                return _agent_follow_up(a, text)
            # the AI reads every message about this answer (config.ASK_AI_FIRST): what to change, show, count,
            # give as a file, or ask anew; the rules below read it only when the AI is off
            ai_first = open_ and config.ASK_AI_FIRST and config.ask_enabled() and not narrowing
            # "as excel", "pdf please": a file of this answer, read exactly with no AI (the AI read it too when it
            # read every message first: an AI call, rows sent to it, and no download at once)
            fmt = askchat.file_only(text) if open_ else None
            if fmt == "zip":
                # "as a zip": the files of a list of attachments, else the emails behind the answer
                fmt = "attachments" if plan.route == "files" else "emails"
            if fmt:
                not_while_narrowing()
                later = "start" if _waits_for_start(a) else \
                    "reading" if manager.ask_state(sid, aid).get("state") not in FINAL_STATES else None
                if later:
                    # "as excel" while the question waits for Start or is still being read: its file once it is
                    # read (the page downloads it then), never one of the 0 or 6 conversations read so far, nor
                    # "this answer cites no emails" before anything was read (r4-product-1)
                    name = DOWNLOAD_NAMES.get(fmt, "a file")
                    reply = (f"Nothing has been read yet. It downloads as {name} once it is read: press Start "
                             "reading on the card above." if later == "start" else
                             f"The answer is still being worked out. It downloads as {name} once it is ready.")
                    n = a.add_chat(text, reply, "said")
                    refine.note_chat(a, n, later=fmt)
                    return {"kind": "said", "reply": reply, "n": n, "later": fmt}
                empty = _nothing_to_zip(s, a, fmt, cur)
                if empty:
                    n = a.add_chat(text, empty, "said")
                    return {"kind": "said", "reply": empty, "n": n}
                n = a.add_chat(text, "", "file", fmt=fmt)
                refine.note_chat(a, n, v=cur)
                offer = _download_offer(sid, aid, a, fmt, cur)
                return {"kind": "file", "fmt": fmt, "n": n, "download": offer, "reply": offer["reply"]}
            if open_ and not narrowing and plan.route == "answer" and _THOSE_EMAILS.fullmatch(text) and \
                    (a.get("answer") or {}).get("agent"):
                # "show me those emails" under a table the AI wrote: the emails its rows and words cite, no AI
                return _those_emails(a, text)
            by = refine.parse_count_by(text, _columns(a, cur)) if open_ and not narrowing else None
            if by is not None:
                # "how many placements by client", "count them by vendor": the rows shown now, counted by that
                # column here, exactly, with no AI
                reply = table.count_by_text(a, cur or a.current_v(), by["col"], noun=_ROW_NOUNS.get(plan.route),
                                            period=by["period"])
                n = a.add_chat(text, reply, "said")
                return {"kind": "said", "reply": reply, "n": n}
            if open_ and not ai_first:
                if plan.route == "answer" and askjob.wants_more(text):
                    # "read more", "read the rest": the next most relevant conversations, merged into this answer
                    return _read_more(sid, aid, a, text=text)
                if plan.route != "answer" and _HOW_MANY.fullmatch(text):
                    # "how many?", "how many are there?": the rows shown now, counted here with no AI
                    v = cur or a.current_v()
                    n_rows = rows_now(a, v)
                    if n_rows is not None:
                        noun = {"mails": ("email", "emails"), "directory": ("person", "people"),
                                "files": ("attachment", "attachments")}.get(
                            plan.route, ("row", "rows"))
                        reply = (f"{n_rows:,} {noun[0] if n_rows == 1 else noun[1]} in this list now"
                                 + (", so far: the question is still being answered." if narrowing else "."))
                        n = a.add_chat(text, reply, "said")
                        return {"kind": "said", "reply": reply, "n": n}
            static = askstore.is_static(a, plan)
            # "include offers" adds to the filters of the version shown, not to the plan's first ones
            filters = table.effective_filters(a, cur) if not static else None
            companies = table.company_names(a) if not static else None
            ops = None if ai_first else \
                refine.parse_local(text, _columns(a, cur), plan, filters=filters, companies=companies)
            if ops is None and open_ and not ai_first and plan.route != "answer" and _AS_LIST.search(text) \
                    and not narrowing:
                hidden = [str(c.get("label") or "").split("(")[0].strip().casefold()
                          for c in _columns(a, cur) if c.get("hidden")]
                if not any(h and re.search(r"\b" + re.escape(h) + r"s?\b", text.casefold()) for h in hidden):
                    v = cur or a.current_v()
                    n_rows = rows_now(a, v) or 0
                    noun = {"mails": ("email", "emails"), "directory": ("person", "people"),
                            "files": ("attachment", "attachments")}.get(plan.route, ("row", "rows"))
                    reply = (f"Here {'is the' if n_rows == 1 else 'are all'} {n_rows:,} "
                             f"{noun[0] if n_rows == 1 else noun[1]}, numbered.")
                    n = a.add_chat(text, reply, "done")
                    return {"kind": "said", "reply": reply, "n": n}
            if ops and all(o.get("op") == "read_more" for o in ops):
                # "read more" with nothing left to read: said so, never "Done: Reading 50 more conversations."
                nothing = _nothing_more(a, plan, static)
                if nothing:
                    n = a.add_chat(text, nothing, "said")
                    return {"kind": "said", "reply": nothing, "n": n}
            # "and in 2023?", "emails from her", "what about selma?": it leans on this answer
            leans = bool(_LEANS.match(text) or _BACK_REFERENCE.search(text))
            # "emails from anyone but rhea", "emails sent to me or selma": a whole question for emails that leans
            # on nothing above. Asked as typed (PLAN reads what the rules do not), never merged into this list.
            alone = ops is None and open_ and not ai_first and not leans and askplan._mail_reading(text) is not None
            # "for selma@larkspurtech.test", "with selma@larkspurtech.test please": this list for (or with)
            # someone else. Read alone it is her timeline (every date, every email): never taken for that.
            cued = ops is None and open_ and not ai_first and _cued_address(text)
            # after a table or a list of people too: this answer for (or with) someone else, read with it
            to_ai = cued and plan.route != "mails"
            if ops is None and open_ and not ai_first and plan.route == "mails" and not alone and \
                    not _stands_alone(text) and \
                    (leans or cued or not _own_question(text)):
                # "and in 2023?", "what about Selma?", "and the ones she sent us?": this list, changed. Never "the
                # other ones" or "emails with other people" (read as emails that mention "other"): the AI below
                merged = None if askchat.NOT_IN_IT.search(text) else \
                    _mail_follow_up(s, text, plan, a.get("mailbox_dates") or {})
                shown = _mails_shown(a, cur) if merged is not None else None
                if merged is not None and shown is not None:
                    # the list shown was changed ("only those with attachments", "remove the ones from x@y"):
                    # "how many of those are from 2024" counts the emails shown, never the list the question
                    # alone makes; another list ("and in 2023?") is for the AI, with the list
                    merged = merged if shown != "cut" and askplan.follow_up_narrows(text) else None
                if merged is not None:
                    return _new_question(a, text, askplan.mails_question(merged), plan=merged,
                                         within=shown if isinstance(shown, list) else None)
                # "and the ones she replied to?", "for selma@larkspurtech.test": more than the rules read, about
                # this list: the AI reads it with the list (and says when it is another question), never asked alone
                to_ai = leans or cued
            if ops is None and open_ and static and not ai_first:
                # "only vendors": what someone is, never a word to look for in the rows. A role column filters it;
                # with none, the AI reads it below (parse_mention never takes a role word)
                role = refine.parse_role(text, _columns(a, cur))
                if role:
                    ops = [role]
            if ops is None and open_ and static and not ai_first:
                # "only people from bluepeak", "remove ben": the rows of this list that mention it (as a whole
                # word); when no row does, the AI reads the message below
                want = refine.parse_mention(text)
                if want and table.mentions(a, cur, want["value"]):
                    ops = [{"op": "filter_rows", "column": table.ANY_COLUMN, **want}]
            if ops is None and open_ and not ai_first and not to_ai and \
                    (alone or _own_question(text) or _who_is(s, text)):
                # a question of its own ("everyone", "and emails to selma?", "who is selma?"): asked as typed,
                # never glued to this one, whose words would then decide the new answer
                return _new_question(a, text, text)
            if ops is None and open_ and _waits_for_start(a):
                # the question waits for Start before its first read (its cost is shown, nothing was read): a
                # message now is a question of its own, asked at once with its own estimate ("only the ones in
                # 2024" with this question, "who sent the most emails?" as typed); this one keeps waiting. Never
                # a change queued behind a read that has not started: it was never made ("Working on it…" for good)
                own = _own_question(text) or askchat.asks_alone(text)
                return _new_question(a, text, text if own else
                                     askchat.with_context(text, str(a.get("request") or "")))
            if ops is None:          # not a change the program understands by itself: one AI request
                # a list of people or emails: the AI changes it, or says which new question the message is
                ai_list = open_ and (plan.route in askstore.STATIC_KINDS or ai_first)
                if _no_ai(a, plan) and not ai_list:
                    if open_:
                        # "how many emails was that?" after a written answer: written out with the question
                        # before it, which only the AI reads (askchat.glued)
                        return _new_question(a, text, askchat.with_context(text, a.get("request") or ""))
                    raise SessionError(NOT_UNDERSTOOD, 400, "not_understood")
                not_while_narrowing()
                _ai_ready()
                _can_queue(a, sid, aid, refine_task=True)
                task_id = a.add_task("refine", [], [], {"text": text, "base_v": cur}, -100)
                a.add_chat(text, "", "working", task_id=task_id)
            elif not ops:
                not_while_narrowing()
                v, reply = _typed_undo(a, cur)
                if reply in (NOTHING_TO_UNDO, BEFORE_NARROWED):
                    # nothing changed: a reply, never kept as a change ("Now 103 rows", "The changed answer")
                    a.add_chat(text, reply, "said", rows=rows_now(a, v))
                    return {"kind": "undo", "v": v, "reply": reply}
                _note_counts(sid, aid, a, v)
                a.add_chat(text, reply, "done", rows=rows_now(a, v))
                return {"kind": "undo", "v": v, "reply": reply}
            else:
                not_while_narrowing()
                result, tasks = _apply_ops(a, cur, ops, queue_check=lambda: _can_queue(a, sid, aid))
                if not tasks:
                    _note_counts(sid, aid, a, result["v"])
                label = str(result.get("label") or "").rstrip(".")
                a.add_chat(text, f"Done: {label}." if label else "Done.", "done", rows=rows_now(a, result["v"]))
                result = {"kind": "local", **result}
                return _enqueue_after(sid, aid, result) if tasks else result
        try:
            manager.enqueue_ask(sid, aid)
        except SessionError as e:
            # Refused after all (the queue filled meanwhile): the typed change is not kept for later.
            with _ask_lock(aid), _ask_store(sid, aid) as a:
                a.finish_task(task_id, "failed", "not queued")
                a.finish_chat(task_id, str(e), "error")
            raise
        return {"kind": "queued", "reply": "Working on it…"}

    return await run_in_threadpool(work)


# a message that starts by leaning on the answer above it ("and from ben", "now selma", "only march")
_LEANS = re.compile(r"(?i)\s*(?:and|also|plus|but|or|now|then|only|just|same|instead|what\s+about|how\s+about)\b")
# "how many did she send", "how many emails was that?" (not "emails that mention the invoice": askchat)
_BACK_REFERENCE = askchat.BACK_REFERENCE
# "who is selma?", "and who's Ben Achterberg", "tell me about bluepeak": a question about someone, not a change
_WHO_IS = re.compile(r"(?is)^\s*(?:(?:and|but|also|so|ok(?:ay)?|now|then)\b[\s,]*)?(?:who\s+(?:is|are|was|were)|"
                     r"who'?s|tell\s+me\s+(?:more\s+)?about|what\s+do\s+(?:we|you|i)\s+know\s+about)\s+(?P<who>\S.*)$")
# "who is the client?", "who was the latest?", "who are the top 5?": not someone named, but one of the answer
# above (or of its rows), which the AI reads with it
_NOT_SOMEONE = re.compile(r"(?i)^(?:the|a|an|this|that|these|those|our|my|your|their|his|her|its|any|some|each|every|"
                          r"all|one|ones|other|others|another|top|latest|last|first|most|least|newest|oldest|"
                          r"earliest|recent|next|previous|main|best|biggest|same)\b|^\d")


# "for x@y", "with x@y please": an address after a word that sets whom a list of emails is for
_CUES = frozenset("for with to from by".split())
_POLITE = frozenset("please pls kindly thanks thank you".split())


def _cued_address(text: str) -> bool:
    """Only an address after for, with, to, from or by (and a "please"): "for selma@larkspurtech.test", "please
    with selma@larkspurtech.test". Not "about x@y", "info for x@y" or "who is x@y" (about the person)."""
    addresses = askplan.emails_in(text)
    if len(addresses) != 1:
        return False
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", re.sub(re.escape(addresses[0]), " ", text, flags=re.I))]
    words = [w for w in words if w not in _POLITE]
    return len(words) == 1 and words[0] in _CUES


def _waits_for_start(a: askstore.AskStore) -> bool:
    """A question waiting for Start before it has read anything (askjob.wait_for_start: a big read, or In depth),
    not one whose typed change found more to read (widen: its answer is there, and changes go to it)."""
    est = a.get("estimate")
    return bool(a.get("stopped")) and not a.get("confirmed") and isinstance(est, dict) and not est.get("widen")


STARTED = "Started reading. The answer shows under your question above once it is read."
NOT_STARTED = "Nothing was read, and nothing is sent until you press Start reading on the card above."
# What may be typed at a Start card to say yes (or no): these words only, and one of them says it. "ok, and what
# about 2023" or "ok so who sent the most" holds other words: a question of its own (r4-fixed-a-3).
_YES = frozenset("yes yeah yep yup ya ok okay k sure go start proceed continue read confirm confirmed approve "
                 "approved alright do".split())
# "ok" and "alright" say yes alone ("ok", "ok, start"), but beside thanks only take note ("ok thanks", "ok cool")
_WEAK_YES = frozenset("ok okay k alright".split())
_NO = frozenset("no nope nah cancel stop dont wait later not never forget leave skip hold nevermind".split())
# a thank-you or "got it" alone: never Start (it is paid for), never a question of its own (r5-fixed-a-9)
_ACK = frozenset("thanks thank thx ty cool got see great nice noted understood gotcha".split())
_AROUND_YES = frozenset("please pls plz ahead it reading now thanks thank you lets let us that the them all emails "
                        "conversations on just then fine good sounds right sir go do not never mind and this i ill "
                        "will yet be maybe actually sorry for at the moment today need thats too many much expensive "
                        "costly big long".split())
# "yes thats too many", "too expensive", "ok let it be": not to start
_NO_PHRASE = re.compile(r"\btoo\s+(?:many|much|expensive|costly|big|long)\b|\blet\s+it\s+be\b")


def _said_at_start(text: str) -> str | None:
    """ "yes": a message that only says to start ("yes go ahead", "start", "ok", "yes please", "start reading");
    "no": one that only says not to ("no", "cancel", "not now", "ok forget it", "not yet"), or only takes note
    ("thanks", "ok thanks", "ok got it": the card's own line answers it, nothing starts and no question is asked);
    None: anything else (a question of its own)."""
    said = re.sub(r"\bno\s+(?:problem|worries)\b|\bwhy\s+not\b", lambda m: " go " if "why" in m.group(0) else " noted ",
                  text.lower().replace("'", "").replace("\u2019", ""))
    words = re.findall(r"[a-z]+|\d+", said)
    if not words or len(words) > 8 or any(w not in _YES and w not in _NO and w not in _AROUND_YES and w not in _ACK
                                          for w in words):
        return None
    if any(w in _NO for w in words) or _NO_PHRASE.search(" ".join(words)):
        return "no"
    if any(w in _YES and w not in _WEAK_YES for w in words):
        return "yes"
    if any(w in _ACK for w in words):
        return "no"
    return "yes" if any(w in _YES for w in words) else None


# a yes that says to start, not only "ok", "sure" or "ok I read it" (after another answer those are a reply to it)
_START_WORD = re.compile(r"(?i)\b(?:yes|yeah|yep|yup|go|start|proceed|continue|confirm|confirmed|approve|approved)\b")


def _says_start(text: str) -> bool:
    """ "yes go ahead", "start reading", "proceed": a message that only says to start a read."""
    return _said_at_start(text) == "yes" and bool(_START_WORD.search(text))


def _newest_waiting(sid: str, aid: str) -> tuple[str, str] | None:
    """(id, question) of the newest other question of this file whose read waits for Start (its card shown), or
    None. Read only: no other ask's lock is taken (its Start, sessions.continue_ask, needs none)."""
    try:
        listed = manager.list_asks(sid)
    except SessionError:
        return None
    for item in listed:                         # the newest first
        bid = item.get("id")
        if not isinstance(bid, str) or bid == aid or item.get("state") != "partial":
            continue
        try:
            with _ask_store(sid, bid) as b:
                if _start_card(b):
                    asked = " ".join(str(item.get("shown") or item.get("request") or "").split())
                    return bid, (asked[:120].rsplit(" ", 1)[0] + "…" if len(asked) > 120 else asked)
        except (SessionError, OSError, sqlite3.Error):
            continue
    return None


def _start_card(a: askstore.AskStore) -> bool:
    """A Start card is shown: a read waits for Start (before the first read, or one a typed change added)."""
    return bool(a.get("stopped")) and not a.get("confirmed") and isinstance(a.get("estimate"), dict)


def _own_question(text: str) -> bool:
    """A chat message that is a question of its own ("everyone in this mailbox", "emails to x@y"), not one
    that leans on the answer above it ("how many did she send", "emails from ben about it": she and it are of
    that answer, even when someone is named)."""
    if _BACK_REFERENCE.search(text):
        return False
    return askplan.quick_route(text) is not None


def _who_is(s: Session, text: str) -> bool:
    """A question about someone named in it: "who is selma?", "tell me about rhea@bluepeak.test". Not "who is
    she?" or "who is the client?" (of the answer above), nor a name no one in this mailbox has: those go to the
    AI with the answer they lean on."""
    m = _WHO_IS.match(text)
    if not m or _BACK_REFERENCE.search(text):
        return False
    who = m.group("who").strip(" \t?.!,;:\"'“”‘’")
    if not who or _NOT_SOMEONE.match(who):
        return False
    addresses = askplan.emails_in(who)
    if addresses:
        return len(addresses) == 1 and who.lower() == addresses[0]
    try:
        with _db(s) as conn:
            # "who is bench?": only a word of longer names (is_known gives None), which the AI tells apart
            return indexdb.has_index(conn) and mails.is_known(conn, who) is True
    except (SessionError, sqlite3.Error, OSError):
        return False            # cannot tell: the AI reads it with the answer above


def _typed_undo(a: askstore.AskStore, cur: int) -> tuple[int, str]:
    """A typed "undo": back one change, never below the answer as the question found it (its own narrowing,
    "everyone except acmetalent", is part of that answer). Returns (version shown now, the reply)."""
    found_v = _found_v(a)
    if cur == found_v:
        return cur, NOTHING_TO_UNDO
    chain = [int(x["v"]) for x in a.chain(cur)]
    if found_v in chain or len(chain) > 1:
        return table.undo(a), "Undone."
    return cur, BEFORE_NARROWED          # the whole list (the table's own Undo went back past the narrowing)


def _stands_alone(text: str) -> bool:
    """A message that is never a change to a list of emails: a question for everyone ("now everyone in this
    mailbox") or about someone ("who is selma?"; "who is she?" goes to the AI)."""
    if _WHO_IS.match(text):
        return True
    plan = askplan.quick_route(text)
    return plan is not None and plan.route == "directory"


def _mail_follow_up(s: Session, text: str, plan, stats: dict):
    """mails_follow_up, with the mailbox's people to tell a name ("and ben?") from a word ("with invoice")."""
    try:
        with _db(s) as conn:
            if indexdb.has_index(conn):
                return askplan.mails_follow_up(text, plan, stats=stats, known=lambda n: mails.is_known(conn, n))
    except (SessionError, sqlite3.Error, OSError):
        pass
    return askplan.mails_follow_up(text, plan, stats=stats)


def _mails_shown(a: askstore.AskStore, v: int) -> list[int] | str | None:
    """The emails (ids) a list of emails shows in version v when they are not all the emails its question
    gave (a row filtered out or deleted, or a list itself made of the emails shown in another); None when they
    are, "cut" when the list holds only the newest of more emails than it keeps (the rest are not known here)."""
    try:
        rows = a.rows()
        keys = {r.row_id: r.row_key for r in rows}
        shown = []
        for row in table._composed(a, v)["answer"]:
            key = keys.get(row.get("id")) or ""
            if not key.startswith("mail:"):
                return None
            shown.append(int(key[5:]))
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        return None
    within = a.get("within_items")
    if within is None and len(set(shown)) == len(rows):
        return None
    count = int((a.get("answer") or {}).get("count") or 0)
    return "cut" if count > len(rows) else sorted(set(shown))


def _agent_words(a: askstore.AskStore, plan) -> bool:
    """An answer in words the AI looked up itself (askagent), with no table of its own shown."""
    ans = a.get("answer")
    return plan is not None and plan.route == "answer" and isinstance(ans, dict) and bool(ans.get("agent")) and \
        not ans.get("table")


def _reworks_lookup(a: askstore.AskStore, text: str) -> bool:
    """ "put that in a table", "shorter", "as bullet points" typed after an answer the AI looked up: that answer in
    another shape, looked up again with it (route "answer", no PLAN call), never planned into a table of its own
    over every matching conversation (owner-4)."""
    ans = a.get("answer")
    return isinstance(ans, dict) and bool(ans.get("agent")) and askchat.reworks(text)


def _agent_running(a: askstore.AskStore, plan) -> bool:
    """A question the AI is still looking up itself (askagent): no answer yet. What it will cite is not known, and
    the emails kept with it are never a table to change."""
    if plan is None or plan.route != "answer" or a.get("answer") is not None:
        return False
    agent = a.get("agent")
    if agent is not None:           # decided when it first answered (askjob.uses_agent)
        return bool(agent)
    return bool(config.ASK_AGENT) and a.get("depth") != "deep" and a.get("searched") is None


# "undo" after an answer in words: it has no change to undo (as refine.parse_local reads the word)
_UNDO = re.compile(r"(?i)\s*(?:undo(?:\s+(?:that|it|the\s+last\s+change|last\s+change))?|go\s+back)\s*[.!]*\s*")
# What only the answer above gives a meaning to, besides leaning words (askchat.leans): "the second one", "as a
# table", "read more", "shorter", "remove …"
_ON_THE_ANSWER = re.compile(
    r"(?i)\b(?:first|second|third|fourth|fifth|last|\d{1,2}(?:st|nd|rd|th))\s+(?:one|row|item|email|line|point|"
    r"person|name|entry)s?\b|\b(?:as|in|into)\s+(?:a\s+|one\s+)?(?:table|list|bullets?|chart|graph|summary)\b|"
    r"\bread\s+(?:more|the\s+rest)\b|\bmore\s+details?\b|\b(?:shorter|longer|simpler|briefly)\b|"
    r"^\s*(?:please\s+)?(?:remove|delete|drop|hide|sort|rename|add\s+(?:a\s+)?(?:column|row))\b")


def _agent_follow_up(a: askstore.AskStore, text: str) -> dict:
    """A message after an answer in words the AI looked up: the next question, looked up the same way with this
    answer given to it (askjob.earlier). One that leans on it ("put it in a table", "show me those emails", "and
    their rates?", "remove the second one") is that question again with the message, looked up again (route
    "answer"), never planned alone: alone, "put it in a table" read every conversation into a table of its own
    and "show me those emails" listed every email. One of its own ("emails from Ravi in 2024") is asked as typed."""
    if _UNDO.fullmatch(text):
        n = a.add_chat(text, NOTHING_TO_UNDO, "said")
        return {"kind": "said", "reply": NOTHING_TO_UNDO, "n": n}
    if _THOSE_EMAILS.fullmatch(text):
        return _those_emails(a, text)
    if _own_question(text) or not (askchat.leans(text) or _ON_THE_ANSWER.search(text)):
        return _new_question(a, text, text)
    question = askchat.with_context(text, str(a.get("request") or ""))
    plan = askplan.answer_plan(question)
    plan.extra_terms = askchat.search_terms(question, plan.extra_terms)
    return _new_question(a, text, question, plan=plan)


# "show me those emails", "list them", "open the sources": the emails the answer above cites
_THOSE_EMAILS = re.compile(
    r"(?i)\s*(?:(?:ok(?:ay)?|so|and|now)[\s,]+)?(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
    r"(?:show|list|open|give|display|pull\s+up|bring\s+up|let\s+me\s+see)(?:\s+(?:me|us))?\s+"
    r"(?:(?:all\s+)?(?:of\s+)?(?:those|these|the|its|your|that|them)(?:\s+(?:cited|quoted|source|sources|same))?"
    r"(?:\s+(?:e-?mails?|messages?|sources?|ones))?|them)(?:\s+(?:please|pls|again))?\s*[.!?]*\s*")
NO_EMAILS_CITED = "This answer cites no emails, so there are none to show."


def _those_emails(a: askstore.AskStore, text: str) -> dict:
    """ "show me those emails" after an answer in words: a list of exactly the emails it cites (or the ones it
    lists or counts), built from this answer's own rows with no AI; never every email a search matches."""
    answer = a.get("answer") if isinstance(a.get("answer"), dict) else {}
    try:
        rows = table.materialize(a, a.current_v(), "answer", limit=MAX_DOWNLOAD_ROWS)["rows"]
    except Exception:
        rows = []
    ids = _answer_items(a, rows)
    if not ids:
        n = a.add_chat(text, NO_EMAILS_CITED, "said")
        return {"kind": "said", "reply": NO_EMAILS_CITED, "n": n}
    request = " ".join(str(a.get("shown") or a.get("request") or "").split())
    if len(request) > 300:
        request = request[:300].rsplit(" ", 1)[0] + "…"
    listed = bool(answer.get("listed"))
    question = f"The {len(ids):,} email{'' if len(ids) == 1 else 's'} the answer to “{request}” " \
               f"{'lists' if listed else 'cites'}"
    # its own headline, never the note of a list changed in the chat ("Only the emails shown … were counted"):
    # the emails an answer in words counted ("52 emails: the ones the answer it was asked after counted.")
    count = answer.get("count")
    counted = listed and bool(answer.get("own_text")) and isinstance(count, int) and count == len(ids) and \
        re.search(rf"(?<![\d,.]){count:,}(?![\d,])|(?<![\d,.]){count}(?![\d,])", str(answer.get("text") or ""))
    plan = askplan.mails_plan(None, source=askjob.COUNTED_SOURCE if counted else
                              askjob.LISTED_SOURCE if listed else askjob.CITED_SOURCE)
    return _new_question(a, text, question, plan=plan, within=sorted(ids))


def _new_question(a: askstore.AskStore, text: str, question: str, plan=None, within: list[int] | None = None) -> dict:
    """A chat message that is another question: kept in this answer's chat, for the browser to ask. plan: the
    list of emails it was read as, which the new question is built from (no reading again, no AI). within: only
    these emails (the ones of the changed list shown)."""
    n = a.add_chat(text, question[:1000], "new", plan=plan, within=within)
    return {"kind": "new", "n": n, "question": question[:1000]}


ASKED_NEW = "Asked as a new question."
ALL_READ = "All {n} matching conversations were read already: there is nothing more to read for this answer."
NOTHING_MORE_LIST = "There is nothing more to read: this list has every {what} already."
_LIST_HAS = {"directory": "person and company found in this mailbox", "mails": "email that matches your question",
             "files": "attachment that matches your question"}


def _nothing_more(a: askstore.AskStore, plan, static: bool) -> str | None:
    """Why a typed "read more" reads nothing: a list made without the AI has everything already, and a table
    whose matching conversations were all taken for reading has none left. None: there is more to read."""
    if static:
        route = plan.route if plan is not None and plan.route in _LIST_HAS else str(a.get("kind") or "")
        return NOTHING_MORE_LIST.format(what=_LIST_HAS.get(route, "row found for your question"))
    rc = a.ranked_counts()
    if rc["over_cap"]:
        return None
    if not rc["all"]:
        return "No conversations matched this question, so there is nothing more to read."
    if rc["all"] == 1:
        return "The one matching conversation was read already: there is nothing more to read."
    return ALL_READ.format(n=f"{rc['all']:,}").replace(" for this answer.", ".")


def _download_offer(sid: str, aid: str, a: askstore.AskStore, fmt: str, v: int) -> dict:
    """The one file a message asked for ("make it a pdf"), for the page to start at once: its format, its
    address (the page adds its time zone as &tz=) and the answer it is of (its question and version)."""
    question = str(a.get("shown") or a.get("request") or "").strip()
    name = DOWNLOAD_NAMES.get(fmt, "a file")
    offer = {"format": fmt, "url": f"/api/sessions/{sid}/asks/{aid}/download?format={fmt}&v={v}&tab=answer",
             "ask": aid, "v": v, "of": question[:200]}
    try:
        counts = table.counts(a, v)
        too_many = sum(int(counts.get(k) or 0) for k in ("answer", "review", "outside")) > MAX_DOWNLOAD_ROWS
    except Exception:
        too_many = False
    if too_many:
        offer.update(url=None, too_many=True)
        offer["reply"] = (f"The answer to “{question[:120]}” has more than {MAX_DOWNLOAD_ROWS:,} rows, too many for "
                          "one file. Narrow it first, for example to one year or one client.")
    else:
        offer["reply"] = f"Here is the answer to “{question[:120]}” as {name}."
    return offer


def _answer_more(a: askstore.AskStore) -> dict:
    """A written answer's reading: matching conversations, those read, and how many are left (read_more)."""
    info = askjob.answer_reading(a)     # In depth: a conversation is read once every part of it is
    total = int(a.get("answer_total") or 0) and info["total"]
    read = info["read"]
    return {"total": total, "read": read, "read_more": max(0, total - read) if total else 0}


def _read_more(sid: str, aid: str, a: askstore.AskStore, *, text: str | None) -> dict:
    """The next most relevant conversations of a written answer, merged into it by the ask's child. text: the
    chat message that asked for it (None from the API). The caller holds the ask's lock."""
    more = _answer_more(a)
    if not more["read_more"]:
        reply = ALL_READ.format(n=more["total"] or more["read"])
        n = a.add_chat(text, reply, "said") if text else None
        return {"kind": "said", "reply": reply, "n": n, "read_more": 0}
    _ai_ready()
    _can_queue(a, sid, aid, refine_task=True)
    if a.tasks(status="pending", kinds=("read_more",)) or a.tasks(status="running", kinds=("read_more",)):
        raise SessionError(STILL_WORKING, 409, "busy")
    task_id = a.add_task("read_more", [], [], {"answer": True}, -100)
    if text:
        a.add_chat(text, "", "working", task_id=task_id)
    try:
        manager.enqueue_ask(sid, aid)
    except SessionError as e:
        a.finish_task(task_id, "failed", "not queued")
        if text:
            a.finish_chat(task_id, str(e), "error")
        raise
    return {"kind": "queued", "reply": "Working on it…", "read_more": more["read_more"]}


def _chat_view(a: askstore.AskStore, chat: list[dict], sid: str, aid: str) -> list[dict]:
    """The chat with each turn's own facts: "note" (a message asked as a new question says so), "ai_sent" (what
    went to the AI for it, dated: {"sent_rows", "columns", "at"}) and, for a file, "download" (the one file)."""
    notes = refine.chat_notes(a)
    out = []
    for e in chat:
        e = dict(e)
        facts = notes.get(str(e.get("n"))) or {}
        if facts.get("asked_new") and e.get("state") in ("new", "asked"):
            e["note"] = ASKED_NEW
        if isinstance(facts.get("ai_sent"), dict):
            e["ai_sent"] = facts["ai_sent"]
        if facts.get("later") in askchat.FORMATS and e.get("state") == "said":
            e["later"] = facts["later"]     # "as excel" typed before the answer was read: it downloads once it is
        if e.get("state") == "file" and e.get("fmt"):
            v = int(facts.get("v") or a.current_v())
            offer = _download_offer(sid, aid, a, e["fmt"], v)
            e["download"] = {k: x for k, x in offer.items() if k != "reply"}
        out.append(e)
    return out


@app.post("/api/sessions/{sid}/asks/{aid}/read-more")
async def ask_read_more(request: Request, sid: str, aid: str):
    """A written answer: read the next most relevant conversations and merge them into it."""
    _ask_session(request, sid)
    base_v = _int_arg(await _json(request), "base_v")

    def work() -> dict:
        with _ask_lock(aid), _ask_store(sid, aid) as a:
            _check_base(a, base_v)
            plan = _plan_of(a)
            if plan is None or plan.route != "answer" or a.get("answer") is None:
                raise SessionError("Only a finished answer in words can read more conversations.", 400, "bad_request")
            return _read_more(sid, aid, a, text=None)

    return await run_in_threadpool(work)


@app.post("/api/sessions/{sid}/asks/{aid}/undo")
async def ask_undo(request: Request, sid: str, aid: str):
    _ask_session(request, sid)
    base_v = _int_arg(await _json(request), "base_v")

    def work() -> dict:
        with _ask_lock(aid), _ask_store(sid, aid) as a:
            _check_base(a, base_v)
            v = table.undo(a)
            _note_counts(sid, aid, a, v)
            return {"v": v}

    return await run_in_threadpool(work)


@app.post("/api/sessions/{sid}/asks/{aid}/stop")
async def ask_stop(request: Request, sid: str, aid: str):
    _ask_session(request, sid)
    await _json(request)
    return {"state": await run_in_threadpool(manager.stop_ask, sid, aid)}


@app.post("/api/sessions/{sid}/asks/{aid}/continue")
async def ask_continue(request: Request, sid: str, aid: str):
    _ask_session(request, sid)
    await _json(request)

    return {"state": await run_in_threadpool(manager.continue_ask, sid, aid)}


def _answer_items(a: askstore.AskStore, rows: list[dict], v: int | None = None) -> list[int]:
    """The emails behind an answer: its written points' sources (the answer as it is now: an older version's
    rows only), then its rows', in order, each once."""
    seen: dict[int, None] = {}
    answer = (a.get("answer") or {}) if v is None or v == a.current_v() else {}
    for part in answer.get("parts") or [] if isinstance(answer, dict) else []:
        for src in (part.get("src") or []) if isinstance(part, dict) else []:
            if isinstance(src, dict) and isinstance(src.get("item_id"), int):
                seen.setdefault(src["item_id"], None)
    if isinstance(answer, dict) and answer.get("agent"):
        # an answer the AI looked up: the emails its words cite ([1] [2]), then its rows'
        for iid in answer.get("items") or []:
            if isinstance(iid, int) and not isinstance(iid, bool):
                seen.setdefault(iid, None)
    # a table's cells name the facts they were read from: the emails those facts came in, in the rows' order
    fact_ids: list[int] = []
    for r in rows:
        for cell in (r.get("cells") or {}).values():
            for src in (cell or {}).get("src") or [] if isinstance(cell, dict) else []:
                if isinstance(src, dict) and isinstance(src.get("fact_id"), int):
                    fact_ids.append(src["fact_id"])
                elif isinstance(src, dict) and isinstance(src.get("item_id"), int):
                    fact_ids.append(-1 - src["item_id"])          # an email named directly, kept in its place
    item_of = {f.fact_id: f.item_id for f in a.facts(ids=[i for i in fact_ids if i >= 0])} if \
        any(i >= 0 for i in fact_ids) else {}
    for key in fact_ids:
        iid = item_of.get(key) if key >= 0 else -1 - key
        if isinstance(iid, int):
            seen.setdefault(iid, None)
    return list(seen)


_ZIP_COUNTS: dict[tuple, dict] = {}
_ZIP_COUNTS_LOCK = threading.Lock()
NO_EMAILS_TO_ZIP = "This answer cites no emails, so there is nothing to zip."
NO_FILES_TO_ZIP = "The emails behind this answer have no attachments, so there is nothing to zip."


def _zip_counts(s: Session, a: askstore.AskStore, v: int) -> dict:
    """{"emails", "attachments"}: what the answer's two zips would hold (0: nothing to zip, so they are not
    offered). Counted once for a version as it is (rows_rev), never at every look while it is read."""
    key = (str(getattr(s, "id", "")), str(getattr(a, "dir", "")), int(v), int(a.get("rows_rev") or 0))
    with _ZIP_COUNTS_LOCK:
        if key in _ZIP_COUNTS:
            return dict(_ZIP_COUNTS[key])
    rows = table.materialize(a, v, "answer", limit=MAX_DOWNLOAD_ROWS)["rows"]
    items = _answer_items(a, rows, v)
    plan = a.plan()
    if plan is not None and plan.route == "files":
        atts = len(files.atts_of(rows)) - len(files.missing_of(rows))
    elif items:
        atts = 0
        with _db(s) as db:
            for i in range(0, len(items), 500):
                chunk = items[i:i + 500]
                atts += int(db.execute(
                    f"SELECT COUNT(*) FROM attachments WHERE inline = 0 AND item_id IN ({','.join('?' * len(chunk))}) "
                    "AND (embedded_item_id IS NOT NULL OR coalesce(blob, '') <> '')", chunk).fetchone()[0])
    else:
        atts = 0
    out = {"emails": len(items), "attachments": max(0, atts)}
    with _ZIP_COUNTS_LOCK:
        if len(_ZIP_COUNTS) > 256:
            _ZIP_COUNTS.clear()
        _ZIP_COUNTS[key] = out
    return dict(out)


def _zips_offered(s: Session, a: askstore.AskStore, v: int) -> dict | None:
    """{"emails": n, "attachments": n} for the page's zip buttons; None when it cannot be told (all are shown)."""
    try:
        return _zip_counts(s, a, v)
    except Exception as e:
        log.info("zip counts unavailable: %s", type(e).__name__)
        return None


def _nothing_to_zip(s: Session | None, a: askstore.AskStore, fmt: str, v: int) -> str | None:
    """Why a zip asked for in the chat ("as a zip") would hold nothing, said at once instead of a file that fails
    to download; None when it holds something (or cannot be counted here: the download says so then)."""
    if fmt not in ZIPS or s is None:
        return None
    try:
        counts = _zip_counts(s, a, v or a.current_v())
    except Exception:
        return None
    if fmt == "emails" and not counts["emails"]:
        return NO_EMAILS_TO_ZIP
    if fmt == "attachments" and not counts["attachments"]:
        return NO_EMAILS_TO_ZIP if not counts["emails"] else NO_FILES_TO_ZIP
    return None


def _zip_name(used: set[str], name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    unique, n = name, 2
    while unique.lower() in used:
        unique = f"{stem} ({n}).{ext}" if dot else f"{name} ({n})"
        n += 1
    used.add(unique.lower())
    return unique


def _index_csv(header: list[str], lines: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([export.csv_cell(x) for x in header])
    for line in lines:
        w.writerow([export.csv_cell(x) for x in line])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _room_for(size: int) -> bool:
    """On the office site, is there room to write this many more bytes and still keep the disk's reserve?"""
    if config.MODE != "server":
        return True
    return manager.free_bytes() - size >= int(config.DISK_RESERVE_GB * config.GB)


def _ask_zip(s: Session, what: str, items: list[int], atts: list[int] | None,
             missing: list[str] | None = None) -> Path:
    """A zip of an answer's emails (.eml, or .ics/.vcf for calendar items and contacts) or of their attachments
    (atts: exactly these, for a list of attachments; missing: the names of the listed files that are not stored
    in the mailbox), with _index.csv saying which email each file came from, and _left-out.txt naming whatever
    is not in it. Written to a temporary file in the session folder."""
    tmp = s.dir / f"ask-{what}-{secrets.token_hex(6)}.zip"
    used: set[str] = {"_index.csv", "_left-out.txt"}       # the zip's own files: never a mailbox file's name
    index: list[list] = []
    left: list[str] = [f"{m}: not stored inside the mailbox, so it cannot be downloaded." for m in missing or []]
    added = 0
    total = 0
    try:
        with _db(s) as db, zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            def meta(iid: int):
                return db.execute("SELECT i.date, i.sender_name, i.sender_email, i.to_text, i.subject, f.path "
                                  "FROM items i LEFT JOIN folders f ON f.id = i.folder_id WHERE i.id = ?",
                                  (iid,)).fetchone()
            if what == "emails":
                for n, iid in enumerate(items):
                    if n >= MAX_ZIP_FILES:
                        left.append(f"{len(items) - n:,} more emails: a zip holds at most {MAX_ZIP_FILES:,}.")
                        break
                    try:
                        r = _item_row(db, iid)
                    except SessionError:
                        left.append(f"Email {iid}: no longer in this mailbox.")
                        continue
                    stem = export.safe_name(f"{(r['date'] or '')[:10]} {r['subject'] or 'no subject'}".strip(), 100)
                    if r["item_type"] == "appointment":
                        data, ext = emlbuild.build_ics(r), "ics"
                    elif r["item_type"] == "contact":
                        data, ext = emlbuild.build_vcf(r), "vcf"
                    else:
                        data, ext = emlbuild.build_eml(db, s.dir / "blobs", iid), "eml"
                    label = f"{(r['date'] or '')[:10]} {r['subject'] or '(no subject)'}".strip()
                    if total + len(data) > MAX_ZIP_BYTES:
                        left.append(f"{label}: the zip would be larger than {MAX_ZIP_BYTES // 1024 ** 2:,} MB; "
                                    "download it from the mailbox.")
                        continue
                    if not _room_for(len(data)):
                        left.append(f"{label}: the server is short of disk space; download it from the mailbox.")
                        continue
                    total += len(data)
                    name = _zip_name(used, f"{stem}.{ext}")
                    z.writestr(name, data)
                    m = meta(iid)
                    index.append([name, (m["date"] or "")[:16].replace("T", " ") if m else "",
                                  people_addr(m["sender_name"], m["sender_email"]) if m else "",
                                  (m["to_text"] or "")[:500] if m else "", (m["subject"] or "") if m else "",
                                  (m["path"] or "") if m else ""])
                    added += 1
                header = ["File", "Date", "From", "To", "Subject", "Folder"]
            else:
                if atts is None:
                    rows = []
                    for i in range(0, len(items), 500):
                        chunk = items[i:i + 500]
                        marks = ",".join("?" * len(chunk))
                        rows += db.execute(f"SELECT * FROM attachments WHERE inline = 0 AND item_id IN ({marks})",
                                           chunk).fetchall()
                    order = {iid: k for k, iid in enumerate(items)}
                    rows.sort(key=lambda r: (order.get(r["item_id"], 0), r["position"]))
                else:
                    by_id = {}
                    for i in range(0, len(atts), 500):
                        chunk = atts[i:i + 500]
                        marks = ",".join("?" * len(chunk))
                        for r in db.execute(f"SELECT * FROM attachments WHERE id IN ({marks})", chunk):
                            by_id[r["id"]] = r
                    rows = [by_id[x] for x in atts if x in by_id]
                for r in rows:
                    label = r["filename"] or f"attachment {r['position'] + 1}"
                    if added >= MAX_ZIP_FILES:
                        left.append(f"{label}: a zip holds at most {MAX_ZIP_FILES:,} files.")
                        continue
                    if r["embedded_item_id"]:
                        stem = (r["filename"] or "attached email").rsplit(".", 1)
                        base = stem[0] if len(stem) == 2 and stem[1].lower() in ("msg", "eml") else \
                            (r["filename"] or "attached email")
                        name, data, path = export.safe_name(f"{base}.eml"), \
                            emlbuild.build_eml(db, s.dir / "blobs", r["embedded_item_id"]), None
                        size = len(data)
                    else:
                        path = emlbuild.blob_path(s.dir / "blobs", r["blob"])
                        if path is None:
                            left.append(f"{label}: not stored inside the mailbox, so it cannot be downloaded.")
                            continue
                        name, data, size = export.safe_name(label), None, int(r["size"] or 0)
                    if total + size > MAX_ZIP_BYTES:
                        left.append(f"{label}: the zip would be larger than {MAX_ZIP_BYTES // 1024 ** 2:,} MB; "
                                    "download it from its email.")
                        continue
                    if not _room_for(size):
                        left.append(f"{label}: the server is short of disk space; download it from its email.")
                        continue
                    total += size
                    name = _zip_name(used, name)
                    if data is not None:
                        z.writestr(name, data)
                    else:
                        z.write(path, name)
                    m = meta(r["item_id"])
                    index.append([name, label, (m["date"] or "")[:16].replace("T", " ") if m else "",
                                  people_addr(m["sender_name"], m["sender_email"]) if m else "",
                                  (m["subject"] or "") if m else ""])
                    added += 1
                header = ["File in this zip", "Original name", "Email date", "From", "Email subject"]
            if added:
                z.writestr("_index.csv", _index_csv(header, index))
            if left:
                z.writestr("_left-out.txt", ("Not in this zip:\r\n" + "\r\n".join(left) + "\r\n").encode("utf-8"))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if not added:
        tmp.unlink(missing_ok=True)
        if left:
            raise SessionError("Nothing could be put in the zip: " + left[0], 404, "nothing_to_zip")
        raise SessionError("This answer has no emails to download." if what == "emails" else
                           "The emails behind this answer have no attachments that can be downloaded.", 404,
                           "nothing_to_zip")
    return tmp


def people_addr(name: str | None, email: str | None) -> str:
    name, email = (name or "").strip(), (email or "").strip()
    return f"{name} <{email}>" if name and email and name.lower() != email.lower() else (name or email)


@app.get("/api/sessions/{sid}/asks/{aid}/download")
def ask_download(request: Request, sid: str, aid: str, fmt: str = Query("xlsx", alias="format"), v: int = 0,
                 tab: str = "answer", tz: int = 0):
    s = _ask_session(request, sid)
    if fmt not in DOWNLOADS and fmt != "zip" or tab not in ASK_TABS:
        return _err("Unknown download format.", 400)
    tz = max(-14 * 60, min(14 * 60, tz))
    with _ask_store(sid, aid) as a:
        v = v or a.current_v()
        if a.version(v) is None:
            return _err("This version of the answer no longer exists.", 404)
        if not _has_table(a):
            return _err(NOT_READY, 409, code="not_ready")
        counts = table.counts(a, v)
        if sum(int(counts.get(k) or 0) for k in ("answer", "review", "outside")) > MAX_DOWNLOAD_ROWS:
            return _err(f"This answer has more than {MAX_DOWNLOAD_ROWS:,} rows, too many for one file. Narrow it "
                        "first, for example to one year or one client.", 413, code="too_many_rows")
        if fmt == "zip":
            # "as a zip": the files themselves for a list of attachments, else the emails (as the chat reads it)
            plan = a.plan()
            fmt = "attachments" if plan is not None and plan.route == "files" else "emails"
        if fmt in ZIPS:
            rows = table.materialize(a, v, "answer", limit=MAX_DOWNLOAD_ROWS)["rows"]
            plan = a.plan()
            items = _answer_items(a, rows, v)
            listed = fmt == "attachments" and plan is not None and plan.route == "files"
            atts = files.atts_of(rows) if listed else None
            missing = files.missing_of(rows) if listed else []
            name = askexport.file_name(a, fmt, tz_offset_min=tz)
        elif fmt == "xlsx":
            data = askexport.build_xlsx(a, v, tz_offset_min=tz)
        elif fmt == "pdf":
            data = askexport.build_pdf(a, v, tz_offset_min=tz)
        elif fmt == "docx":
            data = askexport.build_docx(a, v, tz_offset_min=tz)
        elif fmt in askexport.BUILDERS:
            data = askexport.BUILDERS[fmt](a, v, tz_offset_min=tz)
        else:
            data = askexport.build_csv(a, v, tab)
        ctype = DOWNLOADS[fmt]
        if fmt not in ZIPS:
            name = askexport.file_name(a, fmt, tz_offset_min=tz)
    if fmt in ZIPS:
        # read from the mailbox outside the ask's lock: a big zip never holds up the chat
        path = _ask_zip(s, fmt, items, atts, missing)
        return FileResponse(path, media_type="application/zip",
                            headers={"Content-Disposition": _disposition("attachment", name), "Cache-Control": "no-store"},
                            background=BackgroundTask(path.unlink, missing_ok=True))
    return Response(data, media_type=ctype, headers={"Content-Disposition": _disposition("attachment", name),
                                                     "Cache-Control": "no-store"})


@app.delete("/api/sessions/{sid}/asks/{aid}")
async def delete_ask(request: Request, sid: str, aid: str):
    _ask_session(request, sid)
    await run_in_threadpool(manager.delete_ask, sid, aid)
    return Response(status_code=204)

"""The web portal: upload (resumable), status, viewer API, downloads."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
import zipfile
import zlib
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import __version__, config, emlbuild, export, picker, search, store, triage, workfolder
from .sessions import NOT_PST, Session, SessionError, manager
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
    except ValueError:
        return {}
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
    return _err(str(exc), exc.status, code=exc.code or None)


@app.exception_handler(search.SearchError)
async def _search_error(_request: Request, exc: search.SearchError):
    return _err(str(exc), 400)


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
    with manager.lock:
        states = [s.state for s in manager.sessions.values()]
        queue = len(manager.queue)
    ok = free >= reserve or config.MODE == "local"
    body = {"ok": ok, "app": "pst-viewer", "version": __version__, "instance": config.INSTANCE_ID,
            "mode": config.MODE, "draining": manager.draining(), "files_open": len(states),
            "busy": sum(1 for st in states if st in ("uploading", "queued", "processing")), "queue": queue,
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
_fails_by_ip: dict[str, deque] = {}
_fails_all: deque = deque()
_prune_state = {"last": 0.0}
_MAX_TRACKED = 10_000


def _prune_fails(now: float) -> None:
    cutoff = now - config.ACCESS_WINDOW_SECONDS
    while _fails_all and _fails_all[0] < cutoff:
        _fails_all.popleft()
    if now - _prune_state["last"] < 30 and len(_fails_by_ip) < _MAX_TRACKED:
        return
    _prune_state["last"] = now
    for k in list(_fails_by_ip):
        q = _fails_by_ip[k]
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            del _fails_by_ip[k]
    if len(_fails_by_ip) >= _MAX_TRACKED:     # many addresses at once: forget the oldest
        for k in sorted(_fails_by_ip, key=lambda k: _fails_by_ip[k][-1])[:len(_fails_by_ip) - _MAX_TRACKED // 2]:
            del _fails_by_ip[k]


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
    _prune_fails(now)
    key = _client_key(request)
    mine = _fails_by_ip.get(key)
    if mine is not None and len(mine) >= config.ACCESS_TRIES_PER_IP:
        wait = int(mine[0] + config.ACCESS_WINDOW_SECONDS - now) + 1
        return _err(f"Too many wrong codes. Please wait {max(1, round(wait / 60))} minutes and try again.", 429,
                    headers={"Retry-After": str(wait)}, code="too_many_tries")
    if len(_fails_all) >= config.ACCESS_TRIES_TOTAL:
        wait = int(_fails_all[0] + config.ACCESS_WINDOW_SECONDS - now) + 1
        return _err("Too many wrong codes have been tried on this site recently. Please wait a few minutes and "
                    "try again.", 429, headers={"Retry-After": str(wait)}, code="too_many_tries")
    if not config.ACCESS_CODE or not _code_matches(code):
        _fails_by_ip.setdefault(key, deque()).append(now)
        _fails_all.append(now)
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
               "category", "hide_dups", "thread", "sort")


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

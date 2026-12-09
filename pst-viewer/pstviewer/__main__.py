"""Start the viewer.

    pst-viewer                 On this computer only: opens your browser. Files are read where they are.
    pst-viewer --server        Office server: people upload files from their browser.

Options: --host, --port, --no-browser, --proxy (trust X-Forwarded-* from a reverse proxy).
"""

from __future__ import annotations

import argparse
import json
import logging
import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/healthz", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == "pst-viewer"
    except Exception:
        return False


def _open_when_ready(url: str, host: str, port: int) -> None:
    for _ in range(100):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)
    webbrowser.open(url)


def main() -> None:
    from . import __version__, config

    parser = argparse.ArgumentParser(prog="pst-viewer", description="Outlook PST/OST viewer (temporary, nothing is kept)")
    parser.add_argument("--server", action="store_true",
                        help="office server mode: listen for other computers, files are uploaded from the browser")
    parser.add_argument("--host", default=None, help="address to listen on (default 127.0.0.1, or 0.0.0.0 with --server)")
    parser.add_argument("--port", type=int, default=None, help=f"port (default {config.PORT})")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    parser.add_argument("--proxy", action="store_true", help="trust X-Forwarded-* headers from a reverse proxy")
    parser.add_argument("--version", action="version", version=f"pst-viewer {__version__}")
    args = parser.parse_args()

    server_mode = args.server or os.environ.get("PSTV_MODE", "").lower() == "server"
    host = args.host or os.environ.get("PSTV_HOST") or ("0.0.0.0" if server_mode else "127.0.0.1")
    port = args.port or config.PORT

    config.MODE = "server" if server_mode else "local"
    config.LOCAL_FILES = config.MODE == "local" and host in LOOPBACK
    if config.MODE == "local" and host not in LOOPBACK:
        print("Note: listening on the network, so opening files from this computer is turned off. Use --server for office use.")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0", "::", "::1") else host
    if config.MODE == "local":
        url = f"http://localhost:{port}"
        if not _port_free(host, port):
            if _already_running(url):
                print(f"PST Viewer is already running. Opening {url}")
                webbrowser.open(url)
                return
            port = _free_port(host)
        url = f"http://localhost:{port}"
    else:
        url = f"http://{shown}:{port}"

    import uvicorn
    from .app import app, last_activity
    from .sessions import manager

    print(f"PST Viewer {__version__}  ({'office server' if config.MODE == 'server' else 'on this computer only'})")
    print(f"  Address:         {url}")
    print(f"  Temporary files: {config.WORK_DIR}  (emptied at every start and stop)")
    print(f"  Auto-delete:     {config.IDLE_MINUTES} min after the page is closed, {config.MAX_HOURS} h at most")
    if config.MODE == "server" and not config.ACCESS_CODE:
        print("  Note: no access code is set (PSTV_ACCESS_CODE). Anyone who can reach this address can use it.")
    if config.MODE == "local":
        print("  Close this window, or press Ctrl+C, to stop. Everything is deleted when it stops.")

    server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, workers=1, log_level="warning", proxy_headers=args.proxy,
        forwarded_allow_ips="*" if args.proxy else None, timeout_keep_alive=30))

    if config.MODE == "local" and config.EXIT_WHEN_IDLE_MINUTES > 0:
        def watch() -> None:
            # Stop after the last browser tab has been closed for a while (open pages check in every minute).
            limit = config.EXIT_WHEN_IDLE_MINUTES * 60
            while not server.should_exit:
                time.sleep(15)
                busy = any(s.state in ("uploading", "queued", "processing") for s in list(manager.sessions.values()))
                if not busy and time.monotonic() - last_activity() > limit:
                    print("No open pages for a while: stopping and deleting temporary files.")
                    server.should_exit = True
        threading.Thread(target=watch, name="pstv-idle", daemon=True).start()

    if not args.no_browser and config.MODE == "local":
        threading.Thread(target=_open_when_ready, args=(url, "127.0.0.1" if host in ("0.0.0.0", "127.0.0.1") else host, port),
                         daemon=True).start()
    server.run()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()

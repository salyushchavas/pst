"""Start the viewer.

    pst-viewer                 On this computer only: opens your browser. Files are read where they are.
    pst-viewer --server        Office server: people upload files from their browser.

Options: --host, --port, --no-browser, --proxy and --proxy-ip (behind a reverse proxy), --drain, --cleanup.
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import multiprocessing
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

LOOPBACK = ("127.0.0.1", "localhost", "::1")
CONSOLE_BROWSERS = {"lynx", "w3m", "links", "elinks", "www-browser", "links2", "browsh"}


def _say(*parts) -> None:
    """Print to the console window. Never fails (the window may already be closed)."""
    try:
        print(*parts, flush=True)
    except (OSError, ValueError):
        pass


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


def _health(port: int) -> dict:
    """What answers on this port of this computer, if it is a PST Viewer."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1.5) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:     # 503 (low disk) still carries the answer
        try:
            data = json.loads(e.read())
        except ValueError:
            return {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("app") == "pst-viewer" else {}


def _open_browser(url: str) -> bool:
    """Open a graphical browser. Returns False if there is none (for example on a server without a screen),
    so the caller can print the address instead. Never starts a text browser inside this window."""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    if os.path.basename(getattr(browser, "name", "") or "").lower() in CONSOLE_BROWSERS:
        return False
    try:
        return bool(browser.open(url))
    except Exception:
        return False


def _open_when_ready(url: str, port: int, shown_url: str) -> None:
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)
    if not _open_browser(url):
        _say(f"\nOpen this link in your browser to start (it works once, for {_ticket_minutes()} minutes):\n  {url}\n")


def _ticket_minutes() -> int:
    from .workfolder import TICKET_SECONDS
    return TICKET_SECONDS // 60


def _detach_console() -> None:
    """After the console window is gone, writing to it fails: send output nowhere instead."""
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            try:
                os.dup2(devnull, fd)
            except OSError:
                pass
    except OSError:
        pass


def _install_windows_close_handler(server, manager) -> None:
    """Windows: closing the console window gives the program about five seconds. Stop the readers and
    delete the temporary files before returning, because Windows ends the program right after."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handler(event: int) -> bool:
        if event in (0, 1):           # Ctrl+C, Ctrl+Break: normal stop, handled by Python
            return False
        server.should_exit = True     # 2 close window, 5 log off, 6 shut down
        manager.shutdown_now()
        return True

    keep = handler_type(handler)
    _install_windows_close_handler.keep = keep    # must stay alive as long as the program
    ctypes.windll.kernel32.SetConsoleCtrlHandler(keep, True)


def _setup_logging(log_file: str) -> None:
    # Ordinary messages go to standard output and only errors to standard error, because hosting dashboards
    # (Railway, Docker) show everything written to standard error as an error.
    out = logging.StreamHandler(sys.stdout)
    out.addFilter(lambda record: record.levelno < logging.ERROR)
    err = logging.StreamHandler(sys.stderr)
    err.setLevel(logging.ERROR)
    handlers: list[logging.Handler] = [out, err]
    if log_file:
        try:
            handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
        except OSError as exc:
            _say(f"Note: cannot write the log file {log_file} ({exc.strerror or exc}).")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers, force=True)


def main(argv: list[str] | None = None) -> None:
    from . import __version__, config, workfolder

    parser = argparse.ArgumentParser(prog="pst-viewer", description="Outlook PST/OST viewer (temporary, nothing is kept)")
    parser.add_argument("--server", action="store_true",
                        help="office server mode: listen for other computers, files are uploaded from the browser")
    parser.add_argument("--host", default=None,
                        help="address to listen on (default 127.0.0.1; 0.0.0.0 with --server unless --proxy is used)")
    parser.add_argument("--port", type=int, default=None, help="port (default PSTV_PORT, then PORT in server mode, then 8080)")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser; print the start link instead")
    parser.add_argument("--proxy", action="store_true",
                        help="behind a reverse proxy: read X-Forwarded-For/-Proto, but only from --proxy-ip addresses")
    parser.add_argument("--proxy-ip", action="append", default=None, metavar="IP",
                        help="address or range (10.0.0.0/8) of the reverse proxy; repeat for several "
                             "(default PSTV_PROXY_IPS or 127.0.0.1)")
    parser.add_argument("--drain", action="store_true",
                        help="tell the running server to stop taking new files (before an upgrade), then exit")
    parser.add_argument("--cleanup", action="store_true",
                        help="delete temporary files left by copies that are no longer running, then exit")
    parser.add_argument("--version", action="version", version=f"pst-viewer {__version__}")
    args = parser.parse_args(argv)

    os.umask(0o077)   # everything the viewer writes is readable by this user account only
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass

    server_mode = args.server or os.environ.get("PSTV_MODE", "").lower() == "server"
    railway = config.ON_RAILWAY and server_mode
    proxy = server_mode and (args.proxy or config.PROXY or railway)
    host = args.host or config.HOST or ("0.0.0.0" if server_mode and not proxy else "127.0.0.1")
    port_env = os.environ.get("PSTV_PORT") or (os.environ.get("PORT") if server_mode else None)
    try:
        port = args.port or int(port_env or 8080)
    except ValueError:
        parser.error(f"the port {port_env!r} is not a number")

    config.MODE = "server" if server_mode else "local"
    config.LOCAL_FILES = config.MODE == "local" and host in LOOPBACK
    if config.MODE == "local" and not os.environ.get("PSTV_MAX_HOURS"):
        config.MAX_HOURS = 0          # a person's own file on their own computer: kept as long as they have it open
    config.BIND_HOST = host
    config.PROXY = proxy
    if args.proxy_ip:
        config.PROXY_IPS = [x.strip() for v in args.proxy_ip for x in v.split(",") if x.strip()]
    elif railway and "PSTV_PROXY_IPS" not in os.environ:
        config.PROXY_IPS = ["*"]          # Railway's edge addresses are not published, and it is the only way in
    if railway and not config.CLIENT_IP_HEADER:
        config.CLIENT_IP_HEADER = "x-real-ip"   # set by Railway's edge, which overwrites any value a visitor sends
    bad = [p for p in config.PROXY_IPS if p != "*" and not config.ip_networks([p])]
    if proxy and bad:
        parser.error(f"not an IP address or range: {', '.join(bad)} (PSTV_PROXY_IPS / --proxy-ip)")
    config.ALLOWED_HOSTS = config.compute_allowed_hosts()

    _setup_logging(config.LOG_FILE)

    try:
        app_dir = workfolder.ensure_app_dir(config.WORK_DIR)
    except workfolder.WorkFolderError as exc:
        _say(f"PST Viewer cannot start.\n{exc}")
        sys.exit(2)

    if args.cleanup:
        n = workfolder.clean_stale(app_dir)
        _say(f"Deleted the temporary files of {n} stopped cop{'y' if n == 1 else 'ies'} in {app_dir}.")
        return
    if args.drain:
        workfolder.drain_flag(app_dir).touch()
        _say("The running server now refuses new files; files already open keep working.\n"
             "Wait until /healthz shows \"busy\": 0 (and \"files_open\": 0 if you want nobody interrupted), then "
             "restart or upgrade. Starting the server again takes new files again.")
        return

    if config.MODE == "local":
        # Already running for this user? Open that copy (whatever port it uses) instead of starting another.
        for info in workfolder.live_runs(app_dir):
            if info.get("mode") != "local" or not info.get("port") or not info.get("key"):
                continue
            if _health(int(info["port"])).get("instance") != info.get("instance"):
                continue
            url = f"http://localhost:{info['port']}/start?t={workfolder.make_ticket(info['key'])}"
            if args.no_browser or not _open_browser(url):
                _say(f"PST Viewer is already running. Open this link in your browser (it works once):\n  {url}")
            else:
                _say(f"PST Viewer is already running. Opening it in your browser (http://localhost:{info['port']}).")
            return
        if not _port_free(host, port):
            port = _free_port(host)

    import uvicorn
    from .app import app, last_activity
    from . import presence
    from .sessions import manager

    run = workfolder.start_run(app_dir)
    run.write_info({"pid": os.getpid(), "port": port, "mode": config.MODE, "instance": config.INSTANCE_ID,
                    "key": config.LAUNCH_KEY if config.MODE == "local" else "", "started": time.time()})
    manager.attach(run)
    atexit.register(manager.shutdown_now)

    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0", "::", "::1") else host
    url = f"http://{'localhost' if config.MODE == 'local' else shown}:{port}"
    _say(f"PST Viewer {__version__}  ({'office server' if config.MODE == 'server' else 'on this computer only'})")
    _say(f"  Address:         {url}")
    _say(f"  Temporary files: {run.path}  (deleted when it stops)")
    keep = min(config.IDLE_MINUTES, config.EXIT_WHEN_IDLE_MINUTES or config.IDLE_MINUTES) if config.MODE == "local" \
        else config.IDLE_MINUTES
    _say(f"  Auto-delete:     {keep} min after the page is closed" + (f", {config.MAX_HOURS} h at most" if config.MAX_HOURS else ""))
    if config.MODE == "server":
        names = sorted(h for h in config.ALLOWED_HOSTS if h not in config.LOOPBACK_NAMES)
        _say(f"  Host names:      {', '.join(names) or '-'}, IP addresses and localhost (more: PSTV_ALLOWED_HOSTS)")
        if proxy:
            who = "any address" if "*" in config.PROXY_IPS else ", ".join(config.PROXY_IPS)
            how = config.CLIENT_IP_HEADER or "X-Forwarded-For"
            _say(f"  Reverse proxy:   client address from {how}, trusted only from {who}"
                 + (" (Railway)" if railway else ""))
        if not config.ACCESS_CODE:
            _say("  Note: no access code is set (PSTV_ACCESS_CODE). Anyone who can reach this address can use it.")
        elif len(config.ACCESS_CODE) < 8:
            _say("  Note: the access code is short. Use at least 8 characters (letters and digits) so it cannot be guessed.")
    if config.MODE == "local":
        _say("  Close this window, or press Ctrl+C, to stop. Everything is deleted when it stops.")

    server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, workers=1, log_level="warning", proxy_headers=False, server_header=False,
        timeout_keep_alive=30, timeout_graceful_shutdown=5))

    # Closing the Terminal window (Mac, Linux) sends SIGHUP: stop cleanly so everything is deleted.
    if hasattr(signal, "SIGHUP"):
        def _hangup(_signum, _frame) -> None:
            _detach_console()
            server.should_exit = True
        signal.signal(signal.SIGHUP, _hangup)
    _install_windows_close_handler(server, manager)

    if config.MODE == "local" and config.EXIT_WHEN_IDLE_MINUTES > 0:
        def watch() -> None:
            # Stop after the last browser tab has been closed for a while. An open page checks in every minute; one the
            # browser has put to sleep does not, and is still open (presence.py). Time the computer was asleep does not count.
            limit = config.EXIT_WHEN_IDLE_MINUTES * 60
            beat, slept = time.time(), float("-inf")
            while not server.should_exit:
                time.sleep(15)
                now, before = time.time(), beat
                beat = now
                if now - before > 15 + presence.SLEEP_GAP:
                    slept = time.monotonic()
                if presence.pages.open() or time.monotonic() - slept < limit:
                    continue
                busy = any(s.state in ("uploading", "queued", "processing") for s in list(manager.sessions.values()))
                if not busy and time.monotonic() - last_activity() > limit:
                    _say("No open pages for a while: stopping and deleting temporary files.")
                    server.should_exit = True
        threading.Thread(target=watch, name="pstv-idle", daemon=True).start()

    if config.MODE == "local":
        start_url = f"{url}/start?t={workfolder.make_ticket(config.LAUNCH_KEY)}"
        if args.no_browser:
            _say(f"\nOpen this link in your browser to start (it works once, for {_ticket_minutes()} minutes):\n  {start_url}\n")
        else:
            threading.Thread(target=_open_when_ready, args=(start_url, port, url), daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:       # Ctrl+C has stopped it already: nothing went wrong
        pass
    finally:
        manager.shutdown_now()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()

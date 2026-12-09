"""Code that runs in a separate child process, so a damaged file can never crash the web server."""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _limit_resources(memory_gb: float) -> None:
    try:
        os.nice(5)
    except OSError:
        pass
    if memory_gb > 0 and sys.platform.startswith("linux"):
        import resource
        limit = int(memory_gb * 1024 ** 3)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def ingest_main(session_dir: str, memory_gb: float, original: str | None = None) -> None:
    """Read the file into mail.db. An uploaded copy (source.pst) is deleted afterwards;
    an original opened in place is only read, never changed or deleted."""
    from .extract import Extractor, UserFacingError

    _limit_resources(memory_gb)
    d = Path(session_dir)
    source = Path(original) if original else d / "source.pst"

    def drop_copy() -> None:
        if not original:
            source.unlink(missing_ok=True)

    def progress(p: dict) -> None:
        write_json(d / "progress.json", p)

    try:
        stats = Extractor(source, d, progress).run()
        # Everything needed for viewing is now extracted: remove the uploaded copy at once.
        drop_copy()
        write_json(d / "status.json", {"status": "ready", "stats": stats})
    except UserFacingError as exc:
        drop_copy()
        write_json(d / "status.json", {"status": "failed", "message": str(exc)})
    except MemoryError:
        write_json(d / "status.json", {"status": "failed",
                                       "message": "The file needed more memory than this server allows."})
    except Exception:
        traceback.print_exc(file=sys.stderr)
        write_json(d / "status.json", {"status": "failed",
                                       "message": "The file could not be read completely. It may be damaged."})


def export_main(session_dir: str, export_id: str, fmt: str, params: dict, title: str, memory_gb: float) -> None:
    from .export import Exporter

    _limit_resources(memory_gb)
    d = Path(session_dir)
    out = d / "exports" / f"{export_id}.zip"
    state = d / "exports" / f"{export_id}.json"

    def progress(p: dict) -> None:
        write_json(state, {"status": "running", **p})

    try:
        result = Exporter(d, out, params, fmt, progress, title).run()
        write_json(state, {"status": "ready", **result})
    except Exception:
        traceback.print_exc(file=sys.stderr)
        write_json(state, {"status": "failed", "message": "The download could not be prepared."})

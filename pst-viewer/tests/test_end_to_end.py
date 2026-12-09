"""The whole office-website flow against a real server and a real Outlook file.

Point PSTV_TEST_PST at any .pst or .ost file (for example a public Enron sample) to run it:

    PSTV_TEST_PST=/path/to/sample.pst python -m pytest -q tests/test_end_to_end.py
"""
import base64
import io
import os
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

httpx = pytest.importorskip("httpx")
PST = os.environ.get("PSTV_TEST_PST")
pytestmark = pytest.mark.skipif(not PST or not Path(PST).is_file(), reason="set PSTV_TEST_PST to a sample .pst/.ost")
H = {"X-PSTV": "1", "Tus-Resumable": "1.0.0"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    work = tmp_path_factory.mktemp("work")
    port = _free_port()
    env = {**os.environ, "PSTV_WORK_DIR": str(work)}
    proc = subprocess.Popen([sys.executable, "-m", "pstviewer", "--server", "--host", "127.0.0.1", "--port", str(port)],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(base + "/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("server did not start: " + proc.stderr.read().decode(errors="replace")[-2000:])
    yield base, work
    proc.terminate()
    proc.wait(timeout=10)
    # stopping deletes this copy's temporary files
    assert not list(work.glob("pst-viewer-work/run-*")), list(work.rglob("*"))


def _session_dir(work: Path, sid: str) -> Path:
    """Sessions live in <work>/pst-viewer-work/run-<id>/<session id>."""
    found = list(work.glob(f"pst-viewer-work/run-*/{sid}"))
    assert len(found) == 1, found
    return found[0]


def _upload(c, data: bytes, name: str, chunk: int = 256 * 1024) -> str:
    r = c.post("/api/uploads", headers={**H, "Upload-Length": str(len(data)),
                                         "Upload-Metadata": "filename " + base64.b64encode(name.encode()).decode()})
    assert r.status_code == 201, r.text
    loc, off = r.headers["location"], 0
    while off < len(data):
        r = c.patch(loc, content=data[off:off + chunk],
                    headers={**H, "Upload-Offset": str(off), "Content-Type": "application/offset+octet-stream"})
        assert r.status_code == 204, r.text
        off = int(r.headers["upload-offset"])
        assert int(c.head(loc, headers=H).headers["upload-offset"]) == off  # resumable at every step
    return r.headers.get("x-session-id") or loc.rsplit("/", 1)[-1]


def _wait_ready(c, sid: str) -> dict:
    for _ in range(600):
        s = c.get(f"/api/sessions/{sid}").json()
        if s["state"] in ("ready", "failed"):
            return s
        time.sleep(0.25)
    pytest.fail("file was not read in time")


def test_full_flow(server):
    base_url, work = server
    c = httpx.Client(base_url=base_url, timeout=120)
    c.get("/api/config")
    data = Path(PST).read_bytes()

    # requests without the CSRF header, or at the wrong offset, are refused
    r = c.post("/api/uploads", headers={"Tus-Resumable": "1.0.0", "Upload-Length": "10"})
    assert r.status_code == 403

    sid = _upload(c, data, Path(PST).name)
    s = _wait_ready(c, sid)
    assert s["state"] == "ready", s.get("message")
    base = f"/api/sessions/{sid}"

    folders = c.get(base + "/folders").json()
    assert folders["folders"]
    items = c.get(base + "/items", params={"limit": 5}).json()
    assert items["total"] > 0
    assert c.get(base + "/items", params={"q": '"unterminated AND ( OR'}).status_code in (200, 400)
    assert c.get(base + "/items", params={"folder": "abc"}).status_code == 400
    assert c.get(base + "/facets").status_code == 200
    assert c.get(base + "/overview").status_code == 200

    first = items["items"][0]["id"]
    detail = c.get(f"{base}/items/{first}").json()
    body = c.get(f"{base}/items/{first}/body")
    assert body.status_code == 200 and "sandbox" in body.headers["content-security-policy"]
    assert c.get(f"{base}/items/{first}/print").status_code == 200
    dl = c.get(f"{base}/items/{first}/download")
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert detail["id"] == first

    with_att = c.get(base + "/items", params={"has_att": "1", "limit": 1}).json()["items"]
    if with_att:
        d = c.get(f"{base}/items/{with_att[0]['id']}").json()
        for a in d["attachments"]:
            if a["available"]:
                r = c.get(f"{base}/attachments/{a['id']}")
                assert r.status_code == 200 and len(r.content) == a["size"]
        z = c.get(f"{base}/items/{with_att[0]['id']}/attachments.zip")
        if z.status_code == 200:
            assert zipfile.ZipFile(io.BytesIO(z.content)).namelist()

    # another browser cannot see, export or delete it
    other = httpx.Client(base_url=base_url, timeout=30)
    other.get("/api/config")
    assert other.get(f"{base}/items").status_code == 404
    assert other.delete(base, headers=H).status_code == 404

    for fmt in ("csv", "eml", "html"):
        r = c.post(base + "/exports", json={"format": fmt, "params": {}}, headers=H)
        assert r.status_code == 200, r.text
        eid = r.json()["id"]
        for _ in range(600):
            st = c.get(f"{base}/exports/{eid}").json()
            if st["status"] != "running":
                break
            time.sleep(0.25)
        assert st["status"] == "ready", st
        z = c.get(f"{base}/exports/{eid}/download")
        names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        assert names and not any(n.startswith(("/", "..")) or "/../" in n for n in names)

    # removing it really deletes everything on disk
    folder = _session_dir(work, sid)
    assert folder.is_dir() and (folder / "mail.db").is_file()
    assert c.delete(base, headers=H).status_code in (200, 204)
    assert c.get(base).status_code == 404
    for _ in range(40):
        if not folder.exists():
            break
        time.sleep(0.25)
    assert not folder.exists()


def test_not_an_outlook_file_is_refused(server):
    base_url, _ = server
    c = httpx.Client(base_url=base_url, timeout=30)
    c.get("/api/config")
    r = c.post("/api/uploads", headers={**H, "Upload-Length": "100",
                                         "Upload-Metadata": "filename " + base64.b64encode(b"x.pst").decode()})
    loc = r.headers["location"]
    r = c.patch(loc, content=b"MZ" + b"\0" * 98,
                headers={**H, "Upload-Offset": "0", "Content-Type": "application/offset+octet-stream"})
    assert r.status_code >= 400
    assert "outlook" in r.text.lower() or "pst" in r.text.lower()

"""One ask's state.json holding a non-number "rows" makes Manager.list_asks raise (int(...) of a list or word), so
/ask/status answers 500 and the whole Ask panel of the session is gone, not just that one ask. read_state only
guards against unreadable JSON, not wrong types."""
import pytest
from pstviewer.sessions import manager
from test_ask_api import site  # noqa


@pytest.mark.parametrize("raw", ['{"state": "done", "rows": "x"}', '{"state": "done", "rows": [1]}'])
def test_ask_status_survives_a_bad_state_file(site, raw):
    s = site()
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    s.wait(aid)
    (manager.ask_dir(s.sid, aid) / "state.json").write_text(raw)
    r = s.c.get(s.url("/ask/status"))
    assert r.status_code == 200, r.text

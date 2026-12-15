"""A ledger that parses as JSON but holds a non-number count is neither read nor reset: ValueError escapes Ledger
(_aggregate's int(NaN) on a v2 file, record()'s int("x") on "spent"), every AI ask's child dies with "Something
went wrong", and since no write succeeds the file stays bad: Ask is down until someone deletes it by hand.
_migrate's contract: "only an unreadable file starts again empty"."""
import pytest
from pstviewer import ratelimit
from pstviewer.sessions import manager
from test_ask_api import site  # noqa

BAD = [b'{"v":2,"models":{"m":{"entries":[[1700000000.0,NaN,5]]}}}',
       b'{"v":3,"models":{},"users":{},"spent":{"requests":"x","tokens":0}}']


@pytest.mark.parametrize("raw", BAD)
def test_ledger_with_bad_counts_is_usable(tmp_path, raw):
    p = tmp_path / "ledger.json"
    p.write_bytes(raw)
    ledger = ratelimit.Ledger(p, "m")
    ledger.record(prompt=10, cached=0, completion=5, t=1700000100.0)      # raises ValueError today
    assert ledger.window(1700000200.0)["tokens"] >= 15


@pytest.mark.parametrize("raw", BAD)
def test_ai_ask_survives_a_bad_ledger(site, raw):
    s = site()
    lp = manager.ledger_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_bytes(raw)
    a = s.wait(s.ask("Java placements in 2024").json()["id"])
    assert a["state"] == "done", (a["state"], a["label"])

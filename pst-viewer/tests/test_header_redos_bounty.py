"""Bounty h3: catastrophic backtracking in verify._HEADER_PERSON.

A recipient (or sender) display name with a long run of inner spaces and no address reaches verify._header_people
through the B0 header block ("To: x      ...      y"). The pattern
    (?:"([^"]*)"|([^<>,|"]*?))\\s*<(...)>
backtracks cubically: the lazy name group and \\s* both match the spaces. Doubling the run multiplies the time by
about 8. The ask child runs it in its single AI slot, and nothing kills a stuck child before its session ends.

Fails (times out) today; passes once the pattern is linear (e.g. ([^<>,|"]*?) -> ([^<>,|"\\s][^<>,|"]*?)? or
a possessive/atomic group, or a length cap on header parts)."""
import time

from pstviewer import verify


def _time(n: int) -> float:
    t = time.perf_counter()
    verify._header_people("To: x" + " " * n + "y", "To")
    return time.perf_counter() - t


def test_header_people_is_fast_on_a_long_name():
    small, big = _time(500), _time(2000)
    # linear would be ~4x; quadratic ~16x; the current pattern is ~60x (2000 spaces already take seconds)
    assert big < 0.5, f"2,000 spaces in one display name took {big:.2f}s (500 took {small:.3f}s)"


def test_display_name_reaches_header_block_capped():
    """units builds the E<n>.B0 header from the stored display names with no length cap (the subject is capped at
    300, names are not), so the run of spaces above is exactly what verify scans. Fails today."""
    from pstviewer import units
    name = "x" + " " * 5000 + "y"
    cc = units._people_list([units._person(name, "")])     # a recipient with no SMTP address (e.g. an EX one)
    assert len(cc) <= 500, f"a {len(name):,}-character display name went into the header block whole"


def test_header_people_reads_names_as_before():
    text = ('From: Rhea Castellan <rhea@bluepeak.test> | To: Dana Whitfield <dana@acmetalent.test>, '
            '"Doe, Jane" <JANE@x.test>, bob@x.test, Ben <ben@c.test> | Cc: <solo@x.test>')
    assert verify._header_people(text, "From") == [("Rhea Castellan", "rhea@bluepeak.test")]
    # bob@x.test is shown with no name (no angle brackets): it is read too, with an empty name
    assert verify._header_people(text, "To") == [("Dana Whitfield", "dana@acmetalent.test"), ("Doe, Jane", "jane@x.test"),
                                                 ("Ben", "ben@c.test"), ("", "bob@x.test")]
    assert verify._header_people(text, "Cc") == [("", "solo@x.test")]


class _Stuck:
    """A child stuck inside one step: it never exits by itself."""
    pid, exitcode = 1, None

    def __init__(self):
        self.alive, self.stopped = True, []

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        pass

    def terminate(self):
        self.stopped.append("terminate")
        self.alive = False

    def kill(self):
        self.stopped.append("kill")
        self.alive = False


def test_a_child_that_does_not_stop_when_asked_is_stopped(tmp_path):
    from pstviewer import sessions
    m = object.__new__(sessions.Manager)
    proc = _Stuck()
    s = type("S", (), {"ask_proc": proc, "dir": tmp_path})()
    e = sessions.AiEntry(sid="s1", aid="a1", owner="o", yielded=True, yielded_at=1000.0)
    m._ai_entry, m.sessions, m.ai_queue = e, {"s1": s}, []
    m._take_turns(1000.0 + sessions.YIELD_GRACE_S - 1)
    assert proc.stopped == []                          # still inside its grace: left alone
    m._take_turns(1000.0 + sessions.YIELD_GRACE_S + 1)
    assert proc.stopped == ["terminate"]

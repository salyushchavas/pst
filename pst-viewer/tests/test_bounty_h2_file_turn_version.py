"""Bounty h2: the server keeps each file turn's own version ("make it a pdf" at v3: chat[n].download.v == 3,
app.py _chat_view), but the page's file turn buttons (app.js followNodes -> fileButtons(info, f.fmt, key)) are
built from baseV(info), the version shown now. After a later change, the old turn's "Download PDF" gives a
different table than the one it offered."""
import re
from pathlib import Path

from pstviewer import askjob

APP_JS = Path(askjob.__file__).with_name("static") / "app.js"


def test_the_page_downloads_a_file_turn_at_its_own_version():
    js = APP_JS.read_text()
    branch = js[js.index('if (f.state === "file") {'):]
    branch = branch[:branch.index("}", branch.index("fileButtons("))]
    call = re.search(r"this\.fileButtons\(([^;]*)\)\]", branch).group(1)
    # the turn's own version (f.download.v) must reach fileButtons' atV; today it is left out (current version)
    assert "download" in call, call

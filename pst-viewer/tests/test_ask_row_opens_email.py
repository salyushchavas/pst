"""A row of a table the AI made opens the one email it came from, in the mailbox, in a new tab; no list of
sources under the answer (owner, 2026-12-21: "it should only show that one email", "too many mails mixed")."""
from pathlib import Path

JS = (Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.js").read_text(encoding="utf-8")
CSS = (Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.css").read_text(encoding="utf-8")


def test_every_table_row_in_the_chat_opens_its_email():
    # the AI's first table (a grid of rows) and its other tables (in its words) both
    assert 'h("tr", askRowOpen(askRowSources(r), this.base())' in JS
    assert 'h("tr", askRowOpen(askRowCites(r, ans), base)' in JS


def test_a_row_opens_one_email_in_a_new_tab_never_a_list():
    assert "#/f/${m[1]}?item=${encodeURIComponent(id)}" in JS
    assert 'window.open(askMailHref(base, x.item_id), "_blank", "noopener")' in JS
    assert "This row comes from" not in JS
    assert "chat-row-srcs" not in JS and "chat-row-srcs" not in CSS


def test_the_row_cites_its_own_email_first():
    # the AI writes a row's own [#id] in its last cell: that email is the one a click opens
    assert 'const last = [...cells].reverse().find(' in JS


def test_no_sources_list_under_an_answer():
    assert "sourcesNode" not in JS and "numberedSources" not in JS
    assert "Sources (" not in JS
    assert "chat-src-list" not in JS and "chat-src-list" not in CSS


def test_number_badges_still_open_their_email():
    assert "href: askMailHref(base, x.item_id)," in JS


def test_a_click_on_a_link_or_while_selecting_text_opens_nothing_more():
    assert 'e.target.closest("a, button, input, select, textarea, summary")' in JS
    assert "window.getSelection" in JS
    assert ".chat-table tbody tr.chat-row-open { cursor: pointer; }" in CSS
    assert "tr.chat-row-open:focus-visible" in CSS

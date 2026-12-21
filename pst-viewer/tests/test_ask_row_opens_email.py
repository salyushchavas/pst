"""A row of a table the AI made opens the email it came from, in the mailbox, in a new tab (owner's request)."""
from pathlib import Path

JS = (Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.js").read_text(encoding="utf-8")
CSS = (Path(__file__).resolve().parent.parent / "pstviewer" / "static" / "app.css").read_text(encoding="utf-8")


def test_every_table_row_in_the_chat_opens_its_email():
    # the AI's first table (a grid of rows) and its other tables (in its words) both
    assert 'h("tr", askRowOpen(askRowSources(r), this.base())' in JS
    assert 'h("tr", askRowOpen(askRowCites(r, ans), base)' in JS


def test_the_email_opens_in_the_mailbox_in_a_new_tab():
    assert "#/f/${m[1]}?item=${encodeURIComponent(id)}" in JS
    assert 'window.open(askMailHref(base, list[0].item_id), "_blank", "noopener")' in JS
    # its number badges and the Sources list open it the same way
    assert "href: askMailHref(base, x.item_id)," in JS
    assert "href: askMailHref(this.base(), x.item_id)" in JS


def test_a_click_on_a_link_or_while_selecting_text_opens_nothing_more():
    assert 'e.target.closest("a, button, input, select, textarea, summary")' in JS
    assert "window.getSelection" in JS


def test_a_row_from_several_emails_lists_them_and_rows_show_they_open():
    assert "This row comes from ${list.length} emails" in JS
    assert ".chat-table tbody tr.chat-row-open { cursor: pointer; }" in CSS
    assert "tr.chat-row-open:focus-visible" in CSS

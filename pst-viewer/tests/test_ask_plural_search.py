"""Word search for written answers (funnel.top_conversations): a plural and its singular find each other as whole
words, in an email and in its attachments alike ("parties" finds party and parties, never "Partners";
"obligations" finds the MSA whose attachment says it), and names, addresses and phrases stay as written.
Synthetic mailbox only (owner dana@acmetalent.test); the AI is OracleProvider, never Groq."""
import sqlite3

import pytest

from fake_ai import OracleProvider
from pstviewer import askplan, funnel, indexdb
from pstviewer.askstore import AskStore


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


def ask(conn, *words: str, fallback: bool = False, exact: frozenset[str] = frozenset(),
        date_from: str | None = None, date_to: str | None = None) -> funnel.FunnelResult:
    plan = askplan.answer_plan("a question")
    plan.extra_terms = list(words)
    plan.date_from, plan.date_to = date_from, date_to
    return funnel.top_conversations(conn, plan, fallback=fallback, exact=exact)


def found(res: funnel.FunnelResult) -> set[int]:
    return {i for r in res.ranked for i in r.item_ids}


def holders(conn, *words: str) -> set[int]:
    """The emails (eligible for Ask) whose own text or attachments hold one of these exact words or phrases."""
    out: set[int] = set()
    for w in words:
        out |= {r[0] for r in conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (f'"{w}"',))}
        out |= set(funnel._Index(conn).fts_att(w))
    return out & {r[0] for r in conn.execute("SELECT item_id FROM ix.item_flags")}


def in_attachments(conn, word: str) -> set[int]:
    return set(funnel._Index(conn).fts_att(word))


# ---------------------------------------------------------------------------------------------- -ies plurals
def test_parties_does_not_find_partners(conn):
    # no email says party or parties; "part"* would find partner, partners, partner01 ... and call them a match
    assert not holders(conn, "party", "parties") and holders(conn, "partners", "partner")
    assert ask(conn, "parties").ranked == []
    res = ask(conn, "parties", fallback=True)
    assert res.stages[0]["label"] == "the newest conversations (no email held the words of your question)"
    assert not any("parties" in r.match for r in res.ranked)


@pytest.mark.parametrize("word", ["apply", "applies"])
def test_a_y_word_and_its_ies_plural_find_each_other(conn, word):
    # "apply" is in an email of its own, "applies" only in the MSA's attachment
    apply, applies = holders(conn, "apply"), holders(conn, "applies")
    assert apply and applies and not apply & applies and applies <= in_attachments(conn, "applies")
    got = found(ask(conn, word))
    assert got == holders(conn, "apply", "applies"), got          # not "application" through "appl"*


def _match(docs: dict[int, str], word: str) -> set[int]:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize='unicode61 remove_diacritics 2', prefix='2 3')")
    db.executemany("INSERT INTO t(rowid, text) VALUES (?, ?)", docs.items())
    return {r[0] for r in db.execute("SELECT rowid FROM t WHERE t MATCH ?", (funnel._word_match(word),))}


@pytest.mark.parametrize("word,want", [
    ("parties", {1, 2}), ("party", {1, 2}), ("policies", {3, 4}), ("policy", {3, 4}),
    ("boxes", {5, 6}), ("box", {5, 6}), ("caches", {7, 8}), ("classes", {9, 10}), ("class", {9, 10}),
    ("invoices", {11, 12}), ("invoice", {11, 12}), ("movies", {13, 14}),
])
def test_a_plural_finds_its_singular_and_the_other_way_round(word, want):
    docs = {1: "The party agreed to the rate", 2: "Both parties signed", 3: "Our leave policy", 4: "HR policies",
            5: "Two boxes of laptops", 6: "One box", 7: "Clear the caches", 8: "A cache miss",
            9: "Two classes", 10: "One class", 11: "Invoice 42 attached", 12: "Three invoices are late",
            13: "The movies", 14: "A movie", 20: "Our partners at Bluepeak", 21: "A part-time role",
            22: "Partridge Lane", 23: "Politics", 24: "Boxer", 25: "Cachet", 26: "Movement"}
    assert _match(docs, word) == want


# ---------------------------------------------------------------------------------------------- attachments
@pytest.mark.parametrize("plural,singular", [
    ("obligations", "obligation"), ("payments", "payment"), ("responsibilities", "responsibility"),
    ("notes", "note"), ("profiles", "profile"), ("terms", "term"),
])
def test_attachments_are_searched_with_the_same_words_as_the_email(conn, plural, singular):
    # the MSA's attachment says "obligations"; resumes say "payments"; the tracker says "notes" (one email "note")
    assert in_attachments(conn, plural) or in_attachments(conn, singular)
    want = holders(conn, plural, singular)
    for asked in (plural, singular):
        got = found(ask(conn, asked))
        assert got >= want, (asked, sorted(want - got))
    assert found(ask(conn, plural)) == want                     # a plural: the two whole words, nothing longer


def test_a_word_of_five_letters_or_more_still_finds_longer_words_in_attachments(conn):
    # "agree" finds the MSA whose attachment says "agreement", as an email saying it would be found
    assert in_attachments(conn, "agreement") and not holders(conn, "agree")
    res = ask(conn, "agree")
    assert found(res) == holders(conn, "agreement") and res.ranked[0].title == "MSA for review"


def test_an_attachment_outside_the_dates_asked_is_left_out(conn):
    (day,) = conn.execute("SELECT substr(date,1,10) FROM items WHERE id IN (SELECT item_id FROM attachments "
                          "WHERE blob IN (SELECT blob FROM ix.att_text WHERE text LIKE '%obligations%'))").fetchone()
    assert found(ask(conn, "obligation", date_from=day, date_to=day)) == holders(conn, "obligations")
    assert ask(conn, "obligation", date_to="2000-01-01").ranked == []


def test_an_obligations_question_reads_the_msa(indexed_small, ask_runner):
    code, ask_dir = ask_runner(indexed_small, "what do the emails say about obligations?",
                               OracleProvider(indexed_small.truth))
    with AskStore(ask_dir) as s:
        assert s.stages()[0]["label"] == "best matches for the words of your question", s.stages()
        assert [r.title for r in s.ranked()][:1] == ["MSA for review"]


# ---------------------------------------------------------------------------------------------- names stay exact
def test_names_addresses_and_phrases_stay_as_written(conn):
    assert ask(conn, "Quill", exact=frozenset({"Quill"})).ranked == []          # not "Quillon"
    assert found(ask(conn, "Quillon Partners")) == holders(conn, "Quillon Partners")
    assert found(ask(conn, "rhea@bluepeak.test")) <= holders(conn, "rhea@bluepeak.test")


@pytest.mark.parametrize("word,not_this", [("Ben", "bench"), ("Java", "javascript")])
def test_a_short_word_is_not_the_start_of_longer_ones(conn, word, not_this):
    # "Ben" is not "Bluepeak bench update"; "Java" is not "JavaScript"
    res = ask(conn, word)
    assert found(res) and found(res) <= holders(conn, word.lower(), word.lower() + "s")
    assert holders(conn, not_this) - holders(conn, word) and \
        not found(res) & (holders(conn, not_this) - holders(conn, word))

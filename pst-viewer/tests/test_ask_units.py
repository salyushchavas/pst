"""units (spec 4.3.4): block ids, headers, signatures, quotes, attachments (resume excerpt or full, trackers),
data budget, multi-candidate units, masking and item metadata. Built from the funnel's real output."""
import dataclasses
import re

import pytest

import synth
from conftest import TODAY
from pstviewer import askplan, funnel, indexdb, units
from pstviewer.mask import Masker

UNIT_TOKENS = 1300
RESUME_TOKENS = 700
BLOCK_ID = re.compile(r"^[EA]\d+\.B\d+$")
HEADER = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} \| From: .+ \| To: .+ \| Subject: ")
HEADER_FROM_TO = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} \| From: .+ \| To: .+")


@pytest.fixture(scope="module")
def conn(indexed_small):
    c = indexdb.open_mail(indexed_small.dir)
    yield c
    c.close()


@pytest.fixture(scope="module")
def truth(indexed_small):
    return indexed_small.truth


@pytest.fixture(scope="module")
def plan(conn, truth):
    q = synth.Q_JAVA_2024
    return askplan.validate(truth["questions"][q]["plan"], q, askplan.mailbox_stats(conn), TODAY)


@pytest.fixture(scope="module")
def ranked(conn, plan):
    return funnel.run(conn, plan).ranked


def build(conn, indexed_small, ranked, plan, *, sent=None, start=(1, 1, 1)):
    sent = set() if sent is None else sent
    out = units.build_units(conn, indexed_small.blobs, ranked, plan, Masker(), unit_tokens=UNIT_TOKENS,
                            resume_tokens=RESUME_TOKENS, cpt=3.2, start_unit=start[0], start_e=start[1],
                            start_a=start[2], sent=sent)
    return (*out, sent)


@pytest.fixture(scope="module")
def built(conn, indexed_small, ranked, plan):
    return build(conn, indexed_small, ranked, plan)


def _conv(conn, item_id):
    return conn.execute("SELECT conv FROM ix.item_flags WHERE item_id=?", (item_id,)).fetchone()[0]


def _unit_of(us, conn, item_id):
    conv = _conv(conn, item_id)
    return [u for u in us if u.conv == conv]


def _blocks_of(blocks, unit_ids):
    return [b for b in blocks if b.unit_id in set(unit_ids)]


def _email_prefix(blocks, item_id):
    """The E<n> of an item in these blocks (its B0 header block)."""
    return next(b.block_id.split(".")[0] for b in blocks if b.item_id == item_id and b.kind == "header")


# ---------------------------------------------------------------------------------------------- ids and headers
def test_block_ids_and_global_numbering(built):
    us, blocks, metas, _ = built
    assert us and blocks
    assert all(BLOCK_ID.match(b.block_id) for b in blocks)
    seen_e: dict[str, str] = {}
    order = []
    for u in us:
        for b in _blocks_of(blocks, [u.unit_id]):
            pre = b.block_id.split(".")[0]
            if pre.startswith("E") and pre not in seen_e:
                seen_e[pre] = u.unit_id
                order.append(int(pre[1:]))
    assert order == sorted(order)                      # E numbers assigned in unit order
    assert len(order) == len(set(order))
    assert [u.unit_id for u in us] == [f"U{i}" for i in range(1, len(us) + 1)]
    for u in us:
        seqs = [b.seq for b in _blocks_of(blocks, [u.unit_id])]
        assert seqs == list(range(len(seqs)))


def test_numbering_continues_from_start(conn, indexed_small, ranked, plan):
    us, blocks, _, _ = build(conn, indexed_small, ranked[:2], plan, start=(40, 300, 70))
    assert us[0].unit_id == "U40"
    nums = sorted(int(b.block_id[1:].split(".")[0]) for b in blocks if b.block_id.startswith("E"))
    assert nums[0] == 300
    a = [int(b.block_id[1:].split(".")[0]) for b in blocks if b.block_id.startswith("A")]
    assert not a or min(a) == 70


def test_header_block_has_from_to_subject(built, truth, conn):
    us, blocks, _, _ = built
    item = truth["cases"]["P01"]["thread"]["start"]
    pre = _email_prefix(blocks, item)
    b0 = next(b for b in blocks if b.block_id == f"{pre}.B0")
    assert b0.kind == "header" and HEADER_FROM_TO.match(b0.text), b0.text
    assert "dana@acmetalent.test" in b0.text            # the To address
    # the subject is sent once per unit: on this header, or on the header just before it when this reply's subject
    # is the same one (fewer tokens, nothing lost)
    heads = [b for b in blocks if b.unit_id == b0.unit_id and b.kind == "header"]
    assert HEADER.match(heads[0].text)
    assert any("Subject: " in h.text and "Submission - Nikhil Varmaan - Java" in h.text
               for h in heads[:heads.index(b0) + 1])


def test_signature_block(built, truth):
    _, blocks, _, _ = built
    item = truth["cases"]["P01"]["thread"]["start"]
    # her signature is sent once in the unit: with this email, or with her earlier one when it is the same
    unit = next(b.unit_id for b in blocks if b.item_id == item and b.kind == "header")
    sigs = [b for b in blocks if b.unit_id == unit and b.kind == "signature" and "Rhea Castellan" in b.text]
    assert len(sigs) == 1
    assert "Bluepeak Systems" in sigs[0].text
    texts = [b.text for b in blocks if b.item_id == item and b.kind == "text"]
    assert texts and not any("rhea@bluepeak.test" in t for t in texts)


# ---------------------------------------------------------------------------------------------- quotes
def test_q01_same_unit_quote_dropped(built, truth, conn):
    us, blocks, _, _ = built
    case = truth["cases"]["Q01"]
    mine = _blocks_of(blocks, [u.unit_id for u in _unit_of(us, conn, case["reply"])])
    assert mine, "Q01 must be read"
    reply = [b for b in mine if b.item_id == case["reply"]]
    assert not [b for b in reply if b.kind == "quote"]
    assert sum("accepted the offer" in b.text for b in mine if b.kind in ("text", "quote")) == 1


def test_q02_forward_kept_as_quote(built, truth, conn):
    us, blocks, _, _ = built
    item = truth["cases"]["Q02"]["item"]
    quotes = [b for b in blocks if b.item_id == item and b.kind == "quote"]
    assert quotes
    assert any("Greta Solberg has joined" in b.text for b in quotes)
    assert sum(len(b.text) for b in quotes) <= 1500 + 50


# ---------------------------------------------------------------------------------------------- attachments
def _att_blocks(blocks, blob):
    heads = [b for b in blocks if b.blob == blob and b.kind == "att_header"]
    body = [b for b in blocks if b.blob == blob and b.kind != "att_header"]
    return heads, body


def test_r04_resume_excerpt_for_job_meaning(built, truth, conn):
    us, blocks, _, _ = built
    case = truth["cases"]["R04"]
    heads, body = _att_blocks(blocks, case["blob"])
    if not heads:
        pytest.skip("R04 is not part of this question's conversations")
    assert sum(1 for h in heads if "same file as" not in h.text) == 1      # sent once per unit
    assert any("same file as A" in h.text for h in heads)
    assert sum(len(b.text) for b in body) < 150 * 3.2 * 2.5                 # an excerpt, not the full resume


def test_resume_full_once_per_ask_for_resume_meaning(conn, indexed_small, ranked, plan, truth):
    wide = dataclasses.replace(plan, skill_meaning="resume")
    blob = truth["cases"]["R04"]["blob"]
    r04 = [r for r in ranked if set(truth["cases"]["R04"]["items"]) & set(r.item_ids)] or \
        [r for r in funnel.run(conn, dataclasses.replace(wide, events=[], event_filter_required=False)).ranked
         if set(truth["cases"]["R04"]["items"]) & set(r.item_ids)]
    assert r04
    sent: set[str] = set()
    _, blocks1, _, _ = build(conn, indexed_small, r04, wide, sent=sent)
    _, body1 = _att_blocks(blocks1, blob)
    full = sum(len(b.text) for b in body1)
    assert blob in sent
    _, blocks2, _, _ = build(conn, indexed_small, r04, wide, sent=sent)        # later in the same ask
    _, body2 = _att_blocks(blocks2, blob)
    assert sum(len(b.text) for b in body2) < full


def test_x02_tracker_rows_sent_once(conn, indexed_small, truth):
    plan = askplan.validate(truth["questions"][synth.Q_JAVA_2024]["plan"], synth.Q_JAVA_2024,
                            askplan.mailbox_stats(conn), TODAY)
    x = truth["cases"]["X01"]
    ranked = [r for r in funnel.run(conn, dataclasses.replace(plan, events=[], event_filter_required=False,
                                                                 date_from=None, date_to=None)).ranked
              if set(x["items"]) & set(r.item_ids)]
    assert ranked
    _, blocks, _, _ = build(conn, indexed_small, ranked, plan)
    rows = [b.text for b in blocks if b.kind == "tracker_row"]
    assert rows
    assert len(rows) == len(set(rows))
    assert any("Sanjay Brightwater" in t for t in rows)
    assert all(re.search(r"\w+: ", t) for t in rows)           # "<Header>: value | ..."
    assert len(rows) <= x["rows"] + 1


# ---------------------------------------------------------------------------------------------- budget and flags
def test_unit_budget(built):
    us, blocks, _, _ = built
    for u in us:
        assert u.est_tokens <= UNIT_TOKENS * 1.1, (u.unit_id, u.est_tokens)
        assert len(u.item_ids) <= 25
        assert u.status == "unread"


def test_m01_multi_candidate(built, truth, conn):
    us, _, _, _ = built
    item = truth["cases"]["M01"]["item"]
    mine = _unit_of(us, conn, item)
    assert mine and any(u.multi_candidate for u in mine)
    single = _unit_of(us, conn, truth["cases"]["P01"]["thread"]["start"])
    assert single and not any(u.multi_candidate for u in single)


def test_m02_table_rows(built, truth):
    _, blocks, _, _ = built
    item = truth["cases"]["M02"]["item"]
    rows = [b for b in blocks if b.item_id == item and b.kind == "table_row"]
    assert any("Lucas Ferrante" in b.text and "$70/hr" in b.text for b in rows)
    assert any("Noor Valencia" in b.text for b in rows)
    assert all(" | " in b.text for b in rows)


def test_c01_values_masked_in_blocks(conn, indexed_small, truth, plan):
    case = truth["cases"]["C01"]
    conv = _conv(conn, case["item"])
    from pstviewer.askstore import Ranked
    r = Ranked(conv=conv, rank=0, score=1.0, match="test", item_ids=[case["item"]], cids=[], title="t",
               first_date="2024-01-01", last_date="2024-12-31")
    _, blocks, _, _ = build(conn, indexed_small, [r], plan)
    text = "\n".join(b.text for b in blocks)
    assert blocks
    for v in case["values"]:
        assert v not in text
    assert "[SSN]" in text


def test_dup_copies_never_in_units(built, truth):
    us, blocks, metas, _ = built
    dups = {int(k) for k in truth["dups"]}
    assert not dups & {b.item_id for b in blocks}
    assert not dups & {i for u in us for i in u.item_ids}


def test_items_meta(built, truth):
    us, blocks, metas, _ = built
    ids = {i for u in us for i in u.item_ids}
    by_id = {m.item_id: m for m in metas}
    assert ids <= set(by_id)
    m = by_id[truth["cases"]["P01"]["thread"]["start"]]
    assert m.sender == "Rhea Castellan <rhea@bluepeak.test>"
    assert "dana@acmetalent.test" in m.recipients
    assert m.subject.startswith("RE: Submission - Nikhil Varmaan")
    assert m.folder and m.date.startswith("2024-03")
    assert len(m.subject) <= 200


def test_e01_embedded_read_with_parent(built, truth, conn):
    us, blocks, _, _ = built
    case = truth["cases"]["E01"]
    mine = _unit_of(us, conn, case["parent"])
    assert mine
    assert case["child"] in {i for u in mine for i in u.item_ids}


def test_quote_search_is_newest_first_and_bounded(monkeypatch):
    """A quote is compared with recent emails first, and the search stops after EARLIER_SCAN_CHARS, so a long
    thread costs time in proportion to its length rather than its square."""
    e = units._EarlierOwn()
    e.add("hello raj the candidate starts monday at contoso")
    for _ in range(3):
        e.add("x" * 60)
    assert e.has("candidate starts monday") and not e.has("not written anywhere")
    monkeypatch.setattr(units, "EARLIER_SCAN_CHARS", 100)
    assert e.has("x" * 30) and not e.has("candidate starts monday")

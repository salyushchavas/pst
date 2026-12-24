"""How many steps a question really has. No AI, no cost."""
from __future__ import annotations

from datetime import date

import pytest

from pstviewer import askagent

pytestmark = pytest.mark.agent


def test_a_paid_question_has_room_for_its_steps():
    """16 steps were allowed and "Steps left: 4" was said before the first: the hard questions ran out at 30,000 tokens."""
    size = askagent.sizes(True, 6_500, 8_000, tpm=250_000)
    first = 10_000                      # what a question starts with: the instructions, the functions, the tables, the first look
    room = size.request_tokens - size.answer_tokens - 400 - first
    assert size.steps == 16 and room // size.result_tokens >= 8 and room // askagent._USUAL_RESULT >= size.steps
    assert size.request_tokens + size.answer_tokens < 131_072
    small = askagent.sizes(True, 6_500, 8_000, tpm=20_000)      # an owner's own limit stays the limit
    assert small.request_tokens <= 18_000


def test_what_reads_in_bulk_keeps_its_size():
    size = askagent.sizes(True, 6_500, 8_000, tpm=250_000)
    assert askagent.READ_REQUEST == 48_000 < size.request_tokens
    # a long chat before a question is not let grow with it: about half of a bulk request, the newest turns kept
    turns = [f"turn {n}: " + "what was said before. " * 400 for n in range(60)]
    text = askagent.fit_earlier(turns, "and now?", date(2026, 12, 1), "dana@fabrikam.test", {}, size, 4.0)
    assert "turn 59:" in text and "turn 0:" not in text and len(text) < askagent.READ_REQUEST * 4 * 0.75


def test_the_free_plans_steps_are_as_they_were():
    size = askagent.sizes(False, 6_500, 1_500)
    assert (size.steps, size.request_tokens, size.result_tokens) == (4, 6_500, 900)

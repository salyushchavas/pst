"""A currency nothing shown gives is no part of an answer: the AI is asked once to write the number as it stands. No AI, no cost."""
from __future__ import annotations

import pytest

import fake_ai
from pstviewer import askagent

from test_ask_agent_v2_fixes2 import _ask, session  # noqa: F401 - a small mailbox and a question run on a paid plan

pytestmark = pytest.mark.agent


@pytest.mark.parametrize("text,shown,signs", [
    ("The rate is ₹60 (sheet Q4) and ₹ 9 later.", ["Billing Rate: 60; Vendor: Northwind", "Billing Rate: 9"], ["₹60", "₹ 9"]),
    ("$61.5 per hour", ["Rate: 61.5"], ["$61.5"]),
    ("$61.5 per hour", ["Rate: 61.5", "Total: $400"], []),                      # the currency stands in what was shown
    ("$61.5 per hour", ["Rate: 61.5 USD"], []),
    ("Son $500 en total.", ["500", "¿Cuánto es en dólares?"], []),
    ("£1,225 and €10", ["rent of 1,225 pounds", "10"], ["€10"]),
    ("₹5 lakh", ["5 lakhs"], []),
    ("Column $A$1, `awk '{print $1}'` and\n```\n=SUM($1:$5)\n```", ["x"], []),   # code is no money
])
def test_only_a_currency_nothing_gives_is_found(text, shown, signs):
    assert askagent.unseen_signs(text, shown) == signs


@pytest.mark.parametrize("sign", ["₹", "$", "€"])               # "$" and "€" stand in the app's own words on the SQL views: no proof
@pytest.mark.parametrize("second,left", [("The figure is 60 [#1].", False), ("The figure is ₹60 [#1].", True), ("The figure is about sixty.", True)])
def test_the_ai_writes_the_number_as_it_stands(session, second, left, sign):
    """The app never edits an answer's words: it asks for that one value once, keeps the first answer when the second lost something,
    and says so on the page when the sign is still there."""
    said = [{"step": "search", "query": "budget"}, {"content": f"The figure is {sign}60 [#1]."}, {"content": second.replace("₹", sign)}]
    asked = []

    class Prov:
        name, model, send_turns = "scripted", "scripted", False

        def chat(self, req):
            asked.append(req.user)
            return fake_ai.chat_result(said[min(len(asked), 3) - 1], req)
    answer = _ask(session, "what is the figure?", Prov())[2]
    assert len(asked) == 3 and f"gives a currency for {sign}60" in asked[2]
    assert (f"{sign}60" in answer["text"]) == left and bool(answer["checks"].get("signs_not_in_results")) == left

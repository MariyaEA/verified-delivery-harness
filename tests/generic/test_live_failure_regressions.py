"""Regressions from the first official attempt (larkspur-final-1 at 186f18a).

1. Analysis stopped with "Requirement without an executable example": the
   obligation heuristic read "48 hours" as an amount an effect must carry,
   so all six valid skip/pause/swap examples were unlabeled.
2. Discovery asked no questions: the World view lists people under
   ``data.personas``; only ``people`` was recognised, and a failed or
   unrecognised view was silently treated as "nobody to ask".
"""

import json
from pathlib import Path

import pytest

from verified_delivery_harness.generic import analysis as an
from verified_delivery_harness.generic.discovery import (
    GenericDiscovery,
    PeopleUnavailable,
    people_from_view,
)
from verified_delivery_harness.productkit.spec import Decision, Example, Requirement

CAPTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "larkspur_failed_analysis.json").read_text())
TOOLS = {"helpdesk_reply", "subscription_skip", "subscription_pause", "subscription_swap", "subscription_cancel",
         "payments_refund", "payments_issue_credit", "teamchat_request_approval"}


def mapping(examples):
    reqs = [Requirement(**r) for r in CAPTURE["requirements"]]
    decisions = [Decision(**d) for d in CAPTURE["decisions"]]
    exs = [Example(**e) for e in examples]
    _, unlabeled, obls = an.check_mapping(reqs, exs, decisions, TOOLS)
    return unlabeled, an.uncovered_obligations(obls, [e.model_dump() for e in exs])


def test_duration_examples_are_accepted():
    unlabeled, missing = mapping(CAPTURE["examples"])
    assert unlabeled == [] and missing == []


def test_missing_coverage_is_still_blocked():
    without = [e for e in CAPTURE["examples"] if e["requirement_ids"] != ["REQ-2"]]
    _, missing = mapping(without)
    assert {m["requirement"] for m in missing} == {"REQ-2"}


@pytest.mark.parametrize("quote, quantity", [
    ("You can skip, pause or change your box up to 48 hours before your delivery day.", False),
    ("Contact us within 7 days.", False),
    ("Changes close 2 business days before delivery.", False),
    ("Audit runs at 11:00 on 2026-03-14.", False),
    ("Refunds above $40 need approval.", True),
    ("Credit 2 meals for a missing box.", True),
])
def test_durations_dates_and_times_are_not_amounts(quote, quantity):
    req = Requirement(id="REQ-1", text=quote, evidence=[{"source": "order", "ref": "p", "quote": quote}])
    obls = an.obligations(req, [], TOOLS)
    assert [o["quantity"] for o in obls] == [quantity]


# Shape of the real Larkspur view (ids and roles only).
VIEW = {"ok": True, "data": {"run": {"phase": {"id": "order"}}, "personas": [
    {"id": "roisin", "display_name": "Róisín · Customer care lead", "role": "customer-care-lead",
     "suggested_questions": []},
    {"id": "declan", "display_name": "Declan · Kitchen operations", "role": "kitchen-operations"},
    {"id": "aoife", "display_name": "Aoife · Accounts", "role": "accounts"},
    {"id": "tomas", "display_name": "Tomás · Office accounts", "role": "account-manager"},
]}}


def test_personas_in_the_world_view_are_people():
    people = people_from_view(VIEW)
    assert [p["id"] for p in people] == ["roisin", "declan", "aoife", "tomas"]
    assert "Customer care lead" in people[0]["role"]
    # Ids ask_person would refuse are dropped, never invented from names.
    assert people_from_view({"data": {"personas": [{"id": "Bad Id!"}, {"display_name": "No Id"}]}}) == []


class Client:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    async def call_tool(self, name, args):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def no_sleep(_):
    return None


@pytest.mark.asyncio
async def test_a_failed_view_is_retried_then_raised_and_recorded(tmp_path):
    d = GenericDiscovery(Client([TimeoutError(), VIEW]), tmp_path, "Larkspur")
    assert len(await d.people({"view"}, sleep=no_sleep)) == 4
    d = GenericDiscovery(Client([TimeoutError()] * 3), tmp_path / "f", "Larkspur")
    with pytest.raises(PeopleUnavailable, match="failed after 3 attempts"):
        await d.people({"view"}, sleep=no_sleep)
    assert json.loads((tmp_path / "f" / "people-error.json").read_text())["error"] == "TimeoutError"


@pytest.mark.asyncio
async def test_an_unrecognised_view_is_raised_with_its_shape(tmp_path):
    d = GenericDiscovery(Client([{"data": {"staff": [{"id": "x"}]}}]), tmp_path, "Larkspur")
    with pytest.raises(PeopleUnavailable, match="no people"):
        await d.people({"view"}, sleep=no_sleep)
    shape = json.loads((tmp_path / "people-error.json").read_text())["view_shape"]
    assert shape == {"data": {"staff": [{"id": "str"}]}}

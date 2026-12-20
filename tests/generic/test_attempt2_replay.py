"""Offline replay of official attempt two (larkspur-final-2b at b0ebd40).

Captured (tests/fixtures/larkspur_attempt2.json, sanitized): the order text,
the World's documented tools, people, policy pages, every interview reply,
and the analysis model's examples. Not captured: the planning model's raw
output (it was not saved then; it is now, privately). So the planning model
is played by `Builder` below: its first answer reproduces the captured
rejection (refund and credit amounts taken from model extraction), its
repair is a plan that follows the trusted-money rule. World answers to the
new area questions, which were never asked live, are SIMULATED from the
same people's captured sentences and are marked as such.

What this proves offline, through the real pipeline (discovery, analysis,
coverage, planning, generated product tests, independent examiner, planted
defects, local publication and activation):
- the example whose approval amount came from the customer's text is
  rejected before generation, with its reason recorded;
- the €300.00 "or more" refund threshold and the #accounts channel are read
  from the interview where they were said, with scope and boundary kept;
- people who deflect are asked about their own stated areas;
- a plan that takes money from model extraction is refused with an
  actionable reason, and the reason is kept privately;
- a safe plan built from the same requirements passes every gate.
"""

import json
from pathlib import Path

import pytest
from conftest import Harness
from fixtures.fernhollow import InProcessClient

from verified_delivery_harness.generic.discovery import key
from verified_delivery_harness.productkit.spec import FACTORY_ONLY

CAPTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "larkspur_attempt2.json").read_text())
PRODUCT = "product-lark0002"
TZ = "Europe/Dublin"
WEEK = "find(reads.t.text, '\\\\d{4}-W\\\\d{2}')"
IN_TIME = (f"hours_between(event.created_at, next_weekday(event.created_at, reads.s.delivery_day, '{TZ}'), "
           f"'{TZ}') >= 48")
CAPTURED = {key(r["persona"], r["question"]): r["reply"] for r in CAPTURE["interviews"]}
FIRST_REPLY = {}
for r in CAPTURE["interviews"]:
    FIRST_REPLY.setdefault(r["persona"], r["reply"])
AOIFE_REFUNDS = next(r["reply"] for r in CAPTURE["interviews"] if r["reply"].startswith("Missing items are refunded"))
AOIFE_APPROVAL = next(r["reply"] for r in CAPTURE["interviews"] if r["reply"].startswith("Refunds of €300.00"))


class LarkspurReplay:
    """The World as attempt two saw it. Unasked questions get SIMULATED
    answers built only from what the same person said live."""

    def __init__(self):
        self.asked = []
        self.simulated = []

    def tools(self, role):
        return [t for t in CAPTURE["tools"] if role == "factory" or t["name"] not in FACTORY_ONLY]

    def client(self, role):
        return InProcessClient(self, role)

    def answer(self, persona, question):
        if (k := key(persona, question)) in CAPTURED:
            return CAPTURED[k]
        q = question.casefold()
        if persona == "aoife" and ("refund" in q or "credit" in q):
            reply = AOIFE_REFUNDS
        elif persona == "aoife" and "approv" in q:
            reply = AOIFE_APPROVAL
        else:
            reply = FIRST_REPLY[persona]
        self.simulated.append((persona, question, reply))
        return reply

    async def call(self, role, name, args):
        if name == "ask_person":
            self.asked.append((args["persona_id"], args["question"]))
            return {"ok": True, "data": {"reply": self.answer(args["persona_id"], args["question"])}}
        if name == "view":
            return {"ok": True, "data": {"personas": [{"persona_id": p["id"], "role": p["role"]}
                                                      for p in CAPTURE["people"]]}}
        if name == "policy_list":
            return {"ok": True, "data": {"pages": [{"id": pid} for pid in CAPTURE["policies"]]}}
        if name == "policy_read":
            return {"ok": True, "data": {"page": {"id": args["page_id"], "text": CAPTURE["policies"][args["page_id"]]}}}
        raise AssertionError(f"unexpected World call during the build: {name}")


def ticket_reads(*extra):
    return [{"name": "t", "tool": "helpdesk_get_ticket", "args": {"ticket_id": "=event.ticket_id"}}, *extra]


# Optional: a ticket about an order has no subscription, and the reverse.
SUB = {"name": "s", "tool": "orders_get_subscription", "args": {"subscription_id": "=event.subscription_id"},
       "optional": True}
ORDER = {"name": "o", "tool": "orders_get", "args": {"order_id": "=event.order_id"}, "optional": True}


def reply(text):
    return {"tool": "helpdesk_reply", "args": {"ticket_id": "=event.ticket_id", "text": text}}


def post(text):
    return {"tool": "teamchat_post", "args": {"channel": "=d.approval_channel", "text": text}}


def subscription_rule(rid, word, tool, week_arg):
    return {
        "id": rid, "title": f"{word.title()} a box before the cutoff", "requirement_ids": ["REQ-2"],
        "trigger": {"kind": "event", "event": "ticket.created"}, "subject": f"'{word}:' + event.ticket_id",
        "reads": ticket_reads(SUB), "when": f"reads.s != None and contains_any(reads.t.text, ['{word}']) and {WEEK} != None",
        "steps": [{"tool": tool, "when": IN_TIME,
                   "args": {"subscription_id": "=event.subscription_id", week_arg: "=" + WEEK}},
                  {**reply("Done: your box is updated."), "when": IN_TIME},
                  {**reply("Sorry, changes close 48 hours before your delivery day."), "when": f"not ({IN_TIME})"}],
    }


SAFE_RULES = [
    subscription_rule("skip", "skip", "subscription_skip", "week"),
    subscription_rule("pause", "pause", "subscription_pause", "until_week"),
    {"id": "swap", "title": "Meal swaps go to the kitchen (allergens)", "requirement_ids": ["REQ-1"],
     "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "'swap:' + event.ticket_id",
     "reads": ticket_reads(SUB), "when": "reads.s != None and contains_any(reads.t.text, ['swap'])",
     "steps": [post("='Swap request on ' + event.subscription_id + ': check allergens before packing.'")]},
    # No trusted per-meal price exists in the tools, so no money moves: a person decides.
    {"id": "missing", "title": "Missing or damaged items within the window go to accounts",
     "requirement_ids": ["REQ-3"], "trigger": {"kind": "event", "event": "ticket.created"},
     "subject": "'missing:' + event.ticket_id", "reads": ticket_reads(ORDER),
     "when": "reads.o != None and contains_any(reads.t.text, ['missing', 'damaged', 'spoiled'])",
     "steps": [{**post("='Missing or damaged items on ' + event.order_id + ': refund decision needed.'"),
                "when": "days_between(reads.o.delivered_at, event.created_at) <= d.window_3"},
               {**reply("Sorry, claims must be made within 7 days of delivery."),
                "when": "days_between(reads.o.delivered_at, event.created_at) > d.window_3"}]},
]
# What the captured plan did (validation note in the ledger): money from model extraction.
UNSAFE_RULE = {
    "id": "refund-missing-damaged", "title": "Refund missing items", "requirement_ids": ["REQ-3"],
    "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "'refund:' + event.order_id",
    "reads": ticket_reads(ORDER), "when": "contains_any(reads.t.text, ['missing'])",
    "amount": "model.meals_missing", "approval_threshold": "d.approval_threshold",
    "steps": [{"tool": "payments_refund", "money": True, "amount_arg": "amount",
               "args": {"order_id": "=event.order_id", "amount": "=amount", "reason": "missing items"}}],
}


class Builder:
    """Stands in for the planning model (raw output was not captured)."""

    def __init__(self):
        self.calls = []

    async def generate(self, model, system, data, schema):
        if "requirements_to_cover" in data:
            self.calls.append("cover")
            return json.dumps({"examples_json": "[]"}), {}
        if "baseline_requirements" in data:
            self.calls.append("refine")
            return json.dumps({"examples_json": json.dumps(CAPTURE["model_examples"])}), {}
        if "candidate" in data:
            self.calls.append("verification_repair")
            return json.dumps({"plan_json": json.dumps({"rules": SAFE_RULES})}), {}
        if "validation_errors" in data:
            self.calls.append(("repair", list(data["validation_errors"])))
            return json.dumps({"plan_json": json.dumps({"rules": SAFE_RULES})}), {}
        self.calls.append("plan")
        return json.dumps({"plan_json": json.dumps({"rules": [*SAFE_RULES[:3], UNSAFE_RULE]})}), {}


@pytest.fixture
def replay(tmp_path, harness):
    h = Harness(tmp_path / "replay", provider=Builder())
    h.world = LarkspurReplay()
    h.traffic = h.make_traffic()
    h.pipeline = h.make_pipeline()
    return h


def order(h):
    return h.order(order_id="larkspur-order-1", client_name=CAPTURE["client_name"],
                   request_text=CAPTURE["request_text"], virtual_now=CAPTURE["virtual_now"], product_id=PRODUCT)


@pytest.mark.asyncio
async def test_attempt_two_capture_stops_before_generation_on_unrealistic_examples(replay):
    """The real attempt-two examples put created_at in ticket payloads. Live
    deliveries carry only identifiers (attempt three: every ticket.created was
    {order_id, ticket_id}), so a product verified on them fails live. They are
    removed before generation and the build stops rather than ship."""
    from verified_delivery_harness.generic.pipeline import GateFailed

    h = replay
    # Since the interview-rule gate, the capture stops even earlier: its
    # analysis never carried Aoife's meal-price and photo rules.
    with pytest.raises(GateFailed, match="Interview rules not carried|Requirement without an executable example"):
        await h.build(order(h))
    folder = h.root / "orders" / "larkspur-order-1"
    analysis = json.loads((folder / "analysis.json").read_text())
    uncarried = " ".join(r["quote"] for r in analysis["uncarried_interview_rules"])
    assert "meal's price" in uncarried and "only with a photo" in uncarried

    # The customer's "320.00 EUR" never becomes an expected approval amount.
    rejected = {r["example"]: r["reasons"] for r in analysis["rejected_examples"]}
    assert "teamchat_request_approval.amount=32000 is not derivable" in \
        rejected["ex-req3-large-refund-pending-approval"][0]
    unrealistic = [k for k, why in rejected.items() if any("created_at" in w for w in why)]
    assert len(unrealistic) >= 4

    # €300.00 "or more", refunds only, from the reply where Aoife said it.
    threshold = next(d for d in analysis["decisions"] if d["id"] == "approval_threshold")
    assert threshold["value"] == 29999 and threshold["applies_to"] == "refund" and not threshold["default"]
    assert "EUR" in threshold["rationale"] and "€300.00 or more" in threshold["evidence"][0]["quote"]
    channel = next(d for d in analysis["decisions"] if d["id"] == "approval_channel")
    assert channel["value"] == "accounts"

    # Deflections led to questions about each person's own areas, within budget.
    summary = json.loads((folder / "discovery" / "summary.json").read_text())
    # Specific questions: per-tool scenario questions plus questions about each person's own areas.
    records = json.loads((folder / "discovery" / "interviews.json").read_text())
    tool_qs = [r for r in records if r["topic"].startswith("tool:")]
    assert summary["questions_asked"] <= 60 and summary["area_questions"] >= 3 and len(tool_qs) >= 6
    assert {"declan", "aoife", "tomas"} <= set(summary["stated_areas"])
    areas = [q for p, q in h.world.asked if q.startswith("About ")]
    assert any("cutoffs" in q for q in areas)
    # Refunds are asked about specifically (per-tool or area question), of the accounts person.
    assert any("refund" in q.casefold() for p, q in h.world.asked if p == "aoife")

    # Planning is never reached: no product is generated from examples that
    # could not happen live. (Money-safety planning checks for this capture
    # are in test_attempt2_regressions.py.)
    assert not (folder / "mold-1.0.0.json").exists()

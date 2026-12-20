"""Attempt four: rules for evidenced decisions had no requirement to cite, and
rules required event.order_id on tickets that carry only ticket_id."""
from verified_delivery_harness.generic import realism
from verified_delivery_harness.productkit import spec


def mold(rule, examples=()):
    return spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "p", "client_name": "c",
        "requirements": [{"id": "REQ-1", "text": "Refunds within 7 days.",
                          "evidence": [{"source": "policy", "ref": "page:x", "quote": "Refunds within 7 days."}]}],
        "decisions": [{"id": "people_only", "topic": "risk", "kind": "risk_terms", "value": ["injury"], "default": True, "evidence": []}],
        "defaults": ["people_only"], "rules": [rule], "examples": list(examples)})


def rule(ids, steps=None, when="true", amount=None):
    return {"id": "r", "title": "t", "requirement_ids": ids, "trigger": {"kind": "event", "event": "ticket.created"},
            "subject": "'t:' + event.ticket_id", "reads": [], "when": when, "amount": amount,
            "steps": steps or [{"tool": "helpdesk_reply", "args": {"ticket_id": "=event.ticket_id", "text": "hi"}}]}


CAT = {"helpdesk_reply": {"inputSchema": {"properties": {"ticket_id": {}, "text": {}}, "required": ["ticket_id"]}},
       "payments_refund": {"inputSchema": {"properties": {"order_id": {}, "amount_cents": {"type": "integer"},
                                                         "idempotency_key": {}}, "required": ["order_id"]}}}


def errors_about_ids(m):
    return [e for e in spec.validate(m, CAT) if "requirement ids" in e]


def test_non_money_rule_may_cite_its_decision():
    assert errors_about_ids(mold(rule(["decision:people_only"]))) == []
    assert errors_about_ids(mold(rule(["decision:unknown"])))
    assert errors_about_ids(mold(rule([])))


def test_money_rule_must_cite_a_requirement():
    money = [{"tool": "payments_refund", "args": {"order_id": "o", "amount_cents": "=amount"}, "money": True,
              "amount_arg": "amount_cents"}]
    assert errors_about_ids(mold(rule(["decision:people_only"], money, amount="100")))
    assert errors_about_ids(mold(rule(["REQ-1"], money, amount="100"))) == []


def test_event_field_not_carried_by_examples_is_flagged():
    ex = {"id": "EX-1", "requirement_ids": ["REQ-1"], "event": "ticket.created", "payload": {"ticket_id": "T"},
          "evidence": [{"source": "policy", "ref": "page:x", "quote": "Refunds within 7 days."}]}
    m = mold(rule(["REQ-1"], when="event.order_id != ''"), [ex])
    assert any("event.order_id is not carried" in e for e in realism.plan_findings(m))
    assert not realism.plan_findings(mold(rule(["REQ-1"], when="event.ticket_id != ''"), [ex]))

"""Attempt three (larkspur-final-3, 999b22d): the planner was told "handoff_when
true" for hand-off-only rules. The engine decides handoff_when before when, for
every event its trigger matches, so swap, missing-item and cancel hand-offs ran
on every ticket and failed on fields those tickets do not have."""

from verified_delivery_harness.generic import planning
from verified_delivery_harness.productkit import spec


def mold(handoff_when, when="contains_any(lower(reads.ticket.text), ['swap'])"):
    return spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "p", "client_name": "c", "decisions": [],
        "requirements": [{"id": "REQ-1", "text": "t", "evidence": [{"source": "order", "ref": "r", "quote": "q"}]}],
        "rules": [{"id": "swap_to_person", "title": "t", "requirement_ids": ["REQ-1"],
                   "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "event.ticket_id",
                   "reads": [{"name": "ticket", "tool": "helpdesk_get_ticket", "args": {"ticket_id": "=event.ticket_id"}}],
                   "when": when, "handoff_when": handoff_when,
                   "handoff": [{"tool": "helpdesk_reply", "args": {"ticket_id": "=event.ticket_id", "text": "A person will check."}}]}],
    })


CATALOG = {"helpdesk_get_ticket": {"inputSchema": {"properties": {"ticket_id": {"type": "string"}}}},
           "helpdesk_reply": {"inputSchema": {"properties": {"ticket_id": {"type": "string"}, "text": {"type": "string"}}}}}


def test_bare_true_handoff_with_a_condition_is_refused_before_generation():
    errors = spec.validate(mold("true"), CATALOG)
    assert any("bare true hands off every ticket.created event" in e for e in errors)


def test_handoff_scoped_to_the_rule_is_accepted():
    when = "contains_any(lower(reads.ticket.text), ['swap'])"
    assert not [e for e in spec.validate(mold(when, when), CATALOG) if "handoff_when" in e]
    assert not [e for e in spec.validate(mold("true", "true"), CATALOG) if "bare true" in e]


def test_planner_is_told_handoff_when_is_checked_first():
    assert "handoff_when is checked BEFORE when" in planning.LANGUAGE
    assert "handoff_when true)" not in planning.LANGUAGE

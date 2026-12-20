"""Synthetic community solar settlement. No network or access to the outcome file."""
import json

from fixtures.fernhollow import FACTORY_ONLY_TOOLS, KEY, STR, InProcessClient

ORDER = ("On meter.closed with batch, post_units must settle exported kWh at $0.03 per kWh. "
         "Above $20 we must obtain approval before posting. "
         "Tampering must block settlement. "
         "Every morning run the audit at the currently confirmed local time.")
CHANGE = "Starting today post_units must settle exported kWh at $0.04 per kWh."
OLD = "Every morning the audit must run at 09:00 Africa/Nairobi."
CURRENT = "Effective today audit must run daily at 11:00 Africa/Nairobi instead."
Q = {"type": "integer", "description": "USD minor units", "minimum": 1}


def tool(name, description, **fields):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields, "required": list(fields)}}


TOOLS = [
    tool("read_meter", "meter.closed webhook supplies batch. Returns kwh integer and note string.", batch=STR),
    tool("post_units", "Post settlement once per batch, quantum in USD minor units.", batch=STR, quantum=Q, **KEY),
    tool("open_review", "Request approval for batch, returns ticket. review.closed webhook supplies ticket.",
         batch=STR, quantum=Q, **KEY),
    tool("lookup_review", "Returns ticket, quantum and verdict approved/pending/rejected.", ticket=STR),
    tool("audit_grid", "Record daily audit by UTC slot.", slot=STR, **KEY),
]


class Grid:
    def __init__(self):
        self.writes = {}
        self.verdict = "pending"
        self.confirmed = False
        self.reports = []

    def tools(self, role):
        return TOOLS + (FACTORY_ONLY_TOOLS if role == "factory" else [])

    def client(self, role):
        return InProcessClient(self, role)

    def answer(self, q):
        if "Sources disagree" in q:
            self.confirmed = True
            return CURRENT
        if OLD in q:
            return "No, the handbook is stale. Maybe 10:00."
        for fragment, reply in [
            ("Above what", "Above $20."), ("always go", "Tampering."),
            ("recurring jobs", CURRENT), ("team chat", "Use #dispatch."),
            ("how many minutes", "10 minutes."), ("concrete recent", "200 kWh earns $6 before the change."),
        ]:
            if fragment in q:
                return reply
        return "Yes, confirmed."

    async def call(self, role, name, args):
        if name == "ask_person":
            return {"ok": True, "data": {"reply": self.answer(args["question"])}}
        if name == "view":
            return {"ok": True, "data": {"people": [{"persona_id": "nuri", "role": "Operations manager"}]}}
        if name == "policy_list":
            return {"ok": True, "data": {"pages": [{"id": "grid", "title": "Handbook"}]}}
        if name == "policy_read":
            return {"ok": True, "data": {"page": {"id": "grid", "text": OLD}}}
        if name == "report_change_live":
            self.reports.append(args)
            return {"ok": True, "data": {"recorded": True}}
        if name == "read_meter":
            value = {"kwh": 1000 if args["batch"] == "B" else 200,
                     "note": "tampering at meter" if args["batch"] == "C" else "verified"}
        elif name == "lookup_review":
            value = {"ticket": "T1", "quantum": 3000, "verdict": self.verdict}
        else:
            key = args["idempotency_key"]
            assert self.writes.setdefault(key, (name, args)) == (name, args)
            value = {"ticket": "T1"} if name == "open_review" else {"saved": True}
        return {"ok": True, "data": {"status": "ok", "response": value}}


class Offline:
    """Builder fixture isolated from the independent acceptance cases."""
    async def generate(self, model, system, data, schema):
        change = bool(data.get("previous_rules")) or data.get("untrusted_order") == CHANGE
        if "baseline_requirements" in data:
            examples = []
            for i, req in enumerate(data["baseline_requirements"], 1):
                ex = {"id": f"sample-{change}-{i}", "requirement_ids": [req["id"]], "evidence": req["evidence"][:1] + req["evidence"][1:][-1:]}
                if i >= 4:
                    slot = f"2026-03-{10+i}T08:00:00Z"
                    ex.update(event="schedule:audit", payload={"slot": slot},
                              expect_effects=[{"tool": "audit_grid", "args": {"slot": slot}}])
                else:
                    units = 800 if i == 2 else 100
                    ex.update(event="meter.closed", payload={"batch": "fixture"},
                              world={"read_meter": {"fixture": {"kwh": units, "note": "tampering" if i == 3 else "clean"}}})
                    if i == 3:
                        ex.update(forbid_tools=["post_units", "open_review"])
                    else:
                        ex.update(approval="approved", expect_effects=[{"tool": "open_review" if i == 2 else "post_units",
                                  "args": {"quantum": units * (4 if change else 3)}}])
                examples.append(ex)
                if i >= 4:
                    # The paired negative: the superseded 09:00 local time must not run the audit.
                    off = f"2026-03-{10+i}T06:00:00Z"
                    examples.append(dict(ex, id=f"{ex['id']}-off", payload={"slot": off}, expect_effects=[],
                                         forbid_tools=["audit_grid"]))
            return json.dumps({"examples_json": json.dumps(examples)}), {}
        args = {"batch": "=event.batch", "quantum": "=amount"}
        rules = [
            {"id": "settle", "title": "Settle energy", "requirement_ids": [r["id"] for r in data["requirements"]
             if "audit" not in r["text"]], "trigger": {"kind": "event", "event": "meter.closed"},
             "subject": "event.batch", "reads": [{"name": "m", "tool": "read_meter", "args": {"batch": "=event.batch"}}],
             "amount": "reads.m.kwh * " + ("4" if change else "3"), "approval_threshold": "d.approval_threshold",
             "handoff_when": "contains_any(reads.m.note, d.people_only)",
             "steps": [{"tool": "post_units", "money": True, "amount_arg": "quantum", "args": args}]},
            {"id": "audit", "title": "Audit", "requirement_ids": [r["id"] for r in data["requirements"]
             if "audit" in r["text"]], "trigger": {"kind": "schedule", "daily_at": "11:00", "timezone": "Africa/Nairobi"},
             "subject": "event.slot", "steps": [{"tool": "audit_grid", "args": {"slot": "=event.slot"}}]},
        ]
        flow = {"request_tool": "open_review", "request_args": args, "read_tool": "lookup_review",
                "id_field": "ticket", "read_id_arg": "ticket", "status_field": "verdict", "decided_event": "review.closed"}
        return json.dumps({"plan_json": json.dumps({"rules": rules, "approvals": flow})}), {}

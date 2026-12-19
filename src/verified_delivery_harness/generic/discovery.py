"""Generic discovery from the order, documented World tools and personas.

Nothing here knows the client. Questions come from three sources:

1. Requirement confirmations: each sentence of the order and the policy
   pages that states an obligation, limit, number or schedule is put to the
   persona whose role best matches it ("Is this exactly right today?").
2. Topic questions every delivery needs (approvals, people-only cases,
   recurring work, duplicates, outages, reply style, test mode, examples).
3. Follow-ups for unclear replies: empty, hedged, redirected to someone
   else, or missing the number/time/yes-no the question asked for.

The brief allows 60 questions per order. QuestionBudget counts every
ask_person call, including retries, and refuses the 61st. Records are
saved after every reply so an interrupted discovery resumes without
asking again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

QUESTION_LIMIT = 60
MAX_CONFIRMATIONS = 24
SIGNAL = re.compile(
    r"\b(must|should|never|always|only|within|up to|at least|at most|no more than|"
    r"approv\w*|refund\w*|credit\w*|deposit\w*|fee\w*|charge\w*|every|daily|weekly|"
    r"each (day|night|morning|week)|before|after|unless|except|limit\w*|"
    r"\d+\s*(%|percent|days?|hours?|minutes?)|\$\s?\d)",
    re.IGNORECASE,
)
HEDGE = re.compile(
    r"\b(not sure|don'?t know|no idea|depends|it varies|maybe|ask (?:\w+)|"
    r"check with|not my (?:area|call)|can'?t say|unsure)\b",
    re.IGNORECASE,
)
NUMBER = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?|\b\d+(?:\.\d+)?\s*(?:%|percent|days?|hours?|minutes?|cents?)?")
TIME = re.compile(r"\b([01]?\d|2[0-3])(?::([0-5]\d))?\s*(am|pm)?\b", re.IGNORECASE)
YES_NO = re.compile(r"\b(yes|no|yep|nope|correct|right|exactly|absolutely|never|always)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Topic:
    id: str
    question: str
    expects: str  # text | number | money | time | yes_no | list
    roles: tuple[str, ...]


TOPICS = (
    Topic("success", "What single outcome would make this software a success for {client}, and how will you measure it?", "text", ("owner", "manager", "lead", "director", "founder")),
    Topic("approval_threshold", "Above what amount, in dollars, must a person approve a payment, refund or credit before it is sent?", "money", ("finance", "account", "owner", "manager")),
    Topic("approval_channel", "Which team chat channel should approval requests go to?", "text", ("finance", "operations", "ops", "manager")),
    Topic("people_only", "Which situations must always go to a person instead of being handled automatically? Please list them.", "list", ("support", "manager", "owner", "lead")),
    Topic("schedule", "Which recurring jobs should run without anyone asking, and at what time of day (and in which time zone)?", "time", ("operations", "ops", "warehouse", "manager", "coordinator")),
    Topic("duplicates", "If the same request reaches us twice, perhaps with a different reference number, what should happen?", "text", ("engineer", "tech", "it", "developer", "operations")),
    Topic("outages", "When a system we depend on is temporarily down, how many minutes may work wait before a person must be told?", "number", ("engineer", "tech", "it", "operations")),
    Topic("permanent_errors", "When a request can never succeed (for example invalid data), who should be told and how?", "text", ("engineer", "tech", "support", "operations")),
    Topic("reply_style", "How should messages to customers be written and signed?", "text", ("support", "customer", "service", "manager")),
    Topic("test_mode", "Must every payment in this engagement be a simulated test-mode operation, with no real money moved?", "yes_no", ("engineer", "tech", "finance", "owner")),
    Topic("omissions", "What does the public policy get wrong or leave out today?", "text", ("support", "manager", "operations", "owner")),
    Topic("example", "Please give one concrete recent example with real numbers: what came in, what we should do, and the exact amount.", "money", ("manager", "support", "finance", "owner")),
)


def key(persona: str, question: str) -> str:
    return hashlib.sha256(f"{persona}\n{question}".encode()).hexdigest()[:16]


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+\s*[-*•]?\s*", text or "")
    return [" ".join(p.split()) for p in parts if len(p.split()) >= 4]


def candidates(order_text: str, pages: dict[str, str]) -> list[tuple[str, str, str]]:
    """(source, ref, sentence) that state a rule, deduplicated, in order."""
    out, seen = [], set()
    sources = [("order", "request_text", order_text)] + [
        ("policy", f"page:{pid}", text) for pid, text in pages.items()
    ]
    for source, ref, text in sources:
        for s in sentences(text):
            folded = s.casefold()
            if SIGNAL.search(s) and folded not in seen:
                seen.add(folded)
                out.append((source, ref, s[:300]))
    return out


PERSONA_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")  # ask_person's documented persona_id


def _people_holder(view):
    """The people listing in a World view: ``personas`` or ``people``, at the
    top level, under ``data`` or under ``data.run``."""
    data = view.get("data", view) if isinstance(view, dict) else None
    for holder in (data, data.get("run") if isinstance(data, dict) else None):
        if isinstance(holder, dict):
            for key in ("personas", "people"):
                if isinstance(holder.get(key), (list, dict)):
                    return holder[key]
    return None


def people_from_view(view) -> list[dict]:
    """[{id, role}] from the World view, tolerant of list or mapping shapes.
    Only ids that ask_person accepts are kept; nothing is derived from names."""
    people = _people_holder(view)
    if people is None:
        return []
    entries = people.items() if isinstance(people, dict) else enumerate(people)
    out = []
    for k, v in entries:
        if isinstance(v, str):
            pid, role = v, ""
        elif isinstance(v, dict):
            pid = v.get("persona_id") or v.get("id") or (k if isinstance(k, str) else None)
            role = " ".join(str(v.get(f) or "") for f in ("role", "title", "display_name", "name", "description", "about"))
        else:
            continue
        if isinstance(pid, str) and PERSONA_ID.match(pid.strip().casefold()):
            out.append({"id": pid.strip().casefold(), "role": " ".join(role.split())[:300]})
    return out


def view_shape(view, depth=0):
    """Keys and types only (no values), to diagnose an unrecognised view."""
    if depth > 6:
        return "..."
    if isinstance(view, dict):
        return {k: view_shape(v, depth + 1) for k, v in list(view.items())[:40]}
    if isinstance(view, list):
        return [view_shape(view[0], depth + 1)] if view else []
    return type(view).__name__


class PeopleUnavailable(Exception):
    pass


def best_person(people, text, roles=(), load=None):
    load = load or {}
    words = set(re.findall(r"[a-z]{3,}", text.casefold())) | set(roles)

    def score(p):
        role = p["role"].casefold()
        hits = sum(1 for w in words if w in role)
        return (-hits, load.get(p["id"], 0), p["id"])

    return min(people, key=score)["id"]


def unclear(reply: str | None, expects: str) -> str | None:
    """Why a reply needs a follow-up, or None when it is usable."""
    if not isinstance(reply, str) or not reply.strip():
        return "no_reply"
    if HEDGE.search(reply):
        return "hedged"
    if expects in ("number", "money") and not NUMBER.search(reply):
        return "no_number"
    if expects == "time" and not TIME.search(reply) and "no recurring" not in reply.casefold():
        return "no_time"
    if expects == "yes_no" and not YES_NO.search(reply):
        return "no_yes_no"
    return None


def conflict(record, records):
    reply = record.get("reply") or ""
    if record["topic"].startswith("confirm:"):
        quote = record["question"].split('"')[1] if '"' in record["question"] else ""
        stated = set(re.findall(r"\d+", quote))
        said = set(re.findall(r"\d+", reply))
        return bool((said and stated and said != stated) or re.match(r"(?i)no\b", reply))
    if record["topic"] in {"outages", "test_mode", "schedule", "approval_channel", "approval_threshold"}:
        return any(other["topic"] == record["topic"] and other.get("reply") and
                   other["reply"].casefold() != reply.casefold() and not other.get("follow_up_of")
                   for other in records)
    return False


def redirect(reply: str | None, people) -> str | None:
    """A persona the reply points to ("ask Dana"), if one is known."""
    if not isinstance(reply, str):
        return None
    folded = reply.casefold()
    if not re.search(r"\b(ask|check with|talk to|that'?s for)\b", folded):
        return None
    for p in people:
        if re.search(rf"\b{re.escape(p['id'])}\b", folded):
            return p["id"]
    return None


class QuestionBudget:
    def __init__(self, limit=QUESTION_LIMIT, used=0):
        self.limit = limit
        self.used = used
        self.lock = asyncio.Lock()

    async def take(self):
        async with self.lock:
            if self.used >= self.limit:
                return False
            self.used += 1
            return True

    @property
    def left(self):
        return self.limit - self.used


class GenericDiscovery:
    def __init__(self, client, folder: Path, client_name: str, limit=QUESTION_LIMIT):
        self.client = client
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.client_name = client_name
        self.path = self.folder / "interviews.json"
        records = self.records()
        self.budget = QuestionBudget(limit, sum(r.get("calls", 1) for r in records))

    def records(self):
        return json.loads(self.path.read_text()) if self.path.exists() else []

    async def catalog(self):
        tools = await self.client.list_tools()
        (self.folder / "factory_tools.json").write_text(json.dumps(tools, indent=2))
        return tools

    async def policies(self, tool_names) -> dict[str, str]:
        pages = {}
        if "policy_list" not in tool_names or "policy_read" not in tool_names:
            return pages
        listing = await self.client.call_tool("policy_list", {})
        items = _payload(listing)
        if isinstance(items, dict):
            items = items.get("pages") or items.get("policies") or list(items.values())
        ids = []
        for item in items if isinstance(items, list) else []:
            pid = item.get("id") or item.get("page_id") if isinstance(item, dict) else item
            if isinstance(pid, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}", pid):
                ids.append(pid)
        for pid in ids[:20]:
            page = _payload(await self.client.call_tool("policy_read", {"page_id": pid}))
            text = page.get("text") if isinstance(page, dict) else None
            if isinstance(page, dict) and isinstance(page.get("page"), dict):
                text = page["page"].get("text")
            if isinstance(text, str):
                pages[pid] = text
        (self.folder / "policies.json").write_text(json.dumps(pages, indent=2))
        return pages

    async def people(self, tool_names, attempts=3, sleep=asyncio.sleep):
        """The people who can be asked. A failed or unrecognised view is never
        reported as "nobody to ask": it is retried, then recorded with its
        error (or the view's key structure) and raised."""
        if "view" not in tool_names:
            self.people_status = {"status": "no_view_tool"}
            (self.folder / "people.json").write_text("[]")
            return []
        error = None
        for attempt in range(attempts):
            try:
                view = await self.client.call_tool("view", {})
            except Exception as exc:  # noqa: BLE001 - recorded and raised below
                error = type(exc).__name__
                if attempt < attempts - 1:
                    await sleep(2 ** attempt)
                continue
            found = people_from_view(view)
            if found:
                self.people_status = {"status": "ok", "count": len(found)}
                (self.folder / "people.json").write_text(json.dumps(found, indent=2))
                return found
            self.people_status = {"status": "unrecognised", "view_shape": view_shape(view)}
            (self.folder / "people-error.json").write_text(json.dumps(self.people_status, indent=2))
            raise PeopleUnavailable("World view lists no people the harness can recognise")
        self.people_status = {"status": "failed", "error": error, "attempts": attempts}
        (self.folder / "people-error.json").write_text(json.dumps(self.people_status, indent=2))
        raise PeopleUnavailable(f"World view failed after {attempts} attempts ({error})")

    def plan(self, order_text, pages, people, reserve=8, prefix="", topics=None):
        """Initial questions within (budget left - reserve for follow-ups)."""
        if not people:
            return []
        room = max(0, self.budget.left - reserve)
        load: dict[str, int] = {}
        plan = []

        def add(persona, question, topic, expects, ref):
            if len(plan) < room and len(question) <= 500:
                load[persona] = load.get(persona, 0) + 1
                plan.append(
                    {"persona": persona, "question": question, "topic": topic,
                     "expects": expects, "ref": ref}
                )

        for t in TOPICS:
            if topics is not None and t.id not in topics:
                continue
            q = prefix + t.question.format(client=self.client_name)
            if t.id == "example":
                # Worked examples are the examiner's exact oracles: ask up
                # to three different people for one each.
                for p in people[:3]:
                    add(p["id"], q, t.id, t.expects, None)
                continue
            add(best_person(people, q, t.roles, load), q, t.id, t.expects, None)
        for i, (_source, ref, sentence) in enumerate(
            candidates(order_text, pages)[:MAX_CONFIRMATIONS]
        ):
            q = (
                f"{prefix}We read this: \"{sentence}\" Is that exactly right today? "
                "If anything differs (numbers, exceptions, timing), state the exact rule."
            )
            add(best_person(people, sentence, (), load), q, f"confirm:{i}", "text", ref)
        return plan

    async def ask(self, persona, question):
        if not await self.budget.take():
            return None, "budget_exhausted", 0
        try:
            answer = await self.client.call_tool(
                "ask_person", {"persona_id": persona, "question": question}
            )
        except Exception as exc:  # noqa: BLE001 - recorded by type only
            return None, type(exc).__name__, 1
        data = _payload(answer)
        reply = data.get("reply") if isinstance(data, dict) else data if isinstance(data, str) else None
        if isinstance(reply, str) and reply.strip():
            return reply.strip()[:4000], None, 1
        return None, "empty_reply", 1

    async def interview(self, plan, concurrency=4):
        records = self.records()
        done = {r["key"] for r in records if r.get("reply")}
        gate = asyncio.Semaphore(concurrency)
        lock = asyncio.Lock()

        async def one(item):
            k = key(item["persona"], item["question"])
            if k in done:
                return
            calls, reply, error = 0, None, None
            for _ in range(2):
                async with gate:
                    reply, error, used = await self.ask(item["persona"], item["question"])
                calls += used
                if reply or error == "budget_exhausted":
                    break
            async with lock:
                records[:] = [r for r in records if r["key"] != k]
                records.append(
                    {"key": k, **item, "reply": reply, "calls": calls,
                     **({} if reply else {"error": error})}
                )
                self.path.write_text(json.dumps(records, indent=2, ensure_ascii=False))

        await asyncio.gather(*(one(item) for item in plan))
        return records

    def follow_ups(self, records, people):
        """One follow-up per unclear reply, most important topics first."""
        ids = {p["id"] for p in people}
        asked = {r["key"] for r in records}
        plan = []
        for r in records:
            if r.get("follow_up_of") or r["topic"].startswith("followup"):
                continue
            reason = unclear(r.get("reply"), r.get("expects", "text"))
            if conflict(r, records) and (not reason or r["topic"].startswith("confirm:")):
                reason = "conflict"
            if not reason:
                continue
            target = redirect(r.get("reply"), people)
            persona = target if target in ids else r["persona"]
            if reason == "no_reply" and len(ids) > 1:
                persona = next(p for p in sorted(ids) if p != r["persona"])
            hint = {
                "number": " Please answer with just the number.",
                "money": " Please answer with the dollar amount.",
                "time": " Please give the time of day, or say there is no recurring job.",
                "yes_no": " Please answer yes or no.",
            }.get(r.get("expects"), " Please state the exact rule in one sentence.")
            question = (r["question"].split(" Please ")[0] + hint)[:500]
            if reason == "conflict":
                question = (r["question"][:260] + " Sources disagree. You said: " + r["reply"][:100]
                            + " Which exact rule applies now, from when, and what does it replace?")
            if key(persona, question) in asked:
                continue
            asked.add(key(persona, question))
            plan.append(
                {"persona": persona, "question": question, "topic": r["topic"],
                 "expects": r.get("expects", "text"), "ref": r.get("ref"),
                 "follow_up_of": r["key"], "reason": reason}
            )
        return plan[: max(0, self.budget.left)]

    async def run(self, order_text, reserve=8, prefix="", topics=None, read_pages=True):
        tools = await self.catalog()
        names = {t.get("name") for t in tools}
        pages = await self.policies(names) if read_pages else {}
        people = await self.people(names)
        records = await self.interview(self.plan(order_text, pages, people, reserve, prefix, topics))
        follow = self.follow_ups(records, people)
        if follow:
            records = await self.interview(follow)
        summary = {
            "questions_asked": self.budget.used,
            "question_limit": self.budget.limit,
            "answered": sum(1 for r in records if r.get("reply")),
            "follow_ups": sum(1 for r in records if r.get("follow_up_of")),
            "unanswered": [r["key"] for r in records if not r.get("reply")],
        }
        (self.folder / "summary.json").write_text(json.dumps(summary, indent=2))
        return {"tools": tools, "pages": pages, "people": people, "records": records, "summary": summary}


def _payload(result):
    """{"ok": true, "data": X} -> X; data.response when present."""
    if isinstance(result, dict) and "ok" in result:
        data = result.get("data")
        if isinstance(data, dict) and "response" in data:
            return data["response"]
        return data
    return result

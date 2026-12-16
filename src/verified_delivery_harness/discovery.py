import asyncio
import hashlib
import json
from pathlib import Path

from verified_delivery_harness.world_client import (
    WorldClient,
)

from .business_rules import CHANGE_QUESTIONS, SETTING_QUESTIONS, interview_plan

KNOWN_PEOPLE = ("rosa", "tomas", "ivy", "sam")

# Run 3 asked each person one broad question and got one policy line back,
# so most business rules were never discussed. Personas answer one fact per
# question: ask focused questions, one topic each.
QUESTIONS = {
    persona: [q for p, q, _ in interview_plan() if p == persona]
    for persona in KNOWN_PEOPLE
}


def people_from_view(view):
    """Persona IDs listed by the World view, or None if not recognisable."""
    data = view.get("data") if isinstance(view, dict) else None
    people = None
    for holder in (data, (data or {}).get("run") if isinstance(data, dict) else None):
        if isinstance(holder, dict) and isinstance(holder.get("people"), list | dict):
            people = holder["people"]
            break
    if people is None:
        return None
    entries = people.items() if isinstance(people, dict) else enumerate(people)
    ids = []
    for key, value in entries:
        if isinstance(value, str):
            ids.append(value)
        elif isinstance(value, dict):
            pid = value.get("persona_id") or value.get("id")
            if not pid and isinstance(key, str):
                pid = key
            if isinstance(pid, str):
                ids.append(pid)
    ids = [i.casefold() for i in ids if i.strip()]
    return ids or None


def key(persona, question):
    return hashlib.sha256(f"{persona}\n{question}".encode()).hexdigest()[:16]


class Discovery:
    def __init__(self, order: dict):
        self.order = order

        world = order["world"]

        self.client = WorldClient(
            mcp_url=world["mcp_url"],
            token=world["factory_token"],
        )

    async def inspect_tools(self):
        return await self.client.list_tools()

    async def ask_person(
        self,
        persona_id: str,
        question: str,
    ):
        if len(question) > 500:
            raise ValueError("Question is too long")

        return await self.client.call_tool(
            "ask_person",
            {
                "persona_id": persona_id,
                "question": question,
            },
        )

    async def people(self):
        """Who can be asked. Falls back to the four known personas."""
        try:
            found = people_from_view(await self.client.call_tool("view", {}))
        except Exception:  # noqa: BLE001 - discovery of people is best effort
            found = None
        return list(found) if found else list(KNOWN_PEOPLE)

    async def interview(self, plan, path: Path, limit=4):
        """Ask each (persona, question, setting) once. Resumable from path.

        Each answer is saved as soon as it arrives. A failed question is
        retried once and then recorded as unanswered; defaults stay in force
        for any setting without a clear answer.
        """
        records = json.loads(path.read_text()) if path.exists() else []
        done = {r["key"] for r in records if r.get("reply")}
        gate = asyncio.Semaphore(limit)
        lock = asyncio.Lock()

        async def one(persona, question, setting):
            k = key(persona, question)
            if k in done:
                return
            reply = None
            error = None
            for _ in range(2):
                try:
                    async with gate:
                        answer = await self.ask_person(persona, question)
                    data = answer.get("data") if isinstance(answer, dict) else None
                    if answer.get("ok") is True and isinstance(data, dict):
                        reply = data.get("reply")
                    if isinstance(reply, str) and reply.strip():
                        break
                    error = "empty reply"
                except Exception as exc:  # noqa: BLE001 - recorded by type only
                    error = type(exc).__name__
            async with lock:
                records[:] = [r for r in records if r["key"] != k]
                records.append(
                    {
                        "key": k,
                        "persona_id": persona,
                        "question": question,
                        "setting": setting,
                        "reply": reply if isinstance(reply, str) else None,
                        **({} if reply else {"error": error}),
                    }
                )
                path.write_text(json.dumps(records, indent=2, ensure_ascii=False))

        await asyncio.gather(*(one(*item) for item in plan))
        return records


def new_product_plan(people):
    plan = interview_plan(people)
    extra = [p for p in people if p not in KNOWN_PEOPLE]
    for persona in extra:
        plan.extend(
            (persona, q, None)
            for q in (
                "What is your role in handling Halden Trail returns, and what must our software get right for you?",
                "Which return situations need special handling that the public returns policy does not mention?",
            )
        )
    return plan


def change_plan(people):
    settings = {q: name for name, (_, q, _) in SETTING_QUESTIONS.items()}
    plan = [
        (persona, q, settings.get(q))
        for persona, questions in CHANGE_QUESTIONS.items()
        for q in questions
    ]
    return [x for x in plan if x[0] in people]

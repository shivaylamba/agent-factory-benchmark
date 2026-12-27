"""A4 only: turn each rejection into one short lesson, shown at the tail of later prompts."""

from __future__ import annotations

from cnf.agents.prompts import fill
from cnf.ledger.jsonl import Ledger
from cnf.llm.client import CallMeta, LLMError, TokenFactoryClient


class Lessons:
    def __init__(self, client: TokenFactoryClient, ledger: Ledger, model: str):
        self.client, self.ledger, self.model, self.items = client, ledger, model, []

    async def learn(self, ticket: dict, feedback: str, attempt: int) -> None:
        prompt = fill("lesson", title=ticket["title"], feedback=feedback[:4000])
        meta = CallMeta("lesson", ticket_id=ticket["ticket_id"], attempt=attempt, turn=1)
        try:
            reply = await self.client.chat(self.model, [{"role": "user", "content": prompt}], meta, max_tokens=4000)
        except LLMError as exc:
            if type(exc) is not LLMError:
                raise
            return
        words = (reply.message.get("content") or "").strip().strip("-*\"' ").split()
        lesson = " ".join(words[:20])
        if lesson and lesson not in self.items:
            self.items.append(lesson)
            self.ledger.emit("lesson_added", ticket_id=ticket["ticket_id"], attempt=attempt, lesson=lesson, total=len(self.items))

"""The Builder's tool loop. A1's single agent runs the same loop with a different layout."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from cnf.cache.layouts import Layout
from cnf.config import Config
from cnf.ledger.jsonl import Ledger
from cnf.llm.client import CallMeta, LLMError, TokenFactoryClient, canonical
from cnf.tools.box import ToolBox
from cnf.tools.schemas import TOOLS

NUDGE = "Every reply must contain at least one tool call. Continue with a tool, or call submit if the ticket is fixed."
TURN_NOTICES = (15, 5)
TURNS_LEFT = "turns left in this attempt. Edits in the checkout are judged when the turns run out, submitted or not."


@dataclass
class Conversation:
    """History is append-only. Only the naive layout rebuilds its system message, on every call."""

    ticket: dict
    tail: list[dict]
    history: list[dict] = field(default_factory=list)

    def add(self, message: dict) -> None:
        self.history.append(message)

    def chars(self) -> int:
        return len(canonical([self.tail, self.history]))


@dataclass
class Attempt:
    ended: str  # submit | turn_limit | no_tool_calls | llm_error
    summary: str = ""
    turns: int = 0


def assistant_message(message: dict) -> dict:
    """Keep exactly what the server needs to see again, including reasoning when it was returned."""
    keep = {"role": "assistant", "content": message.get("content") or ""}
    for key in ("reasoning", "reasoning_content", "tool_calls"):
        if message.get(key):
            keep[key] = message[key]
    return keep


class Builder:
    def __init__(self, cfg: Config, client: TokenFactoryClient, ledger: Ledger, layout: Layout, worker_id: str, model: str):
        self.cfg, self.client, self.ledger, self.layout = cfg, client, ledger, layout
        self.worker_id, self.model = worker_id, model

    async def attempt(self, conv: Conversation, box: ToolBox, attempt: int, diff=lambda: "") -> Attempt:
        ticket_id, quiet = conv.ticket["ticket_id"], 0
        for turn in range(1, self.cfg.factory.max_turns_per_attempt + 1):
            if self.client.estimate_tokens(self.model, conv.chars()) > self.cfg.prefix.history_budget_tokens:
                self._reset_history(conv, attempt, turn, await asyncio.to_thread(diff))
            system = self.layout.system("builder", conv.ticket, attempt)
            meta = CallMeta("builder", system.sha256, len(system.text), self.worker_id, ticket_id, attempt, turn)
            try:
                reply = await self.client.chat(self.model, [system.message, *conv.tail, *conv.history], meta, tools=TOOLS)
            except LLMError as exc:
                if type(exc) is not LLMError:
                    raise
                self.ledger.emit(
                    "error", kind="builder_call", ticket_id=ticket_id, attempt=attempt, turn=turn, message=str(exc)[:500]
                )
                return Attempt("llm_error", str(exc)[:200], turn)
            conv.add(assistant_message(reply.message))
            calls = reply.message.get("tool_calls") or []
            if not calls:
                quiet += 1
                if quiet >= 3:
                    return Attempt("no_tool_calls", (reply.message.get("content") or "")[:300], turn)
                conv.add({"role": "user", "content": NUDGE})
                continue
            quiet = 0
            submitted = await self._run_tools(conv, box, calls, attempt, turn)
            if submitted is not None:
                return Attempt("submit", submitted, turn)
            left = self.cfg.factory.max_turns_per_attempt - turn
            if left in TURN_NOTICES:
                conv.add({"role": "user", "content": f"{left} {TURNS_LEFT}"})
        return Attempt("turn_limit", "", turn)

    async def _run_tools(self, conv: Conversation, box: ToolBox, calls: list[dict], attempt: int, turn: int) -> str | None:
        submitted = None
        for call in calls:
            name, arguments = call["function"]["name"], call["function"].get("arguments") or "{}"
            start = time.monotonic()
            if name == "submit":
                ok, text = True, "Submitted to the gate."
                try:
                    submitted = str(json.loads(arguments).get("summary", ""))
                except (json.JSONDecodeError, AttributeError):
                    submitted = ""
            else:
                ok, text = await asyncio.to_thread(box.call, name, arguments)
            conv.add({"role": "tool", "tool_call_id": call.get("id", ""), "content": text})
            self.ledger.emit("tool_call", tool=name, ok=ok, ticket_id=conv.ticket["ticket_id"], worker_id=self.worker_id, attempt=attempt, turn=turn,
                             arguments=arguments[:4000], result_chars=len(text), result=text[:600], duration_s=round(time.monotonic() - start, 2))  # fmt: skip
        return submitted

    def _reset_history(self, conv: Conversation, attempt: int, turn: int, diff: str) -> None:
        """Start a new conversation rather than rewriting the old one, and record the break."""
        self.ledger.emit(
            "history_reset", ticket_id=conv.ticket["ticket_id"], attempt=attempt, turn=turn, dropped_messages=len(conv.history)
        )
        notes = [
            m["content"]
            for m in conv.history
            if m["role"] == "user" and m["content"] != NUDGE and not m["content"].endswith(TURNS_LEFT)
        ]
        text = "Your earlier conversation was too long and was cleared. Your edits are still in the checkout.\n"
        text += "\n\n".join(notes)[-8000:] + f"\n\nCURRENT DIFF\n{diff[-20000:] or '(no changes yet)'}"
        conv.history = [{"role": "user", "content": text}]


def make_box(root: Path, cfg: Config, runner) -> ToolBox:
    return ToolBox(root, cfg, runner)

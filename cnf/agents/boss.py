"""The Boss plans work orders, one ticket at a time or the whole backlog at once, and reviews diffs."""

from __future__ import annotations

import asyncio
import json
import re

from cnf.agents.prompts import fill
from cnf.cache.layouts import WORK_ORDER_SCHEMA, Layout
from cnf.ledger.jsonl import Ledger
from cnf.llm.client import CallMeta, LLMError, TokenFactoryClient


def parse_work_order(text: str, ticket: dict, known: set[str]) -> dict:
    """Validate against WORK_ORDER_SCHEMA. Raises ValueError with a message the model can act on."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("no JSON object found")
    try:
        order = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from None
    return clean_work_order(order, ticket, known)


def clean_work_order(order: dict, ticket: dict, known: set[str]) -> dict:
    for key in WORK_ORDER_SCHEMA["required"]:
        if key not in order:
            raise ValueError(f"missing key: {key}")
    clean = {}
    for key, spec in WORK_ORDER_SCHEMA["properties"].items():
        if key not in order:
            continue
        value = order[key]
        if spec["type"] == "array" and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError(f"{key} must be a list of strings")
        if spec["type"] == "string" and not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
        clean[key] = value
    if clean["ticket_id"] != ticket["ticket_id"]:
        raise ValueError(f"ticket_id must be {ticket['ticket_id']}")
    clean["depends_on"] = [d for d in clean["depends_on"] if d in known and d != ticket["ticket_id"]]
    return clean


def parse_backlog_plan(text: str, tickets: list[dict], known: set[str]) -> tuple[str, dict[str, dict], list[str]]:
    """The map, the valid work orders by ticket, and what is wrong with the rest."""
    text = text or ""
    found = re.search(r"<repo_map>(.*?)</repo_map>", text, re.S)
    repo_map, orders, problems = found.group(1).strip() if found else "", {}, []
    block = re.search(r"<work_orders>.*?(\[.*\]).*?</work_orders>", text, re.S)
    try:
        rows = json.loads(block.group(1)) if block else []
    except json.JSONDecodeError as exc:
        rows, problems = [], [f"the work orders are not valid JSON: {exc}"]
    by_id = {r.get("ticket_id"): r for r in rows if isinstance(r, dict)}
    for ticket in tickets:
        tid = ticket["ticket_id"]
        try:
            if tid not in by_id:
                raise ValueError("no work order")
            orders[tid] = clean_work_order(by_id[tid], ticket, known)
        except ValueError as exc:
            problems.append(f"{tid}: {exc}")
    return repo_map, orders, problems


def parse_verdict(reply: str) -> tuple[str | None, str]:
    """APPROVE, CHANGES or None, and the advice. The word may come first, on a line of its own, or somewhere in the text."""
    word = re.match(r"\W*(APPROVE|CHANGES)\b", reply)
    if not word:
        lines = list(re.finditer(r"^\W*(?:verdict\W+)?(APPROVE|CHANGES)D?\W*$", reply, re.M | re.I))
        loose = list(re.finditer(r"(?<!not )(?<!cannot )(?<!n't )\b(APPROVE|CHANGES)D?\b", reply))
        word = (lines or loose or [None])[-1]
    if not word:
        return None, ""
    after, before = reply[word.end() :].lstrip(" \n*:.#-").rstrip(), reply[: word.start()].strip()
    return word.group(1).upper(), after or before


def fallback_order(ticket: dict) -> dict:
    return {"ticket_id": ticket["ticket_id"], "goal": ticket["title"], "likely_files": [], "constraints": [],
            "acceptance": ["The behaviour described in the ticket"], "depends_on": []}  # fmt: skip


class Boss:
    def __init__(self, client: TokenFactoryClient, ledger: Ledger, layout: Layout, model: str, backlog: list[dict]):
        self.client, self.ledger, self.layout, self.model, self.backlog = client, ledger, layout, model, backlog
        self.large = asyncio.Semaphore(client.cfg.factory.large_boss_in_flight)

    async def _ask(
        self, ticket: dict | None, messages: list[dict], attempt: int, turn: int, max_tokens: int | None = None
    ) -> str:
        system = self.layout.system("boss", ticket, attempt)
        meta = CallMeta("boss", system.sha256, len(system.text), "boss", ticket and ticket["ticket_id"], attempt, turn)
        reply = await self.client.chat(self.model, [system.message, *messages], meta, max_tokens=max_tokens)
        return reply.message.get("content") or ""

    async def plan(self, ticket: dict) -> dict:
        messages = [{"role": "user", "content": self.layout.boss_plan(ticket, self.backlog)}]
        known, order, problem = {t["ticket_id"] for t in self.backlog}, None, ""
        for turn in (1, 2):
            try:
                text = await self._ask(ticket, messages, 0, turn)
                order = parse_work_order(text, ticket, known)
                break
            except ValueError as exc:
                problem = str(exc)
                messages += [
                    {"role": "assistant", "content": text or "(empty)"},
                    {"role": "user", "content": f"That was not valid: {exc}. Reply with the corrected JSON object only."},
                ]
            except LLMError as exc:
                if type(exc) is not LLMError:
                    raise
                problem = str(exc)
                break
        fallback = order is None
        order = order or fallback_order(ticket)
        self.ledger.emit(
            "work_order", ticket_id=ticket["ticket_id"], work_order=order, work_order_fallback=fallback, problem=problem
        )
        return order

    async def review(self, ticket: dict, diff: str, feedback: str, attempt: int, strikes: int) -> str:
        text = fill(
            "boss_review",
            ticket_id=ticket["ticket_id"],
            strikes=strikes,
            title=ticket["title"],
            body=ticket["body"],
            diff=diff[:30000] or "(empty)",
            feedback=feedback,
        )
        try:
            advice = await self._ask(ticket, [{"role": "user", "content": text}], attempt, 1)
        except LLMError as exc:
            if type(exc) is not LLMError:
                raise
            return ""
        self.ledger.emit("boss_review", ticket_id=ticket["ticket_id"], attempt=attempt, advice=advice[:3000])
        return advice.strip()

    async def plan_backlog(self) -> tuple[str, dict[str, dict]]:
        """One call for the whole backlog, and at most one more for what was missing or invalid."""
        f, known = self.client.cfg.factory, {t["ticket_id"] for t in self.backlog}
        messages = [{"role": "user", "content": self.layout.boss_backlog(self.backlog)}]
        repo_map, orders, problems, unusable = "", {}, [], None
        for turn in (1, 2):
            missing = [t for t in self.backlog if t["ticket_id"] not in orders]
            try:
                text = await self._ask(None, messages, 0, turn, f.backlog_plan_max_tokens)
            except LLMError as exc:
                if type(exc) is not LLMError:
                    raise
                problems = [str(exc)]
                break
            new_map, new_orders, problems = parse_backlog_plan(text, missing, known)
            repo_map, orders = repo_map or new_map, orders | new_orders
            if not repo_map:
                problems.append("the repository map is missing")
            if not problems:
                break
            unusable = unusable or {"problems": problems[:3], "reply": text[:3000]}
            wanted = "Send them again in the same form, with " + ("the map and " if not repo_map else "an empty map and ")
            messages += [
                {"role": "assistant", "content": text or "(empty)"},
                {
                    "role": "user",
                    "content": "Some parts were not valid:\n" + "\n".join(problems) + f"\n{wanted}only the missing work orders.",
                },
            ]
        limit = self.client.estimate_tokens(self.model, 1000)  # tokens per 1000 characters
        cut = int(f.repo_map_max_tokens * 1000 / limit)
        self.ledger.emit(
            "repo_map",
            chars=len(repo_map),
            cut=len(repo_map) > cut,
            text=repo_map[:cut],
            problem="; ".join(problems)[:1000],
            **({"first_reply": unusable} if unusable else {}),
        )
        for ticket in self.backlog:
            tid = ticket["ticket_id"]
            fallback = tid not in orders
            orders.setdefault(tid, fallback_order(ticket))
            self.ledger.emit("work_order", ticket_id=tid, work_order=orders[tid], work_order_fallback=fallback, problem="")
        return repo_map[:cut], orders

    async def review_submission(self, ticket: dict, diff: str, feedback: str, attempt: int) -> tuple[bool, str]:
        """(approved, advice) for one submitted change. The gate still decides; an unusable reply counts as approval."""
        text = fill(
            "boss_submission",
            ticket_id=ticket["ticket_id"],
            title=ticket["title"],
            body=ticket["body"],
            diff=diff[:30000],
            feedback=feedback or "(none)",
        )
        limit = self.client.cfg.factory.submission_review_max_tokens
        try:
            async with self.large:
                reply = (await self._ask(ticket, [{"role": "user", "content": text}], attempt, 1, limit)).strip()
        except LLMError as exc:
            if type(exc) is not LLMError:
                raise
            reply = ""
        word, advice = parse_verdict(reply)
        approved = not (word == "CHANGES" and advice)
        self.ledger.emit("boss_submission_review", ticket_id=ticket["ticket_id"], attempt=attempt, approved=approved,
                         readable=bool(word), advice=advice[:3000],
                         **({} if word else {"reply": reply[:3000]}))  # fmt: skip
        return approved, advice

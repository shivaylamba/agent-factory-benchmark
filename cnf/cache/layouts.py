"""Prompt layouts for the architectures.

cached  A3, A4  static text and canonical snapshot first; everything that varies comes after
naive   A2      the same text blocks, but a per-call header leads and files are ordered per ticket
plain   A1, A6  instructions, backlog and ticket; no snapshot, files are fetched with tools
mapped  A5      as cached, but Builders get the short repository map the Boss wrote instead of a snapshot
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from cnf.agents.prompts import fill, template
from cnf.ledger.jsonl import now
from cnf.repo.prefix import Snapshot
from cnf.tools.schemas import TOOLS_JSON

WORK_ORDER_SCHEMA = {
    "type": "object",
    "required": ["ticket_id", "goal", "likely_files", "constraints", "acceptance", "depends_on"],
    "properties": {
        "ticket_id": {"type": "string"},
        "goal": {"type": "string", "description": "One or two sentences"},
        "likely_files": {"type": "array", "items": {"type": "string"}},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "acceptance": {"type": "array", "items": {"type": "string"}, "description": "Plain-language checks"},
        "depends_on": {"type": "array", "items": {"type": "string"}, "description": "Ticket IDs"},
        "repo_map_excerpt": {"type": "string", "description": "Optional compact map of the relevant area"},
    },
}


@dataclass(frozen=True)
class System:
    """A system message plus the identity of the part meant to be reused between calls."""

    text: str
    sha256: str

    @property
    def message(self) -> dict:
        return {"role": "system", "content": self.text}


def _system(text: str, tools: bool) -> System:
    return System(text, hashlib.sha256((text + (TOOLS_JSON if tools else "")).encode()).hexdigest())


def ticket_text(ticket: dict) -> str:
    return f"{ticket['title']}\n{ticket['body']}"


class Layout:
    def __init__(
        self, kind: str, run_id: str, builder: Snapshot | None = None, boss: Snapshot | None = None, max_turns: int = 40
    ):
        self.kind, self.run_id, self.builder, self.boss = kind, run_id, builder, boss
        self.policy = fill("tool_policy", max_turns=max_turns)
        self.repo_map: str | None = None  # mapped layout: set once, before the first Builder prompt
        self._static: dict[str, System] = {}
        self._bodies: dict[tuple, str] = {}

    # -- system messages ---------------------------------------------------------------

    def builder_blocks(self, relevance_to: str | None = None) -> str:
        if self.kind == "mapped":
            if self.repo_map is None:
                raise ValueError("the Boss has not written the repository map yet")
            text = f"=== BEGIN REPOSITORY MAP ===\n{self.repo_map.strip()}\n=== END REPOSITORY MAP ===\n"
            return "\n".join([template("builder_system"), self.policy, text, template("format_rules")])
        return "\n".join([template("builder_system"), self.policy, self.builder.render(relevance_to), template("format_rules")])

    def boss_blocks(self, relevance_to: str | None = None) -> str:
        schema = json.dumps(WORK_ORDER_SCHEMA, sort_keys=True, indent=1)
        return "\n".join([template("boss_system"), self.boss.render(relevance_to), "WORK ORDER SCHEMA", schema, ""])

    def system(self, role: str, ticket: dict | None = None, attempt: int = 0) -> System:
        """The system message for one call. Only the naive layout varies between calls."""
        if self.kind == "naive" and ticket is not None:
            key = (role, ticket["ticket_id"])
            if key not in self._bodies:
                blocks = self.builder_blocks if role == "builder" else self.boss_blocks
                self._bodies[key] = blocks(ticket_text(ticket))
            header = f"Run {self.run_id} | Ticket {ticket['ticket_id']} | Attempt {attempt} | {now()}\n\n"
            return _system(header + self._bodies[key], role == "builder")
        if role not in self._static:
            if self.kind == "plain":
                text = "\n".join([template("single_system"), self.policy, template("format_rules")])
            else:
                text = self.builder_blocks() if role == "builder" else self.boss_blocks()
            self._static[role] = _system(text, role == "builder")
        return self._static[role]

    # -- tails -------------------------------------------------------------------------

    def builder_tail(
        self, ticket: dict, work_order: dict | None, lessons: list[str] = (), backlog: list[dict] = ()
    ) -> list[dict]:
        if self.kind == "plain":
            listing = "\n".join(f"- {t['ticket_id']}: {t['title']}" for t in backlog)
            text = f"BACKLOG\n{listing}\n\nCURRENT TICKET {ticket['ticket_id']}\n{ticket_text(ticket)}"
            return [{"role": "user", "content": text}]
        order = json.dumps(work_order, sort_keys=True, ensure_ascii=False, indent=1)
        tail = [{"role": "user", "content": f"WORK ORDER\n{order}\n\nTICKET\n{ticket_text(ticket)}"}]
        if lessons:
            tail.append({"role": "user", "content": "LESSONS FROM EARLIER TICKETS\n" + "\n".join(f"- {x}" for x in lessons)})
        return tail

    def boss_plan(self, ticket: dict, backlog: list[dict]) -> str:
        listing = "\n".join(f"- {t['ticket_id']}: {t['title']}" for t in backlog)
        return fill("boss_plan", backlog=listing, ticket_id=ticket["ticket_id"], title=ticket["title"], body=ticket["body"])

    def boss_backlog(self, backlog: list[dict]) -> str:
        """One request for the repository map and every work order."""
        return fill(
            "boss_backlog", count=len(backlog), tickets="\n\n".join(f"{t['ticket_id']}: {ticket_text(t)}" for t in backlog)
        )

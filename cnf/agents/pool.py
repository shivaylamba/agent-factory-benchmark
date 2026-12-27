"""Takes tickets from dispatch to a terminal state, with N workers or a single one."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from cnf.agents.boss import Boss
from cnf.agents.builder import Builder, Conversation, make_box
from cnf.agents.lessons import Lessons
from cnf.cache.layouts import Layout
from cnf.config import Config
from cnf.gate.gate import Gate
from cnf.ledger.jsonl import Ledger, now
from cnf.llm.budget import BudgetExceeded
from cnf.workspace.worktrees import Workspace


@dataclass
class TicketState:
    ticket: dict
    status: str = "pending"  # pending | running | merged | handed_back | not_finished
    attempts: int = 0
    strikes: int = 0
    conflict_restarts: int = 0
    claimed_done: bool = False
    reason: str = ""
    dispatch_ts: str | None = None
    terminal_ts: str | None = None
    started: float = 0.0
    seconds_before: float = 0.0  # worked before the run was resumed
    seconds: float | None = None
    work_order: dict | None = None
    findings: list[str] = field(default_factory=list)

    @property
    def terminal(self) -> bool:
        return self.status in ("merged", "handed_back", "not_finished")


class Pool:
    def __init__(self, cfg: Config, ledger: Ledger, layout: Layout, gate: Gate, workspace: Workspace, client, model: str,
                 tickets: list[dict], seed: int, workers: int, boss: Boss | None = None, lessons: Lessons | None = None,
                 review_all: bool = False):  # fmt: skip
        self.cfg, self.ledger, self.layout, self.gate, self.ws = cfg, ledger, layout, gate, workspace
        self.client, self.model, self.boss, self.lessons, self.workers = client, model, boss, lessons, workers
        self.review_all = review_all  # the Boss reads every change before the gate does
        order = list(tickets)
        random.Random(seed).shuffle(order)
        self.backlog = order
        self.states = {t["ticket_id"]: TicketState(t) for t in order}
        self.changed = asyncio.Condition()

    # -- scheduling --------------------------------------------------------------------

    def next_ready(self) -> TicketState | None:
        """The first pending ticket whose declared dependencies are all settled."""
        pending = [s for s in self.states.values() if s.status == "pending"]
        for state in pending:
            deps = (state.work_order or {}).get("depends_on", [])
            if all(self.states[d].terminal for d in deps if d in self.states):
                return state
        running = any(s.status == "running" for s in self.states.values())
        return pending[0] if pending and not running else None  # a dependency cycle: just start one

    async def _take(self) -> TicketState | None:
        async with self.changed:
            while True:
                if not any(s.status == "pending" for s in self.states.values()):
                    return None
                state = self.next_ready()
                if state:
                    state.status = "running"
                    return state
                await self.changed.wait()

    async def plan_backlog(self) -> None:
        """A5: one Boss call plans everything and writes the map that heads every Builder prompt."""
        self.layout.repo_map, orders = await self.boss.plan_backlog()
        for tid, order in orders.items():
            self.states[tid].work_order = order

    def restore(self, resume) -> None:
        """Take over the plan and the progress of an earlier part of this run."""
        self.layout.repo_map = resume.repo_map or self.layout.repo_map
        for tid, order in resume.orders.items():
            self.states[tid].work_order = order
        for tid, values in resume.tickets.items():
            for key, value in values.items():
                setattr(self.states[tid], key, value)

    async def plan_all(self) -> None:
        if not self.boss:
            return
        first, *rest = self.backlog  # the first call fills the Boss's cached prefix for the others
        self.states[first["ticket_id"]].work_order = await self.boss.plan(first)
        orders = await asyncio.gather(*(self.boss.plan(t) for t in rest))
        for ticket, order in zip(rest, orders, strict=True):
            self.states[ticket["ticket_id"]].work_order = order

    async def run(self) -> None:
        first_reply = asyncio.Event()
        if not self.cfg.cache.staggered_builder_start or self.workers == 1 or self.layout.kind == "plain":
            first_reply.set()

        async def worker(index: int):
            if index:
                await first_reply.wait()
            builder = Builder(self.cfg, self.client, self.ledger, self.layout, f"b{index + 1}", self.model)
            if index == 0 and not first_reply.is_set():
                asyncio.get_running_loop().create_task(self._release(first_reply))
            while state := await self._take():
                try:
                    await self._work(builder, state)
                finally:
                    if not state.terminal:
                        state.status, state.reason = "not_finished", state.reason or "run stopped"
                    state.terminal_ts = now()
                    state.seconds = round(state.seconds_before + time.monotonic() - state.started, 2)
                    async with self.changed:
                        self.changed.notify_all()

        async with asyncio.TaskGroup() as group:
            for i in range(self.workers):
                group.create_task(worker(i))

    async def _release(self, event: asyncio.Event) -> None:
        """Let the other Builders start once the first Builder call has returned."""
        cache = self.client.cache
        for _ in range(3000):
            if any(role == "builder" for _, role in cache.first_prefix):
                break
            await asyncio.sleep(0.1)
        event.set()

    # -- one ticket --------------------------------------------------------------------

    def _conversation(self, state: TicketState) -> Conversation:
        lessons = list(self.lessons.items) if self.lessons else []
        conv = Conversation(state.ticket, self.layout.builder_tail(state.ticket, state.work_order, lessons, self.backlog))
        if state.findings:
            text = "You are starting again from the latest main. Findings from earlier attempts:\n\n" + "\n\n".join(
                state.findings
            )
            conv.add({"role": "user", "content": text})
        return conv

    async def _work(self, builder: Builder, state: TicketState) -> None:
        ticket, tid, f = state.ticket, state.ticket["ticket_id"], self.cfg.factory
        state.dispatch_ts, state.started = state.dispatch_ts or now(), time.monotonic()
        self.ledger.emit("ticket_dispatched", ticket_id=tid, worker_id=builder.worker_id)
        path = await asyncio.to_thread(self.ws.create, tid)
        conv = self._conversation(state)
        try:
            while True:
                state.attempts += 1
                box = make_box(path, self.cfg, self.gate.runner)
                result = await builder.attempt(conv, box, state.attempts, diff=lambda p=path: self._diff(p, tid))
                state.claimed_done = result.ended == "submit"
                await asyncio.to_thread(self.ws.commit, path, f"{tid}: attempt {state.attempts}")
                if self.review_all:
                    result = await self._review(builder, conv, box, state, path, result)
                self.ledger.emit("attempt_submitted", ticket_id=tid, attempt=state.attempts, ended=result.ended, turns=result.turns,
                                 claimed_done=state.claimed_done, summary=result.summary[:1000])  # fmt: skip
                verdict = await asyncio.to_thread(self.gate.check, ticket, path, result.summary, state.strikes + 1)
                state.strikes += verdict.kind == "reject"
                self.ledger.emit("gate_verdict", ticket_id=tid, attempt=state.attempts, kind=verdict.kind, failed_check=verdict.failed_check,
                                 files_changed=verdict.files_changed, feedback=verdict.feedback, strike=state.strikes, flaky=verdict.flaky,
                                 duration_s=verdict.duration_s, wait_s=verdict.wait_s)  # fmt: skip
                if verdict.kind == "pass":
                    await self._save_diff(state, path, merged=True)
                    state.status = "merged"
                    self.ledger.emit(
                        "ticket_merged", ticket_id=tid, attempt=state.attempts, main=self.ws.landed.get(tid, ("", ""))[1]
                    )
                    return
                if verdict.kind == "conflict":
                    state.conflict_restarts += 1
                    self.ledger.emit("conflict_restart", ticket_id=tid, attempt=state.attempts, restarts=state.conflict_restarts)
                    if state.conflict_restarts > f.max_conflict_restarts:
                        return await self._hand_back(state, path, "too many conflict restarts")
                    path = await asyncio.to_thread(self.ws.create, tid)
                    conv = self._conversation(state)
                    continue
                state.findings.append(verdict.feedback)
                if self.lessons:
                    await self.lessons.learn(ticket, verdict.feedback, state.attempts)
                if state.strikes >= f.max_strikes:
                    return await self._hand_back(state, path, "three strikes" if f.max_strikes == 3 else "out of strikes")
                conv.add({"role": "user", "content": verdict.feedback})
                if (
                    self.boss
                    and not self.review_all
                    and f.boss_review_after_strikes
                    and state.strikes >= f.boss_review_after_strikes
                ):
                    advice = await self.boss.review(ticket, self.ws.diff(path), verdict.feedback, state.attempts, state.strikes)
                    if advice:
                        conv.add({"role": "user", "content": "REVIEW FROM THE BOSS\n" + advice})
        except BudgetExceeded as exc:
            if exc.scope != "ticket":
                raise
            await self._hand_back(state, path, "ticket budget reached")
        finally:
            await asyncio.to_thread(self.ws.remove, tid)

    async def _review(self, builder: Builder, conv: Conversation, box, state: TicketState, path, result):
        """Let the Boss ask for changes once. The Builder's second version goes to the gate whatever the Boss would say."""
        tid, diff = state.ticket["ticket_id"], await asyncio.to_thread(self.ws.diff, path)
        if not diff.strip():
            return result
        approved, advice = await self.boss.review_submission(
            state.ticket, diff, state.findings[-1] if state.findings else "", state.attempts
        )
        if approved:
            return result
        text = "The Boss reviewed your change and asks for changes before it goes to the test gate:\n"
        conv.add(
            {
                "role": "user",
                "content": text + advice + "\n\nCheck this against the code, correct what is wrong, and submit again.",
            }
        )
        result = await builder.attempt(conv, box, state.attempts, diff=lambda: self._diff(path, tid))
        state.claimed_done = result.ended == "submit"
        await asyncio.to_thread(self.ws.commit, path, f"{tid}: attempt {state.attempts}, after review")
        return result

    def _diff(self, path, tid: str) -> str:
        self.ws.commit(path, f"{tid}: work in progress")
        return self.ws.diff(path)

    async def _save_diff(self, state: TicketState, path, merged: bool) -> None:
        out = self.ledger.run_dir / "artifacts"
        out.mkdir(exist_ok=True)
        tid = state.ticket["ticket_id"]
        landed = merged and tid in self.ws.landed  # nothing lands in independent mode
        text = self.ws.landed_diff(tid) if landed else self.ws.diff(path)
        (out / f"{tid}.{'merged' if merged else 'handed_back'}.diff").write_text(text, errors="surrogateescape")

    async def _hand_back(self, state: TicketState, path, reason: str) -> None:
        await self._save_diff(state, path, merged=False)
        state.status, state.reason = "handed_back", reason
        self.ledger.emit("ticket_handed_back", ticket_id=state.ticket["ticket_id"], attempt=state.attempts, reason=reason)

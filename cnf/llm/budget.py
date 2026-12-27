"""Budget circuit breakers.

Every call reserves its worst-case cost before it is sent, so parallel Builders cannot
each pass the check and then overspend together. Spend also persists across commands in
an append-only file, which is what enforces the project-wide limit.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from cnf.config import Budget
from cnf.ledger.jsonl import now


class BudgetExceeded(RuntimeError):
    def __init__(self, scope: str, limit: float, would_be: float):
        super().__init__(f"{scope} budget: next call could reach {would_be:.4f}, limit {limit}")
        self.scope, self.limit, self.would_be = scope, limit, would_be


@dataclass
class Reservation:
    ticket: str | None
    usd: float
    tokens: int


class SpendFile:
    def __init__(self, path: Path | None):
        self.path = path

    def total(self, label: str | None = None) -> float:
        if not self.path or not self.path.exists():
            return 0.0
        rows = [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
        return sum(r["usd"] for r in rows if label in (None, r["label"]))

    def add(self, label: str, usd: float) -> None:
        if self.path and usd > 0:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps({"ts": now(), "label": label, "usd": round(usd, 6)}) + "\n")


class BudgetTracker:
    CHECKPOINT_USD = 0.25

    def __init__(self, cfg: Budget, label: str, spend: SpendFile, on_event=lambda event, **kw: None):
        self.cfg, self.label, self.spend, self.on_event = cfg, label, spend, on_event
        self.before = spend.total()
        self.run_usd, self.run_tokens = 0.0, 0
        self.ticket_usd: dict[str | None, float] = defaultdict(float)
        self._held_usd, self._held_tokens = 0.0, 0
        self._held_ticket: dict[str | None, float] = defaultdict(float)
        self._unsaved = 0.0
        self._warned: set = set()
        self._lock = threading.Lock()

    def restore(self, calls: list[dict]) -> None:
        """Carry over what a resumed run spent earlier. Whatever had not reached the spend file yet is written there."""
        for c in calls:
            self.run_usd += c["cost_usd"]
            self.run_tokens += c["prompt_tokens"]
            self.ticket_usd[c["ticket_id"]] += c["cost_usd"]
        recorded = self.spend.total(self.label)
        self.before -= recorded  # it is part of run_usd now
        self._unsaved = self.run_usd - recorded
        self._flush()

    def reserve(self, ticket: str | None, usd: float, tokens: int) -> Reservation:
        c = self.cfg
        with self._lock:
            run = self.run_usd + self._held_usd + usd
            checks = [
                ("total", c.max_usd_total, self.before + run),
                ("run", c.max_usd_per_run, run),
                ("run_tokens", c.max_prompt_tokens_per_run, self.run_tokens + self._held_tokens + tokens),
            ]
            if ticket:
                checks.append(("ticket", c.max_usd_per_ticket, self.ticket_usd[ticket] + self._held_ticket[ticket] + usd))
            for scope, limit, would_be in checks:
                if would_be > limit:
                    raise BudgetExceeded(scope, limit, would_be)
            self._held_usd += usd
            self._held_tokens += tokens
            self._held_ticket[ticket] += usd
        return Reservation(ticket, usd, tokens)

    def settle(self, res: Reservation, usd: float, tokens: int) -> None:
        """Replace a reservation with what the call really used (0 if it never completed)."""
        warnings = []
        with self._lock:
            self._held_usd -= res.usd
            self._held_tokens -= res.tokens
            self._held_ticket[res.ticket] -= res.usd
            self.run_usd += usd
            self.run_tokens += tokens
            self.ticket_usd[res.ticket] += usd
            self._unsaved += usd
            if self._unsaved >= self.CHECKPOINT_USD:
                self._flush()
            c = self.cfg
            for scope, used, limit in [
                ("total", self.before + self.run_usd, c.max_usd_total),
                ("run", self.run_usd, c.max_usd_per_run),
                (f"ticket:{res.ticket}", self.ticket_usd[res.ticket] if res.ticket else 0, c.max_usd_per_ticket),
            ]:
                if used >= c.warn_at_fraction * limit and scope not in self._warned:
                    self._warned.add(scope)
                    warnings.append({"scope": scope, "used_usd": used, "limit_usd": limit})
        for w in warnings:
            self.on_event("budget_warning", **w)

    def _flush(self) -> None:
        self.spend.add(self.label, self._unsaved)
        self._unsaved = 0.0

    def close(self) -> None:
        with self._lock:
            self._flush()

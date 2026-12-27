"""Append-only event log. events.jsonl is the source of truth; SQLite is derived from it."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

from cnf.ledger.db import Database

EVENT_TYPES = {
    "run_start", "run_resumed", "run_end", "llm_call", "ticket_dispatched", "work_order", "tool_call", "attempt_submitted",
    "gate_verdict", "conflict_restart", "ticket_merged", "ticket_handed_back", "ticket_result", "lesson_added",
    "boss_review", "boss_submission_review", "repo_map", "history_reset", "budget_warning", "budget_stop", "final_verification", "error",
}  # fmt: skip

# Nebius keys look like "v1.<base64>.<...>"; also catch generic bearer tokens.
_SECRET = re.compile(
    r"\bv1\.[A-Za-z0-9_\-]{20,}(?:\.[A-Za-z0-9_\-]+)*|(?i:bearer)\s+[A-Za-z0-9._\-]{20,}|\beyJ[A-Za-z0-9_\-]{20,}[A-Za-z0-9._\-]*"
)


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Ledger:
    def __init__(self, run_dir: Path, common: dict, sqlite: bool = True):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.common = common
        path = self.run_dir / "events.jsonl"
        cut_off = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
        self._file = path.open("a", encoding="utf-8")
        if cut_off:  # an interrupted run can end in the middle of a line
            self._file.write("\n")
        self._db = Database(self.run_dir / "ledger.sqlite") if sqlite else None
        self._lock = threading.Lock()

    def emit(self, event: str, **fields) -> dict:
        if event not in EVENT_TYPES:
            raise ValueError(f"unknown event type {event!r}")
        row = {"event": event, "ts": now(), **self.common, **fields}
        line = redact(json.dumps(row, ensure_ascii=False, default=str))
        with self._lock:
            self._file.write(line + "\n")
            self._file.flush()
            if self._db:
                self._db.mirror(json.loads(line))
        return row

    def close(self) -> None:
        with self._lock:
            self._file.close()
            if self._db:
                self._db.close()


def read_events(path: Path) -> list[dict]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a truncated last line from an interrupted run
    return rows


def active_clock(events: list[dict]):
    """A function from a timestamp to the seconds the run had been working by then, without the pauses of a resumed run."""

    def seconds(ts: str) -> float:
        return datetime.fromisoformat(ts).timestamp()

    start = seconds(events[0]["ts"])
    pauses = [(seconds(e["stopped_at"]), seconds(e["ts"])) for e in events if e["event"] == "run_resumed"]

    def active(ts: str) -> float:
        t = seconds(ts)
        return t - start - sum(min(t, end) - stop for stop, end in pauses if t > stop)

    return active

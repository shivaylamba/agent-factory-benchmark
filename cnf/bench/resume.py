"""Continue a run that was cut off, for example because its machine restarted.

The event log is enough: it holds the plan, every verdict and every call, and artifacts/ holds the merged changes. Tickets that were
in progress begin their current attempt again, from the latest main and with the feedback of earlier attempts.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from cnf.bench.architectures import ARCHITECTURES
from cnf.config import Config
from cnf.ledger.jsonl import active_clock, now, read_events

# Settings that may differ from the recorded ones: neither changes what a model is shown.
MAY_CHANGE = {("budget", "max_usd_per_run"), ("factory", "submission_review_max_tokens")}


@dataclass
class Resume:
    run_id: str
    run_dir: Path
    prefix_sha256: str
    stopped_at: str
    active_s: float
    changed: dict
    calls: list[dict]
    repo_map: str = ""
    orders: dict[str, dict] = field(default_factory=dict)
    merged: list[str] = field(default_factory=list)  # in the order in which they landed
    tickets: dict[str, dict] = field(default_factory=dict)  # ticket -> values for its TicketState


def changed_settings(recorded: dict, cfg: Config) -> dict[str, list]:
    current = json.loads(json.dumps(cfg.model_dump()))
    out = {}
    for section in sorted(recorded.keys() | current.keys()):
        old, new = recorded.get(section, {}), current.get(section, {})
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                out[f"{section}.{key}"] = [old.get(key), new.get(key)]
    return out


def _tickets(events: list[dict], max_strikes: int) -> dict[str, dict]:
    seconds = active_clock(events)
    rows: dict[str, dict] = defaultdict(lambda: {"attempts": 0, "findings": []})
    working: dict[str, float] = {}  # since when, on the clock that leaves out pauses
    for e in events:
        tid, kind = e.get("ticket_id"), e["event"]
        if kind == "ticket_dispatched":
            rows[tid].setdefault("dispatch_ts", e["ts"])
            working.setdefault(tid, seconds(e["ts"]))
        elif kind == "attempt_submitted":
            rows[tid]["claimed_done"] = e["claimed_done"]
        elif kind == "gate_verdict" and e["kind"] != "pass":  # a pass without a merge never took effect
            rows[tid] |= {"attempts": e["attempt"], "strikes": e["strike"]}
            if e["kind"] == "reject":
                rows[tid]["findings"].append(e["feedback"])
        elif kind == "conflict_restart":
            rows[tid]["conflict_restarts"] = e["restarts"]
        elif kind in ("ticket_merged", "ticket_handed_back"):
            rows[tid] |= {"attempts": e["attempt"], "status": "merged" if kind == "ticket_merged" else "handed_back",
                          "reason": e.get("reason", ""), "terminal_ts": e["ts"],
                          "seconds": round(seconds(e["ts"]) - working[tid], 2)}  # fmt: skip
    for tid, row in rows.items():
        if "status" not in row:
            row["seconds_before"] = seconds(events[-1]["ts"]) - working[tid]
            if row.get("strikes", 0) >= max_strikes:  # cut off just before it was handed back
                row |= {"status": "handed_back", "reason": "out of strikes", "terminal_ts": now(), "seconds": round(row["seconds_before"], 2)}  # fmt: skip
    return dict(rows)


def load_unfinished(run_dir: Path, cfg: Config) -> Resume | None:
    """The state of a stopped run, or None if it stopped before planning was done. Raises if it used other settings."""
    events = read_events(run_dir / "events.jsonl")
    start = events[0]
    spec = ARCHITECTURES[start["architecture"]]
    if spec.lessons:
        raise ValueError(f"{start['run_id']}: runs with lessons cannot be resumed")
    orders = {e["ticket_id"]: e["work_order"] for e in events if e["event"] == "work_order"}
    if spec.boss and len(orders) < start["tickets_total"]:
        return None
    changed = changed_settings(start["config"], cfg)
    refused = [k for k in changed if tuple(k.split(".", 1)) not in MAY_CHANGE]
    if refused:
        raise ValueError(f"{start['run_id']} was started with other settings, so it cannot be resumed: {', '.join(refused)}")
    maps = [e["text"] for e in events if e["event"] == "repo_map"]
    return Resume(
        start["run_id"], run_dir, start["prefix_sha256"], events[-1]["ts"], active_clock(events)(events[-1]["ts"]), changed,
        [e for e in events if e["event"] == "llm_call"], maps[-1] if maps else "", orders,
        [e["ticket_id"] for e in events if e["event"] == "ticket_merged"], _tickets(events, cfg.factory.max_strikes),
    )  # fmt: skip


def find_unfinished(runs_dir: Path, key: tuple, tickets_total: int, cfg: Config) -> Resume | None:
    """The latest run with this Cell key that has no results yet."""
    from cnf.bench.runner import Cell

    paths = [p.parent for p in Path(runs_dir).glob("*/events.jsonl") if not (p.parent / "results.json").exists()]
    found = []
    for path in paths:
        with (path / "events.jsonl").open(encoding="utf-8") as f:
            try:
                e = json.loads(f.readline())
            except json.JSONDecodeError:
                continue
        if e.get("event") != "run_start" or e.get("tickets_total") != tickets_total or e.get("mode") != cfg.benchmark.mode:
            continue
        cell = Cell(
            e["architecture"], e["seed"], e["repeat"], e["builders"], e["boss_model"] or "", e["builder_model"], e.get("tag", "")
        )
        if cell.key == key:
            found.append((e["ts"], path))
    return load_unfinished(max(found)[1], cfg) if found else None

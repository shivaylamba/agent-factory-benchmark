"""Rebuild a recorded run's final main from its merged diffs and verify it again."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from cnf.bench.verify import final_verification
from cnf.gate.gate import HiddenTests
from cnf.ledger.jsonl import read_events
from cnf.sandbox.docker_runner import DockerRunner
from cnf.workspace.worktrees import Workspace


def reverify(cfg, run_dir: Path, tickets: list[dict], base_tree: Path, root: Path) -> dict:
    recorded = json.loads((run_dir / "results.json").read_text())
    ids = {t["ticket_id"] for t in recorded["tickets"]}
    tickets = [t for t in tickets if t["ticket_id"] in ids]
    work = root / "work" / "verify" / recorded["run_id"]
    shutil.rmtree(work, ignore_errors=True)
    ws = Workspace(work / "ws", base_tree)
    merged = [e["ticket_id"] for e in read_events(run_dir / "events.jsonl") if e["event"] == "ticket_merged"]
    for tid in merged:
        ws.replay(tid, run_dir / "artifacts" / f"{tid}.merged.diff")
    hidden = HiddenTests(tickets, root, base_tree, work / "hidden")
    final = final_verification(ws.repo, work / "final", tickets, merged, hidden, DockerRunner(cfg.gate))
    shutil.rmtree(work, ignore_errors=True)
    same = sorted(final["verified"]) == sorted(recorded["final"]["verified"])
    return {"run_id": recorded["run_id"], "matches_recorded": same, **final}

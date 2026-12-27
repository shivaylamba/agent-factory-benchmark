"""Prove the ticket set: fail-to-pass three times per ticket, the gate's own test selection, then every fix through the real gate.

Usage: python scripts/confirm_tickets.py repeat|select|union|gold
"""

import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cnf.bench.curate import Candidate, apply, split_patch, validate
from cnf.bench.verify import final_verification
from cnf.config import ROOT, load_config
from cnf.gate.feedback import hidden_feedback
from cnf.gate.gate import Gate, HiddenTests
from cnf.repo.prepare import BASE, SOURCE
from cnf.sandbox.docker_runner import DockerRunner
from cnf.workspace.worktrees import Workspace

cfg = load_config()
tickets = [json.loads(line) for line in (ROOT / "bench/tickets/manifest.jsonl").read_text().splitlines()]
source, base = (ROOT / SOURCE).resolve(), (ROOT / BASE).resolve()


def repeat() -> dict:
    work = ROOT / "work" / "confirm"
    work.mkdir(parents=True, exist_ok=True)
    runner = DockerRunner(cfg.gate, max_cpus=4)

    def one(t):
        code, tests, code_files, test_files = split_patch(source, t["fix_commit"] + "^", t["fix_commit"], cfg)
        cand = Candidate(t["fix_commit"], "", t["title"], "", code_files, test_files, 0, code, tests)
        cand = validate(cand, base, work.resolve(), runner, cfg.repo.runnable_test_globs, repeats=3)
        ok = cand.status == "validated" and cand.fail_to_pass == t["fail_to_pass"]
        print(t["ticket_id"], "ok" if ok else f"PROBLEM {cand.reason}", flush=True)
        return t["ticket_id"], ok

    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(one, tickets))


def select() -> dict:
    """The gate's own hidden-test job must fail on the base and pass with the reference fix, for every ticket."""
    work = (ROOT / "work" / "select").resolve()
    runner = DockerRunner(cfg.gate, max_cpus=4)
    ws, hidden = Workspace(work / "ws", base), HiddenTests(tickets, ROOT, base, work / "hidden")

    def one(t):
        tid = t["ticket_id"]
        path = ws.create(tid)
        before = hidden.run(runner, path, [tid])[tid]
        failing = hidden.failures(tid, before)
        feedback = hidden_feedback(failing, hidden.text[tid], before.timed_out)
        applied = apply(path, split_patch(source, t["fix_commit"] + "^", t["fix_commit"], cfg)[0])
        after = hidden.failures(tid, hidden.run(runner, path, [tid])[tid])
        ok = applied and not after and len(failing) == len(t["fail_to_pass"]) and all(f.get("message") for f in failing)
        print(tid, "ok" if ok else f"PROBLEM {len(failing)} fail before, {len(after)} after", "\n  ", feedback[:700], flush=True)
        return tid, ok

    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(one, tickets))


def gold() -> dict:
    """Reference fixes go through the gate in a shuffled order, on an accumulating main, as in a run."""
    work = (ROOT / "work" / "gold").resolve()
    runner = DockerRunner(cfg.gate)
    ws, hidden = Workspace(work / "ws", base), HiddenTests(tickets, ROOT, base, work / "hidden")
    gate = Gate(cfg, ws, runner, hidden)
    order = random.Random(cfg.benchmark.seeds[0]).sample(tickets, len(tickets))
    verdicts = {}
    for t in order:
        tid = t["ticket_id"]
        path = ws.create(tid)
        if not apply(path, split_patch(source, t["fix_commit"] + "^", t["fix_commit"], cfg)[0]):
            verdicts[tid] = "does not apply on top of the earlier fixes"
        else:
            ws.commit(path, tid)
            v = gate.check(t, path, "reference fix", 1)
            verdicts[tid] = v.kind if v.kind == "pass" else f"{v.kind} {v.failed_check}: {v.feedback[:600]}"
            print(f"{tid} {v.duration_s:.0f}s", end=" ")
        print(tid, verdicts[tid], flush=True)
        ws.remove(tid)
    final = final_verification(ws.repo, work / "final", tickets, gate.merged, hidden, runner)
    return {"verdicts": verdicts, "suite_ok": final["suite_ok"], "suite_failures": final["suite_failures"],
            "verified": len(final["verified"]), "broken_merges": final["broken_merges"]}  # fmt: skip


def union() -> dict:
    """All reference fixes together: the full suite and every ticket's hidden tests, judged like a finished run."""
    work = (ROOT / "work" / "union").resolve()
    ws, hidden = Workspace(work / "ws", base), HiddenTests(tickets, ROOT, base, work / "hidden")
    order = random.Random(cfg.benchmark.seeds[0]).sample(tickets, len(tickets))
    conflicts = []
    for t in order:
        if apply(ws.repo, split_patch(source, t["fix_commit"] + "^", t["fix_commit"], cfg)[0]):
            ws.commit(ws.repo, t["ticket_id"])
        else:
            conflicts.append(t["ticket_id"])
    final = final_verification(ws.repo, work / "final", tickets, [t["ticket_id"] for t in order], hidden, DockerRunner(cfg.gate))
    return {"does_not_apply": conflicts, "suite_ok": final["suite_ok"], "suite_failures": final["suite_failures"],
            "suite_passed": final["suite_passed"], "verified": len(final["verified"]), "broken_merges": final["broken_merges"]}  # fmt: skip


if __name__ == "__main__":
    mode = sys.argv[1]
    result = {"repeat": repeat, "select": select, "gold": gold, "union": union}[mode]()
    Path(ROOT / "work" / f"confirm_{mode}.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1) if mode in ("gold", "union") else f"{sum(result.values())}/{len(result)} confirmed")

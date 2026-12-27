"""Final verification: a clean checkout of final main, judged independently of the gate."""

from __future__ import annotations

import shutil
from pathlib import Path

from cnf.gate.gate import HiddenTests
from cnf.gitutil import git
from cnf.sandbox.docker_runner import DockerRunner, rerun_job


def final_verification(
    repo: Path, scratch: Path, tickets: list[dict], merged: list[str], hidden: HiddenTests, runner: DockerRunner
) -> dict:
    clean = Path(scratch).resolve()
    shutil.rmtree(clean, ignore_errors=True)
    git(Path(repo), "clone", "-q", "--no-hardlinks", "--branch", "main", str(Path(repo).resolve()), str(clean))
    try:
        suite = runner.suite(clean)
        failing = {f["id"] for f in suite.failures}
        if failing and len(failing) <= 20 and all("::" in i for i in failing):  # same majority rule as the gate
            again = [runner.run(clean, [rerun_job("again", sorted(failing))])["again"] for _ in range(2)]
            failing = {i for i in failing if any(i not in r.ids("passed") for r in again)}
            suite_ok = not failing and bool(suite.tests)
        else:
            suite_ok = suite.ok
        ids = [t["ticket_id"] for t in tickets]
        results = hidden.run(runner, clean, ids)
        passing = [i for i in ids if not hidden.failures(i, results[i])]
        return {
            "suite_ok": suite_ok, "suite_failures": sorted(failing)[:50],
            "suite_passed": len(suite.ids("passed")), "hidden_passing": passing,
            "verified": [i for i in merged if suite_ok and i in passing],
            "broken_merges": [i for i in merged if i not in passing],
            "fixed_incidentally": [i for i in passing if i not in merged],
            "final_commit": git(clean, "rev-parse", "HEAD").stdout.strip(),
        }  # fmt: skip
    finally:
        shutil.rmtree(clean, ignore_errors=True)

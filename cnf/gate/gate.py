"""The merge gate. Plain code: it never asks a model whether a change is correct.

Checks, in order: application code only, up to date with main, existing tests, hidden tests
(this ticket's and every merged ticket's). Checks and merges are serialised behind one lock.
"""

from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from cnf.config import Config
from cnf.gate.feedback import HiddenText, existing_feedback, hidden_feedback, render
from cnf.gitutil import git
from cnf.globs import matches
from cnf.sandbox.docker_runner import DockerRunner, Job, rerun_job
from cnf.workspace.worktrees import Workspace


@dataclass
class Verdict:
    kind: str  # pass | reject | conflict
    failed_check: str | None = None
    feedback: str = ""
    files_changed: list[str] = field(default_factory=list)
    flaky: list[str] = field(default_factory=list)
    duration_s: float = 0.0
    wait_s: float = 0.0


class HiddenTests:
    """Materialises each ticket's held-out test files outside every worktree."""

    def __init__(self, tickets: list[dict], root: Path, base_tree: Path, scratch: Path):
        self.scratch = Path(scratch).resolve()
        self.f2p = {t["ticket_id"]: list(t["fail_to_pass"]) for t in tickets}
        self.text: dict[str, HiddenText] = {}
        if self.scratch.exists():
            shutil.rmtree(self.scratch)
        self.scratch.mkdir(parents=True)
        for t in tickets:
            patch = (Path(root) / t["test_patch_path"]).read_text(encoding="utf-8")
            self.text[t["ticket_id"]] = HiddenText(patch)
            self._materialise(t["ticket_id"], patch, Path(base_tree).resolve())

    def _materialise(self, ticket_id: str, patch: str, base_tree: Path) -> None:
        # Tests never change on main, so a patch made against the base always applies to the base's files.
        tree = self.scratch / "tmp"
        git(self.scratch, "clone", "-q", "--shared", str(base_tree), str(tree))
        git(tree, "apply", "--whitespace=nowarn", "-", input=patch)
        out = git(tree, "status", "--porcelain", "-z", "--untracked-files=all").stdout
        for entry in filter(None, out.split("\0")):
            name = entry[3:]
            if (tree / name).is_file():
                dest = self.scratch / ticket_id / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(tree / name, dest)
        shutil.rmtree(tree)

    def job(self, ticket_id: str) -> Job:
        job = rerun_job(ticket_id, self.f2p[ticket_id], overlay=ticket_id)
        job.args.append("--assert=plain")
        return job

    def run(self, runner: DockerRunner, repo: Path, ticket_ids: list[str]) -> dict:
        return runner.run(repo, [self.job(t) for t in ticket_ids], overlays=self.scratch) if ticket_ids else {}

    def failures(self, ticket_id: str, result) -> list[dict]:
        """Failing or missing fail-to-pass tests. Empty means the ticket's checks pass."""
        passed = result.ids("passed")
        missing = [i for i in self.f2p[ticket_id] if i not in passed]
        return [result.tests.get(i, {"id": i, "message": _collection_error(result)}) for i in missing]


def _collection_error(result) -> str:
    for row in result.failures:
        if "::" not in row["id"]:
            return row.get("message", "").strip().splitlines()[-1] if row.get("message") else ""
    return ""


class Gate:
    def __init__(self, cfg: Config, workspace: Workspace, runner: DockerRunner, hidden: HiddenTests, accumulate: bool = True):
        self.cfg, self.ws, self.runner, self.hidden = cfg, workspace, runner, hidden
        self.accumulate = accumulate  # False in independent mode: verdicts only, main never moves
        self.merged: list[str] = []
        self.lock = threading.Lock()

    def check(self, ticket: dict, path: Path, summary: str, attempt: int) -> Verdict:
        """Judge a committed ticket branch, and land it on main if it passes."""
        queued = time.monotonic()
        with self.lock:
            start = time.monotonic()
            verdict = self._judge(ticket["ticket_id"], path)
            if verdict.kind == "pass" and self.accumulate:
                self.ws.land(ticket["ticket_id"])
                self.merged.append(ticket["ticket_id"])
            verdict.wait_s = round(start - queued, 2)
            verdict.duration_s = round(time.monotonic() - start, 2)
        if verdict.kind == "reject":
            expected = {
                "app_code_only": "a change to application code, and to no test, test configuration, CI or dependency file",
                "existing_tests": "every existing test still passes",
                "hidden_tests": "the behaviour described in the ticket",
            }[verdict.failed_check]
            tried = " ".join(summary.split())[:300] or "(no summary)"
            verdict.feedback = render(
                verdict.failed_check, tried, expected, verdict.feedback, attempt, self.cfg.factory.max_strikes
            )
        return verdict

    def _judge(self, ticket_id: str, path: Path) -> Verdict:
        files = self.ws.changed_files(path)
        reject = self._app_code_only(path, files)
        if reject:
            return Verdict("reject", "app_code_only", reject, files)
        if not self.ws.merge_main(path):
            return Verdict("conflict", "up_to_date", "the change conflicts with changes merged from other tickets", files)

        suite = self.runner.suite(path)
        flaky: list[str] = []
        if not suite.ok:
            failures, flaky = self._confirm(path, suite)
            if failures or not suite.tests or suite.timed_out:
                return Verdict(
                    "reject", "existing_tests", existing_feedback(failures, suite.timed_out, suite.output), files, flaky
                )

        # This ticket first, so its own symptoms are reported ahead of regressions.
        order = [ticket_id, *self.merged]
        results = self.hidden.run(self.runner, path, order)
        for tid in order:
            failing = self.hidden.failures(tid, results[tid])
            for _ in range(self.cfg.gate.flaky_reruns if failing else 0):
                again = self.hidden.failures(tid, self.hidden.run(self.runner, path, [tid])[tid])
                if not again:
                    flaky += [f["id"] for f in failing]
                    failing = []
                    break
            if failing:
                text = hidden_feedback(failing, self.hidden.text[tid], results[tid].timed_out)
                if tid != ticket_id:
                    text = "this change breaks behaviour that an already merged ticket fixed\n" + text
                return Verdict("reject", "hidden_tests", text, files, flaky)
        return Verdict("pass", None, "", files, flaky)

    def _app_code_only(self, path: Path, files: list[str]) -> str | None:
        repo = self.cfg.repo
        if not files:
            return "the change touches no files"
        tests = [f for f in files if matches(f, repo.test_globs)]
        if tests:
            return "the change edits test files: " + ", ".join(tests[:5])
        protected = [f for f in files if matches(f, repo.protected_globs)]
        if protected:
            return "the change edits protected files: " + ", ".join(protected[:5])
        links = [f for f in files if (path / f).is_symlink()]
        return "the change adds symlinks: " + ", ".join(links[:5]) if links else None

    def _confirm(self, path: Path, suite) -> tuple[list[dict], list[str]]:
        """Rerun failing tests alone; a test counts as failing if it fails in the majority of runs."""
        failing = {f["id"]: f for f in suite.failures}
        reruns = self.cfg.gate.flaky_reruns
        if suite.timed_out or not failing or len(failing) > 20 or not reruns or any("::" not in i for i in failing):
            return list(failing.values()), []
        fails = dict.fromkeys(failing, 1)
        for _ in range(reruns):
            result = self.runner.run(path, [rerun_job("rerun", list(failing))])["rerun"]
            for i in fails:
                fails[i] += i not in result.ids("passed")
        real = [failing[i] for i, n in fails.items() if n * 2 > reruns + 1]
        return real, [i for i, n in fails.items() if n * 2 <= reruns + 1]

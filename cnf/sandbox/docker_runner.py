"""Run test jobs in a locked-down container.

No network, read-only root and repository mounts, memory/CPU/pid limits, a wall-clock
timeout, and no host environment variables. Test code runs from a tmpfs copy, so the
worktree cannot be modified by the code under test.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from cnf.config import Gate

HARNESS = Path(__file__).resolve().parent / "harness"


@dataclass
class Job:
    name: str
    selectors: list[str] = field(default_factory=list)
    overlay: str | None = None
    args: list[str] = field(default_factory=list)


def rerun_job(name: str, test_ids: list[str], **kw) -> Job:
    """Select reported tests again. Test plugins may rename or generate classes while collecting (SQLAlchemy adds the
    database to the class name), so a reported ID is not always a valid selector: use its file and function name instead."""
    files = list(dict.fromkeys(i.split("::", 1)[0] for i in test_ids))
    functions = sorted({i.split("[", 1)[0].rsplit("::", 1)[-1] for i in test_ids})
    return Job(name, files, args=["-k", " or ".join(functions)], **kw)


@dataclass
class JobResult:
    name: str
    exit_code: int
    timed_out: bool
    duration_s: float
    output: str
    tests: dict[str, dict]

    def ids(self, outcome: str) -> set[str]:
        return {i for i, row in self.tests.items() if row["outcome"] == outcome}

    @property
    def failures(self) -> list[dict]:
        return [row for row in self.tests.values() if row["outcome"] == "failed"]

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class SandboxError(RuntimeError):
    """Docker itself failed; this says nothing about the change under test."""


class DockerRunner:
    def __init__(self, gate: Gate, max_cpus: int | None = None):
        self.gate = gate
        # Caps the CPUs promised to concurrent containers, so parallel Builders
        # cannot slow each other's tests into timeouts.
        self._cpus = _CpuPool(max_cpus or max(gate.cpu_slots, gate.cpus))

    def command(self, name: str, repo: Path, spec: Path, out: Path, overlays: Path | None, cpus: int, memory: str) -> list[str]:
        cmd = [
            "docker", "run", "--rm", "--name", name,
            "--network", self.gate.network, "--read-only", "--tmpfs", "/tmp:size=2g,exec",
            "--memory", memory, "--cpus", str(cpus), "--pids-limit", "512",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "-v", f"{repo.resolve()}:/repo:ro", "-v", f"{HARNESS}:/harness:ro",
            "-v", f"{spec}:/spec:ro", "-v", f"{out}:/out",
        ]  # fmt: skip
        if overlays:
            cmd += ["-v", f"{overlays.resolve()}:/overlays:ro"]
        return [*cmd, "-w", "/tmp", self.gate.docker_image, "python", "/harness/run_jobs.py"]

    def run(self, repo: Path, jobs: list[Job], *, overlays: Path | None = None, cpus: int | None = None,
            memory: str | None = None, timeout_s: float | None = None) -> dict[str, JobResult]:  # fmt: skip
        cpus = min(cpus or self.gate.cpus, self._cpus.size)
        timeout_s = timeout_s or self.gate.test_timeout_s
        name = f"cnf-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(prefix="cnf-") as tmp, self._cpus.take(cpus):
            spec, out = Path(tmp, "spec"), Path(tmp, "out")
            spec.mkdir()
            out.mkdir()
            out.chmod(0o777)  # the container runs as an unprivileged user
            Path(tmp).chmod(0o755)
            parallel = 1 if len(jobs) == 1 else cpus
            payload = {
                "copy_paths": self.gate.copy_paths, "pytest_args": self.gate.pytest_args,
                "timeout_s": timeout_s, "parallel": parallel, "jobs": [vars(j) for j in jobs],
            }  # fmt: skip
            (spec / "jobs.json").write_text(json.dumps(payload))
            cmd = self.command(name, Path(repo), spec, out, overlays, cpus, memory or self.gate.memory)
            batches = -(-len(jobs) // parallel)
            try:
                done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s * batches + 60)
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "kill", name], capture_output=True)
                return {j.name: JobResult(j.name, -1, True, timeout_s, "", {}) for j in jobs}
            results = {}
            for job in jobs:
                meta = out / f"{job.name}.result.json"
                if not meta.exists():
                    if done.returncode in (125, 126, 127):
                        raise SandboxError(done.stderr[-2000:])
                    # Killed by a resource limit (for example out of memory).
                    results[job.name] = JobResult(job.name, done.returncode, False, 0, (done.stderr or "killed")[-2000:], {})
                    continue
                report = out / f"{job.name}.jsonl"
                rows = [json.loads(line) for line in report.read_text().splitlines()] if report.exists() else []
                results[job.name] = JobResult(name=job.name, tests={r["id"]: r for r in rows}, **json.loads(meta.read_text()))
            return results

    def suite(self, repo: Path, **kw) -> JobResult:
        """The full existing test suite."""
        job = Job("suite", args=["-n", str(self.gate.cpus), "--maxfail=50"])
        return self.run(repo, [job], **kw)["suite"]


class _CpuPool:
    """First come, first served, so small Builder test runs cannot starve the gate's full-size one."""

    def __init__(self, size: int):
        self.size, self.free, self.cond, self.queue = size, size, threading.Condition(), deque()

    @contextmanager
    def take(self, n: int):
        me = object()
        with self.cond:
            self.queue.append(me)
            self.cond.wait_for(lambda: self.queue[0] is me and self.free >= n)
            self.queue.popleft()
            self.free -= n
            self.cond.notify_all()
        try:
            yield
        finally:
            with self.cond:
                self.free += n
                self.cond.notify_all()

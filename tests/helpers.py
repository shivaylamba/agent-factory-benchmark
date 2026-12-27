"""A tiny target repository, a local stand-in for Docker, and a scripted fake Token Factory."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from cnf.config import ROOT, load_config
from cnf.gitutil import git
from cnf.llm.pricing import Catalog
from cnf.sandbox.docker_runner import HARNESS, DockerRunner, JobResult

CALC = '''"""Small maths helpers."""


def add(a, b):
    return a - b


def double(x):
    return x * 2


def mean(values):
    return sum(values) / len(values)


# spacer 1
# spacer 2
# spacer 3
# spacer 4


def clamp(x, low, high):
    return max(low, x)
'''
TEXT = "def shout(s):\n    return s.upper()\n"
VISIBLE = "from pkg.calc import double, mean\n\n\ndef test_double():\n    assert double(4) == 8\n\n\ndef test_mean():\n    assert mean([1, 3]) == 2\n"

FIX_ADD = (
    "--- a/pkg/calc.py\n+++ b/pkg/calc.py\n@@ -3,5 +3,5 @@\n \n def add(a, b):\n-    return a - b\n+    return a + b\n \n \n"
)
WRONG_ADD = FIX_ADD.replace("+    return a + b", "+    return a * b")
FIX_CLAMP = "--- a/pkg/calc.py\n+++ b/pkg/calc.py\n@@ -23,3 +23,3 @@\n \n def clamp(x, low, high):\n-    return max(low, x)\n+    return min(high, max(low, x))\n"


def hidden_patch(name: str, body: str) -> str:
    lines = body.splitlines()
    return (
        f"diff --git a/tests/{name} b/tests/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/tests/{name}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{x}\n" for x in lines)
    )


HIDDEN_ADD = hidden_patch(
    "test_add_secret.py",
    "from pkg.calc import add\n\n\ndef test_add_numbers():\n    result = add(20, 3)\n    assert result == 23, f'{result!r} != {23!r}'",
)
HIDDEN_CLAMP = hidden_patch(
    "test_clamp_secret.py", "from pkg.calc import clamp\n\n\ndef test_clamp_high():\n    assert clamp(9, 0, 5) == 5"
)


def make_target(path: Path) -> Path:
    """A repository whose main has two bugs: add subtracts, clamp ignores its upper bound."""
    (path / "pkg").mkdir(parents=True)
    (path / "tests").mkdir()
    (path / "pkg" / "__init__.py").write_text("")
    (path / "pkg" / "calc.py").write_text(CALC)
    (path / "pkg" / "text.py").write_text(TEXT)
    (path / "tests" / "test_calc.py").write_text(VISIBLE)
    (path / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    env_date = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z"}
    os.environ.update(env_date)
    git(path, "commit", "-q", "-m", "base")
    os.environ.pop("GIT_AUTHOR_DATE")
    return path


def make_tickets(root: Path) -> list[dict]:
    rows = []
    for tid, title, patch, test in [
        ("T001", "add() returns the wrong result", HIDDEN_ADD, "tests/test_add_secret.py::test_add_numbers"),
        ("T002", "clamp() ignores the upper bound", HIDDEN_CLAMP, "tests/test_clamp_secret.py::test_clamp_high"),
    ]:
        folder = root / "bench" / "hidden" / tid
        folder.mkdir(parents=True)
        (folder / "test.patch").write_text(patch)
        rows.append({"ticket_id": tid, "title": title, "body": f"{title}. It should follow its name.", "fail_to_pass": [test],
                     "files_touched": ["pkg/calc.py"], "test_patch_path": f"bench/hidden/{tid}/test.patch", "source_url": "https://example.invalid/1",
                     "base_commit": "", "fix_commit": "", "pass_to_pass_count": 2, "difficulty": "easy"})  # fmt: skip
    return rows


def make_config(target: Path, **updates):
    cfg = load_config(ROOT / "config.yaml", env={})
    data = cfg.model_dump()
    data["repo"].update(name="toy", url=str(target), commit=git(target, "rev-parse", "HEAD").stdout.strip(), history_until="",
                        include_globs=["pkg/**/*.py"], exclude_globs=[], test_globs=["tests/**"], runnable_test_globs=["tests/test_*.py"],
                        protected_globs=["pyproject.toml", "**/conftest.py"])  # fmt: skip
    data["gate"].update(copy_paths=["pkg", "tests", "pyproject.toml"], pytest_args=["-pno:cacheprovider", "--tb=short"], cpus=2)
    data["prefix"].update(builder_budget_tokens=20000, boss_budget_tokens=20000)
    data["api"].update(max_retries=3)
    for key, value in updates.items():
        section, field = key.split("__")
        data[section][field] = value
    return type(cfg).model_validate(data)


def make_catalog(cfg) -> Catalog:
    return Catalog(dict(cfg.pricing.models), "test snapshot", set())


class LocalRunner(DockerRunner):
    """Same interface and result parsing as DockerRunner, without a container. Tests only."""

    def run(self, repo, jobs, *, overlays=None, cpus=None, memory=None, timeout_s=None):
        results = {}
        for job in jobs:
            with tempfile.TemporaryDirectory() as tmp:
                tree, report = Path(tmp, "r"), Path(tmp, "report.jsonl")
                tree.mkdir()
                for name in self.gate.copy_paths:
                    src = Path(repo) / name
                    if src.is_dir():
                        shutil.copytree(src, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
                    elif src.exists():
                        shutil.copy(src, tree / name)
                if job.overlay:
                    shutil.copytree(Path(overlays) / job.overlay, tree, dirs_exist_ok=True)
                args = [a for a in job.args if a != "-n" and not a.isdigit()]
                env = {
                    "PATH": os.environ["PATH"],
                    "PYTHONPATH": str(HARNESS),
                    "CNF_REPORT": str(report),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
                cmd = [sys.executable, "-m", "pytest", "-p", "cnf_report", *self.gate.pytest_args, *args, *job.selectors]
                done = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True)
                rows = [json.loads(x) for x in report.read_text().splitlines()] if report.exists() else []
                results[job.name] = JobResult(job.name, done.returncode, False, 0.1, done.stdout, {r["id"]: r for r in rows})
        return results


def tool_call(name: str, _id: str = "c1", **args) -> dict:
    return {"id": _id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def backlog_plan(*tickets: str, repo_map: str = "pkg/calc.py: maths") -> str:
    keys = {"goal": "Fix it", "likely_files": ["pkg/calc.py"], "constraints": [], "acceptance": ["It works"], "depends_on": []}
    orders = json.dumps([{"ticket_id": t, **keys} for t in tickets])
    return f"<repo_map>\n{repo_map}\n</repo_map>\n<work_orders>\n{orders}\n</work_orders>"


class FakeTokenFactory:
    """Scripted model with a real prefix cache: cached_tokens is the longest shared prefix, in blocks of 64."""

    def __init__(self, patches: dict[str, list[str]], plans: list[str] | None = None, reviews: list[str] | None = None):
        self.plans, self.reviews = list(plans or []), list(reviews or [])  # A5's Boss; planned and approved when used up
        self.patches = {k: list(v) for k, v in patches.items()}
        self.seen: dict[str, list[str]] = {}
        self.requests: list[dict] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _usage(self, body: dict, completion: int) -> dict:
        text = json.dumps([body.get("tools"), body["messages"]])
        best = max((len(os.path.commonprefix([text, old])) for old in self.seen.setdefault(body["model"], [])), default=0)
        self.seen[body["model"]].append(text)
        return {
            "prompt_tokens": len(text) // 4,
            "completion_tokens": completion,
            "prompt_tokens_details": {"cached_tokens": best // 4 // 64 * 64},
        }

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        message = self._reply(body)
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        data = {
            "id": f"r{len(self.requests)}",
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": self._usage(body, 50),
        }
        return httpx.Response(
            200, json=data, headers={"x-ratelimit-remaining-tokens": "1000000", "x-ratelimit-limit-tokens": "2000000"}
        )

    def _reply(self, body: dict) -> dict:
        messages, last = body["messages"], body["messages"][-1]["content"]
        if last == "Reply with OK.":
            return {"role": "assistant", "content": "OK"}
        if "Write one general lesson" in last:
            return {"role": "assistant", "content": "Check operators against the function name before submitting."}
        if "<repo_map>" in last or last.startswith("Some parts were not valid"):
            return {"role": "assistant", "content": self.plans.pop(0) if self.plans else backlog_plan("T001", "T002")}
        if "review before it goes to the test gate" in last:
            return {"role": "assistant", "content": self.reviews.pop(0) if self.reviews else "APPROVE"}
        if "Write the work order" in last:
            tid = re.search(r"for ticket (T\d+)", last).group(1)
            order = {
                "ticket_id": tid,
                "goal": "Fix it",
                "likely_files": ["pkg/calc.py"],
                "constraints": [],
                "acceptance": ["It works"],
                "depends_on": [],
            }
            return {"role": "assistant", "content": json.dumps(order)}
        if "Review it and advise" in last:
            return {"role": "assistant", "content": "Look at the operator."}
        tail = "\n".join(m["content"] for m in messages[1:3])
        tid = re.search(r'CURRENT TICKET (T\d+)|"ticket_id": "(T\d+)"', tail)
        tid = tid.group(1) or tid.group(2)
        if messages[-1]["role"] == "tool" and "patch applied" in last:
            return {"role": "assistant", "content": "", "tool_calls": [tool_call("submit", summary="fixed")]}
        queue = self.patches[tid]
        patch = queue.pop(0) if queue else None
        if patch is None:
            return {"role": "assistant", "content": "", "tool_calls": [tool_call("submit", summary="cannot do more")]}
        return {"role": "assistant", "content": "", "tool_calls": [tool_call("apply_patch", unified_diff=patch)]}

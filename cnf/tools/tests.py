"""The Builders' test tool: visible tests only, in the same sandbox as the gate."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from cnf.config import Config
from cnf.globs import matches
from cnf.sandbox.docker_runner import DockerRunner, Job
from cnf.tools.files import ToolError, resolve

TIMEOUT_S = 300


def parse_selector(root: Path, selector: str, cfg: Config) -> tuple[list[str], list[str]]:
    """Accept test paths and -k only, so a selector cannot smuggle in other pytest options."""
    try:
        tokens = shlex.split(selector or "")
    except ValueError as exc:
        raise ToolError(f"bad selector: {exc}") from None
    paths, args = [], []
    it = iter(tokens)
    for token in it:
        if token == "-k":
            args = ["-k", next(it, "")]
        elif token.startswith("-"):
            raise ToolError(f"option not allowed: {token}")
        else:
            file = token.split("::", 1)[0]
            if not matches(file.rstrip("/") + "/x", cfg.repo.test_globs) and not matches(file, cfg.repo.test_globs):
                raise ToolError(f"not a test path: {file}")
            if not resolve(root, file).exists():
                raise ToolError(f"no such test path: {file}")
            if cfg.repo.generated_class_suffix:
                token = re.sub(cfg.repo.generated_class_suffix, "", token)
            paths.append(token)
    if not paths:
        raise ToolError('give a test file, for example "test/sql/test_cte.py"; the full suite runs at the gate')
    return paths, args


def run_tests(root: Path, selector: str, cfg: Config, runner: DockerRunner) -> str:
    paths, args = parse_selector(root, selector, cfg)
    job = Job("visible", paths, args=[*args, "--maxfail=20"])
    g = cfg.gate
    result = runner.run(root, [job], cpus=g.builder_test_cpus, memory=g.builder_test_memory, timeout_s=TIMEOUT_S)["visible"]
    if result.timed_out:
        return f"tests timed out after {TIMEOUT_S} s; use a narrower selector"
    counts = f"{len(result.ids('passed'))} passed, {len(result.failures)} failed, {len(result.ids('skipped'))} skipped"
    if result.ok:
        return counts
    if not result.tests:
        return "no tests ran\n" + result.output[-3000:]
    details = "\n\n".join(f"{f['id']}\n{f.get('detail', '')[-1500:]}" for f in result.failures[:5])
    return f"{counts}\n\n{details}"

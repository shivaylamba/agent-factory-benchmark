"""Subprocess git with a clean, deterministic environment."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(
    cwd: str | Path, *args: str, input: str | None = None, check: bool = True, user_config: bool = False
) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_SSL_CAINFO"}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    if not user_config:  # user hooks, signing and aliases must not affect benchmark repositories
        env.update(
            GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
            GIT_AUTHOR_NAME="cnf", GIT_AUTHOR_EMAIL="cnf@example.invalid",
            GIT_COMMITTER_NAME="cnf", GIT_COMMITTER_EMAIL="cnf@example.invalid",
        )  # fmt: skip
    done = subprocess.run(["git", *args], cwd=cwd, env=env, input=input, capture_output=True, text=True, errors="surrogateescape")
    if check and done.returncode:
        raise GitError(f"git {' '.join(args[:4])}: {(done.stderr or done.stdout).strip()[-1500:]}")
    return done

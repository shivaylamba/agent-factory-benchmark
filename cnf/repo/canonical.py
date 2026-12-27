"""Deterministic file selection and normalisation."""

from __future__ import annotations

from pathlib import Path

from cnf.config import Repo
from cnf.gitutil import git
from cnf.globs import matches


def normalize(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    return text if text.endswith("\n") else text + "\n"


def source_files(tree: Path, repo: Repo) -> dict[str, str]:
    """Tracked source files, keyed by path and sorted by UTF-8 bytes."""
    names = git(tree, "ls-files", "-z").stdout.split("\0")
    keep = [n for n in names if n and matches(n, repo.include_globs) and not matches(n, repo.exclude_globs)]
    keep = [n for n in keep if not (tree / n).is_symlink()]
    if not keep:
        raise ValueError(f"no source files match repo.include_globs in {tree}")
    return {n: normalize((tree / n).read_bytes()) for n in sorted(keep, key=lambda n: n.encode())}


def churn(source: Path, repo: Repo) -> dict[str, int]:
    """Commits touching each file in the history *before* the base commit.

    Used to pick which files are worth their place in the prefix. It cannot leak ticket
    information, because every ticket's fix landed after the base commit.
    """
    out = git(source, "log", "--no-merges", "--format=", "--name-only", repo.commit).stdout
    counts: dict[str, int] = {}
    for name in out.splitlines():
        if name and matches(name, repo.include_globs) and not matches(name, repo.exclude_globs):
            counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].encode())))

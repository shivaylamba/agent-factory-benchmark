"""Sandboxed file tools: every path must stay inside the checkout."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from cnf.config import Repo
from cnf.globs import matches

MAX_LINES = 2000


class ToolError(Exception):
    """Shown to the model as the tool's result."""


def resolve(root: Path, path: str) -> Path:
    if "\0" in path:
        raise ToolError("invalid path")
    pure = PurePosixPath(path or ".")
    if pure.is_absolute() or ".." in pure.parts:
        raise ToolError(f"path must be relative and inside the checkout: {path}")
    if ".git" in pure.parts:
        raise ToolError(".git is not accessible")
    root = root.resolve()
    full = (root / pure).resolve()
    if full != root and root not in full.parents:
        raise ToolError(f"path escapes the checkout: {path}")
    return full


def check_writable(root: Path, path: str, repo: Repo) -> Path:
    full = resolve(root, path)
    # Judge both the given name and where it really points.
    for name in {PurePosixPath(path).as_posix(), full.relative_to(root.resolve()).as_posix()}:
        if matches(name, repo.test_globs):
            raise ToolError(f"test files are read-only: {path}")
        if matches(name, repo.protected_globs):
            raise ToolError(f"this file is protected and may not be changed: {path}")
    return full


def list_dir(root: Path, path: str) -> str:
    full = resolve(root, path)
    if not full.is_dir():
        raise ToolError(f"not a directory: {path}")
    entries = sorted((e for e in os.scandir(full) if e.name != ".git"), key=lambda e: e.name.encode())
    return "\n".join(e.name + ("/" if e.is_dir(follow_symlinks=False) else "") for e in entries) or "(empty)"


def read_file(root: Path, path: str, start_line: int | None = None, end_line: int | None = None, max_chars: int = 20000) -> str:
    full = resolve(root, path)
    if not full.is_file():
        raise ToolError(f"no such file: {path}")
    lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, start_line or 1)
    stop = min(len(lines), end_line or len(lines), start + MAX_LINES - 1)
    if start > len(lines) and lines:
        raise ToolError(f"{path} has only {len(lines)} lines")
    out, size = [], 0
    for number in range(start, stop + 1):
        row = f"{number}\t{lines[number - 1]}"
        size += len(row) + 1
        if size > max_chars:
            stop = number - 1
            break
        out.append(row)
    more = (
        f"\n({path} has {len(lines)} lines; showing {start}-{stop}. Use start_line to continue.)"
        if stop < len(lines) or start > 1
        else ""
    )
    return "\n".join(out) + more or "(empty file)"

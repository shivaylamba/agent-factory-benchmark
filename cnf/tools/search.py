from __future__ import annotations

import subprocess
from pathlib import Path

from cnf.tools.files import ToolError, resolve

MAX_MATCHES = 200


def search(root: Path, pattern: str, path: str | None = None, glob: str | None = None) -> str:
    target = resolve(root, path or ".")
    if not target.exists():
        raise ToolError(f"no such path: {path}")
    relative = target.relative_to(root.resolve()).as_posix()
    cmd = [
        "rg",
        "--no-config",
        "--line-number",
        "--with-filename",
        "--no-heading",
        "--color=never",
        "--sort=path",
        "--max-columns=240",
        "--max-columns-preview",
    ]
    if glob:
        cmd.append(f"--glob={glob}")
    cmd += ["--glob=!.git", f"--regexp={pattern}", "--", relative]
    try:
        done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, errors="replace", timeout=30)
    except subprocess.TimeoutExpired:
        raise ToolError("search timed out; use a narrower pattern or path") from None
    if done.returncode == 2 and not done.stdout:
        raise ToolError(done.stderr.strip()[:500])
    lines = [line.removeprefix("./") for line in done.stdout.splitlines()]
    if not lines:
        return "no matches"
    extra = f"\n({len(lines) - MAX_MATCHES} more matches not shown; narrow the search)" if len(lines) > MAX_MATCHES else ""
    return "\n".join(lines[:MAX_MATCHES]) + extra

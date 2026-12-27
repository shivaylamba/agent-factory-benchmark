"""Apply a model-written unified diff, atomically, after checking every path it touches."""

from __future__ import annotations

import re
from pathlib import Path

from cnf.config import Repo
from cnf.gitutil import git
from cnf.tools.files import ToolError, check_writable

_FENCE = re.compile(r"\A\s*```[a-z]*\n(.*?)\n?```\s*\Z", re.S)


def patch_paths(diff: str) -> list[str]:
    paths = []
    for line in diff.splitlines():
        m = re.match(r"(?:---|\+\+\+) (?:[ab]/)?([^\t\n]+)", line) or re.match(r"(?:rename|copy) (?:from|to) (.+)", line)
        if m and m.group(1).strip() != "/dev/null":
            paths.append(m.group(1).strip())
        elif line.startswith("diff --git "):
            paths += [p[2:] for p in line.split()[2:4] if p[:2] in ("a/", "b/")]
    return list(dict.fromkeys(paths))


def _prepare(diff: str) -> str:
    fenced = _FENCE.match(diff)
    diff = fenced.group(1) if fenced else diff
    diff = diff.replace("\r\n", "\n")
    # Models often omit the a/ and b/ prefixes that git expects.
    diff = re.sub(r"^--- (?!a/|/dev/null)(?=\S+\s*$)", "--- a/", diff, flags=re.M)
    diff = re.sub(r"^\+\+\+ (?!b/|/dev/null)(?=\S+\s*$)", "+++ b/", diff, flags=re.M)
    return diff if diff.endswith("\n") else diff + "\n"


def apply_patch(root: Path, unified_diff: str, repo: Repo) -> str:
    diff = _prepare(unified_diff)
    paths = patch_paths(diff)
    if not paths:
        raise ToolError("no file headers found; send a unified diff with '--- a/<path>' and '+++ b/<path>'")
    if re.search(r"^(?:new file mode|new mode) (?:120000|160000)", diff, re.M):
        raise ToolError("symlinks and submodules are not allowed")
    for path in paths:
        check_writable(root, path, repo)
    errors = ""
    # --recount repairs wrong hunk line counts; the second try also tolerates less context.
    for extra in ([], ["-C1"]):
        done = git(root, "apply", "--recount", "--whitespace=nowarn", *extra, "-", input=diff, check=False)
        if done.returncode == 0:
            stat = git(root, "diff", "--stat", "HEAD").stdout.strip().splitlines()
            return "patch applied\n" + "\n".join(stat[-10:])
        errors = errors or done.stderr.strip()
    raise ToolError("patch failed, nothing was changed\n" + errors[:1500] + _nearby(root, errors))


def _nearby(root: Path, errors: str) -> str:
    """Show what the file really contains where the first failing hunk was aimed."""
    m = re.search(r"patch failed: (.+):(\d+)", errors)
    if not m or not (root / m.group(1)).is_file():
        return ""
    lines = (root / m.group(1)).read_text(errors="replace").splitlines()
    at = int(m.group(2))
    lo, hi = max(1, at - 5), min(len(lines), at + 20)
    return f"\n\n{m.group(1)} lines {lo}-{hi} are:\n" + "\n".join(f"{n}\t{lines[n - 1]}" for n in range(lo, hi + 1))

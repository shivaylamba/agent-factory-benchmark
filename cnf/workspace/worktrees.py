"""One git worktree per Builder. All git metadata operations share one lock.

Creating worktrees concurrently can fail with "failed to read .git/worktrees/.../commondir".
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

from cnf.gitutil import git


class Workspace:
    def __init__(self, root: Path, base_tree: Path):
        self.root = Path(root).resolve()
        self.repo = self.root / "main"
        self.lock = threading.RLock()
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir(parents=True)
        # base_tree holds only the base commit, so upstream fixes are not in any object store here.
        git(self.root, "clone", "-q", "--no-hardlinks", str(Path(base_tree).resolve()), str(self.repo))
        git(self.repo, "remote", "remove", "origin")
        self.base = self.head()
        self.landed: dict[str, tuple[str, str]] = {}  # ticket -> main before and after its merge

    def head(self) -> str:
        return git(self.repo, "rev-parse", "main").stdout.strip()

    def create(self, name: str) -> Path:
        """A fresh worktree and branch from the current main, replacing any earlier one."""
        path = self.root / f"wt-{name}"
        with self.lock:
            self.remove(name)
            git(self.repo, "worktree", "add", "-q", "-B", f"ticket/{name}", str(path), "main")
        return path

    def remove(self, name: str) -> None:
        path = self.root / f"wt-{name}"
        with self.lock:
            if path.exists():
                git(self.repo, "worktree", "remove", "--force", str(path), check=False)
                shutil.rmtree(path, ignore_errors=True)
            git(self.repo, "worktree", "prune")

    def commit(self, path: Path, message: str) -> None:
        with self.lock:
            git(path, "add", "-A")
            if git(path, "diff", "--cached", "--quiet", check=False).returncode:
                git(path, "commit", "-q", "--no-verify", "-m", message)

    def diff(self, path: Path) -> str:
        with self.lock:
            return git(path, "diff", "main...HEAD").stdout

    def changed_files(self, path: Path) -> list[str]:
        with self.lock:
            out = git(path, "diff", "--name-only", "--no-renames", "-z", "main...HEAD").stdout
        return [n for n in out.split("\0") if n]

    def merge_main(self, path: Path) -> bool:
        """Merge main into the ticket branch. False (and no change) on conflict."""
        with self.lock:
            done = git(path, "merge", "-q", "--no-edit", "main", check=False)
            if done.returncode:
                git(path, "merge", "--abort", check=False)
            return done.returncode == 0

    def land(self, name: str) -> str:
        with self.lock:
            before = self.head()
            git(self.repo, "merge", "-q", "--ff-only", f"ticket/{name}")
            self.landed[name] = (before, self.head())
            return self.landed[name][1]

    def replay(self, name: str, diff: Path) -> None:
        """Put a recorded change on main."""
        with self.lock:
            before = self.head()
            git(self.repo, "apply", "--index", "--whitespace=nowarn", str(Path(diff).resolve()))
            git(self.repo, "commit", "-q", "-m", name)
            self.landed[name] = (before, self.head())

    def landed_diff(self, name: str) -> str:
        with self.lock:
            return git(self.repo, "diff", *self.landed[name]).stdout

    def destroy(self) -> None:
        with self.lock:
            shutil.rmtree(self.root, ignore_errors=True)

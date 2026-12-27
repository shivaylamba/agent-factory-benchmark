"""Build the tiered repository snapshot that heads every factory prompt.

Tier 1  full text of the most frequently changed source files
Tier 2  outline (classes, functions, line numbers) of the other files, most changed first
Tier 3  tree of every source file with line counts

Which files enter a tier is decided by pre-base history; the order they are *emitted* in is
always canonical, so the same inputs give the same bytes.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import tokenize
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from cnf.config import Config
from cnf.repo.canonical import source_files
from cnf.repo.repomap import outline


@dataclass(frozen=True)
class Snapshot:
    repo: str
    commit: str
    files: tuple[tuple[str, str], ...]  # tier 1 blocks
    outlines: tuple[tuple[str, str], ...]  # tier 2 blocks
    tree: str  # tier 3
    stripped: bool = False  # docstrings and comments were left out of tier 1

    @property
    def sha256(self) -> str:
        return hashlib.sha256(
            "\x00".join([self.tree, *(p + "\x01" + t for p, t in (*self.files, *self.outlines))]).encode()
        ).hexdigest()

    def render(self, relevance_to: str | None = None) -> str:
        """Canonical order, or (for the naive factory) ordered by relevance to a ticket."""
        files, outlines = list(self.files), list(self.outlines)
        if relevance_to is not None:
            words = Counter(re.findall(r"[a-z]{4,}", relevance_to.lower()))
            files.sort(key=lambda b: (-_score(b, words), b[0].encode()))
            outlines.sort(key=lambda b: (-_score(b, words), b[0].encode()))
        parts = [
            f"=== BEGIN REPO {self.repo}@{self.commit[:12]} snapshot={self.sha256[:12]} ===\n",
            "--- SOURCE TREE (path, lines) ---\n",
            self.tree,
        ]
        if self.stripped:
            parts.append(
                "Docstrings, comments and blank lines are left out of the full files below, so count no line numbers in them.\n"
            )
        parts += [f"--- OUTLINE: {path} ---\n{text}\n" for path, text in outlines]
        parts += [f"--- FILE: {path} ---\n{text}" for path, text in files]
        parts.append("=== END REPO ===\n")
        return "".join(parts)


def _score(block: tuple[str, str], words: Counter) -> int:
    path, text = block
    text, path = text.lower(), path.lower()
    return sum(min(text.count(w), 5) * n + 20 * (w in path) for w, n in words.items())


def strip_docs(text: str) -> str:
    """The file without docstrings, comment lines and blank lines. Unchanged if it cannot be parsed."""
    try:
        tree, tokens = ast.parse(text), list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, tokenize.TokenError):
        return text
    drop: set[int] = set()
    for node in ast.walk(tree):
        if (
            not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            or ast.get_docstring(node, False) is None
        ):
            continue
        doc = node.body[0]
        if isinstance(node, ast.Module) or doc.lineno > node.lineno:  # not "def f(): 'text'" on one line
            drop.update(range(doc.lineno, doc.end_lineno + 1))
    for token in tokens:
        line = token.line.strip()
        if (token.type == tokenize.COMMENT and line.startswith("#")) or (token.type == tokenize.NL and not line):
            drop.add(token.start[0])
    return "".join(line for i, line in enumerate(text.splitlines(keepends=True), 1) if i not in drop)


def build_snapshot(
    cfg: Config,
    tree: Path,
    ranking: dict[str, int],
    budget_tokens: int,
    chars_per_token: float | None = None,
    strip: bool = False,
) -> Snapshot:
    budget = int(budget_tokens * (chars_per_token or cfg.prefix.chars_per_token))
    sources = source_files(tree, cfg.repo)
    ranked = sorted(sources, key=lambda n: (-ranking.get(n, 0), n.encode()))
    listing = "".join(f"{n} {t.count(chr(10))}\n" for n, t in sources.items())
    left = budget - len(listing) - 200 - 120 * strip
    whole = sources  # outlines give real line numbers, so they come from the whole file
    if strip:
        sources = {n: strip_docs(t) for n, t in sources.items()}
    if sum(len(t) + 40 for t in sources.values()) <= left:  # the whole repository fits
        return Snapshot(cfg.repo.name, cfg.repo.commit, tuple(sources.items()), (), listing, strip)

    core_budget = int(left * cfg.prefix.core_fraction)
    core: set[str] = set()
    for name in ranked:
        cost = len(sources[name]) + len(name) + 20
        # One file may not take more than 40% of the tier, so the tier stays varied.
        if cost <= core_budget and cost <= 0.4 * left * cfg.prefix.core_fraction:
            core.add(name)
            core_budget -= cost
            left -= cost
    outlines: dict[str, str] = {}
    skipped = False
    for name in ranked:
        if name in core:
            continue
        text = outline(whole[name])
        cost = len(text) + len(name) + 24
        if text and cost <= left:
            outlines[name] = text
            left -= cost
        elif text:
            skipped = True
    if not skipped:  # a large budget: every file has an outline, so spend the rest on more full files
        for name in ranked:
            cost = len(sources[name]) + len(name) + 20 - len(outlines.get(name, ""))
            if name not in core and cost <= left:
                core.add(name)
                outlines.pop(name, None)
                left -= cost
    return Snapshot(
        cfg.repo.name, cfg.repo.commit,
        tuple((n, sources[n]) for n in sources if n in core),
        tuple((n, outlines[n]) for n in sources if n in outlines), listing, strip,
    )  # fmt: skip


def write_manifest(path: Path, role: str, snapshot: Snapshot, prefix: str, tokens: int) -> None:
    data = json.loads(path.read_text()) if path.exists() else {}
    data[role] = {
        "prefix_sha256": hashlib.sha256(prefix.encode()).hexdigest(), "snapshot_sha256": snapshot.sha256,
        "bytes": len(prefix.encode()), "estimated_tokens": tokens,
        "tier1_files": [p for p, _ in snapshot.files], "tier2_outlines": [p for p, _ in snapshot.outlines],
        "tier3_files": snapshot.tree.count("\n"),
    }  # fmt: skip
    path.write_text(json.dumps(data, indent=2) + "\n")

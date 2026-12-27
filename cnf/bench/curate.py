"""Mine upstream fixes for ticket candidates and prove each one with fail-to-pass checks.

A sequential run starts every ticket from one shared base commit, so a candidate is
validated there, not only at the fix's own parent:

1. base + test patch          -> at least one test fails
2. base + test patch + fix    -> those tests pass, nothing else in those files fails
3. base + fix, original tests -> nothing fails, i.e. the gate's "existing tests" check is passable
4. steps 1 and 2 repeated     -> the fail-to-pass set is identical every time
"""

from __future__ import annotations

import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from cnf.config import Config
from cnf.gitutil import GitError, git
from cnf.globs import matches
from cnf.repo.prepare import export_tree
from cnf.sandbox.docker_runner import DockerRunner, Job


@dataclass
class Candidate:
    fix_commit: str
    parent: str
    subject: str
    description: str
    code_files: list[str]
    test_files: list[str]
    lines_changed: int
    code_patch: str = ""
    test_patch: str = ""
    fail_to_pass: list[str] = field(default_factory=list)
    pass_to_pass_count: int = 0
    status: str = "candidate"
    reason: str = ""


def split_patch(source: Path, parent: str, fix: str, cfg: Config) -> tuple[str, str, list[str], list[str]]:
    names = git(source, "diff", "--name-only", "--no-renames", parent, fix).stdout.split("\n")
    tests = [n for n in names if n and matches(n, cfg.repo.test_globs)]
    code = [n for n in names if n and matches(n, cfg.repo.include_globs) and n not in tests]

    def diff(paths):
        return git(source, "diff", "--no-renames", "--full-index", parent, fix, "--", *paths).stdout if paths else ""

    return diff(code), diff(tests), code, tests


def _description(source: Path, fix: str) -> str:
    """Commit body plus any added changelog text: the raw material for a neutral ticket."""
    body = git(source, "log", "-1", "--format=%B", fix).stdout.strip()
    log = git(source, "show", "--format=", "--unified=0", fix, "--", "doc/build/changelog", "CHANGES*", "docs/releases").stdout
    added = "\n".join(line[1:] for line in log.splitlines() if line.startswith("+") and not line.startswith("+++"))
    return f"{body}\n\n--- changelog ---\n{added}".strip()


def mine(source: Path, cfg: Config, max_code_files: int = 4, max_code_lines: int = 250) -> list[Candidate]:
    end = cfg.repo.history_until or "HEAD"
    shas = git(source, "log", "--no-merges", "--reverse", "--format=%H", f"{cfg.repo.commit}..{end}").stdout.split()
    found = []
    for fix in shas:
        parent = f"{fix}^"
        code_patch, test_patch, code, tests = split_patch(source, parent, fix, cfg)
        runnable = [t for t in tests if matches(t, cfg.repo.runnable_test_globs)]
        if not code or not runnable or len(code) > max_code_files:
            continue
        changed = sum(1 for x in code_patch.splitlines() if x[:1] in "+-" and x[:3] not in ("+++", "---"))
        if changed > max_code_lines:
            continue
        subject = git(source, "log", "-1", "--format=%s", fix).stdout.strip()
        found.append(
            Candidate(
                fix,
                git(source, "rev-parse", parent).stdout.strip(),
                subject,
                _description(source, fix),
                code,
                tests,
                changed,
                code_patch,
                test_patch,
            )
        )
    return found


def apply(tree: Path, patch: str) -> bool:
    return git(tree, "apply", "--whitespace=nowarn", "-", input=patch, check=False).returncode == 0


def validate(
    cand: Candidate, base_tree: Path, work: Path, runner: DockerRunner, runnable: list[str], repeats: int = 1
) -> Candidate:
    tree = work / cand.fix_commit[:10]
    selectors = [t for t in cand.test_files if matches(t, runnable)]

    def run(*patches) -> set | dict:
        git(tree, "checkout", "-q", "-f", "main")
        git(tree, "clean", "-fdq")
        for p in patches:
            if not apply(tree, p):
                raise GitError("patch does not apply to the shared base")
        existing = [s for s in selectors if (tree / s).exists()]
        return runner.run(tree, [Job("t", existing)], cpus=1, memory="3g")["t"]

    def reject(reason):
        cand.status, cand.reason = "rejected", reason
        return cand

    try:
        if tree.exists():
            shutil.rmtree(tree)
        git(work, "clone", "-q", str(base_tree.resolve()), str(tree))
        stable = None
        for _ in range(repeats):
            before = run(cand.test_patch)
            after = run(cand.test_patch, cand.code_patch)
            if after.failures or not after.ids("passed"):
                return reject("tests fail with the reference fix at the shared base")
            f2p = after.ids("passed") - before.ids("passed")
            if not f2p:
                return reject("no test fails without the fix")
            if stable is not None and f2p != stable:
                return reject("fail-to-pass set is not reproducible")
            stable = f2p
        gate_view = run(cand.code_patch)
        if gate_view.failures or gate_view.timed_out:
            return reject("the reference fix breaks an existing test, so the gate could never accept it")
        cand.fail_to_pass = sorted(stable)
        cand.pass_to_pass_count = len(after.ids("passed")) - len(stable)
        cand.status = "validated"
        return cand
    except GitError as exc:
        return reject(str(exc)[:200])
    finally:
        shutil.rmtree(tree, ignore_errors=True)


def preflight(runner: DockerRunner, base: Path, cands: list[Candidate], runnable: list[str]) -> None:
    """Unmodified tests must pass on the base, or every verdict below would be meaningless."""
    probe = next(t for c in cands for t in c.test_files if matches(t, runnable) and (base / t).exists())
    result = runner.run(base, [Job("preflight", [probe])], cpus=1)["preflight"]
    if not result.ok or not result.ids("passed"):
        raise RuntimeError(f"preflight failed on {probe}:\n{result.output[-2000:]}")


def curate(
    cfg: Config, source: Path, work: Path, out: Path, limit: int, repeats: int = 1, parallel: int = 4, log=print
) -> list[Candidate]:
    source, work = source.resolve(), work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {}
    if out.exists():
        done = {c["fix_commit"]: Candidate(**c) for c in map(json.loads, out.read_text().splitlines())}
    base = export_tree(source, cfg.repo.commit, work / "base")
    runner = DockerRunner(cfg.gate, max_cpus=parallel)
    cands = mine(source, cfg)
    preflight(runner, base, cands, cfg.repo.runnable_test_globs)
    todo = [c for c in cands if c.fix_commit not in done][:limit]
    log(f"{len(cands)} candidates, {len(done)} already checked, checking {len(todo)}")
    with ThreadPoolExecutor(parallel) as pool, out.open("a") as sink:
        for cand in pool.map(lambda c: validate(c, base, work, runner, cfg.repo.runnable_test_globs, repeats), todo):
            sink.write(json.dumps(vars(cand)) + "\n")
            sink.flush()
            done[cand.fix_commit] = cand
            log(f"{cand.status:9} {cand.fix_commit[:9]} f2p={len(cand.fail_to_pass):3} {cand.subject[:70]} {cand.reason}")
    return list(done.values())


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze(manifest: Path, root: Path) -> str:
    """Check every ticket is complete, then record the hash of the manifest and hidden patches."""
    tickets = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    ids = [t["ticket_id"] for t in tickets]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ticket ids")
    lines = [f"{sha256_file(manifest)}  {manifest.name}"]
    for t in tickets:
        for key in ("title", "body", "fail_to_pass", "files_touched"):
            if not t.get(key):
                raise ValueError(f"{t['ticket_id']}: missing {key}")
        patch = root / t["test_patch_path"]
        lines.append(f"{sha256_file(patch)}  {t['test_patch_path']}")
    target = manifest.parent / "MANIFEST.sha256"
    target.write_text("\n".join(lines) + "\n")
    return lines[0].split()[0]


def verify_frozen(manifest: Path, root: Path) -> None:
    for line in (manifest.parent / "MANIFEST.sha256").read_text().splitlines():
        digest, name = line.split("  ", 1)
        path = manifest if name == manifest.name else root / name
        if sha256_file(path) != digest:
            raise ValueError(f"{name} changed since the tickets were frozen")

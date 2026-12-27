"""Clone and pin the target, build its test image, and prove the suite passes on the base commit."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from cnf.config import ROOT, Config
from cnf.gitutil import git
from cnf.repo.canonical import churn, source_files
from cnf.sandbox.docker_runner import DockerRunner

SOURCE, BASE, RANKING, LOCK = "work/source", "work/base", "bench/file_ranking.json", "bench/repos.lock"
# Wheel tags accepted when the pinned dependencies are downloaded for the image.
PLATFORMS = ["manylinux_2_28_x86_64", "manylinux_2_24_x86_64", "manylinux2014_x86_64"]


def export_tree(source: Path, commit: str, dest: Path) -> Path:
    """A checkout holding one commit and no other history, so upstream fixes cannot be found in it."""
    dest = Path(dest).resolve()
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    git(dest, "init", "-q", "-b", "main")
    git(dest, "fetch", "-q", "--depth", "1", str(Path(source).resolve()), commit, user_config=True)
    git(dest, "checkout", "-q", "-B", "main", "FETCH_HEAD")
    return dest


def build_image(cfg: Config, root: Path = ROOT, log=print) -> None:
    context = root / "work" / "image"
    wheels = context / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    for name in ("Dockerfile.target", "requirements.lock"):
        shutil.copy(root / "bench" / "docker" / name, context / name)
    log("downloading pinned test dependencies")
    cmd = ["uvx", "pip", "download", "-q", "--require-hashes", "-r", str(context / "requirements.lock"), "-d", str(wheels),
           "--python-version", "3.12", "--only-binary=:all:"]  # fmt: skip
    subprocess.run(cmd + [f"--platform={p}" for p in PLATFORMS], check=True)
    log(f"building {cfg.gate.docker_image}")
    subprocess.run(
        ["docker", "build", "-q", "-t", cfg.gate.docker_image, "-f", str(context / "Dockerfile.target"), str(context)], check=True
    )


def ensure_base(cfg: Config, root: Path = ROOT, log=print) -> Path:
    """The pinned base tree, cloning upstream only when it is missing."""
    base = root / BASE
    if base.exists() and git(base, "rev-parse", "HEAD", check=False).stdout.strip() == cfg.repo.commit:
        return base
    source = root / SOURCE
    if not source.exists():
        log(f"cloning {cfg.repo.url}")
        source.parent.mkdir(parents=True, exist_ok=True)
        git(source.parent, "clone", "-q", "--shallow-since=2025-12-01", cfg.repo.url, str(source.resolve()), user_config=True)
    return export_tree(source, cfg.repo.commit, base)


def prepare(cfg: Config, root: Path = ROOT, suite_runs: int = 3, log=print) -> dict:
    base = ensure_base(cfg, root, log)
    source = root / SOURCE
    build_image(cfg, root, log)
    if source.exists():
        (root / RANKING).write_text(json.dumps(churn(source, cfg.repo), indent=0) + "\n")
    files = source_files(base, cfg.repo)
    lines = sum(t.count("\n") for t in files.values())
    blank = sum(1 for t in files.values() for x in t.splitlines() if not x.strip())
    runner, counts, seconds = DockerRunner(cfg.gate), [], []
    for i in range(suite_runs):
        result = runner.suite(base)
        if not result.ok:
            raise RuntimeError(f"the existing suite fails on the base commit:\n{result.output[-3000:]}")
        counts.append(len(result.ids("passed")))
        seconds.append(round(result.duration_s))
        log(f"suite run {i + 1}: {counts[-1]} passed in {seconds[-1]} s")
    lock = {
        "name": cfg.repo.name,
        "url": cfg.repo.url,
        "commit": cfg.repo.commit,
        "license": cfg.repo.license,
        "license_file": "LICENSE",
        "source_files": len(files),
        "source_lines": lines,
        "source_lines_nonblank": lines - blank,
        "line_count_method": "physical lines of files matched by repo.include_globs minus exclude_globs",
        "suite_passed": counts,
        "suite_seconds": seconds,
    }
    path = root / LOCK
    old = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**old, **lock}, indent=2) + "\n")
    return lock


def load_ranking(root: Path = ROOT) -> dict[str, int]:
    path = root / RANKING
    return json.loads(path.read_text()) if path.exists() else {}

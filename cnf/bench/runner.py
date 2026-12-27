"""Runs the experiment matrix: interleaved, seeded and resumable at run level."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from cnf.bench.architectures import ARCHITECTURES, run_architecture
from cnf.bench.resume import find_unfinished
from cnf.config import ROOT, Config


@dataclass(frozen=True)
class Cell:
    arch: str
    seed: int
    repeat: int
    builders: int
    boss: str
    builder_model: str
    tag: str = ""

    @property
    def key(self) -> tuple:
        # Settings an architecture does not use do not distinguish its runs.
        spec = ARCHITECTURES[self.arch]
        return (
            self.arch,
            self.seed,
            self.repeat,
            self.builders if spec.parallel else 1,
            self.boss if spec.boss else "",
            self.builder_model,
            self.tag,
        )


def matrix(cfg: Config, archs: list[str] | None = None, builders: int | None = None, tag: str = "") -> list[Cell]:
    archs = archs or cfg.benchmark.architectures
    unknown = set(archs) - set(ARCHITECTURES)
    if unknown:
        raise ValueError(f"unknown architectures: {sorted(unknown)}")
    n, m = builders or cfg.factory.builders, cfg.models
    cells = [
        Cell(a, cfg.benchmark.seeds[r], r + 1, n, m.boss, m.builder, tag) for r in range(cfg.benchmark.repeats) for a in archs
    ]
    return cells if cfg.benchmark.interleave else sorted(cells, key=lambda c: (c.arch, c.repeat))


def finished(runs_dirs: list[Path], tickets_total: int) -> set[tuple]:
    """Keys of runs that completed on a backlog of this size. Stopped or failed runs do not count."""
    keys = set()
    for path in (p for d in runs_dirs if d.exists() for p in d.glob("*/results.json")):
        r = json.loads(path.read_text())
        if r["status"] == "complete" and r["tickets_total"] == tickets_total:
            keys.add(
                Cell(
                    r["architecture"],
                    r["seed"],
                    r["repeat"],
                    r["builders"],
                    r["boss_model"] or "",
                    r["builder_model"],
                    r.get("tag", ""),
                ).key
            )
    return keys


def run_matrix(
    cfg: Config,
    cells: list[Cell],
    tickets: list[dict],
    catalog,
    *,
    root: Path = ROOT,
    on_done=None,
    resume: bool = False,
    log=print,
    **kw,
) -> list[dict]:
    done = finished([root / cfg.ledger.dir, root / "replay"], len(tickets))
    todo = [c for c in cells if c.key not in done]
    log(f"{len(cells)} runs in the matrix, {len(cells) - len(todo)} already finished")
    results = []
    for cell in todo:
        run_cfg = cfg.model_copy(
            update={"models": cfg.models.model_copy(update={"boss": cell.boss, "builder": cell.builder_model})}
        )
        earlier = find_unfinished(root / cfg.ledger.dir, cell.key, len(tickets), run_cfg) if resume else None
        result = asyncio.run(
            run_architecture(
                run_cfg,
                cell.arch,
                cell.seed,
                cell.repeat,
                tickets,
                catalog,
                builders=cell.builders,
                tag=cell.tag,
                root=root,
                resume=earlier,
                keep_open=resume,
                log=log,
                **kw,
            )
        )
        results.append(result)
        if on_done and not result.get("open"):
            on_done(result)
        if result["status"] != "complete":
            log("stopping the matrix; run the same command again to resume")
            break
    return results

"""Dry-run cost estimates. Uses measured calls per ticket when recorded runs exist, else assumptions."""

from __future__ import annotations

import json
from pathlib import Path

from cnf.config import Config
from cnf.llm.pricing import Catalog, cost_usd

ASSUMED = {"calls_per_ticket": 30, "tail_tokens": 30000, "new_tokens_per_call": 3000, "output_tokens": 700, "hit_rate": 0.95}


def measured(runs_dirs: list[Path], arch: str) -> tuple[float, int]:
    """Mean cost per ticket over finished runs of one architecture, and how many runs that is."""
    costs = []
    for d in runs_dirs:
        for path in d.glob("*/results.json") if d.exists() else []:
            r = json.loads(path.read_text())
            if r["architecture"] == arch and r["status"] == "complete" and r["tickets_total"]:
                costs.append(r["total_cost_usd"] / r["tickets_total"])
    return (sum(costs) / len(costs), len(costs)) if costs else (0.0, 0)


def assumed_run_cost(cfg: Config, catalog: Catalog, arch: str, tickets: int) -> float:
    a, builder, boss = ASSUMED, catalog.price(cfg.models.builder), catalog.price(cfg.models.boss)
    prefix = {"A1": 0, "A6": 0, "A5": cfg.factory.repo_map_max_tokens}.get(arch, cfg.prefix.builder_budget_tokens)
    calls = a["calls_per_ticket"] * tickets
    prompt = prefix + a["tail_tokens"]
    cached = 0 if arch == "A2" else int((prompt - a["new_tokens_per_call"]) * a["hit_rate"])
    total = calls * cost_usd(builder, prompt, cached, a["output_tokens"])[0]
    if arch not in ("A1", "A6"):
        size = cfg.prefix.boss_budget_tokens + 2000
        total += tickets * cost_usd(boss, size, 0 if arch == "A2" else int(0.95 * size), 1500)[0]
    return total


def estimate(cfg: Config, catalog: Catalog, cells, tickets: int, runs_dirs: list[Path]) -> tuple[float, list[str]]:
    total, lines, seen = 0.0, [], {}
    for cell in cells:
        if cell.arch not in seen:
            per_ticket, n = measured(runs_dirs, cell.arch)
            cost = per_ticket * tickets if n else assumed_run_cost(cfg, catalog, cell.arch, tickets)
            seen[cell.arch] = (cost, f"measured over {n} runs" if n else "assumed")
        total += seen[cell.arch][0]
    for arch, (cost, basis) in seen.items():
        count = sum(c.arch == arch for c in cells)
        lines.append(f"{arch}: {count} x ${cost:.2f} ({basis})")
    return total, lines

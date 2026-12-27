"""Command line for the Cache-Native Factory benchmark."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

from cnf.bench import runner as matrix_runner
from cnf.bench.curate import curate, freeze, verify_frozen
from cnf.bench.estimate import estimate
from cnf.config import ROOT, load_config
from cnf.llm.budget import SpendFile
from cnf.llm.pricing import check_models, load_catalog
from cnf.repo.prepare import SOURCE, ensure_base, load_ranking, prepare


def _log(message: str) -> None:
    print(message, flush=True)


def _tickets(cfg, limit: int | None = None, only: str | None = None, *, pilot: bool = False) -> list[dict]:
    path = ROOT / cfg.benchmark.tickets_manifest
    verify_frozen(path, ROOT)
    tickets = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if only:
        wanted = only.split(",")
        tickets = [t for t in tickets if t["ticket_id"] in wanted]
    elif not pilot:
        tickets = [t for t in tickets if t["ticket_id"] not in cfg.benchmark.pilot_tickets]
    return tickets[:limit]


def _size(text: str) -> int:
    return int(float(text.lower().removesuffix("k")) * (1000 if text.lower().endswith("k") else 1))


def _confirm_spend(cfg, args, cells, tickets, catalog) -> bool:
    """Print the estimate; False means do not start."""
    total, lines = estimate(cfg, catalog, cells, len(tickets), [ROOT / cfg.ledger.dir, ROOT / "replay"])
    spent = SpendFile(ROOT / cfg.budget.spend_file).total()
    left = cfg.budget.max_usd_total - spent
    _log("\n".join(lines))
    _log(f"estimate ${total:.2f}; spent so far ${spent:.2f} of ${cfg.budget.max_usd_total:.0f}; prices from {catalog.source}")
    if args.dry_run:
        return False
    per_run = max(
        (estimate(cfg, catalog, [c], len(tickets), [ROOT / cfg.ledger.dir, ROOT / "replay"])[0] for c in cells), default=0
    )
    if (total > left or per_run > cfg.budget.max_usd_per_run) and not args.allow_over_estimate:
        _log("the estimate exceeds the budget; pass --allow-over-estimate to start anyway (the limits still apply)")
        return False
    return True


def cmd_catalog(cfg, args) -> int:
    catalog = load_catalog(cfg)
    _log(f"source: {catalog.source}")
    for model, p in sorted(catalog.prices.items()):
        cached = "missing" if p.cached_price_missing else f"{p.cached:g}"
        _log(
            f"{model:45} {p.context:>9} in {p.input:g} cached {cached} out {p.output:g}{' deprecated' if model in catalog.deprecated else ''}"
        )
    return 0


def cmd_models(cfg, args) -> int:
    problems = check_models(cfg, load_catalog(cfg))
    _log("\n".join(problems) or "all configured models are live")
    return bool(problems)


def cmd_repo(cfg, args) -> int:
    _log(json.dumps(prepare(cfg, log=_log), indent=2))
    return 0


def cmd_prefix(cfg, args) -> int:
    from cnf.cache.layouts import Layout
    from cnf.repo.prefix import build_snapshot, write_manifest

    budget = cfg.prefix.builder_budget_tokens if args.role == "builder" else cfg.prefix.boss_budget_tokens
    snap = build_snapshot(cfg, ensure_base(cfg, log=_log), load_ranking(), budget)
    text = Layout("cached", "", snap, snap, cfg.factory.max_turns_per_attempt).system(args.role).text
    out = ROOT / "work" / "prefix"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.role}.txt").write_text(text)
    write_manifest(out / "prefix_manifest.json", args.role, snap, text, int(len(text) / cfg.prefix.chars_per_token))
    _log(json.dumps(json.loads((out / "prefix_manifest.json").read_text())[args.role], indent=2))
    return 0


def cmd_tickets(cfg, args) -> int:
    if args.action == "freeze":
        _log(freeze(ROOT / cfg.benchmark.tickets_manifest, ROOT))
        return 0
    ensure_base(cfg, log=_log)
    source = Path(args.repo) if args.repo else ROOT / SOURCE
    curate(cfg, source, ROOT / "work" / "curate", ROOT / "work" / "candidates.jsonl", args.limit, args.repeats, log=_log)
    return 0


BUDGET_STOP = 3  # exit code


def _record(result: dict) -> None:
    """Copy what replay and re-verification need from runs/ (not tracked) to replay/ (tracked)."""
    source, dest = ROOT / "runs" / result["run_id"], ROOT / "replay" / result["run_id"]
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("events.jsonl", "results.json", "config.resolved.yaml", "prefix_manifest.json"):
        if (source / name).exists():
            shutil.copy(source / name, dest / name)
    if (source / "artifacts").exists():
        shutil.copytree(source / "artifacts", dest / "artifacts", dirs_exist_ok=True)


def _run_cells(cfg, args, cells, tickets) -> int:
    if getattr(args, "max_usd", None):
        limit = min(args.max_usd, cfg.budget.max_usd_per_run)
        cfg = cfg.model_copy(update={"budget": cfg.budget.model_copy(update={"max_usd_per_run": limit})})

    def on_done(result):
        if args.record:
            _record(result)
        if args.after:
            subprocess.run([args.after, result["run_id"]], check=False)

    catalog = load_catalog(cfg)
    problems = check_models(cfg, catalog)
    if problems:
        _log("\n".join(problems))
        return 1
    if not _confirm_spend(cfg, args, cells, tickets, catalog):
        return 0 if args.dry_run else 1
    results = matrix_runner.run_matrix(
        cfg,
        cells,
        tickets,
        catalog,
        base_tree=ensure_base(cfg, log=_log),
        ranking=load_ranking(),
        on_done=on_done,
        resume=getattr(args, "resume", False),
        log=_log,
    )
    if any(r["status"] == "budget_stop" for r in results):
        return BUDGET_STOP  # running it again would only spend the same money again
    return 0 if all(r["status"] == "complete" for r in results) else 1


def cmd_run(cfg, args) -> int:
    seed = args.seed or cfg.benchmark.seeds[0]
    seeds = cfg.benchmark.seeds
    repeat = seeds.index(seed) + 1 if seed in seeds else 1
    m = cfg.models
    if args.mode:
        cfg = cfg.model_copy(update={"benchmark": cfg.benchmark.model_copy(update={"mode": args.mode})})
    cells = [
        matrix_runner.Cell(
            args.arch,
            seed,
            repeat,
            args.builders or cfg.factory.builders,
            args.boss or m.boss,
            args.builder_model or m.builder,
            args.tag,
        )
    ]
    return _run_cells(cfg, args, cells, _tickets(cfg, args.limit, args.tickets))


def cmd_smoke(cfg, args) -> int:
    budget = cfg.budget.model_copy(update={"max_usd_per_run": 3, "max_usd_per_ticket": 1.5})
    cfg = cfg.model_copy(update={"budget": budget})
    cells = [matrix_runner.Cell("A3", cfg.benchmark.seeds[0], 1, 2, cfg.models.boss, cfg.models.builder, "smoke")]
    return _run_cells(cfg, args, cells, _tickets(cfg, 2, args.tickets or ",".join(cfg.benchmark.pilot_tickets)))


def cmd_matrix(cfg, args) -> int:
    cells = matrix_runner.matrix(cfg, args.arch.split(",") if args.arch else None, args.builders, args.tag)
    if args.boss:
        cells = [matrix_runner.Cell(**{**vars(c), "boss": args.boss}) for c in cells]
    if args.builder_model:
        cells = [matrix_runner.Cell(**{**vars(c), "builder_model": args.builder_model}) for c in cells]
    return _run_cells(cfg, args, cells, _tickets(cfg, args.limit, args.tickets))


def cmd_estimate(cfg, args) -> int:
    args.dry_run = True
    _confirm_spend(cfg, args, matrix_runner.matrix(cfg), _tickets(cfg), load_catalog(cfg))
    return 0


def cmd_probe(cfg, args) -> int:
    from cnf.cache.probe import probe

    catalog = load_catalog(cfg)
    models = args.models.split(",") if args.models else [cfg.models.builder, cfg.models.boss, *cfg.models.boss_alternates]
    gaps, sizes = [float(g) for g in args.gaps.split(",")], [_size(s) for s in args.sizes.split(",")]
    calls = 1 + len(gaps) + 2
    worst = sum(catalog.price(m).input * s * calls * args.repeats / 1e6 for m in models for s in sizes)
    spent = SpendFile(ROOT / cfg.budget.spend_file).total()
    _log(f"worst case ${worst:.2f} if nothing is cached; spent so far ${spent:.2f}")
    if args.dry_run:
        return 0
    if worst > cfg.budget.max_usd_total - spent and not args.allow_over_estimate:
        _log("the worst case exceeds the remaining budget")
        return 1
    asyncio.run(
        probe(
            cfg,
            catalog,
            ensure_base(cfg, log=_log),
            load_ranking(),
            models,
            gaps,
            sizes,
            args.repeats,
            Path(args.out),
            ROOT,
            log=_log,
        )
    )
    return 0


def cmd_verify(cfg, args) -> int:
    path = next((p for d in (cfg.ledger.dir, "replay") if (p := ROOT / d / args.run / "results.json").exists()), None)
    if not path:
        _log(f"no results for {args.run}")
        return 1
    from cnf.bench.reverify import reverify

    result = reverify(cfg, path.parent, _tickets(cfg, pilot=True), ensure_base(cfg, log=_log), ROOT)
    _log(json.dumps(result, indent=2))
    return 0 if result["matches_recorded"] else 1


def cmd_report(cfg, args) -> int:
    from cnf.report.replay import build_report

    build_report(Path(args.runs), Path(args.out), log=_log)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cnf", description=__doc__)
    p.add_argument("--config", default=str(ROOT / "config.yaml"))
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    spend = argparse.ArgumentParser(add_help=False)
    spend.add_argument("--dry-run", action="store_true", help="print the cost estimate and stop")
    spend.add_argument("--allow-over-estimate", action="store_true")
    spend.add_argument("--max-usd", type=float, help="lower the spending limit per run")
    spend.add_argument("--record", action="store_true", help="copy each finished run to replay/")
    spend.add_argument("--resume", action="store_true", help="continue a run that was cut off, instead of starting again")
    spend.add_argument("--after", help="program to start after each run, with the run ID as its argument")
    pick = argparse.ArgumentParser(add_help=False)
    pick.add_argument("--limit", type=int, help="use only the first N tickets")
    pick.add_argument("--tickets", help="comma-separated ticket IDs")
    pick.add_argument("--builders", type=int)
    pick.add_argument("--boss")
    pick.add_argument("--builder-model")
    pick.add_argument("--tag", default="", help="label that keeps an experiment apart from the main matrix")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, fn, parents=(), **kw):
        s = sub.add_parser(name, parents=[common, *parents], **kw)
        s.set_defaults(fn=fn)
        return s

    add("catalog", cmd_catalog).add_argument(
        "--refresh", action="store_true", help="accepted for clarity; the catalog is always live"
    )
    add("models", cmd_models).add_argument("action", choices=["check"])
    add("repo", cmd_repo).add_argument("action", choices=["prepare"])
    s = add("prefix", cmd_prefix)
    s.add_argument("action", choices=["build"])
    s.add_argument("--role", choices=["builder", "boss"], required=True)
    s = add("tickets", cmd_tickets)
    s.add_argument("action", choices=["curate", "freeze"])
    s.add_argument("--repo")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--repeats", type=int, default=3)
    add("smoke", cmd_smoke, [spend]).add_argument("--tickets")
    s = add("run", cmd_run, [spend, pick])
    s.add_argument("--arch", required=True, choices=sorted(matrix_runner.ARCHITECTURES))
    s.add_argument("--seed", type=int)
    s.add_argument("--mode", choices=["sequential", "independent"])
    add("matrix", cmd_matrix, [spend, pick]).add_argument("--arch", help="comma-separated subset")
    s = add("cache-probe", cmd_probe, [spend])
    s.add_argument("--models")
    s.add_argument("--gaps", default="0,30,120,300,600,1200")
    s.add_argument("--sizes", default="50k,150k,300k")
    s.add_argument("--repeats", type=int, default=1)
    s.add_argument("--out", default=str(ROOT / "replay" / "cache_probe.csv"))
    add("verify", cmd_verify).add_argument("--run", required=True)
    for name, runs, out in (("report", "runs", "reports"), ("replay", "replay", "reports/replay")):
        s = add(name, cmd_report)
        s.add_argument("--runs", default=str(ROOT / runs))
        s.add_argument("--out", default=str(ROOT / out))
    add("estimate", cmd_estimate).set_defaults(allow_over_estimate=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return args.fn(load_config(args.config), args)


if __name__ == "__main__":
    sys.exit(main())

"""Wires one run of an architecture from the shared components."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from cnf.agents.boss import Boss
from cnf.agents.lessons import Lessons
from cnf.agents.pool import Pool
from cnf.bench.verify import final_verification
from cnf.cache.layouts import Layout
from cnf.cache.manager import CacheManager
from cnf.config import ROOT, Config
from cnf.gate.gate import Gate, HiddenTests
from cnf.ledger.jsonl import Ledger, now, read_events
from cnf.llm.budget import BudgetExceeded, BudgetTracker, SpendFile
from cnf.llm.client import FatalLLMError, TokenFactoryClient
from cnf.llm.pricing import Catalog
from cnf.repo.prefix import build_snapshot, write_manifest
from cnf.sandbox.docker_runner import DockerRunner, SandboxError
from cnf.tools.schemas import TOOLS
from cnf.workspace.worktrees import Workspace


@dataclass(frozen=True)
class Spec:
    layout: str
    boss: bool
    lessons: bool
    parallel: bool
    whole_backlog: bool = False  # the Boss plans everything in one call, writes the repository map and reviews every change


ARCHITECTURES = {
    "A1": Spec("plain", boss=False, lessons=False, parallel=False),
    "A2": Spec("naive", boss=True, lessons=False, parallel=True),
    "A3": Spec("cached", boss=True, lessons=False, parallel=True),
    "A4": Spec("cached", boss=True, lessons=True, parallel=True),
    "A5": Spec("mapped", boss=True, lessons=False, parallel=True, whole_backlog=True),
    "A6": Spec("plain", boss=False, lessons=False, parallel=True),
}


def new_run_id(arch: str, seed: int, repeat: int, tag: str = "") -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return f"{arch}-s{seed}-r{repeat}{'-' + tag if tag else ''}-{stamp}"


def harness_sha() -> str:
    """The last commit that changed the harness, so recording a run does not change it."""
    done = subprocess.run(["git", "log", "-1", "--format=%H", "--", "cnf"], cwd=ROOT, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "cnf"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return (done.stdout.strip() or "unknown") + ("-dirty" if dirty else "")


def ticket_costs(events: list[dict]) -> dict[str, dict]:
    totals = defaultdict(lambda: {"cost_usd": 0.0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0})
    for e in events:
        if e["event"] == "llm_call" and e.get("ticket_id"):
            for key in totals[e["ticket_id"]]:
                totals[e["ticket_id"]][key] += e[key]
    return totals


async def run_architecture(cfg: Config, arch: str, seed: int, repeat: int, tickets: list[dict], catalog: Catalog, *, base_tree: Path,
                           ranking: dict[str, int], builders: int | None = None, mode: str | None = None, tag: str = "", root: Path = ROOT,
                           runner: DockerRunner | None = None, transport=None, run_id: str | None = None, resume=None, keep_open: bool = False, log=print) -> dict:  # fmt: skip
    spec, mode = ARCHITECTURES[arch], mode or cfg.benchmark.mode
    workers = (builders or cfg.factory.builders) if spec.parallel else 1
    run_id = resume.run_id if resume else run_id or new_run_id(arch, seed, repeat, tag)
    run_dir = (root / cfg.ledger.dir / run_id).resolve()
    work = (root / "work" / "runs" / run_id).resolve()
    ledger = Ledger(run_dir, {"run_id": run_id, "architecture": arch, "seed": seed, "repeat": repeat}, cfg.ledger.sqlite)
    budget = BudgetTracker(cfg.budget, run_id, SpendFile(root / cfg.budget.spend_file), on_event=ledger.emit)
    if resume:
        budget.restore(resume.calls)
    cache = CacheManager(cfg.cache)
    client = TokenFactoryClient(cfg, catalog, ledger, budget, cache, transport=transport)
    runner = runner or DockerRunner(cfg.gate)

    builder_snap = boss_snap = None
    if spec.boss:
        if not spec.whole_backlog:
            builder_snap = build_snapshot(cfg, base_tree, ranking, cfg.prefix.builder_budget_tokens)
        boss_snap = build_snapshot(cfg, base_tree, ranking, cfg.prefix.boss_budget_tokens, strip=cfg.prefix.boss_strip_docs)
    layout = Layout(spec.layout, run_id, builder_snap, boss_snap, cfg.factory.max_turns_per_attempt)
    # For A2 this is the headerless version: same bytes as A3 apart from order. A5's Builder prompt does not exist yet.
    system = layout.system("boss" if spec.whole_backlog else "builder")
    if resume and system.sha256 != resume.prefix_sha256:
        raise ValueError(f"{run_id}: the shared prompt is not the one this run started with, so it cannot be resumed")
    if spec.boss:
        for role, snap in (("builder", builder_snap), ("boss", boss_snap)):
            if snap is None:
                continue
            text = layout.system(role).text
            write_manifest(
                run_dir / "prefix_manifest.json", role, snap, text, client.estimate_tokens(cfg.models.builder, len(text))
            )
    (run_dir / "config.resolved.yaml").write_text(yaml.safe_dump(cfg.model_dump(), sort_keys=False))
    if resume:
        paused = datetime.fromisoformat(now()) - datetime.fromisoformat(resume.stopped_at)
        ledger.emit("run_resumed", stopped_at=resume.stopped_at, paused_s=round(paused.total_seconds(), 1), changed=resume.changed,
                    git_sha_harness=harness_sha(), config_sha256=cfg.digest(), merged=len(resume.merged))  # fmt: skip
    else:
        ledger.emit("run_start", mode=mode, boss_model=cfg.models.boss if spec.boss else None, builder_model=cfg.models.builder, builders=workers,
                git_sha_harness=harness_sha(), prefix_sha256=system.sha256, tickets_total=len(tickets), config=cfg.model_dump(), tag=tag,
                config_sha256=cfg.digest(), price_source=catalog.source, ticket_order_seed=seed)  # fmt: skip

    started, status, problem = time.monotonic() - (resume.active_s if resume else 0), "complete", ""
    workspace = Workspace(work / "ws", base_tree)
    hidden = HiddenTests(tickets, root, base_tree, work / "hidden")
    gate = Gate(cfg, workspace, runner, hidden, accumulate=mode == "sequential")
    boss = lessons = keeper = None
    if spec.lessons:
        lessons = Lessons(client, ledger, cfg.models.lesson)
    pool = Pool(
        cfg,
        ledger,
        layout,
        gate,
        workspace,
        client,
        cfg.models.builder,
        tickets,
        seed,
        workers,
        None,
        lessons,
        spec.whole_backlog,
    )
    if resume:
        pool.restore(resume)
        if mode == "sequential":
            for tid in resume.merged:
                workspace.replay(tid, resume.run_dir / "artifacts" / f"{tid}.merged.diff")
                gate.merged.append(tid)
    if spec.boss:
        boss = pool.boss = Boss(client, ledger, layout, cfg.models.boss, pool.backlog)
    try:
        # A2 gets no warm-up: its prefix is different on every call, so there is nothing to warm.
        if spec.whole_backlog:
            if not resume:
                await pool.plan_backlog()  # this call also fills the Boss's cache for the reviews
            if cfg.cache.warmup:
                await cache.warm(client, cfg.models.builder, layout.system("builder"), TOOLS)
        elif cfg.cache.warmup and spec.layout != "naive":
            jobs = [cache.warm(client, cfg.models.builder, system, TOOLS)]
            if boss:
                jobs.append(cache.warm(client, cfg.models.boss, layout.system("boss")))
            await asyncio.gather(*jobs)
        if cfg.cache.keepalive_enabled and spec.layout == "cached":
            keeper = asyncio.create_task(
                cache.keep_alive(client, [(cfg.models.builder, system, TOOLS), (cfg.models.boss, layout.system("boss"), None)])
            )
        if not spec.whole_backlog and not resume:
            await pool.plan_all()
        if resume:
            log(f"[{run_id}] resumed with {len(resume.merged)} of {len(tickets)} tickets merged, ${budget.run_usd:.2f}")
        else:
            log(f"[{run_id}] planned {len(tickets)} tickets, ${budget.run_usd:.2f}")
        await pool.run()
    except* BudgetExceeded as group:
        status, problem = "budget_stop", str(group.exceptions[0])
    except* (FatalLLMError, SandboxError) as group:
        status, problem = "failed", str(group.exceptions[0])[:500]
    finally:
        if keeper:
            keeper.cancel()
        await client.aclose()
        budget.close()
    backlog_seconds = round(time.monotonic() - started, 2)
    if problem:
        ledger.emit("error", kind="run", message=problem)
        log(f"[{run_id}] {status}: {problem}")
    if status == "failed" and keep_open:  # without results.json it counts as unfinished, and the next --resume continues it
        ledger.close()
        return {"run_id": run_id, "architecture": arch, "status": status, "problem": problem, "open": True}

    if mode == "sequential":
        final = await asyncio.to_thread(final_verification, workspace.repo, work / "final", tickets, gate.merged, hidden, runner)
    else:  # each ticket was judged alone against the base, and nothing accumulated
        won = [t for t, s in pool.states.items() if s.status == "merged"]
        final = {"suite_ok": True, "verified": won, "broken_merges": [], "hidden_passing": won, "fixed_incidentally": []}
    ledger.emit("final_verification", **final)

    events = read_events(run_dir / "events.jsonl")
    costs = ticket_costs(events)
    rows = []
    for tid, s in pool.states.items():
        row = {
            "ticket_id": tid, "status": s.status if s.terminal else "not_finished", "attempts": s.attempts, "strikes": s.strikes,
            "conflict_restarts": s.conflict_restarts, "solved_first_attempt": int(s.status == "merged" and s.attempts == 1),
            "verified_final": int(tid in final["verified"]), "claimed_done": int(s.claimed_done), "dispatch_ts": s.dispatch_ts,
            "terminal_ts": s.terminal_ts, "seconds": s.seconds, "reason": s.reason, **costs[tid],
        }  # fmt: skip
        rows.append(row)
        ledger.emit("ticket_result", **row)
    calls = [e for e in events if e["event"] == "llm_call"]
    summary = {
        "status": status, "problem": problem, "tickets_total": len(tickets), "tickets_merged": len([r for r in rows if r["status"] == "merged"]),
        "tickets_verified": len(final["verified"]), "total_cost_usd": round(sum(c["cost_usd"] for c in calls), 8),
        "total_cost_no_cache_usd": round(sum(c["cost_usd_no_cache_discount"] for c in calls), 8),
        "wall_clock_s": backlog_seconds, "time_to_green_s": backlog_seconds if status == "complete" else None,
    }  # fmt: skip
    ledger.emit("run_end", **summary)
    ledger.close()
    results = {"run_id": run_id, "architecture": arch, "seed": seed, "repeat": repeat, "tag": tag, "mode": mode, "builders": workers,
               "boss_model": cfg.models.boss if spec.boss else None, "builder_model": cfg.models.builder, "config_sha256": cfg.digest(),
               "price_source": catalog.source, **summary, "final": final, "tickets": rows}  # fmt: skip
    (run_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    shutil.rmtree(work, ignore_errors=True)
    log(
        f"[{run_id}] {status}: verified {summary['tickets_verified']}/{len(tickets)}, ${summary['total_cost_usd']:.2f}, {backlog_seconds / 60:.0f} min"
    )
    return results

"""Cache study: how cached_tokens varies with model, prefix length and gap between calls."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import time
import uuid
from pathlib import Path

from cnf.cache.layouts import System
from cnf.cache.manager import CacheManager
from cnf.config import Config
from cnf.ledger.jsonl import Ledger, now
from cnf.llm.budget import BudgetTracker, SpendFile
from cnf.llm.client import CallMeta, TokenFactoryClient
from cnf.repo.prefix import build_snapshot

FIELDS = ["ts", "model", "layout", "size_tokens", "gap_s", "repeat", "prompt_tokens", "cached_tokens", "hit_rate", "latency_ms", "cost_usd",
          "ratelimit_remaining_tokens", "system_fingerprint"]  # fmt: skip


async def probe(cfg: Config, catalog, base_tree: Path, ranking: dict, models: list[str], gaps: list[float], sizes: list[int], repeats: int,
                out: Path, root: Path, anti_pattern: bool = True, transport=None, sleep=asyncio.sleep, log=print) -> list[dict]:  # fmt: skip
    run_id = f"probe-{time.strftime('%Y%m%dT%H%M%S')}"
    ledger = Ledger(root / cfg.ledger.dir / "probes" / run_id, {"run_id": run_id, "architecture": "probe"}, sqlite=False)
    budget = BudgetTracker(cfg.budget, run_id, SpendFile(root / cfg.budget.spend_file), on_event=ledger.emit)
    client = TokenFactoryClient(cfg, catalog, ledger, budget, CacheManager(cfg.cache), transport=transport)
    rows: list[dict] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    sink = out.open("a", newline="")
    writer = csv.DictWriter(sink, FIELDS)
    if new:
        writer.writeheader()

    async def call(model, layout, size, text, gap, repeat):
        system = System(text, hashlib.sha256(text.encode()).hexdigest())
        meta = CallMeta("probe", system.sha256, len(text))
        reply = await client.chat(model, [system.message, {"role": "user", "content": "Reply with OK."}], meta, max_tokens=16)
        u = reply.usage
        row = dict(zip(FIELDS, [now(), model, layout, size, gap, repeat, u.prompt, u.cached, round(u.cached / max(u.prompt, 1), 4),
                   round(reply.latency_ms), round(reply.cost_usd, 6), reply.event["ratelimit_remaining_tokens"], reply.event["system_fingerprint"]], strict=True))  # fmt: skip
        rows.append(row)
        writer.writerow(row)
        sink.flush()
        log(f"{model} {layout} {size // 1000}K gap={gap}: {u.cached}/{u.prompt} cached")

    async def series(model, size, repeat):
        body = build_snapshot(cfg, base_tree, ranking, size).render()
        # A unique first line keeps every series independent of earlier runs and of other users.
        text = f"cache study {uuid.uuid4().hex}\n{body}"
        await call(model, "stable", size, text, None, repeat)
        for gap in gaps:
            await sleep(gap)
            await call(model, "stable", size, text, gap, repeat)
        if anti_pattern:
            for _ in range(2):
                await call(model, "timestamp_first", size, f"{now()} {uuid.uuid4().hex}\n{body}", 0, repeat)

    try:
        for repeat in range(1, repeats + 1):
            await asyncio.gather(*(series(m, s, repeat) for m in models for s in sizes))
    finally:
        await client.aclose()
        budget.close()
        ledger.close()
        sink.close()
    return rows

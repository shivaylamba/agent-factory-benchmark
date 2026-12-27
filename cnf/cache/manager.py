"""Watches cache behaviour: classifies calls, spots prefix drift, warms and keeps prefixes alive."""

from __future__ import annotations

import asyncio
import time

from cnf.cache.layouts import System
from cnf.config import Cache

SHORT_GAP_S = 300  # a miss after a shorter gap than this, on an unchanged prefix, is "unexplained"


class CacheManager:
    def __init__(self, cfg: Cache, clock=time.monotonic):
        self.cfg, self.clock = cfg, clock
        self.last_used: dict[tuple[str, str], float] = {}
        self.first_prefix: dict[tuple[str, str], str] = {}

    def classify(self, cached: int, prefix_estimate: int) -> str:
        if cached <= 0:
            return "miss"
        return "hit" if cached >= self.cfg.hit_threshold * prefix_estimate else "partial"

    def observe(self, model: str, meta, usage, prefix_estimate: int) -> dict:
        """Cache fields for the ledger. Called once per completed call."""
        key, at = (model, meta.prefix_sha256), self.clock()
        gap = at - self.last_used[key] if key in self.last_used else None
        self.last_used[key] = at
        role = {"warmup": None, "keepalive": None}.get(meta.role, meta.role)
        changed = False
        if role and meta.prefix_sha256:
            changed = self.first_prefix.setdefault((model, role), meta.prefix_sha256) != meta.prefix_sha256
        kind = self.classify(usage.cached, prefix_estimate)
        return {
            "cache_class": kind,
            "gap_since_same_prefix_s": None if gap is None else round(gap, 2),
            "prefix_changed": changed,
            "miss_unexplained": kind == "miss" and gap is not None and gap < SHORT_GAP_S and not usage.details_missing,
        }

    async def warm(self, client, model: str, system: System, tools=None, role: str = "warmup"):
        from cnf.llm.client import CallMeta

        messages = [system.message, {"role": "user", "content": "Reply with OK."}]
        meta = CallMeta(role=role, prefix_sha256=system.sha256, prefix_chars=len(system.text))
        return await client.chat(model, messages, meta, tools=tools, max_tokens=16)

    async def keep_alive(self, client, targets: list[tuple[str, System, list | None]]) -> None:
        """Background task. Off by default, because these calls cost money."""
        from cnf.llm.client import LLMError

        interval = self.cfg.keepalive_interval_s
        while True:
            await asyncio.sleep(min(15, interval / 4))
            for model, system, tools in targets:
                if self.clock() - self.last_used.get((model, system.sha256), 0) >= interval:
                    try:
                        await self.warm(client, model, system, tools, role="keepalive")
                    except LLMError:
                        continue

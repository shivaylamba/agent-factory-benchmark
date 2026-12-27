"""Async OpenAI-compatible chat client for Token Factory.

Every completed call is priced and written to the ledger with its cache behaviour.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from collections import defaultdict
from dataclasses import dataclass

import httpx

from cnf.config import Config
from cnf.ledger.jsonl import Ledger
from cnf.llm.budget import BudgetExceeded, BudgetTracker
from cnf.llm.pricing import Catalog, cost_usd

RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504, 529}


class LLMError(RuntimeError):
    """A request the server will not accept. Ends the attempt, not the run."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class FatalLLMError(LLMError):
    """Authentication, missing model, or retries exhausted: the run cannot continue."""


@dataclass
class CallMeta:
    role: str
    prefix_sha256: str = ""
    prefix_chars: int = 0
    worker_id: str | None = None
    ticket_id: str | None = None
    attempt: int | None = None
    turn: int | None = None


@dataclass
class Usage:
    prompt: int
    cached: int
    completion: int
    details_missing: bool


@dataclass
class Reply:
    message: dict
    finish_reason: str
    usage: Usage
    cost_usd: float
    latency_ms: float
    event: dict


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def extract_usage(body: dict) -> Usage:
    usage = body.get("usage") or {}
    prompt = usage.get("prompt_tokens") or 0
    details = usage.get("prompt_tokens_details")
    missing = not isinstance(details, dict) or details.get("cached_tokens") is None
    cached = 0 if missing else details["cached_tokens"]
    return Usage(prompt, min(cached, prompt), usage.get("completion_tokens") or 0, missing)


def _seconds(value: str | None) -> float | None:
    """Parse '12', '1.5s', '300ms' or '1m30s'."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    import re

    parts = re.findall(r"([\d.]+)(ms|s|m|h)", value)
    units = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
    return sum(float(n) * units[u] for n, u in parts) if parts else None


class TokenFactoryClient:
    def __init__(self, cfg: Config, catalog: Catalog, ledger: Ledger, budget: BudgetTracker, cache=None,
                 transport: httpx.AsyncBaseTransport | None = None, sleep=asyncio.sleep, rng: random.Random | None = None):  # fmt: skip
        self.cfg, self.catalog, self.ledger, self.budget, self.cache = cfg, catalog, ledger, budget, cache
        key = os.environ.get(cfg.api.api_key_env)
        if not key and transport is None:
            raise FatalLLMError(f"{cfg.api.api_key_env} is not set; live calls are not possible")
        limits = httpx.Limits(max_connections=64)
        self.http = httpx.AsyncClient(timeout=cfg.api.timeout_s, transport=transport, limits=limits,
                                      headers={"Authorization": f"Bearer {key or 'test'}"})  # fmt: skip
        self.sleep, self.rng = sleep, rng or random.Random()
        self.slots = defaultdict(lambda: asyncio.Semaphore(cfg.api.max_in_flight_per_model))
        self.chars_per_token: dict[str, float] = {}
        self.pause_until: dict[str, float] = defaultdict(float)

    async def aclose(self) -> None:
        await self.http.aclose()

    def estimate_tokens(self, model: str, chars: int) -> int:
        return int(chars / self.chars_per_token.get(model, self.cfg.prefix.chars_per_token)) + 1

    async def chat(self, model: str, messages: list[dict], meta: CallMeta, *, tools: list[dict] | None = None,
                   max_tokens: int | None = None, response_format: dict | None = None) -> Reply:  # fmt: skip
        max_tokens = max_tokens or self.cfg.models.max_output_tokens
        body = {"model": model, "messages": messages, "temperature": self.cfg.models.temperature, "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
        if response_format:
            body["response_format"] = response_format
        keyed = self.cfg.api.use_prompt_cache_key or (self.cfg.api.boss_prompt_cache_key and meta.role == "boss")
        if keyed and meta.prefix_sha256:
            body["prompt_cache_key"] = meta.prefix_sha256[:32]
        content = canonical(body).encode()

        price = self.catalog.price(model)
        chars = len(canonical([messages, tools or []]))
        est = self.estimate_tokens(model, chars)
        window = int(price.context * (1 - self.cfg.prefix.context_safety_margin))
        if est + max_tokens > window:
            raise LLMError(f"request of about {est + max_tokens} tokens exceeds the {window} token window")
        try:
            hold = self.budget.reserve(meta.ticket_id, cost_usd(price, est, 0, max_tokens)[0], est)
        except BudgetExceeded as exc:
            self.ledger.emit("budget_stop", scope=exc.scope, limit=exc.limit, would_be=exc.would_be, ticket_id=meta.ticket_id)
            raise
        spent, used = 0.0, 0
        try:
            async with self.slots[model]:
                response, retries, latency_ms = await self._send(model, content)
            data = response.json()
            usage = extract_usage(data)
            spent, no_cache = cost_usd(price, usage.prompt, usage.cached, usage.completion)
            used = usage.prompt
        finally:
            self.budget.settle(hold, spent, used)

        if usage.prompt >= 2000:
            self.chars_per_token[model] = chars / usage.prompt
        choice = (data.get("choices") or [{}])[0]
        prefix_est = self.estimate_tokens(model, meta.prefix_chars) if meta.prefix_chars else 0
        cache = self.cache.observe(model, meta, usage, prefix_est) if self.cache else {}
        event = self.ledger.emit(
            "llm_call", role=meta.role, worker_id=meta.worker_id, ticket_id=meta.ticket_id, attempt=meta.attempt, turn=meta.turn,
            model=model, request_id=data.get("id"), system_fingerprint=data.get("system_fingerprint"), prefix_sha256=meta.prefix_sha256, prefix_tokens_estimate=prefix_est,
            prompt_tokens=usage.prompt, cached_tokens=usage.cached, uncached_prompt_tokens=usage.prompt - usage.cached,
            completion_tokens=usage.completion, usage_details_missing=usage.details_missing, **cache,
            latency_ms=round(latency_ms, 1), ttft_ms=None, http_status=response.status_code, retries=retries,
            ratelimit_remaining_tokens=_int(response.headers.get("x-ratelimit-remaining-tokens")),
            price_input_per_m=price.input, price_cached_per_m=price.cached, price_output_per_m=price.output,
            cost_usd=round(spent, 8), cost_usd_no_cache_discount=round(no_cache, 8), finish_reason=choice.get("finish_reason"),
        )  # fmt: skip
        if self.cfg.ledger.transcripts:
            with (self.ledger.run_dir / "transcripts.jsonl").open("a") as f:
                row = {"role": meta.role, "ticket_id": meta.ticket_id, "attempt": meta.attempt, "turn": meta.turn, "model": model,
                       "messages": messages, "tools": tools, "reply": choice.get("message")}  # fmt: skip
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return Reply(choice.get("message") or {}, choice.get("finish_reason") or "", usage, spent, latency_ms, event)

    async def _send(self, model: str, content: bytes) -> tuple[httpx.Response, int, float]:
        url = f"{self.cfg.api.base_url.rstrip('/')}/chat/completions"
        for attempt in range(self.cfg.api.max_retries + 1):
            wait = self.pause_until[model] - time.monotonic()
            if wait > 0:
                await self.sleep(wait)
            start, status, reason, hint = time.monotonic(), 0, "", None
            try:
                response = await self.http.post(url, content=content, headers={"Content-Type": "application/json"})
                status = response.status_code
                if status == 200:
                    self._throttle(model, response.headers)
                    return response, attempt, (time.monotonic() - start) * 1000
                reason = response.text[:500]
                hint = _seconds(response.headers.get("retry-after"))
                if hint is None and status == 429:
                    hint = _seconds(response.headers.get("x-ratelimit-reset-tokens")) or _seconds(
                        response.headers.get("x-ratelimit-reset-requests")
                    )
            except httpx.TransportError as exc:
                reason = f"{type(exc).__name__}: {exc}"
            retryable = status in RETRYABLE or status == 0
            self.ledger.emit(
                "error", kind="http", model=model, http_status=status, retry=attempt, retryable=retryable, message=reason
            )
            if not retryable:
                raise (FatalLLMError if status in (401, 402, 403, 404) else LLMError)(f"HTTP {status}: {reason}", status)
            if attempt < self.cfg.api.max_retries:
                backoff = min(60.0, 2.0**attempt) * (0.5 + self.rng.random())
                await self.sleep(max(backoff, min(hint or 0, 120)))
        raise FatalLLMError(f"gave up after {self.cfg.api.max_retries} retries: HTTP {status}: {reason}", status)

    def _throttle(self, model: str, headers) -> None:
        """Pause new calls briefly when the server says the token window is nearly spent."""
        remaining, limit = _int(headers.get("x-ratelimit-remaining-tokens")), _int(headers.get("x-ratelimit-limit-tokens"))
        reset = _seconds(headers.get("x-ratelimit-reset-tokens"))
        if remaining is not None and limit and reset and remaining < 0.05 * limit:
            self.pause_until[model] = time.monotonic() + min(reset, 60)


def _int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None

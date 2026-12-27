"""Model prices: environment override, public catalog, API catalog, then the config snapshot."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

from cnf.config import Config, Price


def cost_usd(price: Price, prompt: int, cached: int, completion: int) -> tuple[float, float]:
    """Return (list-price cost, cost with no cache discount)."""
    cached = min(cached, prompt)
    with_cache = ((prompt - cached) * price.input + cached * price.cached + completion * price.output) / 1e6
    without = (prompt * price.input + completion * price.output) / 1e6
    return with_cache, without


@dataclass
class Catalog:
    prices: dict[str, Price]
    source: str
    deprecated: set[str]

    def price(self, model: str) -> Price:
        if model not in self.prices:
            raise KeyError(f"no price for model {model!r} (source: {self.source})")
        return self.prices[model]


def _num(value) -> float | None:
    return None if value in (None, "") else float(value)


def _price(inp, cached, out, context) -> Price | None:
    inp, cached, out = _num(inp), _num(cached), _num(out)
    if inp is None or out is None:
        return None
    # No published cached price: charge the full input price, and flag it.
    return Price(
        input=round(inp, 6),
        cached_input=None if cached is None else round(cached, 6),
        output=round(out, 6),
        context=int(context or 1048576),
        cached_price_missing=cached is None,
    )


def parse_public_catalog(data) -> tuple[dict[str, Price], set[str]]:
    rows = data if isinstance(data, list) else data.get("models") or data.get("data") or []
    prices, deprecated = {}, set()
    for row in rows:
        model = row.get("model_id") or row.get("id") or row.get("name")
        price = _price(
            row.get("input_price_per_million_tokens"),
            row.get("input_cached_price_per_million_tokens"),
            row.get("output_price_per_million_tokens"),
            row.get("context_window_tokens") or row.get("context_length"),
        )
        if model and price:
            prices[model] = price
            if row.get("deprecated") or row.get("status") == "deprecated":
                deprecated.add(model)
    return prices, deprecated


def parse_api_catalog(data) -> tuple[dict[str, Price], set[str]]:
    """GET /v1/models?verbose=true: prices are USD per token, as strings."""
    prices, deprecated = {}, set()
    for row in data.get("data", []):
        p = row.get("pricing") or {}
        per_m = [None if _num(p.get(k)) is None else _num(p[k]) * 1e6 for k in ("prompt", "input_cache_read", "completion")]
        price = _price(*per_m, row.get("context_length"))
        if price:
            prices[row["id"]] = price
            if row.get("deprecated"):
                deprecated.add(row["id"])
    return prices, deprecated


def _apply_env(prices: dict[str, Price], env) -> bool:
    keys = {"input": "NEBIUS_INPUT_PRICE", "cached_input": "NEBIUS_CACHED_PRICE", "output": "NEBIUS_OUTPUT_PRICE"}
    override = {field: float(env[var]) for field, var in keys.items() if env.get(var)}
    if override:
        for model in prices:
            prices[model] = prices[model].model_copy(update=override)
    return bool(override)


def load_catalog(cfg: Config, live: bool = True, env=None, transport: httpx.BaseTransport | None = None) -> Catalog:
    env = os.environ if env is None else env
    prices, deprecated, source = {}, set(), f"config snapshot {cfg.pricing.snapshot_date}"
    if live:
        key = env.get(cfg.api.api_key_env) or "unset"
        attempts = [
            ("public catalog", cfg.pricing.source, {}, parse_public_catalog),
            ("api catalog", f"{cfg.api.base_url}/models?verbose=true", {"Authorization": f"Bearer {key}"}, parse_api_catalog),
        ]
        with httpx.Client(timeout=30, transport=transport) as http:
            for name, url, headers, parse in attempts:
                try:
                    reply = http.get(url, headers=headers)
                    reply.raise_for_status()
                    prices, deprecated = parse(reply.json())
                except (httpx.HTTPError, ValueError, AttributeError):
                    continue
                if prices:
                    source = name
                    break
    if not prices:
        prices = dict(cfg.pricing.models)
    if _apply_env(prices, env):
        source = f"env override on {source}"
    return Catalog(prices, source, deprecated)


def check_models(cfg: Config, catalog: Catalog) -> list[str]:
    """Problems with the configured model IDs; empty when all are live."""
    m = cfg.models
    problems = []
    for model in dict.fromkeys([m.boss, *m.boss_alternates, m.builder, *m.builder_alternates, m.lesson]):
        if model not in catalog.prices:
            problems.append(f"{model}: not in the catalog")
        elif model in catalog.deprecated:
            problems.append(f"{model}: deprecated")
    return problems

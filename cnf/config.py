"""Typed view of config.yaml, with ${VAR:-default} interpolation from the environment."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveFloat, PositiveInt, model_validator

ROOT = Path(__file__).resolve().parent.parent
Architecture = Literal["A1", "A2", "A3", "A4", "A5", "A6"]
Mode = Literal["sequential", "independent"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Api(Strict):
    base_url: str
    api_key_env: str = "NEBIUS_API_KEY"
    timeout_s: PositiveFloat = 600
    max_retries: NonNegativeInt = 6
    max_in_flight_per_model: PositiveInt = 8
    use_prompt_cache_key: bool = False
    boss_prompt_cache_key: bool = False  # the same for the Boss only


class Models(Strict):
    boss: str
    boss_alternates: list[str] = []
    builder: str
    builder_alternates: list[str] = []
    lesson: str
    temperature: float = Field(0.2, ge=0, le=2)
    max_output_tokens: PositiveInt = 16000


class Price(Strict):
    input: float = Field(ge=0)
    cached_input: float | None = Field(None, ge=0)
    output: float = Field(ge=0)
    context: PositiveInt = 1048576
    cached_price_missing: bool = False

    @property
    def cached(self) -> float:
        return self.input if self.cached_input is None else self.cached_input


class Pricing(Strict):
    source: str
    snapshot_date: str
    models: dict[str, Price]


class Repo(Strict):
    name: str
    url: str
    commit: str
    history_until: str = ""
    license: str
    include_globs: list[str]
    exclude_globs: list[str] = []
    test_globs: list[str]
    generated_class_suffix: str = ""
    runnable_test_globs: list[str]
    protected_globs: list[str] = []


class Prefix(Strict):
    builder_budget_tokens: PositiveInt = 100000
    boss_budget_tokens: PositiveInt = 100000
    boss_strip_docs: bool = False  # leave docstrings and comments out of the Boss's full files, so more code fits
    core_fraction: float = Field(0.6, ge=0, le=1)
    history_budget_tokens: PositiveInt = 200000
    context_safety_margin: float = Field(0.05, ge=0, lt=1)
    chars_per_token: PositiveFloat = 3.6


class Cache(Strict):
    warmup: bool = True
    staggered_builder_start: bool = True
    keepalive_enabled: bool = False
    keepalive_interval_s: PositiveFloat = 180
    hit_threshold: float = Field(0.8, gt=0, le=1)


class Factory(Strict):
    builders: PositiveInt = 4
    builder_sweep: list[PositiveInt] = [1, 2, 4, 8]
    max_turns_per_attempt: PositiveInt = 40
    max_strikes: PositiveInt = 3
    max_conflict_restarts: PositiveInt = 3
    tool_output_max_chars: PositiveInt = 20000
    boss_review_after_strikes: NonNegativeInt = 2
    backlog_plan_max_tokens: PositiveInt = 48000  # A5: one reply holds the repository map and every work order
    submission_review_max_tokens: PositiveInt = 48000  # A5: reasoning counts towards this
    repo_map_max_tokens: PositiveInt = 6000  # A5: a longer map is cut
    large_boss_in_flight: PositiveInt = 2  # A5: calls with a prompt this long use up the rate limit quickly


class Gate(Strict):
    test_timeout_s: PositiveFloat = 900
    flaky_reruns: NonNegativeInt = 2
    docker_image: str = "cnf-target:latest"
    network: Literal["none"] = "none"
    memory: str = "4g"
    cpus: PositiveInt = 2
    cpu_slots: PositiveInt = 6
    builder_test_cpus: PositiveInt = 1
    builder_test_memory: str = "2g"
    copy_paths: list[str]
    pytest_args: list[str] = []


class Benchmark(Strict):
    architectures: list[Architecture]
    repeats: PositiveInt = 3
    seeds: list[int]
    interleave: bool = True
    mode: Mode = "sequential"
    tickets_manifest: str = "bench/tickets/manifest.jsonl"
    pilot_tickets: list[str] = []

    @model_validator(mode="after")
    def enough_seeds(self):
        if len(self.seeds) < self.repeats:
            raise ValueError("benchmark.seeds needs one seed per repeat")
        return self


class Budget(Strict):
    max_usd_per_run: PositiveFloat
    max_usd_total: PositiveFloat
    max_usd_per_ticket: PositiveFloat
    max_prompt_tokens_per_run: PositiveInt
    warn_at_fraction: float = Field(0.8, gt=0, le=1)
    spend_file: str = "bench/spend.jsonl"


class LedgerCfg(Strict):
    dir: str = "runs"
    sqlite: bool = True
    transcripts: bool = False  # also keep full prompts and replies, in runs/<id>/transcripts.jsonl


class Config(Strict):
    api: Api
    models: Models
    pricing: Pricing
    repo: Repo
    prefix: Prefix
    cache: Cache
    factory: Factory
    gate: Gate
    benchmark: Benchmark
    budget: Budget
    ledger: LedgerCfg

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()


_VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")


def interpolate(text: str, env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env

    def sub(m: re.Match) -> str:
        value = env.get(m.group(1)) or m.group(2)
        if value is None:
            raise ValueError(f"config.yaml needs environment variable {m.group(1)}")
        return value

    return _VAR.sub(sub, text)


def load_dotenv(path: Path) -> None:
    """Minimal .env reader. Existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def load_config(path: str | Path = ROOT / "config.yaml", env: dict[str, str] | None = None) -> Config:
    path = Path(path)
    if env is None:
        load_dotenv(path.resolve().parent / ".env")
    return Config.model_validate(yaml.safe_load(interpolate(path.read_text(), env)))

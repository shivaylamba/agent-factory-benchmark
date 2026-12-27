"""Turns recorded runs into numbers. Everything is computed from events.jsonl; results.json is only cross-checked."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median, quantiles

import yaml

from cnf.ledger.jsonl import active_clock, read_events

ARCH_NAMES = {
    "A1": "A1 single agent",
    "A2": "A2 naive factory",
    "A3": "A3 cache-native",
    "A4": "A4 cache-native + lessons",
    "A5": "A5 large-context Boss",
    "A6": "A6 parallel, no Boss",
}
# Tickets found to be wrong after the backlog was frozen. Runs keep them, so that all runs do the same work. The headline numbers
# leave out both their outcome and what was spent on them; Run.metrics_all still counts them.
FAULTY_TICKETS = {
    "SA-025": "gives the exact error message with one space where its held-out tests expect two, so following it always fails",
}
TOKEN_TYPES = ("uncached", "cached", "output")


def ratio(a: float, b: float) -> float | None:
    return a / b if b else None


def bootstrap_ci(values: list[float], seed: int = 0, draws: int = 5000) -> tuple[float, float] | None:
    """95% percentile bootstrap interval for the mean. None with fewer than two runs."""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(draws))
    return means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def summarise(values: list[float | None]) -> dict:
    xs = [v for v in values if v is not None]
    if not xs:
        return {"n": 0, "mean": None, "ci": None, "median": None, "iqr": None, "min": None, "max": None}
    q = quantiles(xs, n=4, method="inclusive") if len(xs) > 1 else [xs[0]] * 3
    return {"n": len(xs), "mean": mean(xs), "ci": bootstrap_ci(xs), "median": median(xs), "iqr": (q[0], q[2]),
            "min": min(xs), "max": max(xs)}  # fmt: skip


def _split_cost(e: dict) -> dict[str, float]:
    return {
        "uncached": e["uncached_prompt_tokens"] * e["price_input_per_m"] / 1e6,
        "cached": e["cached_tokens"] * e["price_cached_per_m"] / 1e6,
        "output": e["completion_tokens"] * e["price_output_per_m"] / 1e6,
    }


def hit_rate(calls: list[dict], role: str | None = None, model: str | None = None) -> float | None:
    calls = [c for c in calls if role in (None, c["role"]) and model in (None, c["model"])]
    return ratio(sum(c["cached_tokens"] for c in calls), sum(c["prompt_tokens"] for c in calls))


class Run:
    """One finished or stopped run, with its metrics recomputed from the event log."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.results = json.loads((self.path / "results.json").read_text())
        self.events = read_events(self.path / "events.jsonl")
        self.start = next(e for e in self.events if e["event"] == "run_start")
        self.all_calls = [e for e in self.events if e["event"] == "llm_call"]
        self.faulty = {e["ticket_id"] for e in self.of("ticket_result")} & set(FAULTY_TICKETS)
        self.calls = [c for c in self.all_calls if c["ticket_id"] not in self.faulty]
        self.id, self.arch = self.results["run_id"], self.results["architecture"]
        self.tag, self.builders = self.results.get("tag", ""), self.results["builders"]
        self.boss, self.builder_model = self.results["boss_model"], self.results["builder_model"]
        self.complete = self.results["status"] == "complete"
        config = self.path / "config.resolved.yaml"
        self.prefix_budget = yaml.safe_load(config.read_text())["prefix"]["builder_budget_tokens"] if config.exists() else None
        self.metrics = self._metrics(self.faulty)
        self.metrics_all = self._metrics(set())
        for key, ours in (("total_cost_usd", self.metrics_all["cost_usd"]), ("tickets_verified", self.metrics_all["verified"])):
            if abs(self.results[key] - ours) > 1e-5:
                raise ValueError(f"{self.id}: {key} is {self.results[key]} in results.json but {ours} from events.jsonl")

    def of(self, event: str) -> list[dict]:
        return [e for e in self.events if e["event"] == event]

    def hit_rate(self, role: str | None = None, model: str | None = None) -> float | None:
        return hit_rate(self.calls, role, model)

    def _metrics(self, skip: set[str]) -> dict:
        """Times are those of the whole run: work on a skipped ticket still kept the Builders and the gate busy."""
        calls = [c for c in self.all_calls if c["ticket_id"] not in skip]
        final = self.of("final_verification")[-1]
        merged = [e["ticket_id"] for e in self.of("ticket_merged") if e["ticket_id"] not in skip]
        verified = [t for t in merged if t in set(final["verified"])]
        tickets = [t for t in self.of("ticket_result") if t["ticket_id"] not in skip]
        all_verdicts = self.of("gate_verdict")
        verdicts = [v for v in all_verdicts if v["ticket_id"] not in skip]
        total = self.start["tickets_total"] - len(skip)
        cost = sum(c["cost_usd"] for c in calls)
        full = sum(c["cost_usd_no_cache_discount"] for c in calls)
        prompt, cached, output = (sum(c[k] for c in calls) for k in ("prompt_tokens", "cached_tokens", "completion_tokens"))
        end = self.of("run_end")[-1]
        first = sum(1 for t in tickets if t["solved_first_attempt"] and t["ticket_id"] in verified)
        return {
            "cost_usd": cost,
            "cost_no_cache_usd": full,
            "merged": len(merged),
            "verified": len(verified),
            "cpmc_usd": ratio(cost, len(verified)),
            "cpmc_no_cache_usd": ratio(full, len(verified)),
            "merge_rate": len(verified) / total,
            "pass_at_1": first / total,
            "hit_rate": hit_rate(calls),
            "hit_rate_builder": hit_rate(calls, "builder"),
            "hit_rate_boss": hit_rate(calls, "boss"),
            "hit_rate_lesson": hit_rate(calls, "lesson"),
            "call_latency_s": median(c["latency_ms"] for c in calls) / 1000 if calls else None,
            "ticket_latency_min": median(s) / 60 if (s := [t["seconds"] for t in tickets if t["seconds"] is not None]) else None,
            "time_to_green_min": end["time_to_green_s"] / 60 if end["time_to_green_s"] is not None else None,
            "prompt_tokens_per_ticket": prompt / total,
            "cached_tokens_per_ticket": cached / total,
            "output_tokens_per_ticket": output / total,
            "calls": len(calls),
            "gate_rejections": sum(v["kind"] == "reject" for v in verdicts),
            "conflict_restarts": sum(e["ticket_id"] not in skip for e in self.of("conflict_restart")),
            "handed_back": sum(t["status"] == "handed_back" for t in tickets),
            "claimed_done": sum(t["claimed_done"] for t in tickets),
            "broken_merges": len(set(final["broken_merges"]) - skip),
            "gate_wait_min": sum(v["wait_s"] for v in all_verdicts) / 60,
            "gate_run_min": sum(v["duration_s"] for v in all_verdicts) / 60,
            "retries": sum(c["retries"] for c in calls),
        }

    def cost_split(self) -> dict[tuple[str, str], float]:
        out: dict[tuple[str, str], float] = defaultdict(float)
        for c in self.calls:
            role = c["role"]
            if role in ("warmup", "keepalive"):  # overhead belongs to whoever uses that model's prefix
                role = "builder" if c["model"] == self.builder_model else "boss"
            for kind, usd in _split_cost(c).items():
                out[role, kind] += usd
        return out

    def merge_curve(self) -> list[tuple[float, int]]:
        """(minutes since the run started, verified merges so far)."""
        verified, seconds = set(self.of("final_verification")[-1]["verified"]), active_clock(self.events)
        times = [seconds(e["ts"]) / 60 for e in self.of("ticket_merged") if e["ticket_id"] in verified]
        return [(t, i) for i, t in enumerate(sorted(times), 1)]

    def rolling_hit_rate(self, window: int = 50) -> list[tuple[int, float]]:
        calls = [c for c in self.calls if c["role"] == "builder"]
        points = []
        for end in range(window, len(calls) + 1, window):
            part = calls[end - window : end]
            points.append((end, sum(c["cached_tokens"] for c in part) / max(1, sum(c["prompt_tokens"] for c in part))))
        return points


class Study:
    """All recorded runs, sorted into the experiments they belong to.

    The tag chosen at launch decides: no tag is the main matrix, "sweep" the Builder count, "boss" the Boss comparison,
    "altbuilder" the Builder comparison, "smallprefix" and "largeprefix" the prefix size, and "followup" the architectures
    that were added after the main matrix.
    """

    def __init__(self, runs: list[Run]):
        self.runs = sorted(runs, key=lambda r: r.start["ts"])
        done = [r for r in self.runs if r.complete]
        self.main = [r for r in done if not r.tag]
        self.architectures = [a for a in ARCH_NAMES if any(r.arch == a for r in self.main)]
        sizes = Counter(r.start["tickets_total"] for r in self.main)
        if len(sizes) > 1:
            raise ValueError(f"main-matrix runs used different backlog sizes: {dict(sizes)}")
        base = [r for r in self.main if r.arch == "A3"]
        self.by_builders = self._group(base + [r for r in done if r.tag == "sweep"], lambda r: r.builders) if base else {}
        self.by_boss = self._group(base + [r for r in done if r.tag == "boss"], lambda r: r.boss) if base else {}
        self.by_builder_model = (
            self._group(base + [r for r in done if r.tag == "altbuilder"], lambda r: r.builder_model) if base else {}
        )
        self.by_prefix = (
            self._group(base + [r for r in done if r.tag in ("smallprefix", "largeprefix")], lambda r: r.prefix_budget or 0)
            if base
            else {}
        )
        self.followup = self._group([r for r in done if r.tag == "followup"], lambda r: r.arch)
        self.faulty = sorted({t for r in done for t in r.faulty})

    @staticmethod
    def _group(runs, key) -> dict:
        groups = defaultdict(list)
        for r in runs:
            groups[key(r)].append(r)
        return dict(sorted(groups.items()))

    def arch(self, name: str) -> list[Run]:
        return [r for r in self.main if r.arch == name]

    def paired(self, a: str, b: str, metric: str) -> list[float]:
        return paired_difference(self.arch(a), self.arch(b), metric)


def paired_difference(a: list[Run], b: list[Run], metric: str) -> list[float]:
    """metric(a) - metric(b), matched on the seed, which fixes the ticket order."""
    right = {r.results["seed"]: r.metrics[metric] for r in b}
    pairs = [(r.metrics[metric], right.get(r.results["seed"])) for r in a]
    return [x - y for x, y in pairs if x is not None and y is not None]


def stats(runs: list[Run], every_ticket: bool = False) -> dict[str, dict]:
    rows = [r.metrics_all if every_ticket else r.metrics for r in runs]
    return {k: summarise([m[k] for m in rows]) for k in rows[0]} if rows else {}


def pooled_cpmc(runs: list[Run], every_ticket: bool = False) -> float | None:
    rows = [r.metrics_all if every_ticket else r.metrics for r in runs]
    return ratio(sum(m["cost_usd"] for m in rows), sum(m["verified"] for m in rows))


def load(runs_dir: Path) -> Study:
    paths = sorted(p.parent for p in Path(runs_dir).glob("*/results.json"))
    return Study([Run(p) for p in paths])

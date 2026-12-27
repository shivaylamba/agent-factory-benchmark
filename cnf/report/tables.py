"""CSV exports and the generated Markdown report."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from cnf.report.aggregate import (
    ARCH_NAMES,
    FAULTY_TICKETS,
    Run,
    Study,
    paired_difference,
    pooled_cpmc,
    ratio,
    stats,
    summarise,
)

CALL_FIELDS = [
    "run_id", "architecture", "repeat", "ts", "role", "worker_id", "ticket_id", "attempt", "turn", "model", "request_id", "system_fingerprint",
    "prefix_sha256", "prompt_tokens", "cached_tokens", "uncached_prompt_tokens", "completion_tokens", "cache_class", "miss_unexplained",
    "latency_ms", "http_status", "retries", "ratelimit_remaining_tokens", "price_input_per_m", "price_cached_per_m", "price_output_per_m",
    "cost_usd", "cost_usd_no_cache_discount", "finish_reason",
]  # fmt: skip
TICKET_FIELDS = [
    "run_id", "architecture", "repeat", "ticket_id", "status", "attempts", "strikes", "conflict_restarts", "solved_first_attempt",
    "verified_final", "claimed_done", "seconds", "cost_usd", "prompt_tokens", "cached_tokens", "completion_tokens", "reason",
]  # fmt: skip


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _summary_rows(groups: dict, name: str, every_ticket: bool = False) -> list[dict]:
    rows = []
    for key, runs in groups.items():
        row = {name: key, "runs": len(runs), "cpmc_pooled_usd": pooled_cpmc(runs, every_ticket)}
        for metric, s in stats(runs, every_ticket).items():
            row[metric] = s["mean"]
            for part in ("median", "min", "max"):
                row[f"{metric}_{part}"] = s[part]
            for part in ("ci", "iqr"):
                row[f"{metric}_{part}_low"], row[f"{metric}_{part}_high"] = s[part] or (None, None)
        rows.append({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})
    return rows


def exports(study: Study, probe_rows: list[dict], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, groups, key in (
        ("summary_by_architecture", {a: study.arch(a) for a in study.architectures}, "architecture"),
        ("tuning_builders", study.by_builders, "builders"),
        ("tuning_boss", study.by_boss, "boss_model"),
        ("tuning_builder_model", study.by_builder_model, "builder_model"),
        ("tuning_prefix", study.by_prefix, "prefix_budget_tokens"),
        ("followup_architectures", study.followup, "architecture"),
    ):
        rows = _summary_rows(groups, key)
        if rows and (key == "architecture" or len(rows) > 1):
            write_csv(out / f"{name}.csv", rows, list(rows[0]))
    if study.main and study.faulty:
        rows = _summary_rows({a: study.arch(a) for a in study.architectures}, "architecture", every_ticket=True)
        write_csv(out / "summary_by_architecture_every_ticket.csv", rows, list(rows[0]))
    write_csv(out / "calls.csv", [c for r in study.runs for c in r.all_calls], CALL_FIELDS)
    write_csv(out / "tickets.csv", [t for r in study.runs for t in r.of("ticket_result")], TICKET_FIELDS)
    if probe_rows:
        write_csv(out / "cache_study.csv", probe_rows, list(probe_rows[0]))


# -- Markdown ------------------------------------------------------------------------


def _usd(v):
    return "n/a" if v is None else f"${v:,.2f}"


def _usd3(v):
    return "n/a" if v is None else f"${v:,.3f}"


def _pct(v):
    return "n/a" if v is None else f"{100 * v:.1f}%"


def _num(v):
    return "n/a" if v is None else f"{v:,.1f}" if abs(v) < 100 else f"{v:,.0f}"


def _with_ci(s: dict, fmt) -> str:
    return fmt(s["mean"]) + (f" ({fmt(s['ci'][0])} to {fmt(s['ci'][1])})" if s["ci"] else "")


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return "\n".join(lines + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


ROWS = [
    ("Cost per merged verified change", "cpmc_usd", _usd3),
    ("The same without the cache discount", "cpmc_no_cache_usd", _usd3),
    ("Verified merge rate", "merge_rate", _pct),
    ("Solved on the first attempt", "pass_at_1", _pct),
    ("Cost per run", "cost_usd", _usd),
    ("Cache hit rate, all calls", "hit_rate", _pct),
    ("Cache hit rate, Builders", "hit_rate_builder", _pct),
    ("Cache hit rate, Boss", "hit_rate_boss", _pct),
    ("Cache hit rate, lesson model", "hit_rate_lesson", _pct),
    ("Median model call, seconds", "call_latency_s", _num),
    ("Median ticket, minutes", "ticket_latency_min", _num),
    ("Time to green backlog, minutes", "time_to_green_min", _num),
    ("Prompt tokens per ticket", "prompt_tokens_per_ticket", _num),
    ("Cached tokens per ticket", "cached_tokens_per_ticket", _num),
    ("Output tokens per ticket", "output_tokens_per_ticket", _num),
    ("Gate rejections", "gate_rejections", _num),
    ("Conflict restarts", "conflict_restarts", _num),
    ("Tickets handed back", "handed_back", _num),
    ("Tickets the agent claimed were done", "claimed_done", _num),
    ("Broken merges on final main", "broken_merges", _num),
    ("Time spent waiting for the gate, minutes", "gate_wait_min", _num),
    ("Time the gate spent checking, minutes", "gate_run_min", _num),
]


HEADLINE = ("cpmc_usd", "cpmc_no_cache_usd", "merge_rate", "pass_at_1", "cost_usd")


def _comparison(groups: dict, names: dict, every_ticket: bool = False) -> str:
    """With every_ticket, only the rows that a faulty ticket changes noticeably."""
    all_stats = {k: stats(r, every_ticket) for k, r in groups.items()}
    rows = [row for row in ROWS if row[1] in HEADLINE] if every_ticket else ROWS
    header = ["Mean per run (95% interval)", *(f"{names.get(k, k)}, n={len(groups[k])}" for k in groups)]
    return _table(header, [[label, *(_with_ci(all_stats[k][m], f) for k in groups)] for label, m, f in rows])


def _single_runs(groups: dict) -> str:
    return (
        "Some settings here ran only once, so small differences may be chance."
        if any(len(r) == 1 for r in groups.values())
        else ""
    )


def _paired(study: Study) -> str:
    rows = []
    for a, b, what in (
        ("A2", "A1", "Boss and parallel Builders, naive prompts"),
        ("A3", "A2", "Cache-ordered prompts"),
        ("A4", "A3", "Shared lessons at the tail"),
        ("A3", "A1", "Cache-native factory against the single agent"),
    ):
        if a in study.architectures and b in study.architectures:
            cpmc = summarise(study.paired(a, b, "cpmc_usd"))
            rate = summarise(study.paired(a, b, "merge_rate"))
            points = {
                **rate,
                "mean": rate["mean"] and rate["mean"] * 100,
                "ci": rate["ci"] and tuple(100 * x for x in rate["ci"]),
            }
            signed = lambda v: "n/a" if v is None else f"{'-' if v < 0 else '+'}${abs(v):.2f}"  # noqa: E731
            plain = lambda v: "0.0" if v is None or abs(v) < 0.05 else f"{v:+.1f}"  # noqa: E731
            rows.append([f"{a} minus {b}", what, _with_ci(cpmc, signed), _with_ci(points, plain), str(cpmc["n"])])
    return _table(["Comparison", "What changes", "CPMC", "Merge rate, points", "Pairs"], rows)


def _hit_rate_range(study: Study) -> str:
    rows = []
    for arch in study.architectures:
        runs = study.arch(arch)
        for role, model in sorted({(c["role"], c["model"]) for r in runs for c in r.calls}):
            s = summarise([r.hit_rate(role, model) for r in runs])
            rows.append([arch, role, f"`{model}`", _pct(s["min"]), _pct(s["median"]), _pct(s["max"])])
    return _table(["Architecture", "Role", "Model", "Min", "Median", "Max"], rows)


def _run_table(runs: list[Run]) -> str:
    rows = []
    for r in runs:
        manifest = json.loads(p.read_text()) if (p := r.path / "prefix_manifest.json").exists() else {}
        prefix = r.start["prefix_sha256"][:12] if manifest or r.start["prefix_sha256"] else "none"
        rows.append([f"`{r.id}`", r.results["status"], r.start["ts"][:16].replace("T", " "), r.builders, f"{r.metrics_all['verified']}/{r.start['tickets_total']}",
                     _usd(r.metrics_all["cost_usd"]), f"`{r.results['config_sha256'][:12]}`", f"`{prefix}`", f"`{r.start['git_sha_harness'][:9]}`",
                     r.results["price_source"]])  # fmt: skip
    return _table(
        ["Run", "Status", "Started (UTC)", "Builders", "Verified", "Cost", "Config", "Builder prefix", "Harness", "Prices from"],
        rows,
    )


def _prices(study: Study) -> str:
    seen = {
        (c["model"], c["price_input_per_m"], c["price_cached_per_m"], c["price_output_per_m"])
        for r in study.runs
        for c in r.calls
    }
    return _table(
        ["Model", "Input", "Cached input", "Output"], [[f"`{m}`", f"${i:g}", f"${c:g}", f"${o:g}"] for m, i, c, o in sorted(seen)]
    )


def _submission_reviews(study: Study) -> str:
    """What the Boss's review of every change did: how often it objected, and what the gate then said."""
    rows = []
    for r in study.followup.get("A5", []):
        gate = {(v["ticket_id"], v["attempt"]): v["kind"] for v in r.of("gate_verdict")}
        outcomes: dict[str, list] = {"approved": [], "asked for changes": [], "no usable reply": []}
        for e in r.of("boss_submission_review"):
            if e["ticket_id"] not in r.faulty:
                kind = "no usable reply" if not e["readable"] else "approved" if e["approved"] else "asked for changes"
                outcomes[kind].append(gate.get((e["ticket_id"], e["attempt"])))
        rows += [[f"`{r.id}`", kind, len(v), v.count("pass"), v.count("reject")] for kind, v in outcomes.items()]
    return _table(["Run", "Boss review", "Reviews", "Then passed the gate", "Then rejected"], rows) if rows else ""


def _conditions(runs: list[Run]) -> str:
    """What differed between runs without anyone choosing it: how fast the Builder model answered, cold caches, interruptions."""
    rows = []
    for r in runs:
        builder = [c for c in r.calls if c["role"] == "builder"]
        speed = ratio(1000 * sum(c["completion_tokens"] for c in builder), sum(c["latency_ms"] for c in builder))
        boss = [c for c in r.calls if c["role"] == "boss"]
        pauses = [e["paused_s"] / 60 for e in r.of("run_resumed")]
        rows.append([f"`{r.id}`", _usd3(r.metrics["cpmc_usd"]), r.metrics["verified"], f"{r.metrics['time_to_green_min']:.0f}", _num(speed),
                     f"{sum(c['cached_tokens'] == 0 for c in boss)} of {len(boss)}" if boss else "no Boss",
                     f"{len(pauses)} ({sum(pauses):.0f} min left out)" if pauses else "none"])  # fmt: skip
    return _table(
        [
            "Run",
            "CPMC",
            "Verified",
            "Minutes",
            "Builder output tokens per second",
            "Boss calls without any cached tokens",
            "Interruptions",
        ],
        rows,
    )


def _followup_pairs(study: Study) -> str:
    groups = {a: study.arch(a) for a in study.architectures} | study.followup
    rows = []
    for a, b in (("A6", "A1"), ("A6", "A3"), ("A5", "A1"), ("A5", "A6")):
        if a in groups and b in groups:
            gap = {
                m: summarise(paired_difference(groups[a], groups[b], m)) for m in ("cpmc_usd", "verified", "time_to_green_min")
            }
            signed = lambda v: f"{'-' if v < 0 else '+'}${abs(v):.3f}"  # noqa: E731
            rows.append([f"{a} minus {b}", _with_ci(gap["cpmc_usd"], signed), _with_ci(gap["verified"], "{:+.1f}".format),
                         _with_ci(gap["time_to_green_min"], "{:+.0f}".format), gap["cpmc_usd"]["n"]])  # fmt: skip
    return _table(["Comparison", "CPMC", "Verified tickets per run", "Minutes per run", "Pairs"], rows) if rows else ""


def _followup(study: Study, chart: dict[str, str]) -> list[str]:
    if not study.followup:
        return []
    groups = {a: study.arch(a) for a in ("A1", "A3") if study.arch(a)} | study.followup
    small = [r for r in study.by_prefix.get(10_000, []) if r.tag == "smallprefix"]
    reviews = _submission_reviews(study)
    return [
        "## Follow-up architectures",
        "Added after the main results were known, and run later. Tickets, gate, Builder model and ticket orders are the same. A5: the Boss reads "
        "as much of the repository as its context allows, plans the whole backlog in one call, writes a short repository map that replaces "
        "the snapshot in the Builders' prompts, and reviews every change before the gate. A6: parallel Builders prompted like the single agent, "
        "with no Boss.",
        chart.get("8", ""),
        _single_runs(groups),
        _comparison(groups | ({"small": small} if small else {}), ARCH_NAMES | {"small": "A3, 10K prefix"}),
        "### The same rounds compared",
        "Runs are matched on the seed. They were made on different days, so times also reflect how fast the models answered.",
        _followup_pairs(study),
        "### Conditions of each run",
        _conditions([r for runs in groups.values() for r in runs]),
        *(["### What the Boss's reviews did", reviews] if reviews else []),
    ]


def _faulty(study: Study, groups: dict) -> list[str]:
    if not study.faulty:
        return []
    why = "; ".join(f"{t} {FAULTY_TICKETS[t]}" for t in study.faulty)
    return [
        "### With every ticket",
        f"All tables and charts leave out tickets that turned out to be wrong, and what was spent on them: {why}. "
        "The runs did work on them, so times still include that work. With those tickets counted as failures, the results are:",
        _comparison(groups, ARCH_NAMES, every_ticket=True),
    ]


def report(study: Study, probe_rows: list[dict], charts: list[str], out: Path) -> str:
    chart = {name[0]: f"![{name}](charts/{name}.png)" for name in charts}
    parts = ["# Cache-Native Factory: results", "Generated by `cnf report` from recorded event logs. Do not edit by hand."]
    if study.main:
        groups = {a: study.arch(a) for a in study.architectures}
        parts += [
            "## Architectures", chart["1"], _comparison(groups, ARCH_NAMES),
            "Intervals are percentile bootstrap intervals for the mean over runs. With three runs they cannot be wider than the range of the "
            "three values, so read them as a rough indication and not as a significance test. CPMC counts all model spend of a run, "
            "including tickets that failed.",
            *_faulty(study, groups),
            "### Matched comparisons", "Runs are matched on the seed, which fixes the ticket order. Negative CPMC means cheaper.", _paired(study),
            "## Cache", chart["2"], _hit_rate_range(study),
            "## Cost", chart["3"], "## Progress over time", chart["6"],
        ]  # fmt: skip
    if "4" in chart:
        parts += ["## Cache study", chart["4"], _cache_table(probe_rows)]
    if "5" in chart:
        parts += [
            "## Builder count",
            chart["5"],
            _single_runs(study.by_builders),
            _comparison(study.by_builders, {n: f"{n} Builders" for n in study.by_builders}),
        ]
    if len(study.by_boss) > 1:
        parts += [
            "## Boss model",
            _single_runs(study.by_boss),
            _comparison(study.by_boss, {b: b.split("/")[-1] for b in study.by_boss}),
        ]
    if len(study.by_builder_model) > 1:
        parts += [
            "## Builder model",
            _single_runs(study.by_builder_model),
            _comparison(study.by_builder_model, {b: b.split("/")[-1] for b in study.by_builder_model}),
        ]
    if len(study.by_prefix) > 1:
        names = {n: f"A3, {n // 1000}K prefix" for n in study.by_prefix}
        parts += [
            "## Prefix size",
            chart.get("7", ""),
            "Added after most of the main results were known. The single agent, which has no repository prefix, is shown for reference.",
            _single_runs(study.by_prefix), _comparison({"A1": study.arch("A1")} | study.by_prefix if study.arch("A1") else study.by_prefix, ARCH_NAMES | names),
        ]  # fmt: skip
    parts += _followup(study, chart)
    parts += ["## Prices used, USD per million tokens", _prices(study), "## Runs", _run_table(study.runs)]
    stopped = [r for r in study.runs if not r.complete]
    if stopped:
        parts.append(
            f"{len(stopped)} runs did not complete. They are listed above and in the exports, and are left out of every average."
        )
    text = "\n\n".join(p for p in parts if p) + "\n"
    (out / "report.md").write_text(text)
    return text


def _cache_table(rows: list[dict]) -> str:
    groups: dict[tuple, list[float]] = {}
    for r in rows:
        gap = "first call" if r["gap_s"] in ("", None) else f"{float(r['gap_s']):.0f} s"
        gap = "timestamp first" if r["layout"] == "timestamp_first" else gap
        groups.setdefault((r["model"], int(r["size_tokens"]), gap), []).append(float(r["hit_rate"]))
    gaps = list(dict.fromkeys(k[2] for k in groups))
    keys = sorted({k[:2] for k in groups})
    body = [
        [f"`{m}`", f"{s // 1000}K", *(_pct(sum(v) / len(v)) if (v := groups.get((m, s, g))) else "" for g in gaps)]
        for m, s in keys
    ]
    return _table(["Model", "Prefix", *gaps], body)

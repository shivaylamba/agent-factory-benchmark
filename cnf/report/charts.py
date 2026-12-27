"""The report's charts, as PNG and SVG on a light surface."""

from __future__ import annotations

from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator, PercentFormatter  # noqa: E402

from cnf.report.aggregate import ARCH_NAMES, TOKEN_TYPES, Run, Study, stats  # noqa: E402

SURFACE, INK, MUTED, GRID = "#ffffff", "#191919", "#666666", "#e4e4e4"
SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
ARCH_COLOR = dict(zip(ARCH_NAMES, SLOTS, strict=True))
TYPE_COLOR = dict(zip(TOKEN_TYPES, ["#ee7fac", "#008a17", "#6a4ce2"], strict=True))  # not the architecture hues
TYPE_NAME = {"uncached": "Uncached input", "cached": "Cached input", "output": "Output"}

plt.rcParams.update({
    "font.family": "sans-serif", "font.size": 10, "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
    "axes.edgecolor": GRID, "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False, "axes.grid": True,
    "axes.grid.axis": "y", "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True, "xtick.major.size": 0, "ytick.major.size": 0,
    "lines.linewidth": 2, "lines.solid_capstyle": "round", "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "svg.hashsalt": "cnf",
})  # fmt: skip

DOLLARS = FuncFormatter(lambda v, _: f"${v:,.10g}")
CENTS = FuncFormatter(lambda v, _: f"${v:.2f}")


def _save(fig, out: Path, name: str, title: str, subtitle: str) -> str:
    height = fig.get_size_inches()[1]
    fig.text(0.02, 1 - 0.12 / height, title, fontsize=13, fontweight="bold", color=INK, va="top")
    fig.text(0.02, 1 - 0.40 / height, subtitle, fontsize=9.5, color=MUTED, va="top")
    fig.tight_layout(rect=(0.01, 0.01, 0.99, 1 - 0.68 / height))
    for ext in ("png", "svg"):
        fig.savefig(out / f"{name}.{ext}", dpi=200, metadata={"Date": None} if ext == "svg" else None)
    plt.close(fig)
    return name


def _short(arch: str) -> str:
    return ARCH_NAMES[arch].replace(" ", "\n", 1).replace(" + ", "\n+ ")


def _whisker(ax, x, s, color=INK):
    if s["ci"]:
        ax.vlines(x, *s["ci"], color=color, linewidth=1.5, zorder=4)


def cpmc(study: Study, out: Path) -> str:
    fig, ax = plt.subplots(figsize=(7, 4.4))
    top = 0
    for i, arch in enumerate(study.architectures):
        runs = study.arch(arch)
        s = stats(runs)["cpmc_usd"]
        if not s["n"]:
            continue
        ax.bar(i, s["mean"], width=0.34, color=ARCH_COLOR[arch])
        _whisker(ax, i, s)
        values = [r.metrics["cpmc_usd"] for r in runs if r.metrics["cpmc_usd"] is not None]
        ax.scatter([i + 0.25] * len(values), values, s=26, color=ARCH_COLOR[arch], edgecolor=SURFACE, linewidth=1, zorder=5)
        high = max(values + [s["mean"]])
        ax.annotate(f"${s['mean']:.2f}", (i, high), xytext=(0, 6), textcoords="offset points", ha="center", fontweight="bold")
        top = max(top, high)
    ax.set_xticks(range(len(study.architectures)), [_short(a) for a in study.architectures], color=INK)
    ax.set_ylim(0, top * 1.14)
    ax.yaxis.set_major_formatter(DOLLARS)
    counts = {len(study.arch(a)) for a in study.architectures}
    n = f"{min(counts)} runs" if len(counts) == 1 else f"{min(counts)} to {max(counts)} runs"
    return _save(fig, out, "1_cpmc_by_architecture", "Cost per merged verified change",
                 f"Mean of {n}. Line: 95% bootstrap interval. Dots: single runs. Lower is better.")  # fmt: skip


def hit_rate_over_calls(study: Study, out: Path) -> str:
    fig, ax = plt.subplots(figsize=(8, 4.4))
    for arch in study.architectures:
        curves = [dict(r.rolling_hit_rate()) for r in study.arch(arch)]
        xs = sorted(set.intersection(*(set(c) for c in curves))) if curves else []
        if xs:
            ax.plot(xs, [median(c[x] for c in curves) for x in xs], color=ARCH_COLOR[arch], label=ARCH_NAMES[arch])
    ax.set_ylim(0, 1.02)
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    ax.set_xlabel("Builder call number within the run")
    ax.legend(frameon=False, ncols=2, loc="upper center", bbox_to_anchor=(0.5, -0.16), labelcolor=INK)
    return _save(fig, out, "2_hit_rate_over_calls", "Share of Builder prompt tokens served from cache",
                 "Windows of 50 calls. Median across runs, up to the length of the shortest run.")  # fmt: skip


def cost_breakdown(study: Study, out: Path) -> str:
    fig, axes = plt.subplots(1, 2, figsize=(9.5, 0.55 * len(study.architectures) + 2), sharey=True, sharex=True)
    names = [ARCH_NAMES[a] for a in study.architectures]
    widest = 0
    for ax, title, roles in zip(axes, ("Builders", "Boss and lessons"), (("builder",), ("boss", "lesson")), strict=True):
        for y, arch in enumerate(study.architectures):
            runs, left = study.arch(arch), 0.0
            for kind in TOKEN_TYPES:
                usd = sum(v for r in runs for (role, k), v in r.cost_split().items() if k == kind and role in roles) / len(runs)
                ax.barh(y, usd, left=left, height=0.42, color=TYPE_COLOR[kind], edgecolor=SURFACE, linewidth=1.2,
                        label=TYPE_NAME[kind] if y == 0 else None)  # fmt: skip
                left += usd
            ax.annotate(f"${left:.2f}", (left, y), xytext=(5, 0), textcoords="offset points", va="center")
            widest = max(widest, left)
        ax.set_title(title, fontsize=10, color=INK, loc="left")
        ax.grid(True, axis="x")
        ax.grid(False, axis="y")
        ax.xaxis.set_major_formatter(DOLLARS)
    axes[0].set_yticks(range(len(names)), names, color=INK)
    axes[0].invert_yaxis()
    axes[0].set_xlim(0, widest * 1.16)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, frameon=False, ncols=3, loc="upper right", bbox_to_anchor=(0.99, 1.0), labelcolor=INK)
    return _save(fig, out, "3_cost_breakdown", "Where the money goes", "Mean cost per run by role and token type.")


def cache_study(rows: list[dict], out: Path) -> str:
    stable = [r for r in rows if r["layout"] == "stable" and r["gap_s"] not in ("", None)]
    sizes, models = sorted({int(r["size_tokens"]) for r in stable}), sorted({r["model"] for r in stable})
    fig, axes = plt.subplots(1, len(sizes), figsize=(3.3 * len(sizes) + 0.6, 4.2), sharey=True, squeeze=False)
    for ax, size in zip(axes[0], sizes, strict=True):
        for model, color in zip(models, SLOTS, strict=False):
            mine = [r for r in stable if r["model"] == model and int(r["size_tokens"]) == size]
            gaps = sorted({float(r["gap_s"]) for r in mine})
            ax.plot(range(len(gaps)), [sum(h := [float(r["hit_rate"]) for r in mine if float(r["gap_s"]) == g]) / len(h) for g in gaps],
                    color=color, label=model.split("/")[-1], marker="o", markersize=6, markeredgecolor=SURFACE)  # fmt: skip
            ax.set_xticks(range(len(gaps)), [f"{g:.0f} s" if g < 60 else f"{g / 60:.0f} min" for g in gaps], fontsize=8.5)
        ax.set_title(f"{size // 1000}K-token prefix", fontsize=10, color=INK, loc="left")
        ax.set_ylim(-0.03, 1.05)
        ax.yaxis.set_major_formatter(PercentFormatter(1))
    fig.supxlabel("Idle time since the previous call", fontsize=10, color=MUTED, y=0.09)
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, frameon=False, ncols=len(models), loc="lower center", labelcolor=INK)
    fig.subplots_adjust(bottom=0.25)
    return _save_with_footer(fig, out, "4_cache_vs_gap", "Does the cache survive idle time?",
                             "Mean share of prompt tokens served from cache, by gap between identical requests.")  # fmt: skip


def _save_with_footer(fig, out, name, title, subtitle) -> str:
    height = fig.get_size_inches()[1]
    fig.text(0.02, 1 - 0.12 / height, title, fontsize=13, fontweight="bold", color=INK, va="top")
    fig.text(0.02, 1 - 0.40 / height, subtitle, fontsize=9.5, color=MUTED, va="top")
    fig.tight_layout(rect=(0.01, 0.13, 0.99, 1 - 0.68 / height))
    for ext in ("png", "svg"):
        fig.savefig(out / f"{name}.{ext}", dpi=200, metadata={"Date": None} if ext == "svg" else None)
    plt.close(fig)
    return name


def builder_sweep(study: Study, out: Path) -> str:
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.9))
    counts = list(study.by_builders)
    for ax, metric, title in zip(axes, ("cpmc_usd", "time_to_green_min"),
                                 ("Cost per merged verified change", "Minutes until every ticket is settled"), strict=True):  # fmt: skip
        ys = []
        for i, n in enumerate(counts):
            s = stats(study.by_builders[n])[metric]
            ys.append(s["mean"])
            _whisker(ax, i, s, MUTED)
        ax.plot(range(len(counts)), ys, color=ARCH_COLOR["A3"], marker="o", markersize=8, markeredgecolor=SURFACE, zorder=5)
        for i, y in enumerate(ys):
            if y is not None:
                text = f"${y:.2f}" if metric == "cpmc_usd" else f"{y:.0f}"
                rising = i + 1 < len(ys) and ys[i + 1] is not None and ys[i + 1] > y  # keep the label off the line
                ax.annotate(text, (i, y), xytext=(9, -15 if rising else 7), textcoords="offset points")
        ax.set_xticks(range(len(counts)), [str(c) for c in counts])
        ax.set_xlim(-0.3, len(counts) - 0.5)
        ax.set_xlabel("Builders")
        ax.set_title(title, fontsize=10, color=INK, loc="left")
        tops = [y for y in ys if y is not None] + [s["max"] for r in study.by_builders.values() if (s := stats(r)[metric])["max"]]
        ax.set_ylim(0, 1.2 * max(tops, default=1))
        if metric == "cpmc_usd":
            ax.yaxis.set_major_formatter(CENTS)
    runs = ", ".join(f"{n}: {len(r)}" for n, r in study.by_builders.items())
    return _save(
        fig,
        out,
        "5_builder_count",
        "What more Builders buy (A3)",
        f"Runs per Builder count: {runs}. Lines: 95% bootstrap interval.",
    )


def merges_over_time(study: Study, out: Path) -> str:
    archs = study.architectures
    fig, axes = plt.subplots(1, len(archs), figsize=(2.7 * len(archs) + 0.4, 3.7), sharex=True, sharey=True, squeeze=False)
    for ax, arch in zip(axes[0], archs, strict=True):
        for r in study.main:
            curve = [(0, 0), *r.merge_curve()]
            mine = r.arch == arch
            ax.step(*zip(*curve, strict=True), where="post", color=ARCH_COLOR[arch] if mine else "#dcdcdc",
                    linewidth=1.8 if mine else 0.8, zorder=3 if mine else 1)  # fmt: skip
        ax.set_title(ARCH_NAMES[arch], fontsize=9.5, color=INK, loc="left")
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax.set_ylim(0, None)
        ax.set_xlim(0, None)
    fig.supxlabel("Minutes since the run started", fontsize=10, color=MUTED)
    return _save(fig, out, "6_merges_over_time", "Verified merges over time", "One line per run. Grey: the other architectures.")


def _cost_and_time(groups: list[tuple[str, str, list[Run]]], out: Path, name: str, title: str) -> str:
    fig, axes = plt.subplots(1, 2, figsize=(9 if len(groups) < 5 else 11, 3.9))
    for ax, metric, panel in zip(axes, ("cpmc_usd", "time_to_green_min"),
                                 ("Cost per merged verified change", "Minutes until every ticket is settled"), strict=True):  # fmt: skip
        top = 0
        for i, (_, color, runs) in enumerate(groups):
            s = stats(runs)[metric]
            if not s["n"]:
                continue
            ax.bar(i, s["mean"], width=0.4, color=color)
            _whisker(ax, i, s)
            text = f"${s['mean']:.3f}" if metric == "cpmc_usd" else f"{s['mean']:.0f}"
            ax.annotate(text, (i, s["max"]), xytext=(0, 6), textcoords="offset points", ha="center", fontweight="bold")
            top = max(top, s["max"])
        ax.set_xticks(range(len(groups)), [label for label, _, _ in groups], color=INK, fontsize=9)
        ax.set_ylim(0, (top or 1) * 1.16)
        ax.set_title(panel, fontsize=10, color=INK, loc="left")
        if metric == "cpmc_usd":
            ax.yaxis.set_major_formatter(CENTS)
    counts = sorted({len(runs) for _, _, runs in groups})
    n = f"{counts[0]} run{'s' * (counts[0] > 1)}" if len(counts) == 1 else f"{counts[0]} to {counts[-1]} runs"
    return _save(fig, out, name, title, f"Mean of {n}. Line: 95% bootstrap interval. Lower is better.")


def followup(study: Study, out: Path) -> str:
    small = [r for r in study.by_prefix.get(10_000, []) if r.tag == "smallprefix"]
    groups = [
        ("A1\none agent", "A1", study.arch("A1")),
        ("A6\nparallel,\nno Boss", "A6", study.followup.get("A6", [])),
        ("A3\nBoss,\n10K prefix", "A3", small),
        ("A3\nBoss,\n100K prefix", "A3", study.arch("A3")),
        ("A5\nBoss reads\n880K tokens", "A5", study.followup.get("A5", [])),
    ]
    shown = [(label, ARCH_COLOR[a], runs) for label, a, runs in groups if runs]
    return _cost_and_time(shown, out, "8_followup_architectures", "Does the Boss pay for itself?")


def prefix_size(study: Study, out: Path) -> str:
    groups = [(f"A3 factory\n{n // 1000}K prefix", ARCH_COLOR["A3"], runs) for n, runs in study.by_prefix.items()]
    if study.arch("A1"):
        groups.insert(0, ("A1 single agent\nno prefix", ARCH_COLOR["A1"], study.arch("A1")))
    return _cost_and_time(groups, out, "7_prefix_size", "Does the factory need a large prefix?")


def draw_all(study: Study, probe_rows: list[dict], out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    made = []
    if study.main:
        made += [f(study, out) for f in (cpmc, hit_rate_over_calls, cost_breakdown)]
    if any(r["gap_s"] for r in probe_rows):
        made.append(cache_study(probe_rows, out))
    if len(study.by_builders) > 1:
        made.append(builder_sweep(study, out))
    if study.main:
        made.append(merges_over_time(study, out))
    if len(study.by_prefix) > 1:
        made.append(prefix_size(study, out))
    if study.followup:
        made.append(followup(study, out))
    return made

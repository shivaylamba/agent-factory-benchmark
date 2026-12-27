"""Rebuilds every table and chart from recorded runs. Needs no API key and makes no network call."""

from __future__ import annotations

import csv
from pathlib import Path

from cnf.report import aggregate, charts, tables


def build_report(runs_dir: Path, out: Path, log=print) -> aggregate.Study:
    study = aggregate.load(runs_dir)
    probe_rows = [r for p in sorted(Path(runs_dir).glob("cache_probe*.csv")) for r in csv.DictReader(p.open())]
    if not study.runs and not probe_rows:
        raise SystemExit(f"no recorded runs in {runs_dir}")
    out.mkdir(parents=True, exist_ok=True)
    tables.exports(study, probe_rows, out)
    made = charts.draw_all(study, probe_rows, out / "charts")
    tables.report(study, probe_rows, made, out)
    log(f"{len(study.runs)} runs, {len(made)} charts: {out / 'report.md'}")
    return study

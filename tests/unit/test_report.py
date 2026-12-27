"""Aggregation is checked against a small hand-computed ledger, not against itself."""

import csv
import json
import socket

import pytest

from cnf.report.aggregate import Run, Study, bootstrap_ci, load, pooled_cpmc, summarise
from cnf.report.replay import build_report

PRICE = {"price_input_per_m": 1.0, "price_cached_per_m": 0.1, "price_output_per_m": 2.0}


def call(role, prompt, cached, output, latency=1000.0, model="m/builder", ticket="T1"):
    uncached = prompt - cached
    return {"event": "llm_call", "role": role, "model": model, "ticket_id": ticket, "prompt_tokens": prompt, "cached_tokens": cached,
            "uncached_prompt_tokens": uncached, "completion_tokens": output, "latency_ms": latency, "retries": 0, "attempt": 1, "turn": 1,
            "cost_usd": (uncached + 0.1 * cached + 2 * output) / 1e6, "cost_usd_no_cache_discount": (prompt + 2 * output) / 1e6, **PRICE}  # fmt: skip


def record(root, arch="A3", seed=1, tag="", builders=2, boss="m/boss", calls=None, status="complete", verified=("T1",)):
    """Two tickets: T1 merges first time, T2 merges but is broken on final main unless listed as verified."""
    run_id = f"{arch}-s{seed}-{tag or 'main'}-{builders}-{boss[-4:]}"
    calls = calls or [
        call("warmup", 1_000_000, 0, 0),
        call("builder", 1_000_000, 900_000, 100_000, 3000.0),
        call("builder", 2_000_000, 1_000_000, 0, 5000.0, ticket="T2"),
        call("boss", 1_000_000, 500_000, 50_000, 9000.0, model="m/boss"),
    ]
    ts = "2026-12-24T10:{:02d}:00.000+00:00".format
    common = {"run_id": run_id, "architecture": arch, "seed": seed, "repeat": 1}
    tick = {"strikes": 0, "conflict_restarts": 0, "claimed_done": 1, "status": "merged"}
    events = [
        {"event": "run_start", "ts": ts(0), "tickets_total": 4, "prefix_sha256": "ab" * 32, "git_sha_harness": "c" * 40},
        *({**c, "ts": ts(1)} for c in calls),
        {"event": "gate_verdict", "ts": ts(2), "ticket_id": "T2", "attempt": 1, "kind": "reject", "wait_s": 30, "duration_s": 90},
        {"event": "gate_verdict", "ts": ts(4), "ticket_id": "T1", "attempt": 1, "kind": "pass", "wait_s": 30, "duration_s": 90},
        {"event": "ticket_merged", "ts": ts(5), "ticket_id": "T1"},
        {"event": "ticket_merged", "ts": ts(9), "ticket_id": "T2"},
        {"event": "final_verification", "ts": ts(10), "verified": list(verified), "broken_merges": sorted({"T1", "T2"} - set(verified))},
        {"event": "ticket_result", "ts": ts(10), "ticket_id": "T1", "seconds": 60, "solved_first_attempt": 1, **tick},
        {"event": "ticket_result", "ts": ts(10), "ticket_id": "T2", "seconds": 180, "solved_first_attempt": 0, **tick},
        {"event": "run_end", "ts": ts(10), "time_to_green_s": 600 if status == "complete" else None},
    ]  # fmt: skip
    path = root / run_id
    path.mkdir(parents=True)
    (path / "events.jsonl").write_text("".join(json.dumps({**common, **e}) + "\n" for e in events))
    results = {**common, "tag": tag, "builders": builders, "boss_model": boss, "builder_model": "m/builder", "status": status,
               "total_cost_usd": sum(c["cost_usd"] for c in calls), "tickets_verified": len(verified), "config_sha256": "d" * 64,
               "price_source": "test"}  # fmt: skip
    (path / "results.json").write_text(json.dumps(results))
    return path


def test_metrics_match_hand_computed_values(tmp_path):
    run = Run(record(tmp_path))
    m = run.metrics
    # 1.0 warm-up + (0.1 + 0.09 + 0.2) + (1.0 + 0.1) + (0.5 + 0.05 + 0.1)
    assert m["cost_usd"] == pytest.approx(3.14)
    assert m["cost_no_cache_usd"] == pytest.approx(5.3)
    assert (m["merged"], m["verified"], m["broken_merges"]) == (2, 1, 1)
    assert m["cpmc_usd"] == pytest.approx(3.14)  # the merged but broken ticket does not lower the price
    assert (m["merge_rate"], m["pass_at_1"]) == (0.25, 0.25)
    assert m["hit_rate"] == pytest.approx(2.4 / 5)
    assert m["hit_rate_builder"] == pytest.approx(1.9 / 3)  # the warm-up call is not a Builder call
    assert m["hit_rate_lesson"] is None
    assert m["call_latency_s"] == 4.0
    assert m["ticket_latency_min"] == 2.0
    assert m["time_to_green_min"] == 10.0
    assert m["prompt_tokens_per_ticket"] == 1_250_000
    assert (m["gate_rejections"], m["gate_wait_min"], m["gate_run_min"]) == (1, 1.0, 3.0)
    assert run.merge_curve() == [(5.0, 1)]
    split = run.cost_split()
    assert split["builder", "uncached"] == pytest.approx(2.1) and split["boss", "output"] == pytest.approx(0.1)
    assert sum(split.values()) == pytest.approx(m["cost_usd"])


def test_faulty_tickets_leave_the_headline_but_not_the_full_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr("cnf.report.aggregate.FAULTY_TICKETS", {"T2": "is wrong"})
    run = Run(record(tmp_path))
    m, full = run.metrics, run.metrics_all
    assert (full["cost_usd"], full["merge_rate"], full["broken_merges"]) == (pytest.approx(3.14), 0.25, 1)
    assert (m["cost_usd"], m["merge_rate"], m["broken_merges"]) == (pytest.approx(2.04), pytest.approx(1 / 3), 0)
    assert (m["cpmc_usd"], m["gate_rejections"], m["ticket_latency_min"]) == (pytest.approx(2.04), 0, 1.0)
    assert (m["gate_run_min"], m["time_to_green_min"]) == (3.0, 10.0)  # the time was really spent
    assert run.hit_rate("builder") == pytest.approx(0.9)
    assert sum(run.cost_split().values()) == pytest.approx(2.04)
    assert Study([run]).faulty == ["T2"]


def test_prefix_sizes_are_compared_by_the_recorded_config(tmp_path):
    for tag, size in (("", 100_000), ("smallprefix", 10_000)):
        path = record(tmp_path, tag=tag)
        (path / "config.resolved.yaml").write_text(f"prefix:\n  builder_budget_tokens: {size}\n")
    study = load(tmp_path)
    assert {k: len(v) for k, v in study.by_prefix.items()} == {10_000: 1, 100_000: 1}
    build_report(tmp_path, tmp_path / "out", log=lambda *_: None)
    text = (tmp_path / "out" / "report.md").read_text()
    assert "A3, 10K prefix, n=1" in text and "small differences may be chance" in text
    assert "charts/7_prefix_size.png" in text and (tmp_path / "out" / "charts" / "7_prefix_size.png").exists()


def test_follow_up_architectures_get_their_own_section(tmp_path):
    record(tmp_path, arch="A1")
    before = load(tmp_path).architectures
    path = record(tmp_path, arch="A5", tag="followup")
    review = {
        "event": "boss_submission_review",
        "ts": "2026-12-24T10:01:00.000+00:00",
        "ticket_id": "T1",
        "attempt": 1,
        "approved": True,
        "readable": True,
    }
    with (path / "events.jsonl").open("a") as f:
        f.write(json.dumps(review) + "\n")
    study = load(tmp_path)
    assert study.architectures == before == ["A1"] and list(study.followup) == ["A5"]
    build_report(tmp_path, tmp_path / "out", log=lambda *_: None)
    text = (tmp_path / "out" / "report.md").read_text()
    assert "## Follow-up architectures" in text and "A5 large-context Boss, n=1" in text and "| approved | 1 |" in text


def test_a_run_whose_results_disagree_with_its_events_is_refused(tmp_path):
    path = record(tmp_path)
    results = json.loads((path / "results.json").read_text())
    (path / "results.json").write_text(json.dumps({**results, "total_cost_usd": 1.0}))
    with pytest.raises(ValueError, match="total_cost_usd"):
        Run(path)


def test_zero_verified_tickets_gives_no_cpmc(tmp_path):
    run = Run(record(tmp_path, verified=()))
    assert run.metrics["cpmc_usd"] is None
    assert pooled_cpmc([run]) is None


def test_bootstrap_and_summary():
    assert bootstrap_ci([1.0]) is None
    assert bootstrap_ci([2.0, 2.0, 2.0]) == (2.0, 2.0)
    low, high = bootstrap_ci([1.0, 2.0, 3.0])
    assert 1.0 <= low < 2.0 < high <= 3.0
    s = summarise([1.0, None, 2.0, 3.0])
    assert (s["n"], s["mean"], s["median"], s["iqr"]) == (3, 2.0, 2.0, (1.5, 2.5))


def test_runs_are_sorted_into_experiments(tmp_path):
    for seed in (1, 2):
        for arch in ("A1", "A2", "A3", "A4"):
            record(tmp_path, arch, seed)
    record(tmp_path, tag="sweep", builders=8)
    record(tmp_path, tag="boss", boss="m/kimi")
    record(tmp_path, tag="smoke")
    record(tmp_path, seed=9, status="budget_stop")
    study = load(tmp_path)
    assert len(study.runs) == 12 and len(study.main) == 8
    assert {k: len(v) for k, v in study.by_builders.items()} == {2: 2, 8: 1}
    assert {k: len(v) for k, v in study.by_boss.items()} == {"m/boss": 2, "m/kimi": 1}
    assert study.paired("A3", "A2", "cpmc_usd") == [0.0, 0.0]


def test_mixed_backlog_sizes_are_not_averaged(tmp_path):
    runs = [Run(record(tmp_path, seed=1)), Run(record(tmp_path, seed=2))]
    runs[1].start["tickets_total"] = 5
    with pytest.raises(ValueError, match="different backlog sizes"):
        Study(runs)


def test_replay_builds_everything_without_a_key_or_network(tmp_path, monkeypatch):
    monkeypatch.delenv("NEBIUS_API_KEY", raising=False)

    def refuse(*a, **k):
        raise AssertionError("replay opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    runs, out = tmp_path / "replay", tmp_path / "out"
    many = [call("builder", 1000, 900, 10) for _ in range(120)]
    for seed in (1, 2, 3):
        for arch in ("A1", "A2", "A3", "A4"):
            record(runs, arch, seed, calls=many)
    record(runs, tag="sweep", builders=8, calls=many)
    record(runs, tag="boss", boss="m/kimi", calls=many)
    with (runs / "cache_probe.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(["model", "layout", "size_tokens", "gap_s", "hit_rate"])
        w.writerows([["m/a", "stable", 50000, "", 0], ["m/a", "stable", 50000, 0.0, 0.99], ["m/a", "stable", 50000, 120.0, 0.5],
                     ["m/a", "timestamp_first", 50000, 0, 0]])  # fmt: skip
    build_report(runs, out, log=lambda *_: None)
    for name in ("summary_by_architecture", "calls", "tickets", "cache_study", "tuning_boss", "tuning_builders"):
        assert (out / f"{name}.csv").stat().st_size, name
    assert len(list((out / "charts").glob("*.png"))) == len(list((out / "charts").glob("*.svg"))) == 6
    text = (out / "report.md").read_text()
    assert "A3-s1-main-2-boss" in text and "timestamp first" in text and "None" not in text and "nan" not in text

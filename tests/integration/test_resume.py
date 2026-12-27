"""A run is cut off, as by a machine restart, and continued."""

import json

import httpx
import pytest
from helpers import FIX_ADD, FIX_CLAMP, WRONG_ADD, FakeTokenFactory, LocalRunner, make_catalog

from cnf.bench.runner import Cell, run_matrix
from cnf.ledger.jsonl import read_events
from cnf.report.aggregate import Run

RANKING = {"pkg/calc.py": 3}


def with_settings(cfg, **sections):
    return cfg.model_copy(update={s: getattr(cfg, s).model_copy(update=v) for s, v in sections.items()})


@pytest.fixture
def one(cfg):
    return with_settings(cfg, factory={"builders": 1})


def go(cfg, target, tickets, root, arch, fake, transport=None, resume=True):
    boss = "" if arch in ("A1", "A6") else cfg.models.boss
    cell = Cell(arch, 101, 1, cfg.factory.builders, boss or cfg.models.boss, cfg.models.builder, "t")
    recorded = []
    results = run_matrix(cfg, [cell], tickets, make_catalog(cfg), root=root, base_tree=target, ranking=RANKING, runner=LocalRunner(cfg.gate),
                         transport=transport or fake.transport(), on_done=recorded.append, resume=resume, log=lambda s: None)  # fmt: skip
    return results[0], recorded


def cut(root, result, last, half_line=False):
    """Undo everything after the first event for which last(event) is true, as if the machine had stopped there."""
    run_dir = root / "runs" / result["run_id"]
    lines = (run_dir / "events.jsonl").read_text().splitlines()
    end = next(i for i, x in enumerate(lines) if last(json.loads(x))) + 1
    kept = [json.loads(x) for x in lines[:end]]
    # Every event is a day older, so that the pause is easy to see.
    text = "".join(json.dumps(e | {"ts": e["ts"].replace(e["ts"][:10], "2026-01-01")}) + "\n" for e in kept)
    (run_dir / "events.jsonl").write_text(text + ('{"event": "llm_ca' if half_line else ""))
    (run_dir / "results.json").unlink()
    (root / "bench" / "spend.jsonl").unlink(missing_ok=True)
    return kept


@pytest.mark.parametrize("arch", ["A3", "A5", "A6"])
def test_merges_plan_and_costs_survive(one, target, tickets, tmp_path, arch):
    root = tmp_path / "root"
    first, _ = go(one, target, tickets, root, arch, FakeTokenFactory({"T001": [FIX_ADD], "T002": [FIX_CLAMP]}))
    kept = cut(root, first, lambda e: e["event"] == "ticket_merged", half_line=True)
    merged, other = ("T001", "T002") if kept[-1]["ticket_id"] == "T001" else ("T002", "T001")
    fake = FakeTokenFactory({"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    result, recorded = go(one, target, tickets, root, arch, fake)
    assert result["run_id"] == first["run_id"] and recorded == [result]
    assert (result["status"], result["tickets_verified"], result["final"]["broken_merges"]) == ("complete", 2, [])
    text = [r["messages"][-1]["content"] for r in fake.requests]
    assert not any("Plan the whole backlog" in t or "Write the work order" in t for t in text)
    assert len(fake.patches[merged]) == 1 and not fake.patches[other]  # the merged ticket was not worked on again

    run_dir = root / "runs" / result["run_id"]
    events = read_events(run_dir / "events.jsonl")
    calls = [e for e in events if e["event"] == "llm_call"]
    earlier = sum(e["cost_usd"] for e in kept if e["event"] == "llm_call")
    assert sum(c["cost_usd"] for c in calls) == pytest.approx(result["total_cost_usd"]) and result["total_cost_usd"] > earlier > 0
    spend = [json.loads(x)["usd"] for x in (root / one.budget.spend_file).read_text().splitlines()]
    assert sum(spend) == pytest.approx(result["total_cost_usd"], abs=1e-5)
    assert [e["event"] for e in events].count("run_start") == 1 and [e["event"] for e in events].count("run_resumed") == 1
    # The pause of many months is in no duration.
    assert result["wall_clock_s"] < 600 and all(0 <= t["seconds"] < 600 for t in result["tickets"])
    curve = Run(run_dir).merge_curve()
    assert len(curve) == 2 and 0 < curve[0][0] < curve[1][0] < 10


def test_strikes_and_feedback_survive(one, target, tickets, tmp_path):
    root, only = tmp_path / "root", tickets[:1]
    first, _ = go(one, target, only, root, "A5", FakeTokenFactory({"T001": [WRONG_ADD]}))
    cut(root, first, lambda e: e["event"] == "gate_verdict" and e["strike"] == 1)
    fake = FakeTokenFactory({"T001": [FIX_ADD]})
    result, _ = go(one, target, only, root, "A5", fake)
    row = result["tickets"][0]
    assert (row["status"], row["attempts"], row["strikes"]) == ("merged", 2, 1)
    prompt = json.dumps(next(r for r in fake.requests if r.get("tools") and len(r["messages"]) > 2))
    assert "Findings from earlier attempts" in prompt and "The gate rejected this change" in prompt


def test_only_harmless_settings_may_change(one, target, tickets, tmp_path):
    root = tmp_path / "root"
    patches = {"T001": [FIX_ADD], "T002": [FIX_CLAMP]}
    first, _ = go(one, target, tickets, root, "A6", FakeTokenFactory(patches))
    cut(root, first, lambda e: e["event"] == "ticket_merged")
    other = with_settings(one, models={"temperature": 0.9})
    with pytest.raises(ValueError, match="models.temperature"):
        go(other, target, tickets, root, "A6", FakeTokenFactory(patches))
    fine = with_settings(one, budget={"max_usd_per_run": 7}, factory={"submission_review_max_tokens": 9000})
    result, _ = go(fine, target, tickets, root, "A6", FakeTokenFactory(patches))
    event = next(e for e in read_events(root / "runs" / first["run_id"] / "events.jsonl") if e["event"] == "run_resumed")
    assert result["status"] == "complete" and set(event["changed"]) == {
        "budget.max_usd_per_run",
        "factory.submission_review_max_tokens",
    }


def test_a_run_that_never_finished_planning_starts_again(one, target, tickets, tmp_path):
    root, patches = tmp_path / "root", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]}
    first, _ = go(one, target, tickets, root, "A5", FakeTokenFactory(patches))
    cut(root, first, lambda e: e["event"] == "repo_map")
    result, _ = go(one, target, tickets, root, "A5", FakeTokenFactory(patches))
    assert result["run_id"] != first["run_id"] and result["tickets_verified"] == 2


def test_an_outage_leaves_the_run_open(one, target, tickets, tmp_path, monkeypatch):
    async def no_wait(*_):
        return None

    monkeypatch.setattr("cnf.llm.client.asyncio.sleep", no_wait)
    cfg, root = with_settings(one, api={"max_retries": 0}), tmp_path / "root"
    fake = FakeTokenFactory({"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    handle = fake.transport()

    def outage(request):
        return handle.handler(request) if len(fake.requests) < 4 else httpx.Response(502, text="down")

    result, recorded = go(cfg, target, tickets, root, "A6", fake, httpx.MockTransport(outage))
    assert result["status"] == "failed" and result["open"] and not recorded
    assert not (root / "runs" / result["run_id"] / "results.json").exists()
    again, recorded = go(cfg, target, tickets, root, "A6", FakeTokenFactory({"T001": [FIX_ADD], "T002": [FIX_CLAMP]}))
    assert again["run_id"] == result["run_id"] and again["tickets_verified"] == 2 and len(recorded) == 1

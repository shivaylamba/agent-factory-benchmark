import asyncio
import json
import re

import pytest
import yaml
from helpers import FIX_ADD, FIX_CLAMP, WRONG_ADD, FakeTokenFactory, LocalRunner, backlog_plan, make_catalog, make_config

from cnf.bench.architectures import run_architecture
from cnf.bench.runner import Cell, finished, matrix, run_matrix
from cnf.ledger.jsonl import read_events
from cnf.tools.schemas import TOOLS

RANKING = {"pkg/calc.py": 3}


def run(cfg, target, tickets, root, arch, patches, plans=None, reviews=None, **kw):
    fake = FakeTokenFactory(patches, plans, reviews)
    result = asyncio.run(run_architecture(cfg, arch, 101, 1, tickets, make_catalog(cfg), base_tree=target, ranking=RANKING, root=root,
                                          runner=LocalRunner(cfg.gate), transport=fake.transport(), log=lambda s: None, **kw))  # fmt: skip
    return result, fake, read_events(root / "runs" / result["run_id"] / "events.jsonl")


@pytest.mark.parametrize("arch", ["A1", "A2", "A3", "A4", "A5", "A6"])
def test_one_right_and_one_wrong_patch(cfg, target, tickets, tmp_path, arch):
    root = tmp_path / "root"
    result, fake, events = run(cfg, target, tickets, root, arch, {"T001": [FIX_ADD], "T002": [FIX_CLAMP.replace("min(", "max(")]})
    rows = {t["ticket_id"]: t for t in result["tickets"]}
    assert rows["T001"]["status"] == "merged" and rows["T001"]["verified_final"] == 1
    assert rows["T002"]["status"] == "handed_back" and rows["T002"]["verified_final"] == 0
    assert result["status"] == "complete" and result["final"]["suite_ok"]
    calls = [e for e in events if e["event"] == "llm_call"]
    assert sum(c["cost_usd"] for c in calls) == pytest.approx(result["total_cost_usd"])
    roles = {c["role"] for c in calls}
    roles.discard("lesson")
    assert roles == (
        {"builder", "warmup"} if arch in ("A1", "A6") else {"builder", "boss"} | ({"warmup"} if arch != "A2" else set())
    )
    needed = {
        "prompt_tokens",
        "cached_tokens",
        "completion_tokens",
        "cost_usd",
        "latency_ms",
        "model",
        "role",
        "prefix_sha256",
        "cache_class",
    }
    assert all(needed <= set(c) for c in calls)
    assert not (root / "work" / "runs" / result["run_id"]).exists()


@pytest.mark.parametrize("arch", ["A1", "A3", "A4"])
def test_three_rejections_hand_the_ticket_back(cfg, target, tickets, tmp_path, arch):
    result, fake, events = run(cfg, target, tickets, tmp_path / "root", arch, {"T001": [WRONG_ADD], "T002": [FIX_CLAMP]})
    rows = {t["ticket_id"]: t for t in result["tickets"]}
    assert rows["T001"]["status"] == "handed_back" and rows["T001"]["strikes"] == 3
    assert rows["T002"]["status"] == "merged" and result["tickets_verified"] == 1
    lessons = [e for e in events if e["event"] == "lesson_added"]
    assert bool(lessons) == (arch == "A4")
    if arch != "A1":
        assert [e for e in events if e["event"] == "boss_review"]
    text = json.dumps(fake.requests)
    assert "test_add_secret" not in text and "test_add_numbers" not in text and "add(20, 3)" not in text


def test_a5_plans_once_and_shares_the_map(cfg, target, tickets, tmp_path):
    result, fake, events = run(cfg, target, tickets, tmp_path / "root", "A5", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    assert result["tickets_verified"] == 2
    boss = [r for r in fake.requests if not r.get("tools")]
    assert sum("Plan the whole backlog" in r["messages"][-1]["content"] for r in boss) == 1
    assert sum("review before it goes" in r["messages"][-1]["content"] for r in boss) == 2 and len(boss) == 3
    assert len({r["messages"][0]["content"] for r in boss}) == 1  # planning and reviews share one cached prefix
    prompts = {r["messages"][0]["content"] for r in fake.requests if r.get("tools")}
    assert len(prompts) == 1 and "pkg/calc.py: maths" in prompts.pop()
    assert next(e for e in events if e["event"] == "repo_map")["text"] == "pkg/calc.py: maths"


def test_a5_sends_the_cache_key_with_boss_calls_only(cfg, target, tickets, tmp_path):
    cfg = cfg.model_copy(update={"api": cfg.api.model_copy(update={"boss_prompt_cache_key": True})})
    _, fake, _ = run(cfg, target, tickets, tmp_path / "root", "A5", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    boss, builder = ([r.get("prompt_cache_key") for r in fake.requests if bool(r.get("tools")) == b] for b in (False, True))
    assert len(set(boss)) == 1 and boss[0] and set(builder) == {None}


def test_a5_asks_again_only_for_missing_work_orders(cfg, target, tickets, tmp_path):
    plans = [backlog_plan("T001"), backlog_plan("T002", repo_map="")]
    _, fake, events = run(cfg, target, tickets, tmp_path / "root", "A5", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]}, plans)
    again = [r for r in fake.requests if r["messages"][-1]["content"].startswith("Some parts were not valid")]
    assert len(again) == 1 and "T002: no work order" in again[0]["messages"][-1]["content"]
    assert not any(e["work_order_fallback"] for e in events if e["event"] == "work_order")
    assert next(e for e in events if e["event"] == "repo_map")["text"] == "pkg/calc.py: maths"


def test_a5_boss_can_ask_for_changes_once_and_the_gate_still_decides(cfg, target, tickets, tmp_path):
    cfg = cfg.model_copy(update={"factory": cfg.factory.model_copy(update={"builders": 1})})
    # T001: the Boss objects to a wrong change and the Builder corrects it. T002: the Boss approves a wrong change.
    undo = (
        "--- a/pkg/calc.py\n+++ b/pkg/calc.py\n@@ -3,5 +3,5 @@\n \n def add(a, b):\n-    return a * b\n+    return a + b\n \n \n"
    )
    plans = [backlog_plan("T001", "T002")]
    reviews = ["CHANGES\nadd() must add."] + ["APPROVE"] * 9
    only = [t for t in tickets if t["ticket_id"] == "T001"]
    result, fake, events = run(cfg, target, only, tmp_path / "root", "A5", {"T001": [WRONG_ADD, undo]}, plans, reviews)
    row = result["tickets"][0]
    assert (row["status"], row["attempts"], row["strikes"]) == ("merged", 1, 0)
    assert [e["approved"] for e in events if e["event"] == "boss_submission_review"] == [False]
    assert "add() must add." in json.dumps(fake.requests)
    result, fake, events = run(cfg, target, only, tmp_path / "root", "A5", {"T001": [WRONG_ADD]}, plans, ["APPROVE"] * 9)
    assert result["tickets"][0]["status"] == "handed_back" and result["tickets_verified"] == 0
    assert "test_add_secret" not in json.dumps(fake.requests) and "add(20, 3)" not in json.dumps(fake.requests)


def test_a6_is_a1_with_parallel_builders(cfg, target, tickets, tmp_path):
    seen = {}
    for arch in ("A1", "A6"):
        result, fake, events = run(cfg, target, tickets, tmp_path / "root", arch, {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
        assert result["tickets_verified"] == 2 and result["boss_model"] is None
        assert result["builders"] == (1 if arch == "A1" else cfg.factory.builders)
        seen[arch] = {json.dumps(r["messages"][:2]) for r in fake.requests}
    assert seen["A1"] == seen["A6"]


def test_transcripts_are_written_only_on_request(cfg, target, tickets, tmp_path):
    on = cfg.model_copy(update={"ledger": cfg.ledger.model_copy(update={"transcripts": True})})
    for c, name in ((cfg, "off"), (on, "on")):
        result, _, events = run(c, target, tickets, tmp_path / "root", "A6", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
        path = tmp_path / "root" / "runs" / result["run_id"] / "transcripts.jsonl"
        assert path.exists() == (name == "on")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == sum(e["event"] == "llm_call" for e in events) and all(r["reply"] for r in rows)


def test_history_is_append_only_and_prefix_is_shared(cfg, target, tickets, tmp_path):
    result, fake, events = run(cfg, target, tickets, tmp_path / "root", "A3", {"T001": [WRONG_ADD, None], "T002": [FIX_CLAMP]})
    builder = [r for r in fake.requests if r.get("tools")]
    assert len({r["messages"][0]["content"] for r in builder}) == 1
    turns = [r["messages"] for r in builder if len(r["messages"]) > 1 and '"T001"' in r["messages"][1]["content"]]
    for earlier, later in zip(turns, turns[1:], strict=False):
        assert later[: len(earlier)] == earlier


def test_naive_layout_reuses_nothing_past_the_tool_schemas(cfg, target, tickets, tmp_path):
    rates = {}
    for arch in ("A2", "A3"):
        result, _, events = run(cfg, target, tickets, tmp_path / "root", arch, {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
        calls = [e for e in events if e["event"] == "llm_call" and e["role"] == "builder"]
        if arch == "A2":
            assert max(c["cached_tokens"] for c in calls) <= len(json.dumps(TOOLS)) / 4 + 64
        rates[arch] = sum(c["cached_tokens"] for c in calls) / sum(c["prompt_tokens"] for c in calls)
    assert rates["A2"] < 0.5 < rates["A3"]


def test_conflict_restart_is_not_a_strike(cfg, target, tickets, tmp_path, monkeypatch):
    from cnf.gate.gate import Gate, Verdict

    real, hit = Gate.check, []

    def once(self, ticket, path, summary, attempt):
        if ticket["ticket_id"] == "T001" and not hit:
            hit.append(1)
            return Verdict("conflict", "up_to_date", "conflict")
        return real(self, ticket, path, summary, attempt)

    monkeypatch.setattr(Gate, "check", once)
    result, _, _ = run(cfg, target, tickets, tmp_path / "root", "A3", {"T001": [FIX_ADD, FIX_ADD], "T002": [FIX_CLAMP]})
    row = next(t for t in result["tickets"] if t["ticket_id"] == "T001")
    assert (row["status"], row["strikes"], row["conflict_restarts"], row["attempts"]) == ("merged", 0, 1, 2)


def test_run_budget_stops_cleanly(target, tickets, tmp_path):
    cfg = make_config(target, budget__max_usd_per_run=0.05)
    result, _, events = run(cfg, target, tickets, tmp_path / "root", "A3", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    assert result["status"] == "budget_stop" and result["total_cost_usd"] <= 0.05
    assert any(e["event"] == "budget_stop" for e in events) and events[-1]["event"] == "run_end"
    assert {t["status"] for t in result["tickets"]} <= {"merged", "handed_back", "not_finished"}


def test_ticket_budget_hands_back_only_that_ticket(target, tickets, tmp_path):
    cfg = make_config(target, budget__max_usd_per_ticket=0.03, models__max_output_tokens=16000)
    result, _, _ = run(cfg, target, tickets, tmp_path / "root", "A1", {"T001": [WRONG_ADD], "T002": [FIX_CLAMP]})
    assert result["status"] == "complete" and all(t["status"] in ("merged", "handed_back") for t in result["tickets"])


def test_independent_mode_does_not_accumulate(cfg, target, tickets, tmp_path):
    result, _, _ = run(
        cfg, target, tickets, tmp_path / "root", "A3", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]}, mode="independent"
    )
    assert result["tickets_verified"] == 2 and all(t["conflict_restarts"] == 0 for t in result["tickets"])


def test_matrix_interleaves_and_resumes(cfg, target, tickets, tmp_path):
    root = tmp_path / "root"
    cells = matrix(cfg)
    archs = [c.arch for c in cells]
    assert archs == cfg.benchmark.architectures * 3 and sorted(archs[:4]) == ["A1", "A2", "A3", "A4"]
    assert not any(
        {a, b} == {"A3", "A4"} for a, b in zip(archs, archs[1:], strict=False)
    )  # they share a prefix, so never back to back
    todo = [Cell("A1", 101, 1, 1, "", cfg.models.builder), Cell("A3", 101, 1, 4, cfg.models.boss, cfg.models.builder)]

    def go(patches):
        return run_matrix(cfg, todo, tickets, make_catalog(cfg), root=root, base_tree=target, ranking=RANKING, runner=LocalRunner(cfg.gate),
                          transport=FakeTokenFactory(patches).transport(), log=lambda s: None)  # fmt: skip

    good = {"T001": [FIX_ADD] * 2, "T002": [FIX_CLAMP] * 2}
    first = go(good)
    assert len(first) == 2 and go(good) == []
    path = root / "runs" / first[1]["run_id"] / "results.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "status": "failed"}))
    assert len(finished([root / "runs"], 2)) == 1
    assert [r["architecture"] for r in go(good)] == ["A3"]


def test_no_key_is_written_to_disk(cfg, target, tickets, tmp_path, monkeypatch):
    monkeypatch.setenv("NEBIUS_API_KEY", "v1.supersecretvalue0123456789abcdef")
    result, _, _ = run(cfg, target, tickets, tmp_path / "root", "A3", {"T001": [FIX_ADD], "T002": [FIX_CLAMP]})
    for path in (tmp_path / "root" / "runs" / result["run_id"]).rglob("*"):
        if path.is_file():
            assert b"supersecret" not in path.read_bytes(), path
    resolved = yaml.safe_load((tmp_path / "root/runs" / result["run_id"] / "config.resolved.yaml").read_text())
    assert not re.search("supersecret", json.dumps(resolved))

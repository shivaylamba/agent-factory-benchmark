import json
import re

from helpers import make_target

from cnf.cache.layouts import Layout
from cnf.repo.prefix import build_snapshot
from cnf.tools.schemas import TOOLS, TOOLS_JSON

TICKET = {"ticket_id": "T007", "title": "clamp is wrong", "body": "clamp ignores high", "fail_to_pass": []}
ORDER = {"ticket_id": "T007", "goal": "g"}


def snap(cfg, tree, budget=20000):
    return build_snapshot(cfg, tree, {"pkg/calc.py": 3}, budget)


def test_prefix_is_identical_across_builds_and_fresh_clones(cfg, target, tmp_path):
    other = make_target(tmp_path / "again")
    texts = {
        Layout("cached", rid, snap(cfg, t), snap(cfg, t)).system("builder").sha256
        for rid, t in [("r1", target), ("r2", target), ("r3", other)]
    }
    assert len(texts) == 1


def test_crlf_and_missing_newline_are_normalised(cfg, target):
    before = snap(cfg, target).sha256
    (target / "pkg/text.py").write_bytes((target / "pkg/text.py").read_bytes().replace(b"\n", b"\r\n").rstrip(b"\r\n"))
    assert snap(cfg, target).sha256 == before


def test_tiers_respect_the_budget(cfg, target):
    small = snap(cfg, target, 110)
    assert "pkg/calc.py" not in dict(small.files) and "pkg/text.py" in small.tree
    assert len(small.render()) <= 110 * cfg.prefix.chars_per_token + 200


def test_cached_layout_keeps_everything_variable_in_the_tail(cfg, target):
    s = snap(cfg, target)
    layout = Layout("cached", "RUN-1", s, s)
    first, second = layout.system("builder", TICKET, 1), layout.system("builder", {**TICKET, "ticket_id": "T008"}, 3)
    assert first == second
    assert not re.search(r"RUN-1|T007|T008|Attempt \d|\bA[34]\b|\d{4}-\d\d-\d\dT", first.text)
    tail = layout.builder_tail(TICKET, ORDER, ["a lesson"])
    assert "T007" in tail[0]["content"] and "a lesson" not in tail[0]["content"]
    assert tail[-1]["content"].startswith("LESSONS") and "a lesson" not in first.text


def test_naive_layout_leads_with_a_volatile_header(cfg, target):
    s = snap(cfg, target)
    layout = Layout("naive", "RUN-1", s, s)
    text = layout.system("builder", TICKET, 2).text
    assert re.match(r"Run RUN-1 \| Ticket T007 \| Attempt 2 \| \d{4}-", text)


def test_naive_and_cached_carry_the_same_content(cfg, target):
    s = build_snapshot(cfg, target, {"pkg/calc.py": 3}, 20000)
    for role in ("builder", "boss"):
        cached = Layout("cached", "r", s, s).system(role).text
        naive = Layout("naive", "r", s, s).system(role, TICKET, 1).text.split("\n\n", 1)[1]
        assert sorted(cached.splitlines()) == sorted(naive.splitlines())
    ticket = {**TICKET, "title": "shout text", "body": "shout text upper"}
    assert s.render("shout text") != s.render(), ticket


def test_plain_layout_has_no_snapshot():
    layout = Layout("plain", "r")
    assert "BEGIN REPO" not in layout.system("builder", TICKET, 1).text
    assert "BACKLOG" in layout.builder_tail(TICKET, None, backlog=[TICKET])[0]["content"]


def test_tool_schemas_serialise_canonically():
    assert json.dumps(TOOLS, sort_keys=True, separators=(",", ":")) == TOOLS_JSON
    assert [t["function"]["name"] for t in TOOLS] == ["list_dir", "read_file", "search", "apply_patch", "run_tests", "submit"]


def test_a_budget_larger_than_all_outlines_is_spent_on_more_full_files():
    from pathlib import Path

    from cnf.config import ROOT, load_config
    from cnf.repo.prefix import build_snapshot

    cfg = load_config(ROOT / "config.yaml")
    tree = ROOT / "cnf"
    cfg = cfg.model_copy(update={"repo": cfg.repo.model_copy(update={"include_globs": ["**/*.py"], "exclude_globs": []})})
    whole = sum(len(p.read_text()) for p in Path(tree).rglob("*.py")) / cfg.prefix.chars_per_token
    small, large = (build_snapshot(cfg, tree, {}, int(whole * share)) for share in (0.5, 0.9))
    assert len(large.files) > len(small.files)
    for snap, share in ((small, 0.5), (large, 0.9)):
        assert 0.8 * whole * share < len(snap.render()) / cfg.prefix.chars_per_token <= whole * share
        assert not {p for p, _ in snap.files} & {p for p, _ in snap.outlines}


def test_every_architecture_is_told_the_same_turn_budget(cfg, target):
    s = snap(cfg, target)
    for kind in ("plain", "naive", "cached"):
        text = Layout(kind, "r", s, s, 17).system("builder", TICKET, 1).text
        assert "You have 17 turns per attempt" in text and "{max_turns}" not in text

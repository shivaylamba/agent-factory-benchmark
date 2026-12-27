import ast
import hashlib

import pytest
from helpers import backlog_plan

from cnf.agents.boss import parse_backlog_plan
from cnf.cache.layouts import Layout
from cnf.repo.prefix import Snapshot, build_snapshot, strip_docs

TICKETS = [{"ticket_id": t, "title": f"title {t}", "body": "body"} for t in ("T001", "T002")]
KNOWN = {"T001", "T002"}
SOURCE = '''"""Module text."""
# a comment
import os  # kept: it shares a line with code


class A:
    """Class text
    over two lines."""

    x = """not a docstring

# not a comment
"""

    def f(self): "one line"

    def g(self):
        """Only a docstring and a value."""
        return "# text"
'''


def test_strip_docs_keeps_all_code():
    text = strip_docs(SOURCE)
    for gone in ("Module text", "a comment\n", "Class text", "Only a docstring"):
        assert gone not in text.replace("# not a comment\n", "")
    assert (
        "import os  # kept" in text
        and "# not a comment" in text
        and 'return "# text"' in text
        and 'def f(self): "one line"' in text
    )
    assert "not a docstring\n\n# not" in text  # blank lines inside a string belong to its value
    ast.parse(text)
    assert strip_docs("def broken(:\n  # x\n") == "def broken(:\n  # x\n"


def test_stripped_snapshot_says_so_and_outlines_keep_real_line_numbers(cfg, target):
    (target / "pkg/text.py").write_text('"""Doc."""\n\n\n' + (target / "pkg/text.py").read_text())
    plain, stripped = (build_snapshot(cfg, target, {}, 20000, strip=s) for s in (False, True))
    assert "count no line numbers" in stripped.render() and "count no line numbers" not in plain.render()
    assert '"""Doc."""' in plain.render() and '"""Doc."""' not in stripped.render()


def test_backlog_plan_is_parsed_and_problems_are_named():
    repo_map, orders, problems = parse_backlog_plan(backlog_plan("T001", "T002"), TICKETS, KNOWN)
    assert repo_map == "pkg/calc.py: maths" and set(orders) == KNOWN and not problems
    _, orders, problems = parse_backlog_plan(backlog_plan("T001"), TICKETS, KNOWN)
    assert set(orders) == {"T001"} and problems == ["T002: no work order"]
    repo_map, orders, problems = parse_backlog_plan("<repo_map>m</repo_map><work_orders>[{]</work_orders>", TICKETS, KNOWN)
    assert repo_map == "m" and not orders and "not valid JSON" in problems[0]
    assert parse_backlog_plan("", TICKETS, KNOWN)[:2] == ("", {})


def test_mapped_layout_needs_the_map_and_shares_it():
    layout = Layout("mapped", "r")
    with pytest.raises(ValueError, match="map"):
        layout.system("builder", TICKETS[0], 1)
    layout.repo_map = "THE MAP"
    texts = {layout.system("builder", t, n).text for t in TICKETS for n in (1, 2)}
    assert len(texts) == 1 and "THE MAP" in texts.pop()


def test_prompts_of_the_main_benchmark_never_change():
    """The recorded A1 to A4 runs used exactly these texts. A changed prompt needs a new version and new runs."""
    snap = Snapshot("toy", "c" * 40, (("a.py", "x = 1\n"),), (("b.py", "1 def f()"),), "a.py 1\nb.py 9\n")
    texts = []
    for kind in ("plain", "cached"):
        layout = Layout(kind, "r", snap, snap)
        texts += [layout.system("builder").text, layout.builder_tail(TICKETS[0], {"goal": "g"}, ["l"], TICKETS)[0]["content"]]
    texts += [layout.system("boss").text, layout.boss_plan(TICKETS[0], TICKETS)]
    assert (
        hashlib.sha256("\x00".join(texts).encode()).hexdigest()
        == "6a2f61bc429a26d6ebadb03eaa2611bd89e5fcb986fdfd4f9143a7c3b8e3933e"
    )

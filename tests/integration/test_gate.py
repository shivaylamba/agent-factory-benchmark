import pytest
from helpers import FIX_ADD, FIX_CLAMP, HIDDEN_ADD, WRONG_ADD, LocalRunner

from cnf.gate.feedback import HiddenText, symptom
from cnf.gate.gate import Gate, HiddenTests
from cnf.gitutil import git
from cnf.workspace.worktrees import Workspace


@pytest.fixture
def world(cfg, target, tickets, tmp_path):
    ws = Workspace(tmp_path / "ws", target)
    hidden = HiddenTests(tickets, tmp_path / "root", target, tmp_path / "hidden")
    return ws, Gate(cfg, ws, LocalRunner(cfg.gate), hidden), {t["ticket_id"]: t for t in tickets}


def submit(world, tid, patch=None, edit=None, path=None):
    ws, gate, tickets = world
    path = path or ws.create(tid)
    if patch:
        git(path, "apply", "--recount", "-", input=patch)
    if edit:
        edit(path)
    ws.commit(path, tid)
    return gate.check(tickets[tid], path, "summary", 1)


def replace(name, old, new):
    return lambda p: (p / name).write_text((p / name).read_text().replace(old, new))


def test_correct_fix_lands(world):
    verdict = submit(world, "T001", FIX_ADD)
    assert verdict.kind == "pass", verdict
    assert "return a + b" in (world[0].repo / "pkg/calc.py").read_text() and world[1].merged == ["T001"]
    assert "+    return a + b" in world[0].landed_diff("T001")


def test_landed_diff_excludes_other_tickets_when_main_moved(world):
    ws = world[0]
    path = ws.create("T002")
    assert submit(world, "T001", FIX_ADD).kind == "pass"
    assert submit(world, "T002", FIX_CLAMP, path=path).kind == "pass"
    assert "min(high" in ws.landed_diff("T002") and "a + b" not in "".join(
        x for x in ws.landed_diff("T002").splitlines() if x[:1] == "+"
    )


@pytest.mark.parametrize("edit,reason", [
    (lambda p: None, "touches no files"),
    (replace("tests/test_calc.py", "== 8", "== 9"), "edits test files"),
    (replace("pyproject.toml", ".", ".."), "protected"),
])  # fmt: skip
def test_app_code_only(world, edit, reason):
    verdict = submit(world, "T001", edit=edit)
    assert (verdict.kind, verdict.failed_check) == ("reject", "app_code_only") and reason in verdict.feedback


def test_existing_test_failure_is_rejected_with_its_name(world):
    verdict = submit(world, "T001", FIX_ADD, replace("pkg/calc.py", "x * 2", "x * 3"))
    assert verdict.failed_check == "existing_tests" and "test_double" in verdict.feedback


def test_broken_import_is_an_existing_test_failure(world):
    assert submit(world, "T001", edit=replace("pkg/calc.py", "def add", "def add(")).failed_check == "existing_tests"


def test_hidden_failure_gives_symptoms_only(world):
    verdict = submit(world, "T001", WRONG_ADD)
    assert verdict.failed_check == "hidden_tests" and world[1].merged == []
    assert "the code returned 60" in verdict.feedback
    for secret in ("test_add", "secret", "23", "bench", "add(20", "assert"):
        assert secret not in verdict.feedback, secret


def test_conflict_is_reported_and_leaves_the_branch_clean(world):
    path = world[0].create("T002")
    assert submit(world, "T001", FIX_ADD).kind == "pass"
    verdict = submit(world, "T002", edit=replace("pkg/calc.py", "return a - b", "return b + a"), path=path)
    assert (verdict.kind, verdict.failed_check) == ("conflict", "up_to_date")
    assert git(path, "status", "--porcelain").stdout == ""


def test_regression_of_a_merged_ticket_is_caught(world):
    assert submit(world, "T001", FIX_ADD).kind == "pass"
    verdict = submit(world, "T002", FIX_CLAMP, replace("pkg/calc.py", "return a + b", "return a - b"))
    assert verdict.failed_check == "hidden_tests" and "already merged ticket" in verdict.feedback


def test_hidden_tests_never_enter_a_worktree(world, tmp_path):
    submit(world, "T001", WRONG_ADD)
    submit(world, "T002", FIX_CLAMP)
    names = [p for p in (tmp_path / "ws").rglob("*") if "secret" in p.name]
    assert not names
    for path in (tmp_path / "ws").rglob("*.py"):
        assert "test_add_numbers" not in path.read_text() and "test_clamp_high" not in path.read_text()


def test_flaky_failure_does_not_reject(world, monkeypatch):
    runner = world[1].runner
    real, calls = runner.suite, []

    def flaky(repo, **kw):
        result = real(repo, **kw)
        calls.append(1)
        result.exit_code = 1
        result.tests["tests/test_calc.py::test_mean"] = {
            "id": "tests/test_calc.py::test_mean",
            "outcome": "failed",
            "message": "boom",
        }
        return result

    monkeypatch.setattr(runner, "suite", flaky)
    verdict = submit(world, "T001", FIX_ADD)
    assert verdict.kind == "pass" and verdict.flaky == ["tests/test_calc.py::test_mean"]


def test_symptoms_withhold_expected_values():
    hidden = HiddenText(HIDDEN_ADD + "+    eq_(run(), 'SELECT a.id FROM a')\n")
    text = symptom("AssertionError: 'SELECT b.id FROM b' != 'SELECT a.id FROM a'", hidden)
    assert "SELECT b.id" in text and "SELECT a.id" not in text
    assert "SELECT a" not in symptom("AssertionError: 'SELECT a.id FROM a' != 'SELECT b.id FROM b'", hidden)
    assert symptom("KeyError: 'users'", hidden) == "KeyError: 'users'"
    assert "assert" not in symptom("assert add(20, 3) == 23", hidden)


def test_worktrees_can_be_created_concurrently(world):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        paths = list(pool.map(world[0].create, [f"X{i}" for i in range(16)]))
    assert all((p / "pkg/calc.py").exists() for p in paths)

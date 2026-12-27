import json

import pytest
from helpers import LocalRunner, make_config

from cnf.bench.curate import freeze, mine, validate, verify_frozen
from cnf.gitutil import git

GOOD_TEST = "from pkg.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


def commit(repo, message, **files):
    for name, text in files.items():
        (repo / name.replace("__", "/").replace("_py", ".py")).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def history(target, tmp_path):
    source = tmp_path / "source"
    git(tmp_path, "clone", "-q", str(target), str(source))
    calc = (source / "pkg/calc.py").read_text()
    commit(source, "Fix add", pkg__calc_py=calc.replace("a - b", "a + b"), tests__test_add_py=GOOD_TEST)
    commit(source, "Docs only", README="hello\n")
    commit(source, "Refactor with a test that already passes", pkg__text_py="def shout(s):\n    return str(s).upper()\n",
           tests__test_text_py="from pkg.text import shout\n\n\ndef test_shout():\n    assert shout('a') == 'A'\n")  # fmt: skip
    visible = (source / "tests/test_calc.py").read_text()
    changed = (source / "pkg/calc.py").read_text().replace("x * 2", "x * 4")
    commit(source, "Change expected behaviour", pkg__calc_py=changed, tests__test_calc_py=visible.replace("== 8", "== 16"))
    return source


def test_mining_and_validation(history, target, tmp_path):
    cfg = make_config(target)
    found = {c.subject: c for c in mine(history, cfg)}
    assert "Docs only" not in found and len(found) == 3
    assert "tests/" not in found["Fix add"].code_patch and "pkg/" not in found["Fix add"].test_patch.replace("from pkg", "")
    work = tmp_path / "w"
    work.mkdir()
    done = {
        s: validate(c, target, work, LocalRunner(cfg.gate), cfg.repo.runnable_test_globs, repeats=2) for s, c in found.items()
    }
    assert done["Fix add"].status == "validated" and done["Fix add"].fail_to_pass == ["tests/test_add.py::test_add"]
    assert "no test fails" in done["Refactor with a test that already passes"].reason
    assert "existing test" in done["Change expected behaviour"].reason


def test_freeze_detects_later_edits(tickets, tmp_path):
    root = tmp_path / "root"
    manifest = root / "manifest.jsonl"
    manifest.write_text("".join(json.dumps(t) + "\n" for t in tickets))
    freeze(manifest, root)
    verify_frozen(manifest, root)
    (root / tickets[0]["test_patch_path"]).write_text("changed")
    with pytest.raises(ValueError):
        verify_frozen(manifest, root)

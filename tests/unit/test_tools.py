import json

import pytest
from helpers import FIX_ADD, LocalRunner

from cnf.tools.box import ToolBox
from cnf.tools.files import ToolError, check_writable, resolve


@pytest.fixture
def box(cfg, target):
    return ToolBox(target, cfg, LocalRunner(cfg.gate))


def call(box, name, **args):
    return box.call(name, json.dumps(args))


@pytest.mark.parametrize("path", ["../x", "pkg/../../x", "/etc/passwd", ".git/config", "pkg/\0x"])
def test_paths_outside_the_checkout_are_refused(target, path):
    with pytest.raises(ToolError):
        resolve(target, path)


def test_symlink_escape_is_refused(target, tmp_path):
    (tmp_path / "secret").write_text("s")
    (target / "pkg/link").symlink_to(tmp_path / "secret")
    (target / "pkg/tests_link").symlink_to(target / "tests")
    with pytest.raises(ToolError):
        resolve(target, "pkg/link")
    with pytest.raises(ToolError):
        check_writable(target, "pkg/tests_link/test_calc.py", __import__("helpers").make_config(target).repo)


@pytest.mark.parametrize(
    "path", ["tests/test_calc.py", "tests/new.py", ".git/hooks/pre-commit", "../out.py", "pyproject.toml", "/tmp/x.py"]
)
def test_patches_to_forbidden_paths_change_nothing(box, target, path):
    diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1\n"
    before = (target / "tests/test_calc.py").read_text()
    ok, text = call(box, "apply_patch", unified_diff=diff)
    assert not ok and text.startswith("error:")
    assert (target / "tests/test_calc.py").read_text() == before and not (target / "tests/new.py").exists()


def test_rename_and_symlink_patches_are_refused(box):
    rename = (
        "diff --git a/tests/test_calc.py b/pkg/t.py\nsimilarity index 100%\nrename from tests/test_calc.py\nrename to pkg/t.py\n"
    )
    assert not call(box, "apply_patch", unified_diff=rename)[0]
    link = "diff --git a/pkg/l b/pkg/l\nnew file mode 120000\n--- /dev/null\n+++ b/pkg/l\n@@ -0,0 +1 @@\n+/etc/passwd\n"
    assert not call(box, "apply_patch", unified_diff=link)[0]


def test_good_patch_applies_even_fenced_with_bad_counts(box, target):
    sloppy = (
        "```diff\n"
        + FIX_ADD.replace("@@ -3,5 +3,5 @@", "@@ -3,9 +3,9 @@").replace("a/pkg", "pkg").replace("b/pkg", "pkg")
        + "```"
    )
    ok, text = call(box, "apply_patch", unified_diff=sloppy)
    assert ok, text
    assert "return a + b" in (target / "pkg/calc.py").read_text()


def test_failed_patch_shows_the_real_lines(box):
    ok, text = call(box, "apply_patch", unified_diff=FIX_ADD.replace("return a - b", "return b - a"))
    assert not ok and "return a - b" in text


def test_read_list_search(box):
    assert "5\t    return a - b" in call(box, "read_file", path="pkg/calc.py")[1]
    assert call(box, "read_file", path="pkg/calc.py", start_line=4, end_line=5)[1].startswith("4\tdef add")
    assert "calc.py" in call(box, "list_dir", path="pkg")[1] and ".git" not in call(box, "list_dir", path=".")[1]
    assert "pkg/calc.py:4:def add" in call(box, "search", pattern="def add")[1]
    assert call(box, "search", pattern="nothing_here")[1] == "no matches"
    assert not call(box, "search", pattern="(")[0] and not call(box, "search", pattern="x", path="..")[0]


def test_run_tests_takes_test_paths_only(box):
    assert call(box, "run_tests", selector="tests/test_calc.py -k mean")[1].startswith("1 passed")
    for bad in ["", "-p evil", "tests/test_calc.py --rootdir=/", "pkg/calc.py", "../x", "tests/nope.py"]:
        assert not call(box, "run_tests", selector=bad)[0], bad


def test_bad_arguments_become_messages(box):
    assert not box.call("read_file", '{"path": "pk')[0] and not box.call("read_file", "[]")[0]
    assert not call(box, "shell", cmd="ls")[0]

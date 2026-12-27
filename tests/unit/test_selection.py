from cnf.config import ROOT, load_config
from cnf.gate.feedback import HiddenText, hidden_feedback
from cnf.sandbox.docker_runner import rerun_job
from cnf.tools.tests import parse_selector

IDS = [
    "test/a/test_x.py::FooTest_sqlite+pysqlite_3_46_1::test_one[a-b]",
    "test/a/test_x.py::FooTest_sqlite+pysqlite_3_46_1::test_one[c::d]",
    "test/test_y.py::test_two",
]


def test_reruns_do_not_depend_on_generated_class_names():
    job = rerun_job("j", IDS, overlay="T1")
    assert job.selectors == ["test/a/test_x.py", "test/test_y.py"]
    assert job.args == ["-k", "test_one or test_two"] and job.overlay == "T1"


def test_run_tests_accepts_the_names_that_reports_show(tmp_path):
    cfg = load_config(ROOT / "config.yaml")
    (tmp_path / "test/a").mkdir(parents=True)
    (tmp_path / "test/a/test_x.py").touch()
    paths, _ = parse_selector(tmp_path, "test/a/test_x.py::FooTest_sqlite+pysqlite_3_46_1::test_one", cfg)
    assert paths == ["test/a/test_x.py::FooTest::test_one"]
    paths, _ = parse_selector(tmp_path, "test/a/test_x.py::FooTest_sqlite+pysqlite_3_46_1", cfg)
    assert paths == ["test/a/test_x.py::FooTest"]


def test_feedback_is_never_empty():
    text = hidden_feedback([{"id": "x", "message": ""}], HiddenText(""))
    assert "could not run" in text

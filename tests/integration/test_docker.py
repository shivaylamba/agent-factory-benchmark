"""The real container. Skipped when Docker or the image is missing."""

import pytest

from cnf.sandbox.docker_runner import DockerRunner, Job

pytestmark = pytest.mark.docker

PROBE = """
import os, socket, pathlib, pytest

def test_no_network():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 443), 3)

def test_no_host_environment():
    assert not [k for k in os.environ if "NEBIUS" in k or "PROXY" in k.upper() or "TOKEN" in k]

def test_mounts_are_read_only():
    for path in ("/repo/x", "/harness/x", "/x"):
        with pytest.raises(OSError):
            pathlib.Path(path).write_text("x")

def test_not_root():
    assert os.getuid() != 0
"""


def test_isolation(cfg, target, monkeypatch):
    monkeypatch.setenv("NEBIUS_API_KEY", "secret")
    (target / "tests/test_probe.py").write_text(PROBE)
    result = DockerRunner(cfg.gate).run(target, [Job("probe", ["tests/test_probe.py"])], cpus=1)["probe"]
    assert result.ok and len(result.ids("passed")) == 4, result.output


def test_timeout_memory_and_parallel_jobs(cfg, target):
    (target / "tests/test_slow.py").write_text("import time\n\ndef test_slow():\n    time.sleep(60)\n")
    (target / "tests/test_big.py").write_text("def test_big():\n    x = bytearray(900 * 1024 * 1024)\n")
    runner = DockerRunner(cfg.gate)
    assert runner.run(target, [Job("s", ["tests/test_slow.py"])], timeout_s=3)["s"].timed_out
    assert not runner.run(target, [Job("b", ["tests/test_big.py"])], memory="300m")["b"].ok
    both = runner.run(target, [Job("a", ["tests/test_calc.py"]), Job("c", ["tests/test_calc.py"], args=["-k", "mean"])])
    assert len(both["a"].ids("passed")) == 2 and len(both["c"].ids("passed")) == 1

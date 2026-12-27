import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import helpers  # noqa: E402


@pytest.fixture
def target(tmp_path):
    return helpers.make_target(tmp_path / "target")


@pytest.fixture
def cfg(target):
    return helpers.make_config(target)


@pytest.fixture
def tickets(tmp_path):
    (tmp_path / "root").mkdir()
    return helpers.make_tickets(tmp_path / "root")


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("NEBIUS_API_KEY", raising=False)


def pytest_collection_modifyitems(items):
    if any("docker" in i.keywords for i in items):
        ready = subprocess.run(["docker", "image", "inspect", "cnf-target:latest"], capture_output=True).returncode == 0
        for item in items:
            if "docker" in item.keywords and not ready:
                item.add_marker(pytest.mark.skip(reason="Docker or the target image is not available"))

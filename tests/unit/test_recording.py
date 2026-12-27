from types import SimpleNamespace

from cnf import cli


def test_each_finished_run_is_recorded_before_the_after_program_starts(tmp_path, monkeypatch):
    run = tmp_path / "runs/R1"
    (run / "artifacts").mkdir(parents=True)
    for name in ("events.jsonl", "results.json", "ledger.sqlite"):
        (run / name).write_text(name)
    (run / "artifacts/main.patch").write_text("patch")
    program = tmp_path / "after.sh"
    program.write_text(f"#!/bin/sh\nls {tmp_path}/replay/$1 > {tmp_path}/seen\n")
    program.chmod(0o755)

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    for name, value in {"load_catalog": {}, "check_models": [], "_confirm_spend": True, "ensure_base": None}.items():
        monkeypatch.setattr(cli, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(cli, "load_ranking", dict)
    result = {"run_id": "R1", "status": "complete"}

    def run_matrix(*args, on_done, **kw):
        on_done(result)
        return [result]

    monkeypatch.setattr(cli.matrix_runner, "run_matrix", run_matrix)
    args = SimpleNamespace(record=True, after=str(program), dry_run=False)
    assert cli._run_cells(None, args, [], []) == 0
    assert (tmp_path / "seen").read_text().split() == ["artifacts", "events.jsonl", "results.json"]
    assert (tmp_path / "replay/R1/artifacts/main.patch").read_text() == "patch"


def test_a_budget_stop_has_its_own_exit_code(monkeypatch):
    for name, value in {"load_catalog": {}, "check_models": [], "_confirm_spend": True, "ensure_base": None}.items():
        monkeypatch.setattr(cli, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(cli, "load_ranking", dict)
    args = SimpleNamespace(record=False, after=None, dry_run=False)
    for status, code in {"complete": 0, "budget_stop": 3, "failed": 1}.items():
        monkeypatch.setattr(cli.matrix_runner, "run_matrix", lambda *a, _s=status, **k: [{"run_id": "R", "status": _s}])
        assert cli._run_cells(None, args, [], []) == code

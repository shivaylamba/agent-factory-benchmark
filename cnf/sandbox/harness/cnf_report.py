"""pytest plugin, loaded inside the container: one JSON line per test outcome."""

import json
import os

_rank = {"passed": 0, "skipped": 1, "failed": 2}
_seen = {}


def _crash(report):
    crash = getattr(report.longrepr, "reprcrash", None)
    return (crash.message if crash else str(report.longrepr or ""))[:4000]


def pytest_runtest_logreport(report):
    outcome = report.outcome
    if hasattr(report, "wasxfail"):
        outcome = "skipped"
    old = _seen.get(report.nodeid)
    if old is None or _rank[outcome] > _rank[old["outcome"]]:
        row = {"id": report.nodeid, "outcome": outcome}
        if outcome == "failed":
            row["message"] = _crash(report)
            row["detail"] = str(report.longrepr)[-3000:]
        _seen[report.nodeid] = row


def pytest_collectreport(report):
    if report.failed:
        detail = str(report.longrepr)
        _seen[report.nodeid] = {"id": report.nodeid, "outcome": "failed", "message": detail[-600:], "detail": detail[-3000:]}


def pytest_sessionfinish(session):
    if not hasattr(session.config, "workerinput"):  # controller only under xdist
        with open(os.environ["CNF_REPORT"], "w") as out:
            for row in _seen.values():
                out.write(json.dumps(row) + "\n")

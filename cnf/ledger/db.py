"""SQLite mirror of the event log (plus gate timing)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, architecture TEXT, seed INTEGER, repeat INTEGER, mode TEXT,
  boss_model TEXT, builder_model TEXT, builders INTEGER, started_at TEXT, ended_at TEXT,
  status TEXT, git_sha_harness TEXT, prefix_sha256 TEXT, tickets_total INTEGER,
  tickets_merged INTEGER, tickets_verified INTEGER, total_cost_usd REAL,
  total_cost_no_cache_usd REAL, wall_clock_s REAL, config_json TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY, run_id TEXT REFERENCES runs(run_id), ts TEXT, role TEXT,
  worker_id TEXT, ticket_id TEXT, attempt INTEGER, turn INTEGER, model TEXT,
  prefix_sha256 TEXT, prompt_tokens INTEGER, cached_tokens INTEGER, completion_tokens INTEGER,
  cache_class TEXT, gap_since_same_prefix_s REAL, latency_ms REAL, retries INTEGER,
  cost_usd REAL, cost_usd_no_cache_discount REAL, http_status INTEGER, finish_reason TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
  run_id TEXT, ticket_id TEXT, status TEXT, attempts INTEGER, strikes INTEGER,
  conflict_restarts INTEGER, solved_first_attempt INTEGER, verified_final INTEGER,
  dispatch_ts TEXT, terminal_ts TEXT, cost_usd REAL, prompt_tokens INTEGER,
  cached_tokens INTEGER, completion_tokens INTEGER,
  PRIMARY KEY (run_id, ticket_id)
);
CREATE TABLE IF NOT EXISTS gate_verdicts (
  id INTEGER PRIMARY KEY, run_id TEXT, ticket_id TEXT, attempt INTEGER, kind TEXT,
  failed_check TEXT, strike INTEGER, duration_s REAL, wait_s REAL
);
CREATE INDEX IF NOT EXISTS idx_calls_run_role ON llm_calls(run_id, role);
CREATE INDEX IF NOT EXISTS idx_calls_model ON llm_calls(model);
"""


class Database:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;" + SCHEMA)
        self.columns = {
            t: [r[1] for r in self.conn.execute(f"PRAGMA table_info({t})")]
            for t in ("runs", "llm_calls", "tickets", "gate_verdicts")
        }

    def _insert(self, table: str, row: dict) -> None:
        cols = [c for c in self.columns[table] if c in row]
        marks = ",".join("?" * len(cols))
        self.conn.execute(f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({marks})", [row[c] for c in cols])

    def mirror(self, event: dict) -> None:
        kind = event["event"]
        if kind == "llm_call":
            self._insert("llm_calls", event)
        elif kind == "gate_verdict":
            self._insert("gate_verdicts", event)
        elif kind == "run_start":
            self._insert(
                "runs", {**event, "started_at": event["ts"], "status": "running", "config_json": json.dumps(event.get("config"))}
            )
        elif kind == "run_end":
            fields = {k: v for k, v in {**event, "ended_at": event["ts"]}.items() if k in self.columns["runs"] and k != "run_id"}
            sets = ",".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE runs SET {sets} WHERE run_id=?", [*fields.values(), event["run_id"]])
        elif kind == "ticket_result":
            self._insert("tickets", event)

    def close(self) -> None:
        self.conn.close()

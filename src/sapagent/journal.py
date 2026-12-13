"""SQLite execution journal: commands, runs, checkpoints and retry budgets."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from .bridge import utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
  command_id TEXT PRIMARY KEY, run_id TEXT, op TEXT NOT NULL, args TEXT NOT NULL,
  mutating INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, finished_at TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, package_id TEXT NOT NULL, package_sha TEXT NOT NULL,
  sid TEXT NOT NULL, client TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL,
  ended_at TEXT, halted_reason TEXT, saves INTEGER NOT NULL DEFAULT 0,
  commands INTEGER NOT NULL DEFAULT 0, dirty INTEGER NOT NULL DEFAULT 0, summary TEXT);
CREATE TABLE IF NOT EXISTS checkpoints (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, label TEXT NOT NULL,
  note TEXT, state TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS failures (
  run_id TEXT NOT NULL, step_key TEXT NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY (run_id, step_key));
CREATE TABLE IF NOT EXISTS verifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, label TEXT, passed INTEGER,
  details TEXT, created_at TEXT NOT NULL);
"""


class Journal:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def _x(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.db.execute(sql, params)

    # commands ---------------------------------------------------------
    def add_command(self, command_id: str, run_id: str | None, op: str, args: dict, mutating: bool) -> None:
        self._x("INSERT INTO commands VALUES (?,?,?,?,?,?,?,?,?,?)",
                (command_id, run_id, op, json.dumps(args), int(mutating), "pending", 0, utcnow(), None, None))

    def mark_sent(self, command_id: str) -> None:
        self._x("UPDATE commands SET status='sent', attempts=attempts+1 WHERE command_id=?", (command_id,))

    def finish_command(self, command_id: str, status: str, result: dict | None) -> None:
        self._x("UPDATE commands SET status=?, finished_at=?, result=? WHERE command_id=?",
                (status, utcnow(), json.dumps(result) if result is not None else None, command_id))

    def command(self, command_id: str) -> dict | None:
        row = self._x("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone()
        return dict(row) if row else None

    def unresolved(self) -> list[dict]:
        return [dict(r) for r in self._x(
            "SELECT * FROM commands WHERE status IN ('sent','unknown') ORDER BY created_at")]

    # runs -------------------------------------------------------------
    def create_run(self, run_id: str, package_id: str, sha: str, sid: str, client: str) -> None:
        self._x("INSERT INTO runs (run_id, package_id, package_sha, sid, client, status, started_at) "
                "VALUES (?,?,?,?,?,?,?)", (run_id, package_id, sha, sid, client, "active", utcnow()))

    def run(self, run_id: str) -> dict | None:
        row = self._x("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def active_run(self) -> dict | None:
        row = self._x("SELECT * FROM runs WHERE status IN ('active','halted') ORDER BY started_at DESC").fetchone()
        return dict(row) if row else None

    def runs(self) -> list[dict]:
        return [dict(r) for r in self._x("SELECT * FROM runs ORDER BY started_at DESC")]

    def update_run(self, run_id: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE runs SET {cols} WHERE run_id=?", (*fields.values(), run_id))

    def bump_run(self, run_id: str, column: str) -> int:
        assert column in ("saves", "commands")
        self._x(f"UPDATE runs SET {column}={column}+1 WHERE run_id=?", (run_id,))
        return self.run(run_id)[column]

    # checkpoints / failures / verifications ---------------------------
    def add_checkpoint(self, run_id: str, label: str, note: str, state: dict) -> int:
        cur = self._x("INSERT INTO checkpoints (run_id, label, note, state, created_at) VALUES (?,?,?,?,?)",
                      (run_id, label, note, json.dumps(state), utcnow()))
        return cur.lastrowid

    def checkpoints(self, run_id: str) -> list[dict]:
        rows = self._x("SELECT * FROM checkpoints WHERE run_id=? ORDER BY id", (run_id,))
        return [{**dict(r), "state": json.loads(r["state"] or "{}")} for r in rows]

    def record_failure(self, run_id: str, step_key: str) -> int:
        self._x("INSERT INTO failures VALUES (?,?,1) ON CONFLICT(run_id, step_key) DO UPDATE SET count=count+1",
                (run_id, step_key))
        return self._x("SELECT count FROM failures WHERE run_id=? AND step_key=?", (run_id, step_key)).fetchone()[0]

    def add_verification(self, run_id: str | None, label: str, passed: bool, details: dict) -> None:
        self._x("INSERT INTO verifications (run_id, label, passed, details, created_at) VALUES (?,?,?,?,?)",
                (run_id, label, int(passed), json.dumps(details), utcnow()))

    def verifications(self, run_id: str) -> list[dict]:
        rows = self._x("SELECT * FROM verifications WHERE run_id=? ORDER BY id", (run_id,))
        return [{**dict(r), "details": json.loads(r["details"])} for r in rows]

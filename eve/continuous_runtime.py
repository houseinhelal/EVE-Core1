"""Continuous runtime: EVE keeps working between conversations.

A persistent, SQLite-backed job queue with scheduling, heartbeat,
crash recovery, a kill switch, an audit log, and backup/rollback
helpers (integrating :mod:`eve.backup`). Stdlib only, zero budget,
no network: handlers are local callables registered by name.

Governance notes:
- The kill switch is persisted, so a restart cannot quietly resume
  work the owner stopped. ``resume()`` is the only way back.
- Jobs left ``running`` by a crash return to ``pending`` on startup
  (crash recovery) instead of being lost or stuck forever.
- The audit log redacts secret-looking keys before anything is
  written, so tokens/passwords never land in it in plaintext.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

JOB_STATUSES = ("pending", "running", "done", "failed", "cancelled")

_SECRET_KEYS = ("token", "password", "secret", "api_key", "apikey",
                "authorization", "credential", "private_key",
                "cookie", "session")


class KillSwitchActive(RuntimeError):
    """Raised when work is submitted while the kill switch is on."""


def redact(value):
    """Recursively redact secret-looking values before logging.

    Delegates to eve.security.redact_mapping, which also scrubs
    credential-shaped *strings* (Bearer tokens, API keys) hiding
    inside innocently-named fields — key-name checks alone missed
    those."""
    from eve.security import redact_mapping
    return redact_mapping(value)


class ContinuousRuntime:
    """Persistent job queue + schedule + heartbeat over one SQLite DB."""

    def __init__(self, db_path: str | Path = "data/eve-runtime.db",
                 *, now_fn: Callable[[], float] = time.time,
                 heartbeat_timeout: float = 120.0) -> None:
        self.db_path = str(db_path)
        self._now_fn = now_fn
        self.heartbeat_timeout = float(heartbeat_timeout)
        self._handlers: dict[str, Callable[[dict], object]] = {}
        # Per-handler circuit breakers: a handler that keeps failing
        # stops being retried on every tick (attempts/backoff in the
        # DB still govern each job; the breaker governs the handler).
        self._breakers: dict[str, object] = {}
        # One connection, guarded by a lock, usable from handler
        # threads (check_same_thread=False + lock is the safe pair;
        # a bare connection shared across threads is what broke the
        # installed UI buttons in v0.26).
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(
                parents=True, exist_ok=True)
        self._conn = self._connect()
        self._init_schema()
        self.recovered = self._recover_running()
        self.heartbeat()

    # -- plumbing ---------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    priority INTEGER NOT NULL DEFAULT 0,
                    run_at REAL NOT NULL,
                    interval_seconds REAL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    last_error TEXT,
                    result TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_due
                    ON jobs(status, run_at, priority);
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    event TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS runtime_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """)

    def _now(self, now: float | None = None) -> float:
        return float(self._now_fn() if now is None else now)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "ContinuousRuntime":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- state / audit ----------------------------------------------

    def _get_state(self, key: str, default: str = "") -> str:
        row = self._conn.execute(
            "SELECT value FROM runtime_state WHERE key=?",
            (key,)).fetchone()
        return row["value"] if row else default

    def _set_state(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO runtime_state(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))

    def audit(self, event: str, detail: dict | None = None,
              *, now: float | None = None) -> None:
        """Append to the audit log; secrets are redacted first."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO audit_log(ts, event, detail) VALUES(?,?,?)",
                (self._now(now), str(event),
                 json.dumps(redact(detail or {}), ensure_ascii=False,
                            default=str)))

    def audit_log(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "event": r["event"],
                 "detail": json.loads(r["detail"])}
                for r in reversed(rows)]

    # -- kill switch / heartbeat -------------------------------------

    @property
    def kill_switch_on(self) -> bool:
        with self._lock:
            return self._get_state("kill_switch", "0") == "1"

    def kill_switch(self, *, now: float | None = None) -> dict:
        """Stop all: persist the stop, cancel pending jobs.

        A job already inside its handler cannot be interrupted
        safely; it is marked cancelled and its result is discarded
        when the handler returns (cooperative stop)."""
        with self._lock:
            self._set_state("kill_switch", "1")
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE jobs SET status='cancelled', updated_at=? "
                    "WHERE status IN ('pending', 'running')",
                    (self._now(now),))
            cancelled = cursor.rowcount
        self.audit("kill_switch_on", {"cancelled": cancelled}, now=now)
        return {"kill_switch": True, "cancelled": cancelled}

    def resume(self, *, now: float | None = None) -> dict:
        """Owner explicitly clears the kill switch. Cancelled jobs
        stay cancelled; nothing silently resurrects."""
        with self._lock:
            self._set_state("kill_switch", "0")
        self.audit("kill_switch_off", {}, now=now)
        self.heartbeat(now=now)
        return {"kill_switch": False}

    def heartbeat(self, *, now: float | None = None) -> dict:
        ts = self._now(now)
        with self._lock:
            self._set_state("last_heartbeat", repr(ts))
            if not self._get_state("started_at"):
                self._set_state("started_at", repr(ts))
        return self.status(now=ts)

    def status(self, *, now: float | None = None) -> dict:
        ts = self._now(now)
        with self._lock:
            counts = {status: 0 for status in JOB_STATUSES}
            for row in self._conn.execute(
                    "SELECT status, COUNT(*) AS n FROM jobs "
                    "GROUP BY status"):
                counts[row["status"]] = row["n"]
            last = self._get_state("last_heartbeat")
            started = self._get_state("started_at")
            killed = self._get_state("kill_switch", "0") == "1"
        last_ts = float(last) if last else None
        return {
            "kill_switch": killed,
            "jobs": counts,
            "last_heartbeat": last_ts,
            "alive": (not killed and last_ts is not None
                      and ts - last_ts <= self.heartbeat_timeout),
            "started_at": float(started) if started else None,
            "recovered_on_start": self.recovered,
            "circuit_breakers": self.breaker_status(),
        }

    # -- crash recovery ----------------------------------------------

    def _recover_running(self) -> int:
        """running -> pending: a crashed process loses no job."""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE jobs SET status='pending', updated_at=? "
                "WHERE status='running'", (self._now(),))
            recovered = cursor.rowcount
        if recovered:
            self.audit("crash_recovery", {"recovered": recovered})
        return recovered

    def recover(self) -> int:
        """Explicit recovery pass (same rule as startup)."""
        self.recovered = self._recover_running()
        return self.recovered

    # -- queue ---------------------------------------------------------

    def register_handler(self, name: str,
                         handler: Callable[[dict], object]) -> None:
        if not str(name).strip():
            raise ValueError("handler name must not be empty")
        if not callable(handler):
            raise ValueError("handler must be callable")
        self._handlers[str(name)] = handler

    def enqueue(self, name: str, payload: dict | None = None, *,
                run_at: float | None = None, delay_seconds: float = 0.0,
                priority: int = 0, max_attempts: int = 3,
                interval_seconds: float | None = None,
                now: float | None = None) -> dict:
        """Add a job. With ``interval_seconds`` it is a schedule:
        after each success it re-queues itself that far ahead."""
        if self.kill_switch_on:
            raise KillSwitchActive(
                "kill switch is on: no new work is accepted "
                "until the owner resumes the runtime")
        if not str(name).strip():
            raise ValueError("job name must not be empty")
        if int(max_attempts) < 1:
            raise ValueError("max_attempts must be >= 1")
        if interval_seconds is not None and float(interval_seconds) <= 0:
            raise ValueError("interval_seconds must be > 0")
        try:
            payload_json = json.dumps(payload or {}, ensure_ascii=False)
        except (TypeError, ValueError) as error:
            raise ValueError(f"payload is not JSON-serializable: {error}")
        ts = self._now(now)
        due = float(run_at) if run_at is not None else ts + float(delay_seconds)
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO jobs(name, payload, priority, run_at, "
                "interval_seconds, max_attempts, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (str(name), payload_json, int(priority), due,
                 None if interval_seconds is None
                 else float(interval_seconds),
                 int(max_attempts), ts, ts))
            job_id = cursor.lastrowid
        self.audit("job_enqueued", {"job_id": job_id, "name": str(name),
                                    "run_at": due,
                                    "interval_seconds": interval_seconds},
                   now=ts)
        return self.get_job(job_id)

    def schedule(self, name: str, interval_seconds: float,
                 payload: dict | None = None, *,
                 start_at: float | None = None, priority: int = 0,
                 max_attempts: int = 3,
                 now: float | None = None) -> dict:
        """Recurring job: runs, then re-queues every interval."""
        return self.enqueue(name, payload, run_at=start_at,
                            priority=priority, max_attempts=max_attempts,
                            interval_seconds=interval_seconds, now=now)

    def get_job(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        return self._job_dict(row) if row else None

    def list_jobs(self, status: str | None = None,
                  limit: int = 100) -> list[dict]:
        if status is not None and status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status}")
        query = "SELECT * FROM jobs"
        args: tuple = ()
        if status is not None:
            query += " WHERE status=?"
            args = (status,)
        query += " ORDER BY priority DESC, run_at, id LIMIT ?"
        with self._lock:
            rows = self._conn.execute(
                query, args + (max(1, int(limit)),)).fetchall()
        return [self._job_dict(row) for row in rows]

    @staticmethod
    def _job_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "name": row["name"],
            "payload": json.loads(row["payload"]),
            "status": row["status"], "priority": row["priority"],
            "run_at": row["run_at"],
            "interval_seconds": row["interval_seconds"],
            "attempts": row["attempts"],
            "max_attempts": row["max_attempts"],
            "last_error": row["last_error"],
            "result": (json.loads(row["result"])
                       if row["result"] is not None else None),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def cancel(self, job_id: int, *, now: float | None = None) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE jobs SET status='cancelled', updated_at=? "
                "WHERE id=? AND status IN ('pending', 'running')",
                (self._now(now), int(job_id)))
            cancelled = cursor.rowcount > 0
        if cancelled:
            self.audit("job_cancelled", {"job_id": int(job_id)}, now=now)
        return cancelled

    def _breaker_for(self, name: str):
        breaker = self._breakers.get(name)
        if breaker is None:
            from eve.security import CircuitBreaker
            breaker = CircuitBreaker(
                f"job:{name}", failure_threshold=3, reset_seconds=60.0)
            self._breakers[name] = breaker
        return breaker

    def breaker_status(self) -> list[dict]:
        return [b.status() for b in self._breakers.values()]

    # -- execution -----------------------------------------------------

    def run_once(self, *, now: float | None = None) -> dict | None:
        """Run the highest-priority due job, if any. Returns its
        final state, or None when nothing is due / kill switch on."""
        ts = self._now(now)
        self.heartbeat(now=ts)
        if self.kill_switch_on:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE status='pending' "
                "AND run_at<=? ORDER BY priority DESC, run_at, id "
                "LIMIT 1", (ts,)).fetchone()
            if row is None:
                return None
            job = self._job_dict(row)
            breaker = self._breaker_for(job["name"])
            if not breaker.allow():
                # Circuit open: defer without burning an attempt.
                retry_after = max(1.0, breaker.retry_after())
                with self._conn:
                    self._conn.execute(
                        "UPDATE jobs SET run_at=?, updated_at=? "
                        "WHERE id=?",
                        (ts + retry_after, ts, job["id"]))
                deferred = self.get_job(job["id"])
                deferred["circuit_open"] = True
                deferred["retry_after_seconds"] = retry_after
                return deferred
            with self._conn:
                self._conn.execute(
                    "UPDATE jobs SET status='running', "
                    "attempts=attempts+1, updated_at=? WHERE id=?",
                    (ts, job["id"]))
            job["attempts"] += 1
        self.audit("job_started", {"job_id": job["id"],
                                   "name": job["name"],
                                   "attempt": job["attempts"]}, now=ts)
        handler = self._handlers.get(job["name"])
        try:
            if handler is None:
                raise LookupError(
                    f"no handler registered for job '{job['name']}'")
            result = handler(dict(job["payload"]))
            result_json = json.dumps(result, ensure_ascii=False,
                                     default=str)
        except Exception as error:  # job failure, not runtime failure
            self._breaker_for(job["name"]).record_failure()
            return self._finish_failure(job, error, ts)
        self._breaker_for(job["name"]).record_success()
        return self._finish_success(job, result_json, ts)

    def _finish_success(self, job: dict, result_json: str,
                        ts: float) -> dict:
        with self._lock:
            current = self.get_job(job["id"])
            if current["status"] == "cancelled" or self.kill_switch_on:
                # Kill switch landed mid-handler: discard the result.
                with self._conn:
                    self._conn.execute(
                        "UPDATE jobs SET status='cancelled', "
                        "updated_at=? WHERE id=?", (ts, job["id"]))
                self.audit("job_discarded_kill_switch",
                           {"job_id": job["id"]}, now=ts)
                return self.get_job(job["id"])
            if job["interval_seconds"]:
                with self._conn:
                    self._conn.execute(
                        "UPDATE jobs SET status='pending', attempts=0, "
                        "result=?, last_error=NULL, run_at=?, "
                        "updated_at=? WHERE id=?",
                        (result_json, ts + job["interval_seconds"],
                         ts, job["id"]))
            else:
                with self._conn:
                    self._conn.execute(
                        "UPDATE jobs SET status='done', result=?, "
                        "last_error=NULL, updated_at=? WHERE id=?",
                        (result_json, ts, job["id"]))
        self.audit("job_done", {"job_id": job["id"], "name": job["name"],
                                "rescheduled": bool(
                                    job["interval_seconds"])}, now=ts)
        return self.get_job(job["id"])

    def _finish_failure(self, job: dict, error: Exception,
                        ts: float) -> dict:
        from eve.security import redact_secrets
        message = redact_secrets(f"{type(error).__name__}: {error}")
        retry = job["attempts"] < job["max_attempts"]
        with self._lock:
            current = self.get_job(job["id"])
            if current["status"] == "cancelled" or self.kill_switch_on:
                status, run_at = "cancelled", job["run_at"]
            elif retry:
                # Exponential backoff, capped: 5s, 10s, 20s ... 300s.
                backoff = min(300.0, 5.0 * 2 ** (job["attempts"] - 1))
                status, run_at = "pending", ts + backoff
            else:
                status, run_at = "failed", job["run_at"]
            with self._conn:
                self._conn.execute(
                    "UPDATE jobs SET status=?, run_at=?, last_error=?, "
                    "updated_at=? WHERE id=?",
                    (status, run_at, message, ts, job["id"]))
        self.audit("job_failed", {"job_id": job["id"],
                                  "name": job["name"], "error": message,
                                  "retry": status == "pending"}, now=ts)
        return self.get_job(job["id"])

    def run_due(self, limit: int = 100,
                *, now: float | None = None) -> list[dict]:
        """Run due jobs until none remain (or the limit is hit)."""
        done = []
        for _ in range(max(0, int(limit))):
            job = self.run_once(now=now)
            if job is None:
                break
            done.append(job)
        return done

    # -- backup / rollback ----------------------------------------------

    def backup(self, backup_dir: str = "data/backups",
               keep: int = 7) -> dict:
        """Back up the runtime DB via eve.backup (SQLite online
        backup, rotation). The queue, schedule, audit log and kill
        switch state all travel with it."""
        if self.db_path == ":memory:":
            return {"error": "in-memory runtime has no file to back up"}
        from eve.backup import backup_memory
        with self._lock:
            self._conn.commit()
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            result = backup_memory(self.db_path, backup_dir, keep=keep)
        if "backup" in result:
            self.audit("backup_created", {"backup": result["backup"]})
        return result

    def rollback(self, backup_path: str | Path,
                 backup_dir: str = "data/backups") -> dict:
        """Restore the runtime DB from a backup file.

        Safety: the current DB is backed up first (pre-rollback
        snapshot), the candidate must be a real SQLite DB carrying
        the runtime schema, and after restoring, crash recovery runs
        (running -> pending) before any work can execute."""
        if self.db_path == ":memory:":
            return {"error": "in-memory runtime cannot roll back"}
        source = Path(backup_path).expanduser()
        if not source.is_file():
            return {"error": f"backup not found: {backup_path}"}
        try:
            with closing(sqlite3.connect(
                    f"file:{source}?mode=ro", uri=True)) as probe:
                tables = {row[0] for row in probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                probe.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as error:
            return {"error": f"backup is not a valid database: {error}"}
        if not {"jobs", "audit_log", "runtime_state"} <= tables:
            return {"error": "backup does not contain the runtime "
                             "schema; refusing to roll back"}
        safety = self.backup(backup_dir)
        with self._lock:
            self._conn.close()
            try:
                with closing(sqlite3.connect(source)) as src, \
                        closing(sqlite3.connect(self.db_path)) as dst:
                    src.backup(dst)
            finally:
                self._conn = self._connect()
                self._init_schema()
            self.recovered = self._recover_running()
        self.audit("rollback", {"from": str(source),
                                "safety_backup": safety.get("backup"),
                                "recovered": self.recovered})
        self.heartbeat()
        return {"rolled_back_from": str(source),
                "safety_backup": safety.get("backup"),
                "recovered": self.recovered,
                "status": self.status()}


__all__ = ["ContinuousRuntime", "KillSwitchActive", "JOB_STATUSES",
           "redact"]

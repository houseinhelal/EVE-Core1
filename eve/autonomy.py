"""Integrated autonomous cycle for EVE — initiative with brakes.

This module is the wiring layer that was missing between EVE's
existing cognitive parts.  It does not replace any of them:

- :mod:`eve.temporal`     — durable tasks / decisions / work context
- :mod:`eve.belief`       — sourced beliefs, conflicts, staleness
- :mod:`eve.self_model`   — capabilities, honest limits, self-eval
- :mod:`eve.business_engines` — ``DigitalTwin`` simulation and
  ``OpportunityRadar`` scoring (simulation/scoring only, never spend)
- :mod:`eve.skill_factory` — capability-gap analysis (analysis only;
  building/activating a skill stays behind its own approval gates)
- :mod:`eve.continuous_runtime` — persistent queue, kill switch,
  crash recovery; :meth:`AutonomousCycle.register_with_runtime`
  schedules the cycle on it
- :mod:`eve.reasoning`    — sensitive-act detection and plan
  decomposition for task follow-ups

One cycle is an explicit state machine, persisted phase by phase::

    observe -> review -> plan -> execute -> evaluate -> learn

- **observe** reads open tasks, belief conflicts/staleness, the
  self-model, the runtime/kill switch, known skills, and any
  opportunities/evidence the caller supplies.  Nothing is invented:
  absent inputs are reported absent.
- **review** turns observations into *initiatives* (due goals,
  stale/blocked tasks, belief conflicts, measured weaknesses,
  scored opportunities), each with a confidence in (0, 1) derived
  from its source evidence and past outcomes — never certainty.
- **plan** ranks initiatives and selects what fits the budgets
  (per-cycle actions, wall time, daily cap, per-goal cap) and
  cooldowns.  Every reviewed initiative gets a decision record —
  chosen, deferred, blocked, or gated — with confidence, rationale
  and the alternatives considered, mirrored into TemporalSelf.
- **execute** runs only internal handlers.  External acts (money,
  publishing, contracts, deletion, sending, accounts) are never
  executed here: they become approval requests with
  ``executed=False`` unless the owner explicitly approves that
  initiative fingerprint for that cycle.  A capability the
  self-model cannot confirm blocks execution instead of guessing.
- **evaluate** scores outcomes, runs evidence-based self-assessment
  (no evidence -> no score), and measures confidence calibration
  (Brier score of predicted confidence vs actual outcome).
- **learn** writes the outcome back as a superseding belief with
  lineage, updates cooldowns/failure backoff, and escalates
  repeatedly failing initiatives to an owner-visible task.

Recovery: initiatives left ``running`` by a crash return to
``pending`` on startup; stale in-progress temporal tasks and the
runtime's running jobs are recovered by :meth:`recover`.

This is a scheduler plus bookkeeping over local state.  It makes no
claim of consciousness, sentience, or understanding beyond the
mechanisms above.  Standard library only, zero budget, no network.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from eve.belief import BeliefLineage
from eve.business_engines import (
    DigitalTwin, OpportunityRadar, approval_request)
from eve.reasoning import ReasoningEngine, is_sensitive_step
from eve.self_model import SelfAssessment, SelfModel
from eve.skill_factory import analyze_need as _factory_analyze_need
from eve.temporal import TemporalSelf

PHASES = ("observe", "review", "plan", "execute", "evaluate", "learn")

GOAL_STATUSES = frozenset({"active", "paused", "done", "cancelled"})
INITIATIVE_STATUSES = frozenset({
    "pending", "running", "done", "failed", "blocked",
    "awaiting_approval",
})

# English external-act markers; Arabic actual-act detection is reused
# from eve.reasoning.is_sensitive_step (planning *about* money is not
# gated, ordering the act is).
_EXTERNAL_EN = re.compile(
    r"\b(pay|payment|publish|post publicly|delete|send|email|message|"
    r"contract|buy|sell|transfer|wire|sign up|create account|"
    r"open account|spend|charge|subscribe)\b", re.IGNORECASE)
_APPROVAL_KIND = (
    (re.compile(r"\b(publish|post publicly)\b|انشر|نشر بوست|نشر منشور",
                re.IGNORECASE), "publish"),
    (re.compile(r"\b(contract|sign)\b|عقد", re.IGNORECASE), "contract"),
)


def _clamp_confidence(value: float) -> float:
    """Confidence is evidence, never certainty: keep it in [0.05, 0.95]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        return 0.5
    return round(max(0.05, min(0.95, float(value))), 4)


def _fingerprint(kind: str, key: str) -> str:
    digest = hashlib.sha256(f"{kind}:{key}".encode("utf-8")).hexdigest()
    return f"{kind}:{digest[:16]}"


def classify_external(text: str, payload: dict | None = None) -> bool:
    """True when an initiative would act outside EVE / on the owner."""
    payload = payload or {}
    if payload.get("external") or payload.get("needs_approval"):
        return True
    if str(payload.get("action_kind") or "") in (
            "money", "publish", "contract", "delete", "send", "account"):
        return True
    text = str(text or "")
    return bool(_EXTERNAL_EN.search(text)) or is_sensitive_step(text)


@dataclass
class CycleBudget:
    """Hard bounds for one cycle and one day.  All must be positive."""

    max_actions: int = 3                 # executed initiatives / cycle
    max_seconds: float = 60.0            # wall time for execute phase
    daily_max_actions: int = 20          # executed initiatives / UTC day
    cooldown_seconds: float = 3600.0     # default per-initiative cooldown
    failure_cooldown_base: float = 300.0  # exponential backoff base
    max_attempts: int = 3                # consecutive failures -> blocked
    stale_task_seconds: float = 3600.0   # in_progress older than this
    stale_belief_days: float = 30.0

    def __post_init__(self) -> None:
        for name in ("max_actions", "daily_max_actions", "max_attempts"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 1:
                raise ValueError(f"{name} must be an integer >= 1")
        for name in ("max_seconds", "cooldown_seconds",
                     "failure_cooldown_base", "stale_task_seconds",
                     "stale_belief_days"):
            value = getattr(self, name)
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a finite number > 0")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS autonomy_goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    priority INTEGER NOT NULL DEFAULT 0,
    handler TEXT NOT NULL DEFAULT '',
    capability TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    interval_seconds REAL,
    cooldown_seconds REAL NOT NULL DEFAULT 3600,
    daily_budget INTEGER NOT NULL DEFAULT 4,
    next_due_at REAL NOT NULL,
    last_run_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS autonomy_initiatives (
    fingerprint TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    goal_id INTEGER,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    score REAL NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0.5,
    attempts INTEGER NOT NULL DEFAULT 0,
    total_runs INTEGER NOT NULL DEFAULT 0,
    successes INTEGER NOT NULL DEFAULT 0,
    next_eligible_at REAL NOT NULL DEFAULT 0,
    last_reason TEXT NOT NULL DEFAULT '',
    last_outcome_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS autonomy_cycles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL,
    finished_at REAL,
    status TEXT NOT NULL DEFAULT 'running',
    phases_json TEXT NOT NULL DEFAULT '{}',
    summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS autonomy_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id INTEGER,
    fingerprint TEXT NOT NULL,
    decision TEXT NOT NULL,
    confidence REAL NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    alternatives_json TEXT NOT NULL DEFAULT '[]',
    outcome TEXT,
    temporal_decision_id INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS autonomy_budget (
    day TEXT NOT NULL,
    scope TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, scope)
);
"""


class AutonomousCycle:
    """Goals/initiative scheduler + observe..learn cycle.

    All collaborators are injectable; defaults are local/in-memory so
    constructing one never touches the network or spends anything.
    For durable operation pass file-backed ``db_path``, ``temporal``
    and ``beliefs`` (and a ``runtime`` to honour its kill switch).
    """

    def __init__(self, db_path: str | Path = ":memory:", *,
                 temporal: TemporalSelf | None = None,
                 beliefs: BeliefLineage | None = None,
                 self_model: SelfModel | None = None,
                 skill_factory=None,
                 runtime=None,
                 twin: DigitalTwin | None = None,
                 radar: OpportunityRadar | None = None,
                 assessment: SelfAssessment | None = None,
                 budget: CycleBudget | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.db_path = str(db_path)
        self._clock = clock
        self.budget = budget or CycleBudget()
        self.temporal = temporal or TemporalSelf(":memory:", clock=clock)
        self.beliefs = beliefs or BeliefLineage(clock=clock)
        self.self_model = self_model or SelfModel()
        self.skill_factory = skill_factory
        self.runtime = runtime
        self.twin = twin or DigitalTwin(runs=1000)
        self.radar = radar or OpportunityRadar()
        self.assessment = assessment or SelfAssessment()
        self._handlers: dict[str, Callable[[dict], object]] = {}
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(
                parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)
        # Crash recovery: a cycle that died mid-handler must not leave
        # its initiative stuck in `running` forever.
        self.recovered_initiatives = self._recover_running()

    # -- plumbing --------------------
    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "AutonomousCycle":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _now(self, now: float | None = None) -> float:
        return float(self._clock() if now is None else now)

    @staticmethod
    def _day(now: float) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(now))

    def register_handler(self, name: str,
                         handler: Callable[[dict], object]) -> None:
        """Register an internal executor for a goal handler name or an
        initiative kind.  Handlers receive the initiative dict and
        return a dict/str/bool; external acts stay gated regardless."""
        if not str(name).strip() or not callable(handler):
            raise ValueError("handler needs a name and a callable")
        self._handlers[str(name)] = handler

    # -- goals --------------------
    def add_goal(self, title: str, *, priority: int = 0,
                 handler: str = "", capability: str = "",
                 payload: dict | None = None,
                 interval_seconds: float | None = None,
                 cooldown_seconds: float | None = None,
                 daily_budget: int = 4,
                 first_due_at: float | None = None,
                 now: float | None = None) -> dict:
        if not str(title or "").strip():
            raise ValueError("goal title must not be empty")
        if interval_seconds is not None and (
                not isinstance(interval_seconds, (int, float))
                or isinstance(interval_seconds, bool)
                or not math.isfinite(interval_seconds)
                or interval_seconds <= 0):
            raise ValueError("interval_seconds must be > 0 when given")
        if isinstance(daily_budget, bool) \
                or not isinstance(daily_budget, int) or daily_budget < 1:
            raise ValueError("daily_budget must be an integer >= 1")
        cooldown = self.budget.cooldown_seconds \
            if cooldown_seconds is None else float(cooldown_seconds)
        if not math.isfinite(cooldown) or cooldown < 0:
            raise ValueError("cooldown_seconds must be >= 0")
        try:
            payload_json = json.dumps(payload or {}, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"payload is not JSON-serializable: {exc}")
        ts = self._now(now)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO autonomy_goals(title, priority, handler, "
                "capability, payload_json, interval_seconds, "
                "cooldown_seconds, daily_budget, next_due_at, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (str(title).strip(), int(priority), str(handler or ""),
                 str(capability or ""), payload_json,
                 None if interval_seconds is None
                 else float(interval_seconds), cooldown, daily_budget,
                 ts if first_due_at is None else float(first_due_at),
                 ts, ts))
            goal_id = cur.lastrowid
        return self.get_goal(goal_id)

    @staticmethod
    def _goal_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "title": row["title"],
            "status": row["status"], "priority": row["priority"],
            "handler": row["handler"], "capability": row["capability"],
            "payload": json.loads(row["payload_json"]),
            "interval_seconds": row["interval_seconds"],
            "cooldown_seconds": row["cooldown_seconds"],
            "daily_budget": row["daily_budget"],
            "next_due_at": row["next_due_at"],
            "last_run_at": row["last_run_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_goal(self, goal_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM autonomy_goals WHERE id=?",
                (int(goal_id),)).fetchone()
        return self._goal_dict(row) if row else None

    def list_goals(self, status: str | None = None) -> list[dict]:
        if status is not None and status not in GOAL_STATUSES:
            raise ValueError(f"unknown goal status {status!r}")
        query, args = "SELECT * FROM autonomy_goals", ()
        if status is not None:
            query, args = query + " WHERE status=?", (status,)
        query += " ORDER BY priority DESC, next_due_at, id"
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
        return [self._goal_dict(r) for r in rows]

    def set_goal_status(self, goal_id: int, status: str,
                        *, now: float | None = None) -> dict:
        if status not in GOAL_STATUSES:
            raise ValueError(f"unknown goal status {status!r}")
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE autonomy_goals SET status=?, updated_at=? "
                "WHERE id=?", (status, self._now(now), int(goal_id)))
            if cur.rowcount == 0:
                raise KeyError(f"no goal with id {goal_id}")
        return self.get_goal(goal_id)

    def due_goals(self, now: float | None = None) -> list[dict]:
        ts = self._now(now)
        return [g for g in self.list_goals(status="active")
                if g["next_due_at"] <= ts
                and (g["last_run_at"] is None
                     or ts - g["last_run_at"] >= g["cooldown_seconds"])]

    # -- initiatives / decisions (read side) --------------------
    @staticmethod
    def _initiative_dict(row: sqlite3.Row) -> dict:
        return {
            "fingerprint": row["fingerprint"], "kind": row["kind"],
            "title": row["title"], "source": row["source"],
            "goal_id": row["goal_id"],
            "payload": json.loads(row["payload_json"]),
            "status": row["status"], "score": row["score"],
            "confidence": row["confidence"], "attempts": row["attempts"],
            "total_runs": row["total_runs"],
            "successes": row["successes"],
            "next_eligible_at": row["next_eligible_at"],
            "last_reason": row["last_reason"],
            "last_outcome": (json.loads(row["last_outcome_json"])
                             if row["last_outcome_json"] else None),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_initiative(self, fingerprint: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM autonomy_initiatives WHERE fingerprint=?",
                (str(fingerprint),)).fetchone()
        return self._initiative_dict(row) if row else None

    def list_initiatives(self, status: str | None = None,
                         limit: int = 100) -> list[dict]:
        if status is not None and status not in INITIATIVE_STATUSES:
            raise ValueError(f"unknown initiative status {status!r}")
        query, args = "SELECT * FROM autonomy_initiatives", ()
        if status is not None:
            query, args = query + " WHERE status=?", (status,)
        query += " ORDER BY score DESC, updated_at DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(
                query, args + (max(1, int(limit)),)).fetchall()
        return [self._initiative_dict(r) for r in rows]

    def list_decisions(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM autonomy_decisions ORDER BY id DESC "
                "LIMIT ?", (max(1, int(limit)),)).fetchall()
        return [{
            "id": r["id"], "cycle_id": r["cycle_id"],
            "fingerprint": r["fingerprint"], "decision": r["decision"],
            "confidence": r["confidence"], "rationale": r["rationale"],
            "alternatives": json.loads(r["alternatives_json"]),
            "outcome": r["outcome"],
            "temporal_decision_id": r["temporal_decision_id"],
            "created_at": r["created_at"],
        } for r in rows]

    def calibration(self) -> dict:
        """Brier score over executed decisions with known outcomes."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT confidence, outcome FROM autonomy_decisions "
                "WHERE outcome IN ('success', 'failure')").fetchall()
        if not rows:
            return {"samples": 0, "brier": None,
                    "note": "no executed decisions yet; calibration "
                            "unknown, not assumed good"}
        brier = sum((r["confidence"]
                     - (1.0 if r["outcome"] == "success" else 0.0)) ** 2
                    for r in rows) / len(rows)
        return {"samples": len(rows), "brier": round(brier, 4),
                "note": "lower is better; 0.25 = coin-flip confidence"}

    def budget_used(self, now: float | None = None,
                    scope: str = "global") -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT used FROM autonomy_budget WHERE day=? AND scope=?",
                (self._day(self._now(now)), scope)).fetchone()
        return int(row["used"]) if row else 0

    def _spend_budget(self, now: float, goal_id: int | None) -> None:
        day = self._day(now)
        scopes = ["global"] + ([f"goal:{goal_id}"] if goal_id else [])
        with self._lock, self._conn:
            for scope in scopes:
                self._conn.execute(
                    "INSERT INTO autonomy_budget(day, scope, used) "
                    "VALUES(?,?,1) ON CONFLICT(day, scope) DO UPDATE "
                    "SET used=used+1", (day, scope))

    def status(self, now: float | None = None) -> dict:
        ts = self._now(now)
        with self._lock:
            cycles = self._conn.execute(
                "SELECT COUNT(*) AS n FROM autonomy_cycles").fetchone()["n"]
        return {
            "goals": {s: len(self.list_goals(s)) for s in GOAL_STATUSES},
            "due_goals": len(self.due_goals(ts)),
            "initiatives": {s: len(self.list_initiatives(s, limit=1000))
                            for s in INITIATIVE_STATUSES},
            "cycles_run": int(cycles),
            "budget_today": {"used": self.budget_used(ts),
                             "daily_max": self.budget.daily_max_actions},
            "calibration": self.calibration(),
            "kill_switch": bool(getattr(self.runtime, "kill_switch_on",
                                        False)),
            "recovered_on_start": self.recovered_initiatives,
            "note": "scheduler + bookkeeping over local state; no "
                    "consciousness claim",
        }

    # -- recovery --------------------
    def _recover_running(self) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE autonomy_initiatives SET status='pending', "
                "last_reason='recovered after crash/interruption', "
                "updated_at=? WHERE status='running'", (self._now(),))
            return cur.rowcount

    def recover(self, now: float | None = None) -> dict:
        """Startup recovery across runtime jobs, initiatives, tasks.

        Stale ``in_progress`` temporal tasks return to ``pending``
        (their details are preserved); nothing is marked done.
        """
        ts = self._now(now)
        runtime_recovered = 0
        if self.runtime is not None:
            try:
                runtime_recovered = int(self.runtime.recover())
            except Exception:
                runtime_recovered = 0
        initiatives = self._recover_running()
        tasks = []
        for task in self.temporal.list_tasks(status="in_progress"):
            if ts - task["updated_at"] >= self.budget.stale_task_seconds:
                self.temporal.update_task_status(task["id"], "pending")
                tasks.append(task["id"])
        return {"runtime_jobs": runtime_recovered,
                "initiatives": initiatives,
                "stale_tasks_reset": tasks}

    # -- observe --------------------
    def observe(self, *, opportunities: list[dict] | None = None,
                evidence: dict | None = None,
                now: float | None = None) -> dict:
        ts = self._now(now)
        resumed = self.temporal.resume()
        conflicts = self.beliefs.conflicts()
        stale = self.beliefs.stale_beliefs(self.budget.stale_belief_days,
                                           now=ts)
        skills: list[str] = []
        if self.skill_factory is not None:
            try:
                skills = list(self.skill_factory.list_skills())
            except Exception:
                skills = []
        runtime_status = None
        if self.runtime is not None:
            try:
                runtime_status = self.runtime.status(now=ts)
            except Exception as exc:  # report, don't crash the cycle
                runtime_status = {"error": f"{type(exc).__name__}: {exc}"}
        return {
            "at": ts,
            "open_tasks": resumed["open_tasks"][:50],
            "active_decisions": resumed["active_decisions"],
            "context_keys": sorted(resumed["context"]),
            "belief_conflicts": conflicts[:20],
            "stale_beliefs": [
                {**b.to_dict(),
                 "effective_confidence":
                     self.beliefs.effective_confidence(b, now=ts)}
                for b in stale[:20]],
            "capabilities": [c.to_dict()
                             for c in self.self_model.capabilities()],
            "limits": self.self_model.limits(),
            "known_skills": skills,
            "runtime": runtime_status,
            "kill_switch": bool(getattr(self.runtime, "kill_switch_on",
                                        False)),
            "due_goals": self.due_goals(ts),
            "opportunities_supplied": len(opportunities or []),
            "evidence_supplied": sorted((evidence or {}).keys()),
        }

    # -- review: observations -> initiatives --------------------
    def _past_rate(self, fingerprint: str) -> float | None:
        row = self.get_initiative(fingerprint)
        if not row or row["total_runs"] == 0:
            return None
        return row["successes"] / row["total_runs"]

    def _confidence(self, fingerprint: str, base: float) -> float:
        past = self._past_rate(fingerprint)
        if past is None:
            return _clamp_confidence(base)
        # Blend source evidence with this initiative's track record.
        return _clamp_confidence(0.6 * base + 0.4 * past)

    def _candidate(self, kind: str, key: str, title: str, source: str,
                   urgency: float, base_confidence: float,
                   payload: dict | None = None,
                   goal_id: int | None = None,
                   cooldown: float | None = None) -> dict:
        fingerprint = _fingerprint(kind, key)
        confidence = self._confidence(fingerprint, base_confidence)
        existing = self.get_initiative(fingerprint)
        attempts = existing["attempts"] if existing else 0
        score = round(urgency + confidence * 20 - attempts * 10, 2)
        return {
            "fingerprint": fingerprint, "kind": kind, "title": title,
            "source": source, "goal_id": goal_id,
            "payload": payload or {}, "score": score,
            "confidence": confidence,
            "cooldown_seconds": (self.budget.cooldown_seconds
                                 if cooldown is None else float(cooldown)),
        }

    def review(self, observation: dict, *,
               opportunities: list[dict] | None = None,
               evidence: dict | None = None,
               now: float | None = None) -> list[dict]:
        ts = self._now(now)
        candidates: list[dict] = []

        for goal in observation["due_goals"]:
            payload = dict(goal["payload"])
            payload.setdefault("handler", goal["handler"])
            if goal["capability"]:
                payload["capability"] = goal["capability"]
            overdue_h = max(0.0, (ts - goal["next_due_at"]) / 3600.0)
            candidates.append(self._candidate(
                "goal", str(goal["id"]), goal["title"], "goal_schedule",
                urgency=50 + goal["priority"] * 5 + min(20.0, overdue_h),
                base_confidence=0.7, payload=payload, goal_id=goal["id"],
                cooldown=goal["cooldown_seconds"]))

        for task in observation["open_tasks"]:
            age = ts - task["updated_at"]
            details = task.get("details") or {}
            if task["status"] == "in_progress" \
                    and age >= self.budget.stale_task_seconds:
                candidates.append(self._candidate(
                    "task_recovery", str(task["id"]),
                    f"Recover stale in-progress task: {task['title']}",
                    "temporal_tasks", urgency=80,
                    base_confidence=0.85,
                    payload={"task_id": task["id"]}))
            elif task["status"] == "blocked":
                candidates.append(self._candidate(
                    "task_followup", str(task["id"]),
                    f"Review blocked task: {task['title']}",
                    "temporal_tasks", urgency=60, base_confidence=0.5,
                    payload={"task_id": task["id"],
                             "handler": details.get("handler", "")},
                    cooldown=86400.0))
            elif task["status"] == "pending" and (
                    task["priority"] > 0
                    or age >= self.budget.stale_task_seconds):
                candidates.append(self._candidate(
                    "task_followup", str(task["id"]),
                    f"Follow up pending task: {task['title']}",
                    "temporal_tasks",
                    urgency=45 + task["priority"] * 5,
                    base_confidence=0.6,
                    payload={"task_id": task["id"],
                             "handler": details.get("handler", "")},
                    cooldown=86400.0))

        for conflict in observation["belief_conflicts"]:
            subject = conflict.get("subject", "")
            candidates.append(self._candidate(
                "belief_conflict", str(subject),
                f"Resolve conflicting beliefs about: {subject}",
                "belief_lineage", urgency=65, base_confidence=0.55,
                payload={"conflict": conflict}, cooldown=86400.0))
        for belief in observation["stale_beliefs"]:
            candidates.append(self._candidate(
                "stale_belief", str(belief["id"]),
                f"Refresh stale belief: {belief['subject']}",
                "belief_lineage", urgency=35,
                base_confidence=max(
                    0.1, 1.0 - belief.get("effective_confidence", 0.5)),
                payload={"belief": belief}, cooldown=86400.0))

        if evidence:
            assessed = self.assessment.assess(evidence)
            for weakness in assessed.weaknesses:
                candidates.append(self._candidate(
                    "weakness", weakness["category"],
                    f"Improve measured weakness: {weakness['category']} "
                    f"({weakness['score']:.2f})",
                    "self_assessment",
                    urgency=55 + weakness["gap"] * 40,
                    base_confidence=0.65,
                    payload={"category": weakness["category"],
                             "score": weakness["score"],
                             "evidence": evidence},
                    cooldown=86400.0))
            if not assessed.weaknesses and assessed.overall is not None:
                candidates.append(self._candidate(
                    "self_eval", "evidence", "Record self-evaluation",
                    "self_assessment", urgency=20, base_confidence=0.8,
                    payload={"evidence": evidence}, cooldown=86400.0))

        for opportunity in (opportunities or [])[:20]:
            if not isinstance(opportunity, dict):
                continue
            name = str(opportunity.get("name") or "").strip()
            if not name:
                continue
            scored = self.radar.score(opportunity)
            if "error" in scored:
                continue
            candidates.append(self._candidate(
                "opportunity", name,
                f"Review opportunity: {name}", "opportunity_radar",
                urgency=30 + scored["score"] * 0.4,
                base_confidence=0.3 + scored["score"] / 200.0,
                payload={"opportunity": opportunity, "radar": scored},
                cooldown=86400.0))

        # Dedupe by fingerprint, keep the highest score, rank.
        by_fp: dict[str, dict] = {}
        for cand in candidates:
            old = by_fp.get(cand["fingerprint"])
            if old is None or cand["score"] > old["score"]:
                by_fp[cand["fingerprint"]] = cand
        ranked = sorted(by_fp.values(),
                        key=lambda c: (-c["score"], c["fingerprint"]))
        return ranked[:50]

    def _upsert_initiative(self, cand: dict, now: float) -> dict:
        existing = self.get_initiative(cand["fingerprint"])
        with self._lock, self._conn:
            if existing is None:
                self._conn.execute(
                    "INSERT INTO autonomy_initiatives(fingerprint, kind, "
                    "title, source, goal_id, payload_json, score, "
                    "confidence, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (cand["fingerprint"], cand["kind"], cand["title"],
                     cand["source"], cand["goal_id"],
                     json.dumps(cand["payload"], ensure_ascii=False,
                                default=str),
                     cand["score"], cand["confidence"], now, now))
            else:
                # A finished/waiting initiative whose cooldown passed
                # becomes eligible again; attempts (consecutive
                # failures) survive until a success resets them.
                status = existing["status"]
                if status in ("done", "awaiting_approval", "blocked") \
                        and now >= existing["next_eligible_at"] \
                        and existing["attempts"] < self.budget.max_attempts:
                    status = "pending"
                self._conn.execute(
                    "UPDATE autonomy_initiatives SET title=?, source=?, "
                    "goal_id=?, payload_json=?, score=?, confidence=?, "
                    "status=?, updated_at=? WHERE fingerprint=?",
                    (cand["title"], cand["source"], cand["goal_id"],
                     json.dumps(cand["payload"], ensure_ascii=False,
                                default=str),
                     cand["score"], cand["confidence"], status, now,
                     cand["fingerprint"]))
        return self.get_initiative(cand["fingerprint"])

    # -- plan --------------------
    def _record_decision(self, cycle_id: int | None, cand: dict,
                         decision: str, rationale: str,
                         alternatives: list[str], now: float) -> int:
        temporal_id = None
        try:
            record = self.temporal.record_decision(
                f"autonomy {decision}: {cand['title']}"[:200], rationale,
                context={"fingerprint": cand["fingerprint"],
                         "kind": cand["kind"],
                         "confidence": cand["confidence"],
                         "decision": decision,
                         "alternatives": alternatives})
            temporal_id = record["id"]
        except Exception:
            temporal_id = None  # own table below is still the record
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO autonomy_decisions(cycle_id, fingerprint, "
                "decision, confidence, rationale, alternatives_json, "
                "temporal_decision_id, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (cycle_id, cand["fingerprint"], decision,
                 cand["confidence"], rationale,
                 json.dumps(alternatives, ensure_ascii=False),
                 temporal_id, now))
            return int(cur.lastrowid)

    def plan(self, candidates: list[dict], *, cycle_id: int | None = None,
             approved: set[str] | None = None,
             now: float | None = None) -> dict:
        """Select within budgets/cooldowns; gate external acts.

        Returns {selected, deferred, gated, blocked} — every candidate
        lands in exactly one bucket with a recorded decision.
        """
        ts = self._now(now)
        approved = approved or set()
        selected, deferred, gated, blocked = [], [], [], []
        daily_left = self.budget.daily_max_actions - self.budget_used(ts)
        per_goal_used: dict[int, int] = {}
        titles = [c["title"] for c in candidates]

        for cand in candidates:
            stored = self._upsert_initiative(cand, ts)
            cand = {**cand, "stored_status": stored["status"],
                    "attempts": stored["attempts"],
                    "next_eligible_at": stored["next_eligible_at"]}
            alternatives = [t for t in titles if t != cand["title"]][:3]
            payload = cand["payload"]

            def decide(bucket, decision, rationale, extra=None):
                cand["decision_id"] = self._record_decision(
                    cycle_id, cand, decision, rationale, alternatives, ts)
                cand["rationale"] = rationale
                if extra:
                    cand.update(extra)
                bucket.append(cand)

            if ts < stored["next_eligible_at"]:
                decide(deferred, "deferred",
                       f"cooldown until {stored['next_eligible_at']:.0f} "
                       f"({stored['last_reason'] or 'recently handled'})")
                continue
            if stored["status"] == "blocked" \
                    and stored["attempts"] >= self.budget.max_attempts:
                decide(blocked, "blocked",
                       f"failed {stored['attempts']} times consecutively; "
                       "escalated, not retried silently")
                continue
            if classify_external(cand["title"], payload) \
                    and cand["fingerprint"] not in approved:
                kind = next((k for pattern, k in _APPROVAL_KIND
                             if pattern.search(cand["title"])), "money")
                request = approval_request(
                    kind, cand["title"],
                    amount=(float(payload["amount"])
                            if isinstance(payload.get("amount"),
                                          (int, float))
                            and not isinstance(payload.get("amount"), bool)
                            and payload["amount"] >= 0 else None),
                    ref=cand["fingerprint"])
                self._set_initiative(cand["fingerprint"],
                                     status="awaiting_approval",
                                     next_eligible_at=ts
                                     + cand["cooldown_seconds"],
                                     reason="external act: owner approval "
                                            "required", now=ts)
                decide(gated, "awaiting_approval",
                       "external act; prepared as approval request, "
                       "not executed", {"approval_request": request})
                continue
            capability = str(payload.get("capability") or "")
            if capability:
                can, why = self.self_model.can_do(capability)
                if not can:
                    analysis = self._skill_gap(capability)
                    self._set_initiative(
                        cand["fingerprint"], status="blocked",
                        next_eligible_at=ts + cand["cooldown_seconds"],
                        reason=f"capability not confirmed: {why}", now=ts)
                    decide(blocked, "blocked",
                           f"self-model cannot confirm {capability!r}: "
                           f"{why}; skill-gap analysis recorded, nothing "
                           "executed", {"skill_gap": analysis})
                    continue
            goal_id = cand["goal_id"]
            if goal_id is not None:
                goal = self.get_goal(goal_id)
                used = self.budget_used(ts, f"goal:{goal_id}") \
                    + per_goal_used.get(goal_id, 0)
                if goal and used >= goal["daily_budget"]:
                    decide(deferred, "deferred",
                           f"goal daily budget {goal['daily_budget']} "
                           "already used")
                    continue
            if len(selected) >= self.budget.max_actions:
                decide(deferred, "deferred",
                       f"cycle action budget {self.budget.max_actions} "
                       "reached; higher-ranked initiatives first")
                continue
            if daily_left <= 0:
                decide(deferred, "deferred",
                       f"daily action budget "
                       f"{self.budget.daily_max_actions} exhausted")
                continue
            daily_left -= 1
            if goal_id is not None:
                per_goal_used[goal_id] = per_goal_used.get(goal_id, 0) + 1
            decide(selected, "execute",
                   f"ranked by score {cand['score']} within budgets "
                   f"and cooldowns; confidence {cand['confidence']}")
        return {"selected": selected, "deferred": deferred,
                "gated": gated, "blocked": blocked}

    def _set_initiative(self, fingerprint: str, *, status: str,
                        next_eligible_at: float, reason: str,
                        now: float, outcome: dict | None = None,
                        attempts: int | None = None,
                        count_run: bool = False,
                        count_success: bool = False) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE autonomy_initiatives SET status=?, "
                "next_eligible_at=?, last_reason=?, "
                "last_outcome_json=COALESCE(?, last_outcome_json), "
                "attempts=COALESCE(?, attempts), "
                "total_runs=total_runs+?, successes=successes+?, "
                "updated_at=? WHERE fingerprint=?",
                (status, next_eligible_at, reason,
                 json.dumps(outcome, ensure_ascii=False, default=str)
                 if outcome is not None else None,
                 attempts, 1 if count_run else 0,
                 1 if count_success else 0, now, fingerprint))

    def _skill_gap(self, capability: str) -> dict:
        try:
            if self.skill_factory is not None:
                return self.skill_factory.analyze_need(capability)
            return _factory_analyze_need(capability, [])
        except Exception as exc:
            return {"capability": capability,
                    "error": f"{type(exc).__name__}: {exc}",
                    "note": "gap analysis failed; capability remains "
                            "unconfirmed, nothing built or activated"}

    # -- execute --------------------
    def _builtin(self, cand: dict, inputs: dict) -> dict:
        kind, payload = cand["kind"], cand["payload"]
        handler_name = str(payload.get("handler") or "")

        if handler_name and handler_name in self._handlers:
            return self._normalize(self._handlers[handler_name](cand))
        if kind in self._handlers:
            return self._normalize(self._handlers[kind](cand))

        if kind == "task_recovery":
            task = self.temporal.get_task(payload["task_id"])
            if task is None:
                return {"ok": False, "error": "task no longer exists"}
            if task["status"] == "in_progress":
                self.temporal.update_task_status(task["id"], "pending")
            return {"ok": True,
                    "output": f"task {task['id']} reset to pending "
                              "for re-planning; not marked done",
                    "task_id": task["id"]}
        if kind == "task_followup":
            task = self.temporal.get_task(payload["task_id"])
            if task is None:
                return {"ok": False, "error": "task no longer exists"}
            if task["status"] == "blocked":
                return {"ok": False, "status": "blocked",
                        "error": "task is blocked; needs owner input "
                                 "or unblocking, not silent retry",
                        "task_id": task["id"]}
            plan = ReasoningEngine().decompose(task["title"]).to_dict()
            return {"ok": True,
                    "output": f"planned {plan['total_steps']} steps for "
                              f"task {task['id']}; execution of its "
                              "steps stays with the reasoning engine/"
                              "owner, task not marked done",
                    "task_id": task["id"], "plan": plan}
        if kind == "belief_conflict":
            return {"ok": False, "status": "awaiting_approval",
                    "error": "conflicting beliefs need an owner/source "
                             "decision; EVE does not silently merge them",
                    "conflict": payload.get("conflict")}
        if kind == "stale_belief":
            belief = payload.get("belief") or {}
            marker = f"autonomy-refresh:{belief.get('id')}"
            for task in self.temporal.open_tasks():
                if (task.get("details") or {}).get("marker") == marker:
                    return {"ok": True,
                            "output": f"refresh task {task['id']} "
                                      "already open",
                            "task_id": task["id"]}
            task = self.temporal.add_task(
                f"Refresh stale belief: {belief.get('subject', '')}",
                priority=1,
                details={"marker": marker, "belief_id": belief.get("id"),
                         "source": belief.get("source")})
            return {"ok": True,
                    "output": f"created refresh task {task['id']}; the "
                              "belief itself is unchanged until a "
                              "fresh source arrives",
                    "task_id": task["id"]}
        if kind in ("weakness", "skill_gap"):
            category = payload.get("category") or payload.get(
                "capability") or cand["title"]
            analysis = self._skill_gap(str(category))
            return {"ok": "error" not in analysis,
                    "output": f"skill-gap analysis for {category!r} "
                              "recorded; building/activating anything "
                              "needs the skill-factory approval path",
                    "skill_gap": analysis}
        if kind == "opportunity":
            opportunity = payload.get("opportunity") or {}
            scored = self.radar.score(opportunity)
            result = {"ok": "error" not in scored,
                      "output": f"opportunity scored "
                                f"{scored.get('score')}/100 from supplied "
                                "data; no spend, no guarantee",
                      "radar": scored}
            scenario = opportunity.get("scenario") \
                or inputs.get("scenarios", {}).get(
                    opportunity.get("name"))
            if isinstance(scenario, dict):
                simulation = self.twin.simulate(scenario)
                result["digital_twin"] = simulation
                if "error" not in simulation:
                    result["output"] += (
                        f"; twin profit probability "
                        f"{simulation['probability_profit']:.0%} "
                        "(simulation, not a promise)")
            return result
        if kind == "self_eval" or handler_name == "self_eval":
            evidence = payload.get("evidence") or inputs.get("evidence")
            assessed = self.assessment.assess(evidence)
            return {"ok": True, "output": assessed.verdict,
                    "assessment": assessed.to_dict()}
        if kind == "goal":
            if handler_name:
                return {"ok": False, "status": "blocked",
                        "error": f"no handler registered for "
                                 f"{handler_name!r}; goal not faked done"}
            return {"ok": False, "status": "blocked",
                    "error": "goal has no registered handler; EVE "
                             "records the gap instead of pretending "
                             "to execute it"}
        return {"ok": False, "status": "blocked",
                "error": f"no executor for initiative kind {kind!r}"}

    @staticmethod
    def _normalize(result) -> dict:
        if isinstance(result, dict):
            out = dict(result)
            if "ok" not in out:
                out["ok"] = out.get("status") not in (
                    "blocked", "awaiting_approval", "failed", "error")
            return out
        if isinstance(result, bool):
            return {"ok": result, "output": "handler returned "
                                            f"{result}"}
        text = str(result or "").strip()
        return {"ok": bool(text), "output": text[:2000],
                **({} if text else {"error": "empty handler result"})}

    def execute(self, selected: list[dict], *, inputs: dict,
                now: float | None = None) -> list[dict]:
        ts = self._now(now)
        started_wall, started_mono = ts, time.monotonic()
        outcomes = []
        for cand in selected:
            elapsed = max(self._now() - started_wall,
                          time.monotonic() - started_mono)
            if elapsed > self.budget.max_seconds:
                outcomes.append({**cand, "outcome": "deferred",
                                 "result": {"ok": False,
                                            "error": "cycle time budget "
                                                     "exhausted"}})
                self._set_initiative(
                    cand["fingerprint"], status="pending",
                    next_eligible_at=ts + min(cand["cooldown_seconds"], 300.0),
                    reason="cycle time budget exhausted", now=ts)
                continue
            self._set_initiative(cand["fingerprint"], status="running",
                                 next_eligible_at=ts,
                                 reason="executing", now=ts)
            try:
                result = self._builtin(cand, inputs)
            except Exception as exc:  # handler failure, not cycle death
                result = {"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}
            result = self._normalize(result)
            # Only real executions consume the daily/per-goal budget.
            self._spend_budget(ts, cand["goal_id"])
            if result.get("ok"):
                outcome = "success"
                self._set_initiative(
                    cand["fingerprint"], status="done",
                    next_eligible_at=ts + cand["cooldown_seconds"],
                    reason="completed", now=ts, outcome=result,
                    attempts=0, count_run=True, count_success=True)
            elif result.get("status") in ("blocked",
                                          "awaiting_approval"):
                outcome = result["status"]
                self._set_initiative(
                    cand["fingerprint"], status=outcome,
                    next_eligible_at=ts + cand["cooldown_seconds"],
                    reason=str(result.get("error") or outcome)[:300],
                    now=ts, outcome=result, count_run=True)
            else:
                outcome = "failure"
                attempts = cand.get("attempts", 0) + 1
                if attempts >= self.budget.max_attempts:
                    status, next_at = "blocked", ts + 86400.0
                    self._escalate(cand, result)
                else:
                    status = "pending"
                    backoff = min(
                        86400.0,
                        self.budget.failure_cooldown_base
                        * 2 ** (attempts - 1))
                    next_at = ts + backoff
                self._set_initiative(
                    cand["fingerprint"], status=status,
                    next_eligible_at=next_at,
                    reason=str(result.get("error") or "failed")[:300],
                    now=ts, outcome=result, attempts=attempts,
                    count_run=True)
            if cand.get("decision_id"):
                with self._lock, self._conn:
                    self._conn.execute(
                        "UPDATE autonomy_decisions SET outcome=? "
                        "WHERE id=?", (outcome, cand["decision_id"]))
            if cand["goal_id"] is not None:
                self._advance_goal(cand, outcome, ts)
            outcomes.append({**cand, "outcome": outcome,
                             "result": result})
        return outcomes

    def _advance_goal(self, cand: dict, outcome: str, ts: float) -> None:
        goal = self.get_goal(cand["goal_id"])
        if goal is None:
            return
        if outcome == "success":
            if goal["interval_seconds"]:
                status = "active"
                next_due = ts + max(goal["interval_seconds"],
                                    goal["cooldown_seconds"])
            else:
                status, next_due = "done", goal["next_due_at"]
        elif outcome in ("blocked", "awaiting_approval"):
            status = "active"
            next_due = ts + max(goal["cooldown_seconds"], 3600.0)
        else:  # failure: retry after initiative backoff, goal stays
            status, next_due = "active", goal["next_due_at"]
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE autonomy_goals SET status=?, next_due_at=?, "
                "last_run_at=?, updated_at=? WHERE id=?",
                (status, next_due, ts, ts, goal["id"]))

    def _escalate(self, cand: dict, result: dict) -> None:
        marker = f"autonomy-escalation:{cand['fingerprint']}"
        for task in self.temporal.open_tasks():
            if (task.get("details") or {}).get("marker") == marker:
                return
        self.temporal.add_task(
            f"Autonomy escalation: {cand['title']} failed "
            f"{self.budget.max_attempts} times",
            priority=5,
            details={"marker": marker,
                     "fingerprint": cand["fingerprint"],
                     "last_error": str(result.get("error") or "")[:300]})

    # -- evaluate / learn --------------------
    def evaluate(self, outcomes: list[dict], *,
                 evidence: dict | None = None) -> dict:
        executed = [o for o in outcomes
                    if o["outcome"] in ("success", "failure")]
        successes = sum(1 for o in executed if o["outcome"] == "success")
        merged = dict(evidence or {})
        if executed:
            merged["autonomy_cycle"] = {"passed": successes,
                                        "total": len(executed)}
        assessed = self.assessment.assess(merged or None)
        brier = None
        if executed:
            brier = round(sum(
                (o["confidence"]
                 - (1.0 if o["outcome"] == "success" else 0.0)) ** 2
                for o in executed) / len(executed), 4)
        return {
            "executed": len(executed), "successes": successes,
            "failures": len(executed) - successes,
            "blocked_or_gated": len(outcomes) - len(executed),
            "success_rate": (round(successes / len(executed), 4)
                             if executed else None),
            "cycle_brier": brier,
            "calibration_all_time": self.calibration(),
            "self_assessment": assessed.to_dict(),
        }

    def learn(self, outcomes: list[dict], evaluation: dict,
              *, now: float | None = None) -> dict:
        ts = self._now(now)
        learned = []
        for outcome in outcomes:
            subject = f"autonomy:{outcome['fingerprint']}"
            statement = (
                f"Last {outcome['kind']} initiative "
                f"({outcome['title'][:120]}) outcome: "
                f"{outcome['outcome']} at {ts:.0f}")
            active = self.beliefs.query(subject=subject)
            if active:
                belief = self.beliefs.supersede(
                    active[0].id, statement, "autonomy_cycle", 0.8)
            else:
                belief = self.beliefs.add_belief(
                    subject, statement, "autonomy_cycle", 0.8,
                    tags=("autonomy", outcome["kind"]))
            learned.append({"fingerprint": outcome["fingerprint"],
                            "belief_id": belief.id,
                            "outcome": outcome["outcome"]})
        self.temporal.set_context("autonomy:last_cycle", {
            "at": ts, "evaluation": evaluation,
            "outcomes": [{"fingerprint": o["fingerprint"],
                          "outcome": o["outcome"]} for o in outcomes]})
        return {"beliefs_updated": learned,
                "context_key": "autonomy:last_cycle"}

    # -- the cycle --------------------
    def run_cycle(self, *, opportunities: list[dict] | None = None,
                  scenarios: dict | None = None,
                  evidence: dict | None = None,
                  approved: set[str] | list[str] | None = None,
                  now: float | None = None) -> dict:
        ts = self._now(now)
        inputs = {"opportunities": opportunities or [],
                  "scenarios": scenarios or {}, "evidence": evidence}
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO autonomy_cycles(started_at) VALUES(?)", (ts,))
            cycle_id = int(cur.lastrowid)
        phases: dict[str, object] = {}
        try:
            observation = self.observe(opportunities=opportunities,
                                       evidence=evidence, now=ts)
            phases["observe"] = {
                "open_tasks": len(observation["open_tasks"]),
                "belief_conflicts": len(observation["belief_conflicts"]),
                "stale_beliefs": len(observation["stale_beliefs"]),
                "due_goals": len(observation["due_goals"]),
                "known_skills": observation["known_skills"],
                "kill_switch": observation["kill_switch"],
                "opportunities_supplied":
                    observation["opportunities_supplied"],
                "evidence_supplied": observation["evidence_supplied"],
            }
            if observation["kill_switch"]:
                for phase in PHASES[1:]:
                    phases[phase] = {"skipped": "kill switch is on; "
                                                "owner stopped work"}
                summary = {"status": "stopped_kill_switch",
                           "executed": 0}
                return self._finish_cycle(cycle_id, ts, phases, summary)

            candidates = self.review(observation,
                                     opportunities=opportunities,
                                     evidence=evidence, now=ts)
            phases["review"] = {"initiatives": [
                {"fingerprint": c["fingerprint"], "kind": c["kind"],
                 "title": c["title"], "score": c["score"],
                 "confidence": c["confidence"]} for c in candidates]}

            planned = self.plan(candidates, cycle_id=cycle_id,
                                approved=set(approved or []), now=ts)
            phases["plan"] = {
                bucket: [{"fingerprint": c["fingerprint"],
                          "title": c["title"],
                          "confidence": c["confidence"],
                          "rationale": c.get("rationale", "")}
                         for c in planned[bucket]]
                for bucket in ("selected", "deferred", "gated",
                               "blocked")}

            outcomes = self.execute(planned["selected"], inputs=inputs,
                                    now=ts)
            phases["execute"] = {"outcomes": [
                {"fingerprint": o["fingerprint"], "kind": o["kind"],
                 "outcome": o["outcome"],
                 "result": {k: v for k, v in o["result"].items()
                            if k != "plan"}}
                for o in outcomes]}

            evaluation = self.evaluate(outcomes, evidence=evidence)
            phases["evaluate"] = evaluation
            phases["learn"] = self.learn(outcomes, evaluation, now=ts)

            summary = {
                "status": "completed",
                "initiatives_reviewed": len(candidates),
                "executed": evaluation["executed"],
                "successes": evaluation["successes"],
                "failures": evaluation["failures"],
                "deferred": len(planned["deferred"]),
                "awaiting_approval": len(planned["gated"]),
                "blocked": len(planned["blocked"]),
                "approval_requests": [
                    c["approval_request"] for c in planned["gated"]],
                "budget_today": {"used": self.budget_used(ts),
                                 "daily_max":
                                     self.budget.daily_max_actions},
            }
            result = self._finish_cycle(cycle_id, ts, phases, summary)
            result["outcomes"] = outcomes
            result["planned"] = planned
            return result
        except Exception as exc:
            phases.setdefault("error",
                              f"{type(exc).__name__}: {exc}")
            self._finish_cycle(cycle_id, ts, phases,
                               {"status": "failed",
                                "error": phases["error"]})
            raise

    def _finish_cycle(self, cycle_id: int, started: float,
                      phases: dict, summary: dict) -> dict:
        finished = self._now()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE autonomy_cycles SET finished_at=?, status=?, "
                "phases_json=?, summary_json=? WHERE id=?",
                (finished, summary.get("status", "completed"),
                 json.dumps(phases, ensure_ascii=False, default=str),
                 json.dumps(summary, ensure_ascii=False, default=str),
                 cycle_id))
        return {"cycle_id": cycle_id, "started_at": started,
                "finished_at": finished, "phases": phases,
                "summary": summary}

    def get_cycle(self, cycle_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM autonomy_cycles WHERE id=?",
                (int(cycle_id),)).fetchone()
        if row is None:
            return None
        return {"cycle_id": row["id"], "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "status": row["status"],
                "phases": json.loads(row["phases_json"]),
                "summary": json.loads(row["summary_json"])}

    # -- runtime wiring --------------------
    def register_with_runtime(self, runtime=None, *,
                              interval_seconds: float = 3600.0,
                              payload: dict | None = None,
                              now: float | None = None) -> dict:
        """Schedule this cycle on ContinuousRuntime (idempotent).

        The handler payload may carry JSON ``opportunities`` /
        ``evidence`` / ``scenarios`` for each run.  If the kill
        switch is on, scheduling is refused by the runtime and that
        refusal is reported, not bypassed.
        """
        runtime = runtime or self.runtime
        if runtime is None:
            raise ValueError("no ContinuousRuntime supplied")
        self.runtime = runtime

        def handler(job_payload: dict) -> dict:
            result = self.run_cycle(
                opportunities=job_payload.get("opportunities"),
                scenarios=job_payload.get("scenarios"),
                evidence=job_payload.get("evidence"))
            return {"cycle_id": result["cycle_id"],
                    "summary": result["summary"]}

        runtime.register_handler("autonomy_cycle", handler)
        for job in runtime.list_jobs(limit=200):
            if job["name"] == "autonomy_cycle" and job["status"] in (
                    "pending", "running"):
                return {"scheduled": False, "already_scheduled": True,
                        "job": job}
        try:
            job = runtime.schedule("autonomy_cycle", interval_seconds,
                                   payload or {}, now=now)
        except Exception as exc:
            return {"scheduled": False, "already_scheduled": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        return {"scheduled": True, "already_scheduled": False,
                "job": job}


def build_autonomy(data_dir: str | Path = "data", *,
                   budget: CycleBudget | None = None,
                   clock: Callable[[], float] = time.time,
                   schedule_interval_seconds: float | None = 3600.0
                   ) -> AutonomousCycle:
    """Durable wiring: file-backed temporal/belief/runtime/factory.

    Everything lives under ``data_dir`` (local SQLite + skill-factory
    directory).  When ``schedule_interval_seconds`` is given the cycle
    is registered on the continuous runtime (idempotently); pass
    ``None`` to only construct.  Startup recovery runs before any
    scheduling so crashed work is re-queued, never silently dropped.
    """
    from eve.continuous_runtime import ContinuousRuntime
    from eve.skill_factory import SkillFactory

    root = Path(data_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    cycle = AutonomousCycle(
        root / "autonomy.db",
        temporal=TemporalSelf(root / "temporal.db", clock=clock),
        beliefs=BeliefLineage(root / "beliefs.db", clock=clock),
        skill_factory=SkillFactory(root / "skill_factory", clock=clock),
        runtime=ContinuousRuntime(root / "eve-runtime.db",
                                  now_fn=clock),
        budget=budget, clock=clock)
    cycle.recover()
    if schedule_interval_seconds:
        cycle.register_with_runtime(
            interval_seconds=schedule_interval_seconds)
    return cycle


__all__ = ["AutonomousCycle", "CycleBudget", "PHASES", "GOAL_STATUSES",
           "INITIATIVE_STATUSES", "classify_external", "build_autonomy"]

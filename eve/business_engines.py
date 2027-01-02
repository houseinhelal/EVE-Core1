"""Business engines: simulate, score, run, and account — honestly.

Six engines, one rule above all: EVE prepares and computes, the owner
decides. Anything that would move money, publish in the owner's name,
or bind him to a contract is returned as an ``ApprovalRequest``
object with ``executed=False`` — these engines never execute it.

- ``DigitalTwin``      Monte Carlo over a decision/project scenario:
                       probability of profit, downside, assumptions
                       spelled out. A simulation, never a promise.
- ``OpportunityRadar`` scores opportunities from data the owner
                       supplies (or free data he hands over). No
                       scraping, no accounts, no guaranteed income.
- ``BusinessEngine``   the owner's own projects, tasks, and pipeline
                       (SQLite, ``biz_*`` tables).
- ``ClientEngine``     client work, structurally separate from the
                       owner's own business (``client_*`` tables,
                       deliverable checklists). Same database file is
                       fine; the tables and queries never mix.
- ``FinancialEngine``  exact ledger (integer cents, append-only with
                       reversals), budgets/costs/revenue/profit kept
                       strictly per scope: ``own`` vs ``client``.
- ``GrowthEngine``     funnel metrics in, frank diagnosis and
                       prioritised experiments out.

Standard library only, zero budget.
"""

from __future__ import annotations

import math
import random
import sqlite3
import statistics
import threading
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCOPES = ("own", "client")
APPROVAL_KINDS = ("money", "publish", "contract")

NO_GUARANTEE = ("بصراحة: مفيش ضمان ربح. دي أرقام واحتمالات من بيانات "
                "مدخلة، والسوق الحقيقي ممكن يخالفها.")


# ------------------------------------------------------------------
# Approval gate: money / publish / contract are objects, not actions
# ------------------------------------------------------------------

@dataclass(frozen=True)
class ApprovalRequest:
    """A gated action EVE prepared but will never execute itself.

    Frozen, ``executed`` is always ``False``: only the owner can take
    the step, after seeing exactly this description and amount.
    """

    kind: str                       # money | publish | contract
    description: str
    scope: str = "own"              # own | client
    amount: float | None = None
    ref: str = ""                   # e.g. "own:3" / "client:2"
    status: str = "awaiting_approval"
    requires_approval: bool = True
    executed: bool = False

    def __post_init__(self) -> None:
        if self.kind not in APPROVAL_KINDS:
            raise ValueError(f"approval kind must be one of {APPROVAL_KINDS}")
        if self.scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}")
        if not str(self.description).strip():
            raise ValueError("an approval request needs a description")
        if self.amount is not None and (
                isinstance(self.amount, bool)
                or not isinstance(self.amount, (int, float))
                or not math.isfinite(self.amount) or self.amount < 0):
            raise ValueError("amount must be a finite number >= 0")

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "description": self.description,
            "scope": self.scope,
            "amount": self.amount,
            "ref": self.ref,
            "status": self.status,
            "requires_approval": self.requires_approval,
            "executed": self.executed,
            "note": "محتاج موافقتك الصريحة، وEVE مش هتنفذه من نفسها.",
        }


def approval_request(kind: str, description: str, scope: str = "own",
                     amount: float | None = None, ref: str = "") -> dict:
    return ApprovalRequest(kind=kind, description=description,
                           scope=scope, amount=amount, ref=ref).to_dict()


# ------------------------------------------------------------------
# Small shared helpers
# ------------------------------------------------------------------

def _finite_number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value))


def _clean_text(value, field: str, limit: int = 500) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} must not be empty")
    return text[:limit]


def _connect(db_path: str, schema: str) -> sqlite3.Connection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False,
                           timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(schema)
    conn.commit()
    return conn


def _connect_with_recovery(db_path: str, schema: str) -> sqlite3.Connection:
    try:
        return _connect(db_path, schema)
    except sqlite3.DatabaseError:
        if str(db_path) == ":memory:" or not Path(db_path).exists():
            raise
        # Corrupted file: set it aside (never delete), start fresh.
        Path(db_path).rename(
            Path(f"{db_path}.corrupt-{int(time.time())}"))
        return _connect(db_path, schema)


class _Store:
    """SQLite base: one connection, one lock, corrupt-file recovery."""

    _SCHEMA = ""

    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.Lock()
        self._conn = _connect_with_recovery(db_path, self._SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _insert(self, sql: str, params: tuple) -> int:
        cursor = self._conn.execute(sql, params)
        self._conn.commit()
        return int(cursor.lastrowid)


# ------------------------------------------------------------------
# DigitalTwin — Monte Carlo before any decision costs money
# ------------------------------------------------------------------

def _triangular(spec, field: str) -> tuple[float, float, float] | None:
    """Accept {'low','likely','high'} or a (low, likely, high) tuple."""
    if isinstance(spec, dict):
        values = (spec.get("low"), spec.get("likely"), spec.get("high"))
    elif isinstance(spec, (list, tuple)) and len(spec) == 3:
        values = tuple(spec)
    else:
        return None
    if not all(_finite_number(v) for v in values):
        return None
    low, likely, high = (float(v) for v in values)
    if low < 0 or not low <= likely <= high:
        return None
    return low, likely, high


class DigitalTwin:
    """Simulate a decision/project scenario under uncertainty.

    Scenario shape::

        {"name": "...", "months": 6, "upfront_cost": 500,
         "monthly_revenue": {"low": 0, "likely": 800, "high": 2000},
         "monthly_costs":   {"low": 200, "likely": 300, "high": 500},
         "assumptions": ["..."]}          # optional, echoed back

    Each run draws one revenue level and one cost level from the
    triangular ranges (a good/bad project stays roughly good/bad),
    then jitters each month around that level. The upfront cost, if
    any, comes back as an approval-gated spend object — simulating
    never spends.
    """

    def __init__(self, runs: int = 4000, seed: int = 42):
        if not isinstance(runs, int) or isinstance(runs, bool):
            raise ValueError("runs must be an integer")
        # Bounded so a hostile/huge request cannot hang the machine;
        # at least 100 so a probability means anything.
        self.runs = max(100, min(runs, 100_000))
        self.seed = seed

    def simulate(self, scenario: dict) -> dict:
        if not isinstance(scenario, dict):
            return {"error": "السيناريو لازم يبقى بيانات منظمة (dict)."}
        name = str(scenario.get("name") or "").strip()[:200]
        revenue = _triangular(scenario.get("monthly_revenue"),
                               "monthly_revenue")
        costs = _triangular(scenario.get("monthly_costs"),
                             "monthly_costs")
        months = scenario.get("months", 6)
        upfront = scenario.get("upfront_cost", 0.0)
        if not name or revenue is None or costs is None:
            return {"error": "السيناريو ناقص: اسم، وإيراد وتكاليف شهرية "
                             "بصيغة low <= likely <= high وأرقام >= 0."}
        if not isinstance(months, int) or isinstance(months, bool) \
                or not 1 <= months <= 120:
            return {"error": "المدة لازم تبقى بين شهر و120 شهر."}
        if not _finite_number(upfront) or upfront < 0:
            return {"error": "التكلفة الأولية لازم تبقى رقم >= 0."}

        rng = random.Random(self.seed)
        profits = []
        for _ in range(self.runs):
            rev_level = rng.triangular(*revenue)
            cost_level = rng.triangular(*costs)
            total = -float(upfront)
            for _month in range(months):
                total += max(0.0, rev_level * rng.gauss(1.0, 0.15))
                total -= max(0.0, cost_level * rng.gauss(1.0, 0.10))
            profits.append(total)
        profits.sort()
        n = self.runs
        wins = sum(1 for p in profits if p > 0)
        probability = wins / n
        median = statistics.median(profits)
        downside = profits[int(n * 0.10)]     # bad case: 10th percentile
        assumptions = [str(a)[:300] for a in
                       (scenario.get("assumptions") or [])][:20]
        assumptions += [
            f"إيراد شهري بين {revenue[0]:g} و{revenue[2]:g} "
            f"(الأرجح {revenue[1]:g})، وتكاليف شهرية بين "
            f"{costs[0]:g} و{costs[2]:g} (الأرجح {costs[1]:g}).",
            f"المدة {months} شهر وتكلفة أولية {float(upfront):g}.",
            "مستوى المشروع بيتسحب مرة في كل محاكاة والشهور بتتذبذب "
            "حواليه؛ أحداث كبيرة مفاجئة (حظر منصة، مرض، منافس) مش "
            "داخلة في النموذج.",
        ]
        return {
            "name": name,
            "runs": n,
            "months": months,
            "probability_profit": round(probability, 4),
            "probability_loss": round(1 - probability, 4),
            "median_profit": round(median, 2),
            "mean_profit": round(statistics.fmean(profits), 2),
            "downside_p10": round(downside, 2),
            "worst_observed": round(profits[0], 2),
            "upside_p90": round(profits[int(n * 0.90)], 2),
            "break_even_monthly_revenue": round(
                costs[1] + float(upfront) / months, 2),
            "assumptions": assumptions,
            "spend_gate": (
                approval_request(
                    "money",
                    f"صرف التكلفة الأولية لسيناريو «{name}»",
                    amount=float(upfront))
                if upfront > 0 else None),
            "verdict": (
                f"احتمال الربح {probability:.0%} في {n} محاكاة، "
                f"والحالة السيئة (10%) نتيجتها {downside:,.0f}. "
                + ("الأرقام ضدك غالبًا؛ ما تصرفش قبل ما تغير "
                   "الافتراضات أو تصغر التجربة."
                   if probability < 0.4 else
                   "احتمالية معقولة على الورق، والتجربة الصغيرة "
                   "هي الحكم." if probability < 0.75 else
                   "احتمالية قوية على الورق، بس لسه مش وعد.")
            ),
            "note": NO_GUARANTEE,
        }

    def compare(self, scenarios: list[dict]) -> dict:
        """Rank scenarios by profit probability, then median profit."""
        if not isinstance(scenarios, list) or not scenarios:
            return {"error": "لازم سيناريو واحد على الأقل للمقارنة."}
        results = [self.simulate(s) for s in scenarios[:20]]
        valid = [r for r in results if "error" not in r]
        valid.sort(key=lambda r: (-r["probability_profit"],
                                  -r["median_profit"]))
        for rank, result in enumerate(valid, start=1):
            result["rank"] = rank
        note = NO_GUARANTEE
        if len(valid) >= 2 and abs(
                valid[0]["probability_profit"]
                - valid[1]["probability_profit"]) < 0.03:
            note = ("بصراحة: الفرق بين الأول والتاني صغير ومش حاسم؛ "
                    "اختار الأرخص تجربة أو الأقل خسارة في الحالة "
                    "السيئة. " + NO_GUARANTEE)
        return {
            "ranked": valid,
            "invalid": [r for r in results if "error" in r],
            "best": valid[0]["name"] if valid else None,
            "note": note,
        }


# ------------------------------------------------------------------
# OpportunityRadar — score supplied data, promise nothing
# ------------------------------------------------------------------

# field -> (weight, higher_is_better). Scores are 0..10 inputs.
_RADAR_FIELDS = {
    "demand": (25, True),
    "competition": (15, False),
    "margin": (25, True),
    "ease": (15, True),          # execution ease for one person, free tools
    "repeat_buying": (10, True),
    "cost_ease": (10, True),     # 10 = starts at ~zero cost
}


class OpportunityRadar:
    """Rank opportunities from data the owner supplies.

    Inputs are 0..10 judgements/observations (demand, competition,
    margin, ease, repeat_buying, cost_ease). Missing fields default
    to a neutral 5 and are reported, never silently invented as
    good news. No scraping, no accounts, no live market data —
    garbage in, frank garbage out.
    """

    def score(self, opportunity: dict) -> dict:
        if not isinstance(opportunity, dict):
            return {"error": "الفرصة لازم تبقى بيانات منظمة (dict)."}
        name = str(opportunity.get("name") or "").strip()[:200]
        if not name:
            return {"error": "الفرصة محتاجة اسم."}
        startup_cost = opportunity.get("startup_cost", 0.0)
        if not _finite_number(startup_cost) or startup_cost < 0:
            return {"error": "تكلفة البداية لازم تبقى رقم >= 0."}
        parts: dict[str, float] = {}
        missing: list[str] = []
        for field, (weight, higher_better) in _RADAR_FIELDS.items():
            raw = opportunity.get(field)
            if raw is None:
                missing.append(field)
                value = 5.0
            elif not _finite_number(raw):
                return {"error": f"قيمة {field} لازم تبقى رقم بين 0 و10."}
            else:
                value = max(0.0, min(10.0, float(raw)))
            effective = value if higher_better else 10.0 - value
            parts[field] = round(effective / 10.0 * weight, 2)
        total = round(sum(parts.values()), 1)
        weakest = min(parts, key=lambda f: parts[f] / _RADAR_FIELDS[f][0])
        return {
            "name": name,
            "score": total,
            "of": 100,
            "parts": parts,
            "weakest_point": weakest,
            "missing_fields": missing,
            "startup_cost": float(startup_cost),
            "spend_gate": (
                approval_request(
                    "money", f"تكلفة بداية فرصة «{name}»",
                    amount=float(startup_cost))
                if startup_cost > 0 else None),
            "data_source": "supplied_by_owner_or_free_data",
            "guaranteed": False,
            "next_step": (
                "تجربة صغيرة محسوبة بأقل تكلفة ممكنة، وقيس النتيجة "
                "قبل أي توسع." if total >= 50 else
                "ما تصرفش عليها؛ دور على فرصة أقوى أو حسّن أضعف نقطة "
                "ببيانات حقيقية الأول."),
            "verdict": (
                "فرصة قوية على الورق، تستاهل تجربة صغيرة محسوبة."
                if total >= 70 else
                "متوسطة؛ التجربة الصغيرة بس هي اللي تحكم."
                if total >= 50 else
                "بصراحة: فرصة ضعيفة بالأرقام دي، والكسب السريع "
                "منها وهم غالبًا."),
            "note": NO_GUARANTEE,
        }

    def rank(self, opportunities: list[dict]) -> list[dict]:
        if not isinstance(opportunities, list):
            return [{"error": "قائمة الفرص لازم تبقى list."}]
        scored = [self.score(o) for o in opportunities[:100]]
        valid = sorted((s for s in scored if "error" not in s),
                       key=lambda s: -s["score"])
        for rank, item in enumerate(valid, start=1):
            item["rank"] = rank
        return valid + [s for s in scored if "error" in s]


# ------------------------------------------------------------------
# BusinessEngine — the owner's own projects/tasks/pipeline
# ------------------------------------------------------------------

BIZ_STAGES = ("idea", "validating", "building", "launched",
              "growing", "paused", "closed")
_BIZ_TRANSITIONS = {
    "idea": {"validating", "paused", "closed"},
    "validating": {"building", "idea", "paused", "closed"},
    "building": {"launched", "validating", "paused", "closed"},
    "launched": {"growing", "building", "paused", "closed"},
    "growing": {"launched", "paused", "closed"},
    "paused": {"idea", "validating", "building", "launched",
               "growing", "closed"},
    "closed": set(),
}
TASK_STATUSES = ("todo", "doing", "done")


class BusinessEngine(_Store):
    """Own-business projects, tasks, pipeline. Scope is always own."""

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS biz_projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
        stage TEXT NOT NULL DEFAULT 'idea',
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS biz_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES biz_projects(id),
        title TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'todo',
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    """

    def create_project(self, name: str, goal: str = "",
                       stage: str = "idea") -> int:
        if stage not in BIZ_STAGES:
            raise ValueError(f"stage must be one of {BIZ_STAGES}")
        with self._lock:
            return self._insert(
                "INSERT INTO biz_projects (name, goal, stage) "
                "VALUES (?, ?, ?)",
                (_clean_text(name, "project name"),
                 str(goal or "")[:500], stage))

    def project(self, project_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM biz_projects WHERE id = ?",
                (project_id,)).fetchone()
            return self._project_dict(row) if row else None

    def projects(self, stage: str | None = None) -> list[dict]:
        with self._lock:
            if stage is None:
                rows = self._conn.execute(
                    "SELECT * FROM biz_projects ORDER BY id").fetchall()
            else:
                if stage not in BIZ_STAGES:
                    raise ValueError(f"stage must be one of {BIZ_STAGES}")
                rows = self._conn.execute(
                    "SELECT * FROM biz_projects WHERE stage = ? "
                    "ORDER BY id", (stage,)).fetchall()
            return [self._project_dict(r) for r in rows]

    def _project_dict(self, row: sqlite3.Row) -> dict:
        counts = self._conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(status = 'done') AS done FROM biz_tasks "
            "WHERE project_id = ?", (row["id"],)).fetchone()
        total = counts["total"] or 0
        done = counts["done"] or 0
        return {
            "id": row["id"], "ref": f"own:{row['id']}", "scope": "own",
            "name": row["name"], "goal": row["goal"],
            "stage": row["stage"], "created_at": row["created_at"],
            "tasks_total": total, "tasks_done": done,
            "progress_percent": round(done / total * 100, 1)
            if total else 0.0,
        }

    def _require_project(self, project_id: int) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM biz_projects WHERE id = ?",
            (project_id,)).fetchone()
        if row is None:
            raise ValueError(f"no own-business project with id {project_id}")
        return row

    def set_stage(self, project_id: int, stage: str) -> dict:
        if stage not in BIZ_STAGES:
            raise ValueError(f"stage must be one of {BIZ_STAGES}")
        with self._lock:
            current = self._require_project(project_id)["stage"]
            if stage != current and \
                    stage not in _BIZ_TRANSITIONS[current]:
                raise ValueError(
                    f"cannot move a project from {current} to {stage}")
            self._conn.execute(
                "UPDATE biz_projects SET stage = ? WHERE id = ?",
                (stage, project_id))
            self._conn.commit()
            return self._project_dict(self._require_project(project_id))

    def add_task(self, project_id: int, title: str,
                 priority: int = 0) -> int:
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise ValueError("priority must be an integer")
        with self._lock:
            self._require_project(project_id)
            return self._insert(
                "INSERT INTO biz_tasks (project_id, title, priority) "
                "VALUES (?, ?, ?)",
                (project_id, _clean_text(title, "task title"),
                 max(-10, min(10, priority))))

    def set_task_status(self, task_id: int, status: str) -> dict:
        if status not in TASK_STATUSES:
            raise ValueError(f"status must be one of {TASK_STATUSES}")
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE biz_tasks SET status = ? WHERE id = ?",
                (status, task_id))
            self._conn.commit()
            if cursor.rowcount == 0:
                raise ValueError(f"no task with id {task_id}")
            row = self._conn.execute(
                "SELECT * FROM biz_tasks WHERE id = ?",
                (task_id,)).fetchone()
            return dict(row)

    def tasks(self, project_id: int,
              status: str | None = None) -> list[dict]:
        with self._lock:
            self._require_project(project_id)
            if status is None:
                rows = self._conn.execute(
                    "SELECT * FROM biz_tasks WHERE project_id = ? "
                    "ORDER BY priority DESC, id", (project_id,)).fetchall()
            else:
                if status not in TASK_STATUSES:
                    raise ValueError(
                        f"status must be one of {TASK_STATUSES}")
                rows = self._conn.execute(
                    "SELECT * FROM biz_tasks WHERE project_id = ? "
                    "AND status = ? ORDER BY priority DESC, id",
                    (project_id, status)).fetchall()
            return [dict(r) for r in rows]

    def pipeline(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stage, COUNT(*) AS n FROM biz_projects "
                "GROUP BY stage").fetchall()
            by_stage = {stage: 0 for stage in BIZ_STAGES}
            by_stage.update({r["stage"]: r["n"] for r in rows})
            projects = [self._project_dict(r) for r in self._conn.execute(
                "SELECT * FROM biz_projects ORDER BY id").fetchall()]
            return {"scope": "own", "by_stage": by_stage,
                    "total_projects": len(projects),
                    "projects": projects}

    # Gated proposals: prepared objects, never executed, no state change.
    def propose_spend(self, project_id: int, amount: float,
                      description: str) -> dict:
        with self._lock:
            name = self._require_project(project_id)["name"]
        return approval_request(
            "money", f"{_clean_text(description, 'description')} "
                     f"(مشروعك: {name})",
            scope="own", amount=amount, ref=f"own:{project_id}")

    def propose_publish(self, project_id: int,
                        description: str) -> dict:
        with self._lock:
            name = self._require_project(project_id)["name"]
        return approval_request(
            "publish", f"{_clean_text(description, 'description')} "
                       f"(مشروعك: {name})",
            scope="own", ref=f"own:{project_id}")

    def propose_contract(self, project_id: int,
                         description: str) -> dict:
        with self._lock:
            name = self._require_project(project_id)["name"]
        return approval_request(
            "contract", f"{_clean_text(description, 'description')} "
                        f"(مشروعك: {name})",
            scope="own", ref=f"own:{project_id}")


# ------------------------------------------------------------------
# ClientEngine — client work, strictly separate from own business
# ------------------------------------------------------------------

DELIVERABLE_STATUSES = ("pending", "in_progress", "delivered", "accepted")


class ClientEngine(_Store):
    """Client projects + deliverable checklists. Scope always client.

    Separation is structural: only ``client_*`` tables are read or
    written here, every record is tagged ``scope="client"`` with a
    ``client:<id>`` ref, and there is no method that touches the
    owner's own-business data (or vice versa in ``BusinessEngine``).
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS client_clients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, contact TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS client_projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER NOT NULL REFERENCES client_clients(id),
        name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS client_deliverables (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES client_projects(id),
        title TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    """

    def add_client(self, name: str, contact: str = "") -> int:
        with self._lock:
            return self._insert(
                "INSERT INTO client_clients (name, contact) VALUES (?, ?)",
                (_clean_text(name, "client name"),
                 str(contact or "")[:200]))

    def clients(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM client_clients ORDER BY id").fetchall()
            return [{"id": r["id"], "ref": f"client:{r['id']}",
                     "scope": "client", "name": r["name"],
                     "contact": r["contact"],
                     "created_at": r["created_at"]} for r in rows]

    def create_project(self, client_id: int, name: str,
                       description: str = "",
                       deliverables: list[str] | None = None) -> int:
        titles = [_clean_text(d, "deliverable title")
                  for d in (deliverables or [])][:100]
        with self._lock:
            if self._conn.execute(
                    "SELECT 1 FROM client_clients WHERE id = ?",
                    (client_id,)).fetchone() is None:
                raise ValueError(f"no client with id {client_id}")
            project_id = self._insert(
                "INSERT INTO client_projects "
                "(client_id, name, description) VALUES (?, ?, ?)",
                (client_id, _clean_text(name, "project name"),
                 str(description or "")[:500]))
            for title in titles:
                self._conn.execute(
                    "INSERT INTO client_deliverables "
                    "(project_id, title) VALUES (?, ?)",
                    (project_id, title))
            self._conn.commit()
            return project_id

    def _require_project(self, project_id: int) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT p.*, c.name AS client_name FROM client_projects p "
            "JOIN client_clients c ON c.id = p.client_id "
            "WHERE p.id = ?", (project_id,)).fetchone()
        if row is None:
            raise ValueError(f"no client project with id {project_id}")
        return row

    def project(self, project_id: int) -> dict | None:
        with self._lock:
            try:
                row = self._require_project(project_id)
            except ValueError:
                return None
            return self._project_dict(row)

    def _project_dict(self, row: sqlite3.Row) -> dict:
        counts = self._conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(status IN ('delivered', 'accepted')) AS done "
            "FROM client_deliverables WHERE project_id = ?",
            (row["id"],)).fetchone()
        total = counts["total"] or 0
        done = counts["done"] or 0
        return {
            "id": row["id"], "ref": f"client-project:{row['id']}",
            "scope": "client", "client_id": row["client_id"],
            "client_name": row["client_name"], "name": row["name"],
            "description": row["description"], "status": row["status"],
            "created_at": row["created_at"],
            "deliverables_total": total, "deliverables_done": done,
            "progress_percent": round(done / total * 100, 1)
            if total else 0.0,
        }

    def projects(self, client_id: int | None = None) -> list[dict]:
        with self._lock:
            if client_id is None:
                rows = self._conn.execute(
                    "SELECT p.*, c.name AS client_name "
                    "FROM client_projects p "
                    "JOIN client_clients c ON c.id = p.client_id "
                    "ORDER BY p.id").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT p.*, c.name AS client_name "
                    "FROM client_projects p "
                    "JOIN client_clients c ON c.id = p.client_id "
                    "WHERE p.client_id = ? ORDER BY p.id",
                    (client_id,)).fetchall()
            return [self._project_dict(r) for r in rows]

    def add_deliverable(self, project_id: int, title: str) -> int:
        with self._lock:
            self._require_project(project_id)
            return self._insert(
                "INSERT INTO client_deliverables (project_id, title) "
                "VALUES (?, ?)",
                (project_id, _clean_text(title, "deliverable title")))

    def set_deliverable_status(self, deliverable_id: int,
                               status: str) -> dict:
        if status not in DELIVERABLE_STATUSES:
            raise ValueError(
                f"status must be one of {DELIVERABLE_STATUSES}")
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE client_deliverables SET status = ? WHERE id = ?",
                (status, deliverable_id))
            self._conn.commit()
            if cursor.rowcount == 0:
                raise ValueError(f"no deliverable with id {deliverable_id}")
            row = self._conn.execute(
                "SELECT * FROM client_deliverables WHERE id = ?",
                (deliverable_id,)).fetchone()
            return dict(row)

    def checklist(self, project_id: int) -> dict:
        with self._lock:
            project = self._project_dict(
                self._require_project(project_id))
            items = [dict(r) for r in self._conn.execute(
                "SELECT * FROM client_deliverables "
                "WHERE project_id = ? ORDER BY id",
                (project_id,)).fetchall()]
            missing = [i["title"] for i in items
                       if i["status"] not in ("delivered", "accepted")]
            return {
                "project": project,
                "items": items,
                "missing": missing,
                "ready_to_deliver": bool(items) and not missing,
                "note": ("كل التسليمات جاهزة؛ الإرسال للعميل نفسه "
                         "محتاج موافقتك." if items and not missing else
                         "لسه فيه تسليمات ناقصة، ما تبعتش للعميل "
                         "قبل ما تكمل."),
            }

    # Gated proposals: prepared objects, never executed, no state change.
    def propose_invoice(self, project_id: int, amount: float,
                        description: str) -> dict:
        with self._lock:
            row = self._require_project(project_id)
        return approval_request(
            "money", f"{_clean_text(description, 'description')} "
                     f"(عميل: {row['client_name']} — {row['name']})",
            scope="client", amount=amount,
            ref=f"client-project:{project_id}")

    def propose_contract(self, project_id: int,
                         description: str) -> dict:
        with self._lock:
            row = self._require_project(project_id)
        return approval_request(
            "contract", f"{_clean_text(description, 'description')} "
                        f"(عميل: {row['client_name']} — {row['name']})",
            scope="client", ref=f"client-project:{project_id}")

    def propose_publish(self, project_id: int,
                        description: str) -> dict:
        """Publishing/delivering client work publicly or to the client."""
        with self._lock:
            row = self._require_project(project_id)
        return approval_request(
            "publish", f"{_clean_text(description, 'description')} "
                       f"(عميل: {row['client_name']} — {row['name']})",
            scope="client", ref=f"client-project:{project_id}")


# ------------------------------------------------------------------
# FinancialEngine — exact ledger, own vs client never merged
# ------------------------------------------------------------------

def _to_cents(amount) -> int:
    """Exact money: integer cents only, no float drift, no rounding.

    Accepts int/float/str/Decimal with at most 2 decimal places;
    anything else is rejected rather than silently rounded.
    """
    if isinstance(amount, bool) or amount is None:
        raise ValueError("amount must be a number")
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise ValueError("amount must be a number") from None
    if not value.is_finite() or value <= 0:
        raise ValueError("amount must be finite and > 0")
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError(
            "amount must be exact to the cent (max 2 decimal places)")
    return int(cents)


class FinancialEngine(_Store):
    """Budgets, costs, revenue, profit — per scope, exact to the cent.

    The ledger is append-only: mistakes are fixed with ``reverse()``
    (an opposite entry), never by editing history. ``summary`` is
    always for one scope; ``summaries`` returns both side by side
    and deliberately no merged total, so client money can never be
    mistaken for the owner's own profit.
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS fin_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope TEXT NOT NULL CHECK (scope IN ('own', 'client')),
        kind TEXT NOT NULL CHECK (kind IN ('revenue', 'cost')),
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        category TEXT NOT NULL DEFAULT 'general',
        project_id INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        entry_date TEXT NOT NULL DEFAULT (date('now')),
        reverses_id INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS fin_budgets (
        scope TEXT NOT NULL CHECK (scope IN ('own', 'client')),
        category TEXT NOT NULL DEFAULT 'general',
        project_id INTEGER NOT NULL DEFAULT 0,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        PRIMARY KEY (scope, category, project_id));
    """

    @staticmethod
    def _check_scope(scope: str) -> str:
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}")
        return scope

    @staticmethod
    def _check_project_id(project_id) -> int:
        if project_id is None:
            return 0
        if not isinstance(project_id, int) \
                or isinstance(project_id, bool) or project_id < 0:
            raise ValueError("project_id must be an integer >= 0")
        return project_id

    def set_budget(self, scope: str, amount, category: str = "general",
                   project_id: int | None = None) -> dict:
        scope = self._check_scope(scope)
        cents = _to_cents(amount)
        category = _clean_text(category, "category", 100)
        pid = self._check_project_id(project_id)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO fin_budgets VALUES (?, ?, ?, ?)",
                (scope, category, pid, cents))
            self._conn.commit()
        return {"scope": scope, "category": category, "project_id": pid,
                "budget": cents / 100, "budget_cents": cents}

    def record(self, scope: str, kind: str, amount,
               category: str = "general", note: str = "",
               project_id: int | None = None,
               entry_date: str | None = None) -> int:
        scope = self._check_scope(scope)
        if kind not in ("revenue", "cost"):
            raise ValueError("kind must be 'revenue' or 'cost'")
        cents = _to_cents(amount)
        pid = self._check_project_id(project_id)
        if entry_date is not None:
            # Raises ValueError on a malformed date; stored ISO.
            entry_date = date.fromisoformat(str(entry_date)).isoformat()
        with self._lock:
            if entry_date is None:
                return self._insert(
                    "INSERT INTO fin_ledger (scope, kind, amount_cents, "
                    "category, project_id, note) VALUES (?, ?, ?, ?, ?, ?)",
                    (scope, kind, cents,
                     _clean_text(category, "category", 100), pid,
                     str(note or "")[:500]))
            return self._insert(
                "INSERT INTO fin_ledger (scope, kind, amount_cents, "
                "category, project_id, note, entry_date) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (scope, kind, cents,
                 _clean_text(category, "category", 100), pid,
                 str(note or "")[:500], entry_date))

    def reverse(self, entry_id: int, note: str = "") -> int:
        """Append the exact opposite of an entry; history stays intact."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM fin_ledger WHERE id = ?",
                (entry_id,)).fetchone()
            if row is None:
                raise ValueError(f"no ledger entry with id {entry_id}")
            if row["reverses_id"] is not None:
                raise ValueError("a reversal entry cannot be reversed")
            if self._conn.execute(
                    "SELECT 1 FROM fin_ledger WHERE reverses_id = ?",
                    (entry_id,)).fetchone():
                raise ValueError(f"entry {entry_id} is already reversed")
            opposite = "cost" if row["kind"] == "revenue" else "revenue"
            return self._insert(
                "INSERT INTO fin_ledger (scope, kind, amount_cents, "
                "category, project_id, note, reverses_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (row["scope"], opposite, row["amount_cents"],
                 row["category"], row["project_id"],
                 (str(note or "")[:500]
                  or f"عكس قيد رقم {entry_id}"), entry_id))

    def ledger(self, scope: str | None = None,
               project_id: int | None = None) -> list[dict]:
        with self._lock:
            query = "SELECT * FROM fin_ledger"
            clauses, params = [], []
            if scope is not None:
                clauses.append("scope = ?")
                params.append(self._check_scope(scope))
            if project_id is not None:
                clauses.append("project_id = ?")
                params.append(self._check_project_id(project_id))
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            rows = self._conn.execute(
                query + " ORDER BY id", params).fetchall()
            return [self._entry_dict(r) for r in rows]

    @staticmethod
    def _entry_dict(row: sqlite3.Row) -> dict:
        entry = dict(row)
        entry["amount"] = row["amount_cents"] / 100
        entry["ref"] = f"{row['scope']}:{row['project_id']}" \
            if row["project_id"] else row["scope"]
        return entry

    def summary(self, scope: str,
                project_id: int | None = None) -> dict:
        scope = self._check_scope(scope)
        pid = None if project_id is None \
            else self._check_project_id(project_id)
        with self._lock:
            clause = "scope = ?" + (" AND project_id = ?"
                                     if pid is not None else "")
            params = (scope,) if pid is None else (scope, pid)
            totals = {r["kind"]: (r["cents"] or 0, r["n"]) for r in
                      self._conn.execute(
                          f"SELECT kind, SUM(amount_cents) AS cents, "
                          f"COUNT(*) AS n FROM fin_ledger "
                          f"WHERE {clause} GROUP BY kind",
                          params).fetchall()}
            revenue_cents, revenue_n = totals.get("revenue", (0, 0))
            cost_cents, cost_n = totals.get("cost", (0, 0))
            profit_cents = revenue_cents - cost_cents
            budgets = []
            budget_rows = self._conn.execute(
                f"SELECT * FROM fin_budgets WHERE {clause} "
                f"ORDER BY category", params).fetchall()
            for b in budget_rows:
                spent = self._conn.execute(
                    "SELECT COALESCE(SUM(amount_cents), 0) AS cents "
                    "FROM fin_ledger WHERE scope = ? AND kind = 'cost' "
                    "AND category = ? AND project_id = ?",
                    (scope, b["category"], b["project_id"])
                ).fetchone()["cents"]
                budgets.append({
                    "category": b["category"],
                    "project_id": b["project_id"],
                    "budget": b["amount_cents"] / 100,
                    "spent": spent / 100,
                    "remaining": (b["amount_cents"] - spent) / 100,
                    "over_budget": spent > b["amount_cents"],
                })
            return {
                "scope": scope,
                "project_id": pid,
                "revenue": revenue_cents / 100,
                "revenue_cents": revenue_cents,
                "costs": cost_cents / 100,
                "costs_cents": cost_cents,
                "profit": profit_cents / 100,
                "profit_cents": profit_cents,
                "margin": round(profit_cents / revenue_cents, 4)
                if revenue_cents else None,
                "entries": revenue_n + cost_n,
                "budgets": budgets,
                "verdict": (
                    "بصراحة: التكاليف أكبر من الإيراد في النطاق ده، "
                    "دي خسارة مش ربح." if profit_cents < 0 else
                    "لسه مفيش إيراد مسجل؛ الربح صفر مش إنجاز."
                    if revenue_cents == 0 else
                    "ربح مسجل في الدفتر، وده غير الفلوس اللي في "
                    "إيدك فعلًا لحد ما تتحصل."),
            }

    def summaries(self) -> dict:
        """Both scopes side by side — deliberately no merged total."""
        return {"own": self.summary("own"),
                "client": self.summary("client")}

    def propose_spend(self, scope: str, amount: float,
                      description: str,
                      project_id: int | None = None) -> dict:
        """Gate a spend; records nothing in the ledger."""
        scope = self._check_scope(scope)
        pid = self._check_project_id(project_id)
        return approval_request(
            "money", _clean_text(description, "description"),
            scope=scope, amount=amount,
            ref=f"{scope}:{pid}" if pid else scope)


# ------------------------------------------------------------------
# GrowthEngine — metrics in, frank diagnosis + experiments out
# ------------------------------------------------------------------

# Rough heuristics, labelled as such in every result.
_BENCHMARKS = {"visitor_to_signup": 0.05, "signup_to_customer": 0.20}


class GrowthEngine:
    """Analyze funnel metrics and recommend prioritised experiments.

    Metrics shape (all optional except what you actually measured):
    ``visitors, signups, customers, revenue, ad_spend`` plus an
    optional ``previous`` dict of the same keys for comparison.
    Paid experiments come back approval-gated; publishing content
    in the owner's name is gated too. Nothing here spends or posts.
    """

    @staticmethod
    def _read_metrics(metrics) -> dict | None:
        if not isinstance(metrics, dict):
            return None
        clean = {}
        for key in ("visitors", "signups", "customers",
                    "revenue", "ad_spend"):
            value = metrics.get(key, 0)
            if not _finite_number(value) or value < 0:
                return None
            clean[key] = float(value)
        return clean

    @staticmethod
    def _experiment(name: str, hypothesis: str, metric: str,
                    threshold: str, days: int,
                    gate: dict | None = None) -> dict:
        return {"name": name, "hypothesis": hypothesis,
                "metric": metric, "success_threshold": threshold,
                "duration_days": days, "approval_gate": gate}

    def analyze(self, metrics: dict) -> dict:
        current = self._read_metrics(metrics)
        if current is None:
            return {"error": "المقاييس لازم تبقى أرقام >= 0: visitors, "
                             "signups, customers, revenue, ad_spend."}
        visitors = current["visitors"]
        signups = current["signups"]
        customers = current["customers"]
        revenue = current["revenue"]
        ad_spend = current["ad_spend"]

        def rate(numerator: float, denominator: float):
            return round(numerator / denominator, 4) if denominator else None

        funnel = {
            "visitor_to_signup": rate(signups, visitors),
            "signup_to_customer": rate(customers, signups),
            "visitor_to_customer": rate(customers, visitors),
        }
        cac = round(ad_spend / customers, 2) if customers and ad_spend \
            else None
        revenue_per_customer = round(revenue / customers, 2) \
            if customers else None
        roas = round(revenue / ad_spend, 4) if ad_spend else None

        experiments: list[dict] = []
        findings: list[str] = []

        if visitors < 100:
            findings.append(
                "بصراحة: الزوار أقل من 100، أي نسبة تحويل دلوقتي "
                "ضجيج إحصائي مش حقيقة.")
            experiments.append(self._experiment(
                "محتوى عضوي منتظم",
                "محتوى مفيد في مكان جمهورك هيجيب زوار من غير صرف",
                "visitors", "100+ زائر قبل الحكم على التحويل", 14,
                gate=approval_request(
                    "publish", "نشر محتوى عضوي باسمك لجلب زوار")))
        v2s = funnel["visitor_to_signup"]
        if v2s is not None and visitors >= 100 \
                and v2s < _BENCHMARKS["visitor_to_signup"]:
            findings.append(
                f"التسجيل من الزوار {v2s:.1%}، أقل من مرجع تقريبي "
                f"{_BENCHMARKS['visitor_to_signup']:.0%}: الصفحة أو "
                "العرض مش واضحين كفاية.")
            experiments.append(self._experiment(
                "توضيح العرض في أول الصفحة",
                "عنوان بيقول الفايدة صراحة + خطوة واحدة للتسجيل "
                "هيرفع نسبة التسجيل",
                "visitor_to_signup",
                f">= {_BENCHMARKS['visitor_to_signup']:.0%}", 7,
                gate=approval_request(
                    "publish", "نشر نسخة معدلة من صفحة العرض باسمك")))
        s2c = funnel["signup_to_customer"]
        if s2c is not None and signups >= 20 \
                and s2c < _BENCHMARKS["signup_to_customer"]:
            findings.append(
                f"التحويل من تسجيل لعميل {s2c:.1%}، أقل من مرجع "
                f"تقريبي {_BENCHMARKS['signup_to_customer']:.0%}: "
                "الناس مهتمة بس مش مقتنعة تكمل.")
            experiments.append(self._experiment(
                "متابعة صريحة بعد التسجيل",
                "رسائل متابعة بتجاوب الاعتراضات والسعر بوضوح "
                "هترفع التحويل لعميل",
                "signup_to_customer",
                f">= {_BENCHMARKS['signup_to_customer']:.0%}", 14))
        if cac is not None and revenue_per_customer is not None \
                and cac >= revenue_per_customer:
            findings.append(
                f"بصراحة: تكلفة جلب العميل {cac} أكبر من أو تساوي "
                f"إيراده {revenue_per_customer}؛ الإعلانات بتخسرك "
                "في كل عميل.")
            experiments.append(self._experiment(
                "إيقاف الصرف الإعلاني مؤقتًا",
                "تحسين التحويل والسعر قبل أي صرف جديد هيوقف النزيف",
                "cac", "CAC أقل من إيراد العميل قبل استئناف الصرف",
                7))
        elif roas is not None and roas >= 2 and customers >= 10:
            findings.append(
                f"العائد على الصرف {roas:.1f}x على {customers:.0f} "
                "عميل؛ فيه إشارة تستاهل اختبار توسع صغير، مش قفزة.")
            experiments.append(self._experiment(
                "توسع إعلاني صغير محسوب",
                "زيادة ميزانية صغيرة هتحافظ على العائد لو الطلب حقيقي",
                "roas", "ROAS يفضل >= 1.5 أثناء التوسع", 7,
                gate=approval_request(
                    "money", "زيادة ميزانية إعلانات لاختبار التوسع",
                    amount=round(ad_spend * 0.2, 2))))
        if not experiments:
            findings.append(
                "الأرقام مش بتصرخ بمشكلة واحدة واضحة؛ كمل قياس "
                "وجرب تحسين واحد في كل مرة.")
            experiments.append(self._experiment(
                "تحسين خطوة واحدة في القمع",
                "تغيير واحد مقاس أفضل من تغييرات كتير مش معروفة "
                "نتيجتها",
                "visitor_to_customer", "تحسن ثابت أسبوعين", 14))

        changes = None
        previous = self._read_metrics(metrics.get("previous")) \
            if isinstance(metrics, dict) else None
        if previous:
            changes = {}
            for key in current:
                before = previous[key]
                changes[key] = round(
                    (current[key] - before) / before, 4) if before \
                    else None
            if changes.get("revenue") is not None \
                    and changes["revenue"] < 0:
                findings.append(
                    f"الإيراد نازل {abs(changes['revenue']):.0%} عن "
                    "الفترة اللي فاتت؛ ده الرقم اللي يتحقق منه الأول.")

        return {
            "metrics": current,
            "funnel": funnel,
            "cac": cac,
            "revenue_per_customer": revenue_per_customer,
            "revenue_per_visitor": rate(revenue, visitors),
            "roas": roas,
            "changes_vs_previous": changes,
            "findings": findings,
            "experiments": experiments[:5],
            "assumptions": [
                "المرجعيات (5% تسجيل، 20% تحويل لعميل) تقريبية "
                "وبتختلف حسب المجال والسعر.",
                "النسب من عينات صغيرة ضجيج؛ الحكم بعد حجم كافي.",
            ],
            "note": NO_GUARANTEE,
        }

    def analyze_history(self, history: list[dict]) -> dict:
        """Trend over time-ordered metric snapshots (oldest first)."""
        if not isinstance(history, list) or len(history) < 2:
            return {"error": "لازم فترتين على الأقل عشان يبقى فيه اتجاه."}
        snapshots = [self._read_metrics(h) for h in history[:52]]
        if any(s is None for s in snapshots):
            return {"error": "فيه فترة بمقاييس غلط؛ الأرقام لازم >= 0."}
        trends = {}
        for key in snapshots[0]:
            first, last = snapshots[0][key], snapshots[-1][key]
            trends[key] = {
                "first": first, "last": last,
                "change": round(last - first, 2),
                "change_rate": round((last - first) / first, 4)
                if first else None,
                "direction": ("up" if last > first else
                              "down" if last < first else "flat"),
            }
        latest = self.analyze({**snapshots[-1],
                               "previous": snapshots[-2]})
        return {"periods": len(snapshots), "trends": trends,
                "latest": latest, "note": NO_GUARANTEE}

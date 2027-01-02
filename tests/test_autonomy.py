"""Integrated autonomous cycle: goals, budgets, gates, recovery.

All collaborators are the real modules (temporal/belief/self-model/
twin/radar/skill-factory/runtime) on in-memory or temp storage with
an injected clock.  No network, no model, nothing external executed.
"""

import tempfile
import unittest
from pathlib import Path

from eve.autonomy import (
    PHASES, AutonomousCycle, CycleBudget, build_autonomy,
    classify_external)
from eve.belief import BeliefLineage
from eve.continuous_runtime import ContinuousRuntime
from eve.self_model import Capability, SelfModel
from eve.skill_factory import SkillFactory
from eve.temporal import TemporalSelf

T0 = 1_800_000_000.0


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_cycle(clock=None, budget=None, **kwargs):
    clock = clock or Clock()
    kwargs.setdefault("temporal", TemporalSelf(":memory:", clock=clock))
    kwargs.setdefault("beliefs", BeliefLineage(clock=clock))
    kwargs.setdefault("self_model", SelfModel(
        resources={"cpu_count": 4, "ram_total_bytes": 8 * 1024 ** 3,
                   "ram_total_gb": 8.0, "python_version": "3.12"}))
    return AutonomousCycle(budget=budget, clock=clock, **kwargs), clock


class GoalSchedulerTests(unittest.TestCase):
    def test_due_goal_executes_and_one_shot_completes(self):
        cycle, _ = make_cycle()
        seen = []
        cycle.register_handler("count", lambda cand: seen.append(cand)
                               or {"ok": True, "output": "counted"})
        goal = cycle.add_goal("count notes", handler="count")
        result = cycle.run_cycle()
        self.assertEqual(result["summary"]["successes"], 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(cycle.get_goal(goal["id"])["status"], "done")
        # All six phases ran and were persisted.
        stored = cycle.get_cycle(result["cycle_id"])
        self.assertEqual(sorted(stored["phases"]), sorted(PHASES))

    def test_recurring_goal_respects_interval_and_cooldown(self):
        cycle, clock = make_cycle()
        cycle.register_handler("tick", lambda cand: "ticked")
        goal = cycle.add_goal("hourly review", handler="tick",
                              interval_seconds=3600,
                              cooldown_seconds=3600)
        self.assertEqual(cycle.run_cycle()["summary"]["executed"], 1)
        # Immediately again: not due (interval + cooldown).
        self.assertEqual(cycle.run_cycle()["summary"]["executed"], 0)
        clock.advance(3601)
        self.assertEqual(cycle.run_cycle()["summary"]["executed"], 1)
        self.assertEqual(cycle.get_goal(goal["id"])["status"], "active")

    def test_goal_without_handler_is_blocked_not_faked(self):
        cycle, _ = make_cycle()
        cycle.add_goal("do something vague")
        result = cycle.run_cycle()
        self.assertEqual(result["summary"]["successes"], 0)
        outcome = result["outcomes"][0]
        self.assertEqual(outcome["outcome"], "blocked")
        self.assertIn("no registered handler",
                      outcome["result"]["error"])

    def test_cycle_and_daily_budgets_defer_extras(self):
        cycle, clock = make_cycle(budget=CycleBudget(
            max_actions=1, daily_max_actions=2, cooldown_seconds=0.5))
        cycle.register_handler("ok", lambda cand: "done")
        for i in range(3):
            cycle.add_goal(f"job {i}", handler="ok", priority=i,
                           cooldown_seconds=0)
        first = cycle.run_cycle()
        self.assertEqual(first["summary"]["executed"], 1)
        self.assertEqual(first["summary"]["deferred"], 2)
        clock.advance(10)
        second = cycle.run_cycle()
        self.assertEqual(second["summary"]["executed"], 1)
        clock.advance(10)
        third = cycle.run_cycle()
        self.assertEqual(third["summary"]["executed"], 0)  # daily cap
        self.assertTrue(any("daily action budget" in c["rationale"]
                            for c in third["planned"]["deferred"]))

    def test_per_goal_daily_budget(self):
        cycle, clock = make_cycle(budget=CycleBudget(
            max_actions=5, daily_max_actions=50, cooldown_seconds=0.5))
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("frequent", handler="ok", interval_seconds=10,
                       cooldown_seconds=0, daily_budget=1)
        self.assertEqual(cycle.run_cycle()["summary"]["executed"], 1)
        clock.advance(20)
        result = cycle.run_cycle()
        self.assertEqual(result["summary"]["executed"], 0)
        self.assertTrue(any("goal daily budget" in c["rationale"]
                            for c in result["planned"]["deferred"]))

    def test_time_budget_defers_remaining(self):
        clock = Clock()
        cycle, _ = make_cycle(clock=clock, budget=CycleBudget(
            max_actions=5, max_seconds=5, cooldown_seconds=60))

        def slow(cand):
            clock.advance(100)  # handler ate the wall budget
            return "slow done"

        cycle.register_handler("slow", slow)
        cycle.add_goal("slow job", handler="slow", priority=5)
        cycle.add_goal("next job", handler="slow", priority=1)
        result = cycle.run_cycle()
        outcomes = [o["outcome"] for o in result["outcomes"]]
        self.assertEqual(outcomes, ["success", "deferred"])


class ApprovalGateTests(unittest.TestCase):
    def test_external_goal_gated_never_executed(self):
        cycle, _ = make_cycle()
        calls = []
        cycle.register_handler("pay", lambda cand: calls.append(1)
                               or "paid")
        cycle.add_goal("pay the supplier", handler="pay",
                       payload={"amount": 250})
        result = cycle.run_cycle()
        self.assertEqual(calls, [])
        self.assertEqual(result["summary"]["awaiting_approval"], 1)
        request = result["summary"]["approval_requests"][0]
        self.assertFalse(request["executed"])
        self.assertTrue(request["requires_approval"])
        self.assertEqual(request["amount"], 250.0)

    def test_arabic_external_act_gated_but_planning_is_not(self):
        self.assertTrue(classify_external("ادفع للsupplier"))
        self.assertTrue(classify_external("انشر البوست"))
        self.assertFalse(classify_external("حاكي تكلفة القرض"))
        self.assertFalse(classify_external("راجع خطة التسويق"))

    def test_owner_approval_for_fingerprint_allows_execution(self):
        cycle, _ = make_cycle()
        cycle.register_handler("pay", lambda cand: "owner-approved run")
        cycle.add_goal("pay the supplier", handler="pay")
        gated = cycle.run_cycle()
        fingerprint = gated["planned"]["gated"][0]["fingerprint"]
        # Cooldown from gating must pass before re-review.
        cycle2_clock = cycle._clock
        cycle2_clock.advance(7200)
        result = cycle.run_cycle(approved={fingerprint})
        self.assertEqual(result["summary"]["successes"], 1)

    def test_unknown_capability_blocks_with_skill_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            cycle, _ = make_cycle(
                skill_factory=SkillFactory(Path(tmp) / "factory"))
            cycle.register_handler("x", lambda cand: "ran")
            cycle.add_goal("use telepathy", handler="x",
                           capability="telepathy")
            result = cycle.run_cycle()
            self.assertEqual(result["summary"]["executed"], 0)
            self.assertEqual(result["summary"]["blocked"], 1)
            blocked = result["planned"]["blocked"][0]
            self.assertIn("skill_gap", blocked)
            self.assertIn("telepathy", blocked["rationale"])


class CognitiveIntegrationTests(unittest.TestCase):
    def test_belief_conflict_and_stale_belief_initiatives(self):
        clock = Clock()
        beliefs = BeliefLineage(clock=clock)
        beliefs.add_belief("ram", "8 GB", "owner", 0.9)
        beliefs.add_belief("ram", "16 GB", "guess", 0.3)
        clock.advance(40 * 86400)
        cycle, _ = make_cycle(clock=clock, beliefs=beliefs,
                              budget=CycleBudget(max_actions=5))
        result = cycle.run_cycle()
        kinds = {o["kind"]: o["outcome"] for o in result["outcomes"]}
        self.assertEqual(kinds["belief_conflict"], "awaiting_approval")
        self.assertEqual(kinds["stale_belief"], "success")
        # Stale refresh created a task; beliefs themselves untouched.
        tasks = cycle.temporal.open_tasks()
        self.assertTrue(any("Refresh stale belief" in t["title"]
                            for t in tasks))
        self.assertEqual(len(beliefs.conflicts()), 1)

    def test_weakness_and_opportunity_use_factory_radar_twin(self):
        with tempfile.TemporaryDirectory() as tmp:
            cycle, _ = make_cycle(
                skill_factory=SkillFactory(Path(tmp) / "factory"),
                budget=CycleBudget(max_actions=5))
            result = cycle.run_cycle(
                evidence={"coding": 0.4, "chat": 0.9},
                opportunities=[{
                    "name": "honey", "demand": 8, "margin": 8,
                    "startup_cost": 100,
                    "scenario": {
                        "name": "honey", "months": 3,
                        "monthly_revenue": {"low": 0, "likely": 500,
                                            "high": 1000},
                        "monthly_costs": {"low": 100, "likely": 200,
                                          "high": 300},
                        "upfront_cost": 100}}])
            by_kind = {o["kind"]: o for o in result["outcomes"]}
            self.assertEqual(by_kind["weakness"]["outcome"], "success")
            self.assertIn("skill_gap", by_kind["weakness"]["result"])
            opp = by_kind["opportunity"]["result"]
            self.assertIn("radar", opp)
            self.assertIn("digital_twin", opp)
            self.assertFalse(opp["radar"]["guaranteed"])
            # Spend stays gated inside the radar result.
            self.assertFalse(opp["radar"]["spend_gate"]["executed"])
            evaluation = result["phases"]["evaluate"]
            self.assertIsNotNone(
                evaluation["self_assessment"]["overall"])

    def test_decision_records_confidence_and_alternatives(self):
        cycle, _ = make_cycle(budget=CycleBudget(max_actions=1))
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("alpha", handler="ok", priority=5)
        cycle.add_goal("beta", handler="ok", priority=1)
        cycle.run_cycle()
        decisions = cycle.list_decisions()
        self.assertEqual(len(decisions), 2)
        for decision in decisions:
            self.assertTrue(0 < decision["confidence"] < 1)
            self.assertTrue(decision["alternatives"])
            self.assertIsNotNone(decision["temporal_decision_id"])
        executed = [d for d in decisions if d["decision"] == "execute"]
        self.assertEqual(executed[0]["outcome"], "success")
        # Mirrored into TemporalSelf with confidence in context.
        temporal = cycle.temporal.list_decisions()
        self.assertTrue(any("confidence" in d["context"]
                            for d in temporal))
        calibration = cycle.calibration()
        self.assertEqual(calibration["samples"], 1)
        self.assertIsNotNone(calibration["brier"])

    def test_learn_writes_superseding_belief_lineage(self):
        cycle, clock = make_cycle()
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("recurring", handler="ok", interval_seconds=10,
                       cooldown_seconds=0)
        cycle.run_cycle()
        clock.advance(20)
        cycle.run_cycle()
        subjects = [b.subject for b in cycle.beliefs.query()
                    if b.subject.startswith("autonomy:")]
        self.assertEqual(len(subjects), 1)  # one active, superseded old
        history = cycle.beliefs.history(subjects[0])
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0].status, "superseded")
        context = cycle.temporal.get_context("autonomy:last_cycle")
        self.assertIn("evaluation", context)


class RecoveryAndFailureTests(unittest.TestCase):
    def test_stale_in_progress_task_recovered_by_cycle(self):
        clock = Clock()
        temporal = TemporalSelf(":memory:", clock=clock)
        task = temporal.add_task("half-done work", priority=3)
        temporal.update_task_status(task["id"], "in_progress")
        clock.advance(7200)
        cycle, _ = make_cycle(clock=clock, temporal=temporal)
        result = cycle.run_cycle()
        self.assertEqual(result["outcomes"][0]["kind"], "task_recovery")
        self.assertEqual(temporal.get_task(task["id"])["status"],
                         "pending")

    def test_recover_resets_runtime_initiatives_and_tasks(self):
        clock = Clock()
        runtime = ContinuousRuntime(":memory:", now_fn=clock)
        cycle, _ = make_cycle(clock=clock, runtime=runtime)
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("job", handler="ok")
        cycle.run_cycle()
        # Simulate a crash mid-handler + stale task + running job.
        fingerprint = cycle.list_initiatives()[0]["fingerprint"]
        cycle._set_initiative(fingerprint, status="running",
                              next_eligible_at=clock.now,
                              reason="executing", now=clock.now)
        task = cycle.temporal.add_task("stuck")
        cycle.temporal.update_task_status(task["id"], "in_progress")
        runtime.register_handler("j", lambda payload: "x")
        job = runtime.enqueue("j")
        runtime._conn.execute(
            "UPDATE jobs SET status='running' WHERE id=?", (job["id"],))
        runtime._conn.commit()
        clock.advance(7200)
        recovered = cycle.recover()
        self.assertEqual(recovered["initiatives"], 1)
        self.assertEqual(recovered["runtime_jobs"], 1)
        self.assertEqual(recovered["stale_tasks_reset"], [task["id"]])
        self.assertEqual(cycle.get_initiative(fingerprint)["status"],
                         "pending")

    def test_failure_backoff_then_escalation(self):
        clock = Clock()
        cycle, _ = make_cycle(clock=clock, budget=CycleBudget(
            max_actions=3, max_attempts=2, failure_cooldown_base=100,
            cooldown_seconds=0.5))
        cycle.register_handler(
            "boom", lambda cand: {"ok": False, "error": "nope"})
        cycle.add_goal("failing job", handler="boom",
                       cooldown_seconds=0)
        first = cycle.run_cycle()
        self.assertEqual(first["summary"]["failures"], 1)
        initiative = cycle.list_initiatives()[0]
        self.assertEqual(initiative["status"], "pending")
        self.assertGreater(initiative["next_eligible_at"], clock.now)
        # Cooldown: immediate retry is deferred, not hammered.
        self.assertEqual(cycle.run_cycle()["summary"]["executed"], 0)
        clock.advance(101)
        second = cycle.run_cycle()
        self.assertEqual(second["summary"]["failures"], 1)
        initiative = cycle.list_initiatives()[0]
        self.assertEqual(initiative["status"], "blocked")
        self.assertEqual(initiative["attempts"], 2)
        escalations = [t for t in cycle.temporal.open_tasks()
                       if "escalation" in t["title"]]
        self.assertEqual(len(escalations), 1)

    def test_kill_switch_stops_cycle(self):
        clock = Clock()
        runtime = ContinuousRuntime(":memory:", now_fn=clock)
        cycle, _ = make_cycle(clock=clock, runtime=runtime)
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("job", handler="ok")
        runtime.kill_switch()
        result = cycle.run_cycle()
        self.assertEqual(result["summary"]["status"],
                         "stopped_kill_switch")
        self.assertEqual(result["summary"]["executed"], 0)
        self.assertIn("skipped", result["phases"]["execute"])


class RuntimeWiringTests(unittest.TestCase):
    def test_register_with_runtime_idempotent_and_runs(self):
        clock = Clock()
        runtime = ContinuousRuntime(":memory:", now_fn=clock)
        cycle, _ = make_cycle(clock=clock, runtime=runtime)
        cycle.register_handler("ok", lambda cand: "done")
        cycle.add_goal("scheduled job", handler="ok")
        first = cycle.register_with_runtime(interval_seconds=3600)
        second = cycle.register_with_runtime(interval_seconds=3600)
        self.assertTrue(first["scheduled"])
        self.assertTrue(second["already_scheduled"])
        jobs = runtime.run_due(now=clock.now)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["result"]["summary"]["successes"], 1)
        # Recurring: re-queued one interval ahead.
        self.assertEqual(jobs[0]["status"], "pending")
        self.assertEqual(jobs[0]["run_at"], clock.now + 3600)

    def test_build_autonomy_durable_and_recoverable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cycle = build_autonomy(tmp, clock=Clock())
            cycle.register_handler("ok", lambda cand: "done")
            cycle.add_goal("durable job", handler="ok")
            self.assertEqual(cycle.run_cycle()["summary"]["successes"], 1)
            for name in ("autonomy.db", "temporal.db", "beliefs.db",
                         "eve-runtime.db"):
                self.assertTrue((Path(tmp) / name).is_file(), name)
            status = cycle.status()
            self.assertEqual(status["cycles_run"], 1)
            self.assertIn("no consciousness claim", status["note"])

    def test_daemon_tick_runs_wired_cycle(self):
        from eve.daemon import EveDaemon
        with tempfile.TemporaryDirectory() as tmp:
            cycle, _ = make_cycle()
            cycle.register_handler("ok", lambda cand: "done")
            cycle.add_goal("daemon job", handler="ok")
            daemon = EveDaemon(db_path=str(Path(tmp) / "eve.db"),
                               autonomy=cycle)
            notes = daemon.tick(today="2027-01-03")
            self.assertTrue(any("دورة الاستقلالية" in n for n in notes),
                            notes)
            self.assertEqual(cycle.status()["cycles_run"], 1)

    def test_invalid_budget_and_goal_rejected(self):
        with self.assertRaises(ValueError):
            CycleBudget(max_actions=0)
        cycle, _ = make_cycle()
        with self.assertRaises(ValueError):
            cycle.add_goal("  ")
        with self.assertRaises(ValueError):
            cycle.add_goal("x", daily_budget=0)


if __name__ == "__main__":
    unittest.main()

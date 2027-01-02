"""Resource Intelligence tests.

Almost everything here runs on a SIMULATED machine (injected snapshot
provider, labelled ``simulated`` in every decision/status) so results do
not depend on the host running the tests.  The few real-machine checks
only assert shape/honesty, never specific hardware numbers.
"""

import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

from eve.resource_intelligence import (
    HardwareProfile, Policy, Priority, ResourceEstimate, ResourceIntelligence,
    ResourceSnapshot, compare_profiles, coerce_priority)


class SimulatedMachine:
    """Mutable simulated snapshot provider (8 GB / 4 cores by default)."""

    def __init__(self, total_mb=8192.0, available_mb=6144.0, cores=4.0,
                 cpu_used=0.1, disk_free_mb=50_000.0):
        self.total_mb = total_mb
        self.available_mb = available_mb
        self.cores = cores
        self.cpu_used = cpu_used
        self.disk_free_mb = disk_free_mb

    def __call__(self):
        return ResourceSnapshot(
            cpu_total_cores=self.cores, cpu_used_fraction=self.cpu_used,
            memory_total_mb=self.total_mb,
            memory_available_mb=self.available_mb,
            disk_free_mb=self.disk_free_mb, source="simulated",
            simulated=True)


def make_ri(machine=None, **kwargs):
    machine = machine or SimulatedMachine()
    return ResourceIntelligence(snapshot_provider=machine, **kwargs), machine


SMALL = {"cpu_cores": 0.5, "memory_mb": 256, "duration_s": 5}


class AllocationTests(unittest.TestCase):
    def test_grant_small_task_on_idle_simulated_machine(self):
        ri, _ = make_ri()
        decision = ri.request_resources("chat", priority="normal", est=SMALL)
        self.assertTrue(decision.granted, decision.reason)
        self.assertTrue(decision.grant_id)
        self.assertTrue(decision.reason)
        self.assertTrue(decision.simulated)  # labelled, not real data

    def test_task_dict_and_priority_coercion(self):
        ri, _ = make_ri()
        decision = ri.request_resources(
            {"name": "job1", "task_type": "indexing", "priority": "background",
             "est": SMALL})
        self.assertTrue(decision.granted, decision.reason)
        self.assertIs(decision.priority, Priority.LOW)
        self.assertIs(coerce_priority(95), Priority.HIGH)
        self.assertIs(coerce_priority("urgent"), Priority.CRITICAL)
        self.assertIs(coerce_priority("nonsense"), Priority.NORMAL)

    def test_deny_when_task_can_never_fit(self):
        ri, _ = make_ri()
        huge = ri.request_resources(
            "monster", priority="normal",
            est={"cpu_cores": 1, "memory_mb": 20_000, "duration_s": 5})
        self.assertTrue(huge.denied)
        self.assertIn("RAM", huge.reason)
        disk = ri.request_resources(
            "hoarder", priority="normal",
            est=dict(SMALL, disk_mb=999_999))
        self.assertTrue(disk.denied)
        self.assertIn("disk", disk.reason)
        # Denied work is not queued for a resume that can never succeed.
        self.assertEqual(ri.status()["deferred"], [])

    def test_safety_margin_protects_reserve_but_critical_may_dip_in(self):
        machine = SimulatedMachine(available_mb=2000.0)  # reserve = 1229 MB
        ri, _ = make_ri(machine)
        est = {"cpu_cores": 0.5, "memory_mb": 1000, "duration_s": 5}
        normal = ri.request_resources("normal_job", priority="normal", est=est)
        self.assertTrue(normal.deferred, normal.reason)
        self.assertIn("safety margin", normal.reason)
        critical = ri.request_resources("emergency", priority="critical",
                                        est=est)
        self.assertTrue(critical.granted, critical.reason)

    def test_concurrency_and_per_priority_caps(self):
        ri, _ = make_ri(policy=Policy(max_concurrency=2))
        self.assertTrue(ri.request_resources("a", "normal", SMALL).granted)
        self.assertTrue(ri.request_resources("b", "normal", SMALL).granted)
        third = ri.request_resources("c", "high", SMALL)
        self.assertTrue(third.deferred)
        self.assertIn("concurrency cap", third.reason)
        self.assertTrue(third.preempt_candidates)  # lower-priority running

        ri2, _ = make_ri()  # default low-priority cap is 1
        self.assertTrue(ri2.request_resources("bg1", "low", SMALL).granted)
        bg2 = ri2.request_resources("bg2", "low", SMALL)
        self.assertTrue(bg2.deferred)
        self.assertIn("low-priority", bg2.reason)

    def test_deferred_low_priority_resumes_after_release(self):
        ri, _ = make_ri(policy=Policy(max_concurrency=1))
        first = ri.request_resources("first", "normal", SMALL)
        waiting = ri.request_resources("background", "low", SMALL)
        self.assertTrue(waiting.deferred)
        result = ri.release_resources(first.grant_id)
        self.assertTrue(result["released"])
        self.assertEqual([d["task_id"] for d in result["resumed"]],
                         ["background"])
        self.assertEqual(ri.status()["deferred"], [])

    def test_deferred_resumes_when_pressure_drops_and_cancel(self):
        machine = SimulatedMachine(available_mb=800.0)  # ~90% used: high
        ri, _ = make_ri(machine)
        waiting = ri.request_resources("bg", "low", SMALL)
        self.assertTrue(waiting.deferred)
        self.assertEqual(ri.resume_deferred(), [])  # still pressured
        machine.available_mb = 6144.0
        resumed = ri.resume_deferred()
        self.assertEqual([d.task_id for d in resumed], ["bg"])

        machine.available_mb = 800.0
        ri.request_resources("bg2", "low", SMALL)
        self.assertTrue(ri.cancel_deferred("bg2"))
        self.assertFalse(ri.cancel_deferred("bg2"))

    def test_unknown_ram_is_cautious_not_invented(self):
        machine = SimulatedMachine()
        ri = ResourceIntelligence(snapshot_provider=lambda: ResourceSnapshot(
            cpu_total_cores=4, cpu_used_fraction=0.1, source="simulated",
            simulated=True))
        decision = ri.request_resources("chat", "normal", SMALL)
        self.assertTrue(decision.granted, decision.reason)
        self.assertIsNone(ri.status()["snapshot"]["memory_total_mb"])

    def test_release_unknown_grant_and_hooks(self):
        ri, _ = make_ri()
        self.assertFalse(ri.release_resources("nope")["released"])
        seen = []
        ri.register_hook("grant", lambda d: seen.append(d.task_id))
        ri.register_hook("grant", lambda d: 1 / 0)  # broken hook: no crash
        ri.request_resources("hooked", "normal", SMALL)
        self.assertEqual(seen, ["hooked"])


class MonitoringAndDegradationTests(unittest.TestCase):
    def test_interval_adapts_idle_vs_load(self):
        idle, _ = make_ri(SimulatedMachine(cpu_used=0.05,
                                           available_mb=7000.0))
        loaded, _ = make_ri(SimulatedMachine(cpu_used=0.95,
                                             available_mb=700.0))
        self.assertGreater(idle.next_monitor_interval(),
                           loaded.next_monitor_interval() * 4)
        self.assertGreaterEqual(loaded.next_monitor_interval(),
                                loaded.policy.min_interval_s)
        self.assertLessEqual(idle.next_monitor_interval(),
                             idle.policy.max_interval_s)

    def test_temporary_spike_vs_permanent_change(self):
        machine = SimulatedMachine(available_mb=4096.0)  # 50% used
        ri, _ = make_ri(machine)
        self.assertEqual(ri.monitor_once().kind, "none")  # baseline
        machine.available_mb = 1500.0                     # spike ~82% used
        self.assertEqual(ri.monitor_once().kind, "temporary")
        machine.available_mb = 4096.0                     # returns
        report = ri.monitor_once()
        self.assertEqual(report.kind, "temporary")
        self.assertIn("returned to baseline", report.detail)

        machine.available_mb = 1500.0                     # sustained now
        kinds = [ri.monitor_once().kind for _ in range(3)]
        self.assertEqual(kinds[-1], "permanent")
        self.assertEqual(ri.monitor_once().kind, "none")  # baseline moved
        self.assertIn("permanent_change",
                      [e["kind"] for e in ri.changelog()])

    def test_graceful_degradation_levels_and_gates(self):
        machine = SimulatedMachine(total_mb=16384.0, available_mb=2100.0)
        ri, _ = make_ri(machine)  # ~87% used -> high
        plan = ri.degradation_plan()
        self.assertEqual(plan["level"], "high")
        self.assertIn("defer_low_priority", plan["actions"])
        self.assertTrue(ri.request_resources("bg", "low", SMALL).deferred)
        self.assertTrue(ri.request_resources("ui", "high", SMALL).granted)

        machine.available_mb = 800.0  # ~95% used -> critical
        self.assertEqual(ri.degradation_level(), "critical")
        self.assertEqual(ri.degradation_plan()["effective_concurrency_cap"], 1)
        self.assertTrue(ri.request_resources("chat", "normal", SMALL).deferred)
        crit = ri.request_resources(
            "emergency", "critical",
            {"cpu_cores": 0.5, "memory_mb": 128, "duration_s": 5})
        # Cap is 1 and "ui" still holds it, so critical defers with
        # preemption candidates rather than crashing through.
        self.assertTrue(crit.deferred)
        self.assertTrue(crit.preempt_candidates)


class PredictionAndLearningTests(unittest.TestCase):
    def test_builtin_profile_and_plan_waves(self):
        ri, _ = make_ri()
        llm = ri.estimate_task_cost("llm_inference")
        self.assertGreaterEqual(llm.memory_mb, 1024)
        plan = ri.plan([
            {"task": "bg", "priority": "low", "est": SMALL},
            {"task": "urgent", "priority": "critical", "est": SMALL},
            {"task": "mid", "priority": "normal", "est": SMALL},
            {"task": "mid2", "priority": "normal", "est": SMALL},
            {"task": "mid3", "priority": "normal", "est": SMALL},
        ])
        self.assertEqual(plan["waves"][0][0]["task_id"], "urgent")
        self.assertTrue(all(len(w) <= plan["concurrency_cap"]
                            for w in plan["waves"]))
        self.assertGreater(plan["predicted_total_duration_s"], 0)
        self.assertTrue(plan["simulated"])

    def test_history_learning_converges_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ri.db")
            ri, _ = make_ri(db_path=db)
            base = {"cpu_cores": 1, "memory_mb": 100, "duration_s": 10}
            errors = []
            for _ in range(6):
                predicted = ri.estimate_task_cost("indexing", base)
                result = ri.record_outcome(
                    "indexing", predicted,
                    {"cpu_cores": 2, "memory_mb": 200, "duration_s": 20})
                errors.append(result["error"])
            self.assertLess(errors[-1], errors[0] / 4)  # predictions improve
            self.assertGreater(ri.correction_factor("indexing"), 1.5)
            # Learned history (median actual) drives bare estimates.
            self.assertEqual(ri.estimate_task_cost("indexing").memory_mb, 200)
            ri.close()
            reopened, _ = make_ri(db_path=db)
            self.assertGreater(reopened.correction_factor("indexing"), 1.5)
            self.assertEqual(
                reopened.estimate_task_cost("indexing").memory_mb, 200)
            reopened.close()

    def test_bad_policy_is_rolled_back_and_logged(self):
        ri, _ = make_ri()
        predicted = {"cpu_cores": 1, "memory_mb": 100, "duration_s": 10}
        for _ in range(5):  # mild, consistent underestimate: policy learns
            ri.record_outcome("scan", predicted,
                              {"cpu_cores": 1.2, "memory_mb": 120,
                               "duration_s": 12})
        learned = ri.correction_factor("scan")
        self.assertGreater(learned, 1.0)
        rolled = False
        for _ in range(8):  # predictions under new policy stay wildly bad
            if ri.record_outcome(
                    "scan", predicted,
                    {"cpu_cores": 4, "memory_mb": 400, "duration_s": 40}
            )["rolled_back"]:
                rolled = True
                break  # stop at the rollback, before re-learning begins
        self.assertTrue(rolled)
        self.assertAlmostEqual(ri.correction_factor("scan"), learned, places=6)
        self.assertIn("policy_rollback", [e["kind"] for e in ri.changelog()])

    def test_release_with_actual_learns(self):
        ri, _ = make_ri()
        decision = ri.request_resources("indexing", "normal", SMALL)
        result = ri.release_resources(
            decision.grant_id,
            actual={"cpu_cores": 1, "memory_mb": 512, "duration_s": 10})
        self.assertIsNotNone(result["learning"])
        self.assertGreater(result["learning"]["error"], 0)


class UpgradeDetectionTests(unittest.TestCase):
    def test_baseline_upgrade_downgrade_and_jitter(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ri.db")
            changelog = Path(tmp) / "changelog.json"
            ri, _ = make_ri(db_path=db, changelog_json_path=changelog)
            base = HardwareProfile(cpu_cores=4, memory_total_mb=8192,
                                   disk_total_mb=256_000, platform="Windows")
            first = ri.check_for_upgrade(base)
            self.assertTrue(first.baseline_recorded)
            self.assertFalse(first.changed)
            jitter = HardwareProfile(cpu_cores=4, memory_total_mb=8250,
                                     disk_total_mb=256_000,
                                     platform="Windows")
            self.assertFalse(ri.check_for_upgrade(jitter).changed)
            upgraded = HardwareProfile(cpu_cores=8, memory_total_mb=16384,
                                       disk_total_mb=512_000,
                                       platform="Windows")
            report = ri.check_for_upgrade(upgraded)
            self.assertTrue(report.changed)
            self.assertTrue(report.is_upgrade)
            self.assertEqual({c["field"] for c in report.changes},
                             {"cpu_cores", "memory_total_mb", "disk_total_mb"})
            downgrade = ri.check_for_upgrade(base)
            self.assertTrue(downgrade.is_downgrade)
            kinds = [e["kind"] for e in ri.changelog()]
            self.assertIn("upgrade", kinds)
            self.assertIn("downgrade", kinds)
            # JSON mirror persisted alongside SQLite.
            entries = json.loads(changelog.read_text(encoding="utf-8"))
            self.assertIn("upgrade", [e["kind"] for e in entries])
            ri.close()
            # Persisted profile survives reopening: no phantom change.
            reopened, _ = make_ri(db_path=db)
            self.assertFalse(reopened.check_for_upgrade(base).changed)
            reopened.close()

    def test_compare_profiles_mixed_change(self):
        old = HardwareProfile(cpu_cores=4, memory_total_mb=8192)
        new = HardwareProfile(cpu_cores=8, memory_total_mb=4096)
        report = compare_profiles(old, new)
        self.assertTrue(report.changed)
        self.assertFalse(report.is_upgrade)
        self.assertFalse(report.is_downgrade)


class HardwareDiscoveryIntegrationTests(unittest.TestCase):
    def _with_module(self, module, fn):
        sentinel = object()
        previous = sys.modules.get("eve.hardware_discovery", sentinel)
        if module is None:
            sys.modules["eve.hardware_discovery"] = None  # import fails
        else:
            sys.modules["eve.hardware_discovery"] = module
        try:
            return fn()
        finally:
            if previous is sentinel:
                sys.modules.pop("eve.hardware_discovery", None)
            else:
                sys.modules["eve.hardware_discovery"] = previous

    def test_uses_hardware_discovery_when_present(self):
        fake = types.ModuleType("eve.hardware_discovery")
        fake.discover_hardware = lambda: {  # noqa: E731
            "cpu_cores": 8, "ram_total_bytes": 16 * 1024 ** 3,
            "ram_available_bytes": 12 * 1024 ** 3, "cpu_load": 25,
            "cpu_model": "Simulated CPU", "platform": "SimulatedOS"}
        ri = ResourceIntelligence()
        snapshot = self._with_module(fake, ri.current_snapshot)
        self.assertEqual(snapshot.source, "hardware_discovery")
        self.assertEqual(snapshot.cpu_total_cores, 8)
        self.assertAlmostEqual(snapshot.memory_total_mb, 16384, delta=1)
        self.assertAlmostEqual(snapshot.cpu_used_fraction, 0.25)
        profile = self._with_module(fake, ri.current_profile)
        self.assertEqual(profile.cpu_model, "Simulated CPU")

    def test_nested_hardware_discovery_schema(self):
        # The real eve.hardware_discovery returns nested sections.
        fake = types.ModuleType("eve.hardware_discovery")
        fake.discover_hardware = lambda: {  # noqa: E731
            "platform_kind": "Linux",
            "cpu": {"model": "Sim CPU", "logical_threads": 8,
                    "utilization_percent": 50.0},
            "memory": {"total_bytes": 16 * 1024 ** 3,
                       "available_bytes": 8 * 1024 ** 3},
            "storage": {"total_bytes": 512 * 1024 ** 3,
                        "available_bytes": 256 * 1024 ** 3},
            "gpu": {"devices": [{"name": "Sim GPU"}]},
            "os": {"platform": "SimOS-1"}}
        ri = ResourceIntelligence()
        snapshot = self._with_module(fake, ri.current_snapshot)
        self.assertEqual(snapshot.source, "hardware_discovery")
        self.assertEqual(snapshot.cpu_total_cores, 8)
        self.assertAlmostEqual(snapshot.memory_available_mb, 8192, delta=1)
        self.assertAlmostEqual(snapshot.cpu_used_fraction, 0.5)
        profile = self._with_module(fake, ri.current_profile)
        self.assertEqual(profile.gpu, "Sim GPU")
        self.assertEqual(profile.platform, "SimOS-1")

    def test_fallback_when_discovery_absent_or_broken(self):
        ri = ResourceIntelligence()
        snapshot = self._with_module(None, ri.current_snapshot)
        self.assertEqual(snapshot.source, "fallback")
        self.assertGreaterEqual(snapshot.cpu_total_cores, 1)
        broken = types.ModuleType("eve.hardware_discovery")
        broken.discover_hardware = lambda: 1 / 0  # noqa: E731
        snapshot = self._with_module(broken, ri.current_snapshot)
        self.assertEqual(snapshot.source, "fallback")


class StressSimulatedTests(unittest.TestCase):
    """Stress on a SIMULATED machine: caps and accounting must hold."""

    def test_stress_500_simulated_requests(self):
        ri, _ = make_ri(policy=Policy(max_concurrency=4))
        decisions = []
        for i in range(500):
            priority = ["low", "normal", "high", "critical"][i % 4]
            decisions.append(ri.request_resources(
                f"task-{i}", priority,
                {"cpu_cores": 0.5, "memory_mb": 256, "duration_s": 5}))
        self.assertTrue(all(d.reason for d in decisions))
        self.assertTrue(all(d.simulated for d in decisions))
        status = ri.status()
        self.assertLessEqual(len(status["running"]), 4)
        granted = [d for d in decisions if d.granted]
        self.assertEqual(len(granted), len(status["running"]))
        # Releasing everything drains the deferred queue in waves.
        for _ in range(200):
            running = ri.status()["running"]
            if not running:
                break
            for allocation in running:
                ri.release_resources(allocation["grant_id"])
        self.assertEqual(ri.status()["deferred"], [])
        self.assertEqual(ri.status()["running"], [])

    def test_stress_concurrent_simulated_requests(self):
        ri, _ = make_ri(policy=Policy(max_concurrency=4))
        errors = []

        def worker(n):
            try:
                for i in range(50):
                    ri.request_resources(f"t{n}-{i}", "normal", SMALL)
                    ri.monitor_once()
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,))
                   for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(ri.status()["running"]), 4)


if __name__ == "__main__":
    unittest.main()

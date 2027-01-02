"""v0.8: all four owner missions, governed through the Critic."""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from eve.missions import MissionStore
from eve.runtime import ColonyRuntime
from eve.zooids.critic import CriticZooid
from eve.core.bus import NeuralBus


class TaskMissionTests(unittest.TestCase):
    def test_priority_order_and_completion(self):
        with MissionStore() as store:
            store.add_task("buy coffee")
            store.add_task("!ship v0.8")
            tasks = store.open_tasks()
            self.assertEqual(tasks[0]["text"], "ship v0.8")
            self.assertTrue(store.complete_task(tasks[0]["id"]))
            self.assertEqual(len(store.open_tasks()), 1)
            self.assertFalse(store.complete_task(999))


class WatcherMissionTests(unittest.TestCase):
    def test_baseline_then_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("one")
            with MissionStore() as store:
                first = store.watch(root)
                self.assertTrue(first["baseline"])
                (root / "a.txt").write_text("two")
                (root / "b.txt").write_text("new")
                diff = store.watch(root)
                self.assertEqual(diff["added"], ["b.txt"])
                self.assertEqual(diff["modified"], ["a.txt"])
                (root / "b.txt").unlink()
                self.assertEqual(store.watch(root)["deleted"], ["b.txt"])


class JournalMissionTests(unittest.TestCase):
    def test_journal_quiz_and_search(self):
        with MissionStore() as store:
            store.add_journal(
                "JavaScript closures",
                "a closure captures variables from its outer scope",
            )
            quiz = store.quiz()
            self.assertEqual(quiz["topic"], "JavaScript closures")
            score = store.check_answer(
                quiz["note"], "closure captures outer variables"
            )
            self.assertGreaterEqual(score, 0.35)
            hits = store.search_memory("closure scope")
            self.assertTrue(hits and hits[0]["source"].startswith("journal:"))


class HabitMissionTests(unittest.TestCase):
    def test_streak_counts_consecutive_days(self):
        with MissionStore() as store:
            today = date.today()
            for offset in (2, 1, 0):
                store.log_habit(
                    "coding", (today - timedelta(days=offset)).isoformat()
                )
            self.assertEqual(store.habit_streak("coding"), 3)
            stats = store.habit_stats()
            self.assertEqual(stats[0]["total_days"], 3)


class GovernedMissionTests(unittest.TestCase):
    def test_missions_run_through_critic(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("Task #1", runtime.handle("/task ship it"))
            self.assertIn("ship it", runtime.handle("/tasks"))
            self.assertIn("سلسلة الاستمرار: 1",
                          runtime.handle("/habit coding"))
            executed = [
                e for e in runtime.colony.log
                if e.type.value == "action.executed"
                and e.payload.get("action_kind") == "mission"
            ]
            self.assertEqual(len(executed), 2)

    def test_critic_rejects_unknown_mission(self):
        critic = CriticZooid(NeuralBus())
        reasons = critic.review(
            {
                "action_kind": "mission",
                "mission": "world_domination",
                "response_text": "take over",
                "confidence": 0.95,
            }
        )
        self.assertTrue(any("unknown mission" in r for r in reasons))


if __name__ == "__main__":
    unittest.main()

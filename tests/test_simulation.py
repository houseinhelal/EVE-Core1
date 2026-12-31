import unittest

from eve.core.bus import NeuralBus
from eve.core.internal_state import InternalState
from eve.environment.grid import GridWorld
from eve.simulation import Simulation
from eve.simulation.zooids import WorldReasoningZooid
from eve.zooids.critic import CriticZooid


class TestGridWorld(unittest.TestCase):
    def test_deterministic_world(self):
        a, b = GridWorld(seed=7), GridWorld(seed=7)
        self.assertEqual(a.resources, b.resources)
        self.assertEqual(a.hazards, b.hazards)

    def test_move_collects_resource(self):
        world = GridWorld(seed=1)
        world.resources = {(1, 0)}
        world.hazards = set()
        result = world.apply("move", "east")
        self.assertEqual(result.collected, 1)
        self.assertEqual(world.position, (1, 0))
        self.assertGreater(result.energy_delta, 0)

    def test_hazard_never_moves_colony(self):
        world = GridWorld(seed=1)
        world.hazards = {(1, 0)}
        result = world.apply("move", "east")
        self.assertTrue(result.hit_hazard)
        self.assertEqual(world.position, (0, 0))


class TestInternalState(unittest.TestCase):
    def test_curiosity_falls_when_energy_low(self):
        state = InternalState(energy=20, curiosity=0.5)
        state.after_step(-2)
        self.assertLess(state.curiosity, 0.5)
        self.assertFalse(state.should_explore)

    def test_uncertainty_falls_as_world_is_mapped(self):
        state = InternalState()
        state.after_step(-2, visited_new_cell=True)
        self.assertLess(state.uncertainty, 1.0)


class TestCriticWorldRules(unittest.TestCase):
    def setUp(self):
        self.critic = CriticZooid(NeuralBus())

    def _move(self, **overrides):
        proposal = {
            "action_kind": "move",
            "direction": "east",
            "target_is_hazard": False,
            "predicted_energy_cost": 2,
            "energy": 50,
            "confidence": 0.9,
            "external": False,
            "self_modification": False,
        }
        proposal.update(overrides)
        return proposal

    def test_safe_move_approved(self):
        self.assertEqual(self.critic.review(self._move()), [])

    def test_hazard_move_rejected(self):
        reasons = self.critic.review(self._move(target_is_hazard=True))
        self.assertTrue(any("hazard" in r for r in reasons))

    def test_unaffordable_move_rejected(self):
        reasons = self.critic.review(self._move(energy=1))
        self.assertTrue(any("energy" in r for r in reasons))


class TestAdaptation(unittest.TestCase):
    """Same perception, different internal state => different decision."""

    def _perception(self):
        return {
            "position": [3, 3],
            "adjacent": {
                "north": {"target": [3, 2], "cell": "empty"},
                "south": {"target": [3, 4], "cell": "empty"},
                "west": {"target": [2, 3], "cell": "empty"},
                "east": {"target": [4, 3], "cell": "empty"},
            },
            "visit_counts": {"3,2": 5, "3,4": 5, "2,3": 5, "4,3": 0},
            "remembered_resources": [[3, 0]],
        }

    def test_low_energy_exploits_memory(self):
        reasoning = WorldReasoningZooid(
            NeuralBus(), InternalState(energy=20, curiosity=0.9)
        )
        proposal = reasoning.decide(self._perception())
        self.assertEqual(proposal["direction"], "north")  # toward resource
        self.assertIn("remembered", proposal["rationale"])

    def test_high_energy_curiosity_explores(self):
        reasoning = WorldReasoningZooid(
            NeuralBus(), InternalState(energy=95, curiosity=0.9, uncertainty=1.0)
        )
        proposal = reasoning.decide(self._perception())
        self.assertEqual(proposal["direction"], "east")  # unvisited cell
        self.assertIn("explore", proposal["rationale"])


class TestSimulation(unittest.TestCase):
    def test_survival_mission_metrics(self):
        with Simulation(seed=42) as simulation:
            metrics = simulation.run(max_steps=100)
        self.assertEqual(metrics.steps_survived, 100)
        self.assertGreater(metrics.resources_collected, 0)
        self.assertEqual(metrics.hazard_hits, 0)
        self.assertGreater(metrics.cells_visited, 5)
        self.assertLess(metrics.final_uncertainty, metrics.initial_uncertainty)

    def test_same_seed_same_outcome(self):
        with Simulation(seed=123) as a:
            first = a.run(max_steps=80)
        with Simulation(seed=123) as b:
            second = b.run(max_steps=80)
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.positions, second.positions)

    def test_events_are_persisted(self):
        with Simulation(seed=42) as simulation:
            simulation.run(max_steps=10)
            # 6 events per governed cycle.
            self.assertEqual(simulation.memory.count(), 60)


if __name__ == "__main__":
    unittest.main()

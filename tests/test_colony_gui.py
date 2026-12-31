"""v0.23: the living-colony interface."""

import unittest

from eve.gui import ColonyView


class ColonyViewTests(unittest.TestCase):
    def test_cells_orbit(self):
        view = ColonyView()
        first = view.positions()
        view.tick()
        self.assertNotEqual(first, view.positions())
        self.assertEqual(len(first), 8)

    def test_active_cell_lights_by_request(self):
        view = ColonyView()
        self.assertEqual(view.activate_for("ابني لي موقع"), "builder")
        self.assertEqual(view.activate_for("عايز أعمل قناة"), "digital_income")
        self.assertIsNone(view.activate_for("سلام"))


if __name__ == "__main__":
    unittest.main()

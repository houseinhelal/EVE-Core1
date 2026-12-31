"""v0.18: treating every audit point."""

import tempfile
import unittest
from pathlib import Path

from eve import life_fields, office, voice
from eve.backup import backup_memory
from eve.live_data import weather
from eve.missions import MissionStore


class AuditFixTests(unittest.TestCase):
    def test_office_and_ledger(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.txt").write_text("x", encoding="utf-8")
            Path(folder, "b.txt").write_text("x", encoding="utf-8")
            report = office.organize_report(folder)
            self.assertEqual(len(report["duplicate_groups"]), 1)
        ledger = office.Ledger()
        ledger.record("income", "بيع", 1000, "2026-12-31")
        ledger.record("expense", "شحن", 300, "2026-12-31")
        self.assertEqual(ledger.report("2026-12")["net"], 700)
        outline = office.research_outline("موضوع")
        self.assertEqual(len(outline["structure"]), 8)

    def test_life_fields_frank_limits(self):
        self.assertEqual(life_fields.bmi(70, 1.75)["category"], "طبيعي")
        self.assertTrue(any("مش محامي" in item
                            for item in life_fields.contract_checklist()))
        self.assertEqual(len(life_fields.study_plan("فيزياء", 30, 2)["plan"]), 3)

    def test_voice_and_weather_honest_shapes(self):
        self.assertIn("available", voice.listen())
        report = weather()
        self.assertTrue("temperature_c" in report or "error" in report)

    def test_backup_and_inference(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "eve.db")
            store = MissionStore(db)
            store.set_profile("goal", "ابني EVE")
            store.add_task("مهمة")
            self.assertTrue(store.infer())
            result = backup_memory(db, str(Path(folder) / "backups"))
            self.assertTrue(Path(result["backup"]).is_file())

    def test_runner_modules_importable(self):
        from eve.guardian import runner as guardian_runner
        from eve.simulation import runner as simulation_runner

        self.assertTrue(hasattr(guardian_runner, "Guardian"))
        self.assertTrue(hasattr(simulation_runner, "Simulation"))


if __name__ == "__main__":
    unittest.main()

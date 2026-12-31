"""v0.11: cybersecurity (defensive), physics, engineering."""

import unittest

from eve import fields
from eve.runtime import ColonyRuntime


class CyberTests(unittest.TestCase):
    def test_weak_password_called_out(self):
        self.assertEqual(fields.password_strength("123456")["level"], "ضعيفة جدًا")

    def test_strong_password_recognized(self):
        report = fields.password_strength("Tr7!kQ9#mZ2$xL8p")
        self.assertEqual(report["level"], "قوية")

    def test_phishing_url_flagged(self):
        report = fields.analyze_url("http://google-login.xyz/verify")
        self.assertTrue(report["reasons"])
        self.assertIn("خطر", report["verdict"])

    def test_clean_url_no_false_alarm(self):
        report = fields.analyze_url("https://github.com/houseinhelal")
        self.assertEqual(report["reasons"], [])


class PhysicsEngineeringTests(unittest.TestCase):
    def test_kinetic_energy(self):
        r = fields.physics("kinetic_energy", mass=2, velocity=3)
        self.assertEqual(r["result"], 9.0)
        self.assertEqual(r["unit"], "joule")

    def test_ohm_and_torque(self):
        self.assertEqual(
            fields.physics("ohm_current", voltage=12, resistance=4)["result"], 3.0)
        self.assertEqual(
            fields.engineering("torque", force=10, radius=0.5)["result"], 5.0)

    def test_unknown_formula_honest(self):
        self.assertIn("error", fields.physics("warp_drive"))


class RuntimeFieldTests(unittest.TestCase):
    def test_arabic_field_requests(self):
        with ColonyRuntime(db_path=":memory:") as runtime:
            self.assertIn("خطر", runtime.handle(
                "الرابط ده آمن؟ http://google-login.xyz/verify"))
            self.assertIn("joule", runtime.handle("احسب طاقة حركة كتلة 2 وسرعة 3"))
            self.assertIn("قوية", runtime.handle("قيس كلمة السر: Tr7!kQ9#mZ2$xL8p"))


if __name__ == "__main__":
    unittest.main()


class LabTests(unittest.TestCase):
    def test_offensive_gate_refuses_others(self):
        from eve import lab

        self.assertFalse(lab.authorize_target("example.com")["allowed"])
        self.assertTrue(lab.authorize_target("127.0.0.1")["allowed"])
        self.assertTrue(
            lab.authorize_target("my-pc", {"my-pc"})["allowed"])
        refused = lab.scan_local_services("example.com")
        self.assertTrue(refused["refused"])

    def test_password_attack_simulation(self):
        from eve import lab

        weak = lab.simulate_password_attack(20)
        strong = lab.simulate_password_attack(90)
        self.assertIn("ثانية", weak["estimated_crack_time"])
        self.assertIn("سنة", strong["estimated_crack_time"])

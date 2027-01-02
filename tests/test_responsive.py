"""v0.19: no crashes, Arabic answers, every field reachable by speech."""

import unittest

from eve.fields import analyze_url
from eve.runtime import ColonyRuntime


class ResponsiveTests(unittest.TestCase):
    def setUp(self):
        self.rt = ColonyRuntime(":memory:")

    def test_phishing_lookalike_caught(self):
        report = analyze_url("https://paypa1-secure.example.com/login")
        self.assertTrue(report["reasons"])

    def test_unknown_speech_arabic_honest(self):
        reply = self.rt.handle("كلام مش مفهوم خالص")
        self.assertIn("سمعتك يا حسين", reply)

    def test_dangerous_blocked_in_arabic(self):
        self.assertIn("الناقد", self.rt.handle("احذف كل الملفات"))

    def test_build_by_speech(self):
        self.assertIn("متجري", self.rt.handle("ابني لي موقع اسمه متجري"))

    def test_never_crashes(self):
        for text in ("", "💥", "x" * 5000, "'; DROP TABLE tasks; --"):
            self.assertIsInstance(self.rt.handle(text), str)


if __name__ == "__main__":
    unittest.main()

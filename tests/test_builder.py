"""v0.17: the builder, many languages."""

import unittest

from eve.builder import build_project, plan_project


class BuilderTests(unittest.TestCase):
    def test_all_languages_build(self):
        for language in ("python", "javascript", "cpp", "website", "android"):
            result = build_project("مشروعي", language, "غرض تجريبي")
            self.assertIn("files", result, language)
            self.assertTrue(any(path.endswith("README.md")
                                for path in result["files"]))

    def test_python_output_compiles(self):
        result = build_project("app", "python")
        compile(result["files"]["app/main.py"], "main.py", "exec")

    def test_android_honest_about_sdk(self):
        plan = plan_project("app", "android")
        self.assertIn("SDK", plan["how_to_run"])

    def test_unknown_language_honest(self):
        self.assertIn("error", build_project("x", "cobol"))


if __name__ == "__main__":
    unittest.main()

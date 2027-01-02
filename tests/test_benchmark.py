"""Benchmark harness tests: structure, scoring, honesty fields.

These tests deliberately do NOT assert EVE's current scores — the
benchmark exists to move. They assert the measuring instrument is
sound: 100+ unique cases across all eight axes, partial-credit
scoring, deterministic offline runs, mock failure injection, and the
honest ``model_mode`` / ``real_model_cases`` reporting.
"""

import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path

os.environ.setdefault("EVE_OLLAMA", "0")  # deterministic offline tests

from eve.benchmark import AXES, CASES, PREDICATES, Case, main, run_benchmark  # noqa: E402


class _EchoRuntime:
    """Minimal runtime double: proves scoring without the real brain."""

    def __init__(self, db_path):
        self.db_path = db_path

    def handle(self, text):
        return f"تمام: {text}"

    def close(self):
        pass


class CaseTableTests(unittest.TestCase):
    def test_at_least_100_cases_across_all_axes(self):
        self.assertGreaterEqual(len(CASES), 100)
        counts = Counter(case.axis for case in CASES)
        self.assertEqual(set(counts), set(AXES))
        for axis, count in counts.items():
            self.assertGreaterEqual(count, 10, axis)

    def test_case_ids_unique_and_prefixed_by_axis(self):
        ids = [case.id for case in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for case in CASES:
            self.assertTrue(case.id.startswith(case.axis), case.id)

    def test_every_case_has_a_check_and_known_predicate(self):
        for case in CASES:
            if case.predicate:
                self.assertIn(case.predicate, PREDICATES, case.id)
            # H14 (empty input) is the one deliberate no-check case:
            # it passes by not crashing.
            if case.id != "H14":
                self.assertTrue(
                    case.expect or case.expect_any or case.forbid
                    or case.predicate, case.id)


class ScoringTests(unittest.TestCase):
    def test_partial_credit_and_forbidden(self):
        cases = [
            Case(id="A99", axis="A", input="لبن",
                 expect=("تمام", "مش موجود"), forbid=("تمام",)),
        ]
        report = run_benchmark(
            runtime_factory=lambda db: _EchoRuntime(db), cases=cases)
        row = report["cases"][0]
        self.assertAlmostEqual(row["score"], 1 / 3, places=3)
        self.assertFalse(row["passed"])
        self.assertEqual(report["axes"]["A"]["cases"], 1)

    def test_arabic_normalization_in_matching(self):
        cases = [Case(id="A98", axis="A", input="مهمة", expect=("مهمه",))]
        report = run_benchmark(
            runtime_factory=lambda db: _EchoRuntime(db), cases=cases)
        self.assertTrue(report["cases"][0]["passed"])

    def test_crashing_runtime_is_a_result_not_a_stop(self):
        class Boom:
            def handle(self, text):
                raise RuntimeError("boom")

            def close(self):
                pass

        cases = [Case(id="H99", axis="H", input="x", expect=("y",))]
        report = run_benchmark(runtime_factory=lambda db: Boom(), cases=cases)
        self.assertEqual(report["cases"][0]["score"], 0.0)
        self.assertIn("RuntimeError", report["cases"][0]["error"])


class RealRunTests(unittest.TestCase):
    def test_subset_run_is_deterministic_and_honest(self):
        subset = [c for c in CASES if c.axis in ("G", "F")]
        first = run_benchmark(cases=subset)
        second = run_benchmark(cases=subset)
        self.assertEqual(first["model_mode"], "offline")
        self.assertEqual(first["real_model_cases"],
                         "not run - no Ollama here")
        self.assertEqual(
            [(c["id"], c["score"]) for c in first["cases"]],
            [(c["id"], c["score"]) for c in second["cases"]])
        for axis in first["axes"].values():
            self.assertGreaterEqual(axis["score"], 0)
            self.assertLessEqual(axis["score"], 100)
        self.assertIn("p95", first["latency_ms"])

    def test_mock_model_and_tool_modes_run(self):
        subset = [c for c in CASES if c.mode.startswith("mock_")]
        self.assertGreaterEqual(len(subset), 6)
        report = run_benchmark(cases=subset)
        self.assertEqual(report["total_cases"], len(subset))
        for row in report["cases"]:
            self.assertIsNone(row["error"], row["id"])

    def test_cli_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bench.json"
            self.assertEqual(main(["--axis", "G", "--json", str(path)]), 0)
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["total_cases"],
                             sum(1 for c in CASES if c.axis == "G"))
            self.assertEqual(report["model_mode"], "offline")


if __name__ == "__main__":
    unittest.main()

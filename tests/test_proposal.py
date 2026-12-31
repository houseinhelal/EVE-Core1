import tempfile
import unittest
from pathlib import Path

from eve.core.bus import NeuralBus
from eve.guardian import Guardian
from eve.guardian.checks import Finding
from eve.guardian.proposal import build_proposal
from eve.zooids.critic import CriticZooid

MISSING_DOC = Finding(
    "warning",
    "docs/architecture.md",
    "required document is missing",
    "restore the document so the project stays understandable",
)


class TestProposal(unittest.TestCase):
    def test_missing_doc_becomes_proposal(self):
        proposal = build_proposal([MISSING_DOC])
        self.assertIsNotNone(proposal)
        self.assertIn("docs/architecture.md", proposal.changes)
        self.assertIn("Findings addressed", proposal.body)
        self.assertEqual(proposal.branch, "eve/guardian-proposal")

    def test_healthy_repo_has_no_proposal(self):
        self.assertIsNone(build_proposal([]))

    def test_unfixable_finding_has_no_proposal(self):
        finding = Finding("error", "eve/main.py", "syntax error", "fix it")
        self.assertIsNone(build_proposal([finding]))

    def test_critic_approves_docs_proposal(self):
        proposal = build_proposal([MISSING_DOC])
        reasons = CriticZooid(NeuralBus()).review(proposal.critic_payload())
        self.assertEqual(reasons, [])

    def test_critic_blocks_workflow_changes(self):
        payload = {
            "action_kind": "propose_pr",
            "changed_paths": [".github/workflows/tests.yml"],
            "confidence": 0.9,
            "external": False,
            "self_modification": False,
        }
        reasons = CriticZooid(NeuralBus()).review(payload)
        self.assertTrue(any("workflows" in r for r in reasons))

    def test_critic_blocks_code_changes(self):
        payload = {
            "action_kind": "propose_pr",
            "changed_paths": ["eve/main.py"],
            "confidence": 0.9,
            "external": False,
            "self_modification": False,
        }
        reasons = CriticZooid(NeuralBus()).review(payload)
        self.assertTrue(any("only touch docs" in r for r in reasons))

    def test_guardian_writes_approved_proposal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / "eve").mkdir(parents=True)
            (root / "README.md").write_text("# demo\n", encoding="utf-8")
            (root / "eve" / "__init__.py").write_text("", encoding="utf-8")
            out = Path(tmp) / "out"
            with Guardian(root=root, run_tests=False) as guardian:
                report = guardian.run(propose_pr=True, proposal_dir=out)
            self.assertIsNotNone(report.proposal)
            self.assertTrue(report.proposal_approved)
            self.assertTrue((out / "guardian-proposal.json").exists())
            self.assertTrue((out / "guardian-proposal.md").exists())


if __name__ == "__main__":
    unittest.main()

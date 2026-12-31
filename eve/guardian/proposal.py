"""Guardian proposals as pull requests (v0.4).

The guardian may only propose changes it can make safely and
mechanically — currently: creating a missing required document from
a stub. Everything else stays a report for a human. A proposal is a
branch name, a PR title/body, and file changes; publishing it (via
GitHub) is a separate, human-approved step, and merging is always
the human's decision. Zero budget: no tokens or services in the repo.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from eve.guardian.checks import REQUIRED_DOCS, Finding

# The only paths a guardian proposal may ever touch.
ALLOWED_PREFIXES = ("docs/",)
ALLOWED_FILES = {"README.md"}

_DOC_STUBS = {
    "README.md": "# Project\n\nTODO: describe this project.\n",
    "docs/architecture.md": "# Architecture\n\nTODO: describe the architecture.\n",
    "docs/principles.md": "# Principles\n\nTODO: list the project principles.\n",
}


@dataclass
class Proposal:
    branch: str
    title: str
    body: str
    changes: dict[str, str] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "branch": self.branch,
            "title": self.title,
            "body": self.body,
            "changes": dict(self.changes),
            "findings": [f.to_dict() for f in self.findings],
        }

    def critic_payload(self) -> dict:
        """The proposal as the Critic gate sees it."""
        return {
            "mission": "guardian",
            "action_kind": "propose_pr",
            "response_text": self.title,
            "confidence": 0.9,
            "external": False,
            "self_modification": False,
            "changed_paths": sorted(self.changes),
            "findings": [f.to_dict() for f in self.findings],
        }


def build_proposal(findings: list[Finding]) -> Proposal | None:
    """Turn findings into a safe PR proposal, or None if there is
    nothing the guardian may fix mechanically."""
    changes: dict[str, str] = {}
    addressed: list[Finding] = []
    for finding in findings:
        if finding.path in REQUIRED_DOCS and "missing" in finding.message:
            changes[finding.path] = _DOC_STUBS.get(
                finding.path, f"# {Path(finding.path).stem}\n\nTODO.\n"
            )
            addressed.append(finding)
    if not changes:
        return None

    lines = [
        "## Guardian proposal",
        "",
        "The EVE code guardian found issues it can fix safely and "
        "mechanically. This pull request was proposed through the "
        "Critic gate; merging is a human decision.",
        "",
        "### Findings addressed",
    ]
    for finding in addressed:
        lines.append(
            f"- [{finding.severity}] `{finding.path}`: {finding.message} "
            f"-> {finding.suggestion}"
        )
    other = [f for f in findings if f not in addressed]
    if other:
        lines += ["", "### Other findings (not auto-fixed, for a human)"]
        for finding in other:
            lines.append(
                f"- [{finding.severity}] `{finding.path}`: {finding.message} "
                f"-> {finding.suggestion}"
            )
    lines += [
        "",
        "### Checklist",
        "- [ ] CI is green",
        "- [ ] A human reviewed every changed file",
        "- [ ] Zero budget: no paid service was used",
    ]
    return Proposal(
        branch="eve/guardian-proposal",
        title="Guardian proposal: restore missing documentation",
        body="\n".join(lines) + "\n",
        changes=changes,
        findings=addressed,
    )


def write_proposal(proposal: Proposal, directory: str | Path) -> tuple[Path, Path]:
    """Dry-run publishing: write the proposal as JSON + Markdown."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "guardian-proposal.json"
    md_path = directory / "guardian-proposal.md"
    json_path.write_text(
        json.dumps(proposal.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    md_path.write_text(
        f"# {proposal.title}\n\nBranch: `{proposal.branch}`\n\n{proposal.body}",
        encoding="utf-8",
    )
    return json_path, md_path

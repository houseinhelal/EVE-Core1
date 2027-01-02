"""Guardian proposals as pull requests (v0.4, extended in v0.7).

The guardian may only propose changes it can make safely and
mechanically: creating a missing required document from a stub, and
doc hygiene fixes (H1 title, trailing whitespace, final newline) in
README.md / docs/. Everything else stays a report for a human. A proposal is a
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


_HYGIENE_MARKERS = ("no H1 title", "trailing whitespace", "no final newline")


def _is_doc_path(path: str) -> bool:
    # "docs/../eve/x.py" starts with docs/ but resolves outside it;
    # a proposal must never carry such a path to a publishing step.
    import posixpath

    if not isinstance(path, str) or not path or "\\" in path:
        return False
    if path.startswith("/") or ":" in path.split("/", 1)[0]:
        return False
    normalized = posixpath.normpath(path)
    if normalized != path:
        return False
    return normalized in ALLOWED_FILES or (
        normalized.startswith(ALLOWED_PREFIXES)
        and len(normalized) > len("docs/")
    )


def fix_doc_hygiene(path: str, text: str) -> str:
    """Mechanical, content-preserving doc fixes."""
    lines = [line.rstrip() for line in text.splitlines()]
    fixed = "\n".join(lines).strip("\n")
    if not fixed.lstrip().startswith("# "):
        title = Path(path).stem.replace("-", " ").replace("_", " ").title()
        fixed = f"# {title}\n\n{fixed}"
    return fixed + "\n"


def build_proposal(
    findings: list[Finding], root: str | Path | None = None
) -> Proposal | None:
    """Turn findings into a safe PR proposal, or None if there is
    nothing the guardian may fix mechanically. ``root`` enables the
    v0.7 doc-hygiene fixes, which need the current file contents."""
    changes: dict[str, str] = {}
    addressed: list[Finding] = []
    for finding in findings:
        if finding.path in REQUIRED_DOCS and "missing" in finding.message:
            changes[finding.path] = _DOC_STUBS.get(
                finding.path, f"# {Path(finding.path).stem}\n\nTODO.\n"
            )
            addressed.append(finding)
        elif (
            root is not None
            and _is_doc_path(finding.path)
            and any(marker in finding.message for marker in _HYGIENE_MARKERS)
        ):
            source = Path(root) / finding.path
            if not source.exists():
                continue
            current = changes.get(
                finding.path, source.read_text(encoding="utf-8")
            )
            fixed = fix_doc_hygiene(finding.path, current)
            if fixed != current:
                changes[finding.path] = fixed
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
        title="Guardian proposal: safe documentation fixes",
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

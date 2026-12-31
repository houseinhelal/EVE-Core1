"""Local, zero-budget repository checks.

Everything here runs offline with the Python standard library:
syntax, the test suite, TODO markers, required docs, and a
zero-budget guard that flags non-stdlib runtime imports.
"""

from __future__ import annotations

import ast
import io
import tokenize
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

REQUIRED_DOCS = ["README.md", "docs/architecture.md", "docs/principles.md"]


@dataclass
class Finding:
    severity: str  # "error" | "warning"
    path: str
    message: str
    suggestion: str

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "path": self.path,
            "message": self.message,
            "suggestion": self.suggestion,
        }


def _python_files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*.py")
        if "__pycache__" not in p.parts and ".venv" not in p.parts
    )


def check_syntax(root: Path) -> list[Finding]:
    findings = []
    for path in _python_files(root):
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            findings.append(
                Finding(
                    "error",
                    str(path.relative_to(root)),
                    f"syntax error: {exc.msg} (line {exc.lineno})",
                    "fix the syntax error, then re-run the guardian",
                )
            )
    return findings


def check_todos(root: Path) -> list[Finding]:
    """Only real comments count, not strings mentioning the markers."""
    findings = []
    for path in _python_files(root):
        try:
            with path.open("rb") as handle:
                tokens = list(tokenize.tokenize(handle.readline))
        except (SyntaxError, tokenize.TokenError):
            continue  # the syntax check reports this file already
        for token in tokens:
            if token.type == tokenize.COMMENT and (
                "TODO" in token.string or "FIXME" in token.string
            ):
                findings.append(
                    Finding(
                        "warning",
                        str(path.relative_to(root)),
                        f"unresolved marker at line {token.start[0]}: "
                        f"{token.string.strip()}",
                        "resolve it or turn it into a tracked issue",
                    )
                )
    return findings


def check_required_docs(root: Path) -> list[Finding]:
    return [
        Finding(
            "warning",
            doc,
            "required document is missing",
            "restore the document so the project stays understandable",
        )
        for doc in REQUIRED_DOCS
        if not (root / doc).exists()
    ]


def check_zero_budget(root: Path) -> list[Finding]:
    """Runtime code (eve/) may import only the standard library and
    itself, so the project can never quietly gain a paid dependency."""
    findings = []
    stdlib = sys.stdlib_module_names
    for path in _python_files(root / "eve") if (root / "eve").exists() else []:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue  # the syntax check reports this file already
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                modules = [node.module.split(".")[0]]
            for module in modules:
                if module != "eve" and module not in stdlib:
                    findings.append(
                        Finding(
                            "error",
                            str(path.relative_to(root)),
                            f"non-stdlib runtime import: {module}",
                            "replace it with a standard-library or free "
                            "alternative (zero-budget principle)",
                        )
                    )
    return findings


def check_tests(root: Path) -> list[Finding]:
    tests_dir = root / "tests"
    if not tests_dir.exists():
        return [
            Finding(
                "warning",
                "tests",
                "no test directory found",
                "add tests so changes stay verifiable for free",
            )
        ]
    # Tests import the package under test from the repo root.
    sys.path.insert(0, str(root))
    try:
        suite = unittest.TestLoader().discover(str(tests_dir))
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)
    finally:
        sys.path.remove(str(root))
    if result.wasSuccessful():
        return []
    details = "; ".join(
        f"{test}: {error.strip().splitlines()[-1]}"
        for test, error in result.failures + result.errors
    )
    return [
        Finding(
            "error",
            "tests",
            f"{len(result.failures) + len(result.errors)} failing test(s): {details}",
            "fix the failing tests before merging anything",
        )
    ]


def run_all_checks(root: Path, run_tests: bool = True) -> list[Finding]:
    findings: list[Finding] = []
    findings += check_syntax(root)
    findings += check_zero_budget(root)
    findings += check_required_docs(root)
    findings += check_todos(root)
    if run_tests:
        findings += check_tests(root)
    return findings

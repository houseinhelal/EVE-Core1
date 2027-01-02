"""SkillFactory — a governed factory for small skills.

Pipeline (each stage is recorded, nothing is taken on trust)::

    analyze_need -> attach_research -> design_skill -> build_skill
                 -> run_sandbox_test / run_tests -> benchmark_skill
                 -> compare (replace only if measurably better)
                 -> activate (approval-gated) / rollback (restores files)

Layout under the factory root::

    <root>/registry.json                 versions/deps/origin/decisions
    <root>/skills/<name>/v<version>/
        skill.py                         the skill code (immutable)
        test_skill.py                    its unittest suite (immutable)
        manifest.json                    provenance + stage records
    <root>/backups/<name>/<backup_id>/   copy taken before any replace

Governance rules enforced here:

- A version, once created, is never overwritten; a change is a new
  version.  Names/versions are validated so they cannot escape the
  sandbox directory (no path traversal).
- Research provenance: every source needs a title, a real license
  (missing/``unknown`` is rejected), and a URL or a note.
- Design: inputs/outputs/dependencies/permissions are validated and
  requested permissions must be a subset of the allowed set passed in
  by the caller — a skill can never expand its own permissions.
- Build: code is statically scanned (AST, not substring matching)
  *before* anything is written.  ``os.system``, ``subprocess``,
  ``eval``/``exec``/``compile``/``__import__``, network imports, and
  file writes outside the sandbox are rejected outright.
- No fake independence: every skill records its ``origin``
  (``eve-built`` / ``external-wrapper`` / ``stdlib``).  A skill that
  wraps something external, or imports a non-stdlib module, cannot be
  labelled ``eve-built``.  The default origin is the conservative
  ``external-wrapper`` — independence must be claimed explicitly and
  survive the import/dependency checks, never assumed.
- Tests/benchmarks/snippets run in an isolated subprocess
  (``python -I``, minimal environment, cwd = a sandbox copy) with a
  timeout, and pass/fail is reported honestly.  Honest limit: this is
  process isolation, not an OS security sandbox — code still runs as
  the same OS user.  That is exactly why the static scan and the
  approval gate exist.
- Replacement: ``compare`` only recommends replacing an incumbent
  when the candidate has a recorded passing test run *and* a
  benchmark score measurably better than the incumbent's; otherwise
  the incumbent is kept.  Either way the decision is recorded, a
  backup of the incumbent is taken before any replace, and actual
  activation still requires ``approved=True``.
- ``rollback`` (approval-gated) returns to the previously active
  version and restores its files from the pre-replace backup when one
  exists (hash-verified before restoring).

Standard library only; no network; the factory only writes under its
root directory.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_PERMISSION_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_DEPENDENCY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

ORIGINS = ("eve-built", "external-wrapper", "stdlib")
#: Conservative default: never claim EVE built something by default.
DEFAULT_ORIGIN = "external-wrapper"

# Imports that give a skill process/network/dynamic-code power.  A
# governed skill is pure computation over its inputs; anything needing
# these belongs in EVE's own reviewed modules, not a factory skill.
_BANNED_IMPORTS = {
    "subprocess", "socket", "urllib", "http", "requests", "httpx",
    "aiohttp", "ftplib", "smtplib", "poplib", "imaplib", "telnetlib",
    "websocket", "websockets", "webbrowser", "ctypes", "multiprocessing",
    "importlib", "runpy", "code", "codeop", "pty", "paramiko",
    # Filesystem / interpreter / deserialization power (v0.34 audit):
    # a governed skill is pure computation.  ``import os`` alone gave
    # environ/listdir/posix_spawn, ``pathlib`` gave read_text of any
    # path, ``builtins`` gave eval/exec/open by attribute, and
    # pickle/marshal are code execution by deserialization.
    "os", "sys", "pathlib", "io", "builtins", "pickle", "marshal",
    "shelve", "dbm", "sqlite3", "shutil", "glob", "tempfile", "gc",
    "inspect", "threading", "_thread", "signal", "zipfile", "tarfile",
    "zipimport", "pkgutil", "site", "atexit",
}
_NETWORK_IMPORTS = {
    "socket", "urllib", "http", "requests", "httpx", "aiohttp",
    "ftplib", "smtplib", "poplib", "imaplib", "telnetlib",
    "websocket", "websockets", "webbrowser", "paramiko",
}
_BANNED_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint",
                 "globals", "locals", "vars", "getattr", "setattr",
                 "delattr", "memoryview"}
_BANNED_ATTRS = {
    "system", "popen", "execl", "execle", "execlp", "execlpe", "execv",
    "execve", "execvp", "execvpe", "spawnl", "spawnle", "spawnlp",
    "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "fork",
    "forkpty", "kill", "remove", "unlink", "rmdir", "removedirs",
    "rename", "renames", "replace", "write_text", "write_bytes",
    "touch", "mkdir", "makedirs", "symlink", "link", "chmod", "chown",
    "truncate", "read_text", "read_bytes", "posix_spawn",
    "posix_spawnp", "environ", "getenv", "listdir", "scandir",
    "walk", "glob", "rglob", "eval", "exec", "compile", "__dict__",
}
_BANNED_DUNDERS = {"__class__", "__subclasses__", "__globals__",
                   "__builtins__", "__code__", "__closure__"}
_MISSING_LICENSES = {"", "unknown", "none", "n/a", "na", "-", "?"}
_STOPWORDS = {
    "a", "an", "the", "to", "of", "for", "and", "or", "in", "on",
    "with", "by", "is", "it", "that", "this", "from", "into", "me",
    "my", "please", "can", "you", "do", "does", "ability", "capability",
}
_SEVERITY_SCORES = {"none": 0, "low": 1, "medium": 2, "high": 3,
                    "critical": 4}


class SkillFactoryError(ValueError):
    """A governance rule refused the operation (a ValueError)."""


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            f"skill name must match {_NAME_RE.pattern!r}, got {name!r}")
    return name


def _check_version(version: str) -> tuple[int, int, int]:
    match = _VERSION_RE.match(version or "")
    if not match:
        raise ValueError(
            f"version must be MAJOR.MINOR.PATCH, got {version!r}")
    return tuple(int(p) for p in match.groups())  # type: ignore[return-value]


def _stdlib_names() -> set[str]:
    names = set(getattr(sys, "stdlib_module_names", ()) or ())
    # Always present even on interpreters without the attribute.
    names |= {"os", "sys", "json", "re", "math", "time", "datetime",
              "pathlib", "collections", "itertools", "functools",
              "unittest", "hashlib", "random", "statistics", "string",
              "textwrap", "typing", "dataclasses", "enum", "io"}
    return names


# ---------------------------------------------------------------------------
# Stage 1: need analysis
# ---------------------------------------------------------------------------

def _stem(token: str) -> str:
    for suffix in ("ing", "edly", "ed", "ers", "er", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _tokens(text: object) -> set[str]:
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return {_stem(w) for w in words if w not in _STOPWORDS and len(w) > 1}


def _tool_view(tool: object) -> dict:
    if isinstance(tool, str):
        return {"name": tool, "capabilities": [tool], "tokens": _tokens(tool)}
    if isinstance(tool, dict):
        name = str(tool.get("name") or tool.get("tool") or "")
        caps = tool.get("capabilities") or tool.get("capability") or []
        if isinstance(caps, str):
            caps = [caps]
        caps = [str(c) for c in caps]
        tokens = _tokens(name) | _tokens(tool.get("description", ""))
        for cap in caps:
            tokens |= _tokens(cap)
        for kw in tool.get("keywords") or []:
            tokens |= _tokens(kw)
        return {"name": name, "capabilities": caps, "tokens": tokens}
    raise SkillFactoryError(
        f"existing tool must be a name or a dict, got {type(tool).__name__}")


def analyze_need(capability, existing_tools: Iterable | None = None) -> dict:
    """Gap report: does an existing tool already cover ``capability``?

    ``capability`` is a string or a dict with ``name``/``description``/
    ``keywords`` and optionally ``criticality`` (low|medium|high|
    critical).  ``existing_tools`` is an iterable of names or dicts
    with ``name``/``capabilities``/``description``/``keywords``.

    Matching is token overlap with light stemming — a heuristic, not
    semantic understanding; the report says so and shows its matches
    so a human/brain can overrule it.
    """
    if isinstance(capability, dict):
        cap_name = str(capability.get("name")
                       or capability.get("capability") or "").strip()
        cap_text = " ".join(str(capability.get(k) or "") for k in
                            ("name", "capability", "description"))
        for kw in capability.get("keywords") or []:
            cap_text += " " + str(kw)
        criticality = str(capability.get("criticality")
                          or capability.get("severity") or "").lower()
    else:
        cap_name = str(capability or "").strip()
        cap_text = cap_name
        criticality = ""
    if not cap_name and not cap_text.strip():
        raise SkillFactoryError("capability must not be empty")
    if criticality and criticality not in _SEVERITY_SCORES:
        raise SkillFactoryError(f"unknown criticality: {criticality!r}")
    cap_tokens = _tokens(cap_text)
    if not cap_tokens:
        raise SkillFactoryError(
            f"capability {cap_name!r} has no analysable terms")
    normalized_cap = " ".join(sorted(_tokens(cap_name)))

    covering, partial = [], []
    for raw in existing_tools or []:
        tool = _tool_view(raw)
        exact = any(" ".join(sorted(_tokens(c))) == normalized_cap
                    and normalized_cap for c in tool["capabilities"])
        matched = cap_tokens & tool["tokens"]
        score = 1.0 if exact else len(matched) / len(cap_tokens)
        record = {"tool": tool["name"], "score": round(score, 3),
                  "matched_terms": sorted(matched), "exact": bool(exact)}
        if exact or score >= 0.8:
            covering.append(record)
        elif score > 0:
            partial.append(record)
    partial.sort(key=lambda r: -r["score"])
    covered = bool(covering)
    best_partial = partial[0]["score"] if partial else 0.0

    if covered:
        severity = "none"
    elif criticality in ("high", "critical"):
        severity = criticality
    elif best_partial >= 0.5:
        severity = "low"
    elif best_partial > 0:
        severity = "medium"
    elif criticality == "low":
        severity = "low"
    else:
        severity = "medium"
    recommendation = ("reuse_existing" if covered else
                      "extend_existing" if best_partial >= 0.5 else
                      "build_new")
    return {
        "capability": cap_name or cap_text.strip(),
        "covered": covered,
        "gap": not covered,
        "covering_tools": covering,
        "partial_matches": partial,
        "missing_terms": sorted(cap_tokens - set().union(
            *([set(p["matched_terms"]) for p in covering + partial]
              or [set()]))),
        "severity": severity,
        "severity_score": _SEVERITY_SCORES[severity],
        "recommendation": recommendation,
        "reason": (
            f"covered by {covering[0]['tool']!r}" if covered else
            f"no existing tool covers it "
            f"(best partial match {best_partial:.0%})"),
        "method": "token-overlap heuristic (light stemming); "
                  "not semantic understanding",
    }


# ---------------------------------------------------------------------------
# Stage 2: research provenance
# ---------------------------------------------------------------------------

def validate_research(sources) -> list[dict]:
    """Normalize research sources; license provenance is mandatory."""
    if not isinstance(sources, (list, tuple)) or not sources:
        raise SkillFactoryError(
            "research sources must be a non-empty list of dicts")
    clean = []
    for i, source in enumerate(sources):
        if not isinstance(source, dict):
            raise SkillFactoryError(f"research source #{i} must be a dict")
        title = str(source.get("title") or "").strip()
        license_name = str(source.get("license") or "").strip()
        url = str(source.get("url") or "").strip()
        note = str(source.get("note") or "").strip()
        if not title:
            raise SkillFactoryError(f"research source #{i} has no title")
        if license_name.lower() in _MISSING_LICENSES:
            raise SkillFactoryError(
                f"research source {title!r} has no license: provenance "
                "is required before anything is built from it")
        if not url and not note:
            raise SkillFactoryError(
                f"research source {title!r} needs a url or a note")
        if url and not re.match(r"^https?://", url):
            raise SkillFactoryError(
                f"research source {title!r} url must be http(s): {url!r}")
        clean.append({"title": title, "license": license_name,
                      "url": url or None, "note": note or None})
    return clean


# ---------------------------------------------------------------------------
# Stage 3: design record
# ---------------------------------------------------------------------------

def _validate_io(entries, field: str) -> list:
    if not isinstance(entries, (list, tuple)) or not entries:
        raise SkillFactoryError(f"design {field} must be a non-empty list")
    clean = []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            clean.append(entry.strip())
        elif isinstance(entry, dict) and str(entry.get("name") or "").strip():
            clean.append({"name": str(entry["name"]).strip(),
                          "type": str(entry.get("type") or "any"),
                          **({"description": str(entry["description"])}
                             if entry.get("description") else {})})
        else:
            raise SkillFactoryError(
                f"design {field} entries must be names or "
                f"{{'name': ..., 'type': ...}} dicts, got {entry!r}")
    return clean


def _validate_dependencies(dependencies) -> list[str]:
    deps = []
    for dep in dependencies or []:
        dep = str(dep).strip()
        if not _DEPENDENCY_RE.match(dep):
            raise SkillFactoryError(f"invalid dependency name: {dep!r}")
        if dep not in deps:
            deps.append(dep)
    return deps


def validate_design(spec, allowed_permissions: Iterable | None = ()) -> dict:
    """Validate a design spec; permission expansion is forbidden.

    Requested permissions must be a subset of ``allowed_permissions``
    (default: none allowed).  A design can never grant itself more
    than the caller explicitly allowed.
    """
    if not isinstance(spec, dict):
        raise SkillFactoryError("design spec must be a dict")
    allowed = {str(p).strip() for p in (allowed_permissions or ())}
    permissions = []
    for perm in spec.get("permissions") or []:
        perm = str(perm).strip()
        if not _PERMISSION_RE.match(perm):
            raise SkillFactoryError(f"invalid permission name: {perm!r}")
        if perm not in permissions:
            permissions.append(perm)
    expansion = sorted(set(permissions) - allowed)
    if expansion:
        raise PermissionError(
            "permission expansion forbidden: design requests "
            f"{expansion} but only {sorted(allowed)} were allowed")
    origin = spec.get("origin")
    if origin is not None and origin not in ORIGINS:
        raise SkillFactoryError(
            f"origin must be one of {ORIGINS}, got {origin!r}")
    return {
        "inputs": _validate_io(spec.get("inputs"), "inputs"),
        "outputs": _validate_io(spec.get("outputs"), "outputs"),
        "dependencies": _validate_dependencies(spec.get("dependencies")),
        "permissions": permissions,
        "allowed_permissions": sorted(allowed),
        **({"origin": origin} if origin else {}),
        **({"summary": str(spec["summary"])}
           if spec.get("summary") else {}),
    }


# ---------------------------------------------------------------------------
# Stage 4a: static safety scan (AST, before anything is written)
# ---------------------------------------------------------------------------

def _is_safe_relative_literal(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Constant)
            and isinstance(node.value, str)):
        return False
    path = node.value.replace("\\", "/")
    return bool(path) and not path.startswith("/") \
        and not re.match(r"^[A-Za-z]:", path) \
        and ".." not in path.split("/")


def safety_scan(code: str) -> dict:
    """Statically scan skill code; returns ok/violations/warnings/imports.

    Rejects: ``os.system``-style process calls, ``subprocess`` and
    network imports, ``eval``/``exec``/``compile``/``__import__``,
    dynamic-import machinery, dunder escape hatches, filesystem
    mutation methods, and ``open()`` for writing anywhere except a
    literal relative path inside the sandbox (absolute paths, ``..``
    traversal, and non-literal write paths are all rejected).

    Honest limit: static analysis cannot prove a program safe (e.g.
    data-driven attribute access); it is one gate, alongside the
    subprocess isolation and approval-gated activation.
    """
    violations: list[dict] = []
    warnings: list[dict] = []
    imports: list[str] = []

    def violate(rule: str, node: ast.AST, message: str) -> None:
        violations.append({"rule": rule,
                           "line": getattr(node, "lineno", None),
                           "message": message})

    try:
        tree = ast.parse(code or "")
    except SyntaxError as exc:
        return {"ok": False,
                "violations": [{"rule": "syntax", "line": exc.lineno,
                                "message": f"syntax error: {exc.msg}"}],
                "warnings": [], "imports": []}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imports.append(root)
                if root in _BANNED_IMPORTS:
                    kind = "network" if root in _NETWORK_IMPORTS \
                        else "process/dynamic-code"
                    violate("banned_import", node,
                            f"import of {alias.name!r} ({kind}) is "
                            "forbidden in a governed skill")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level:
                violate("relative_import", node,
                        "relative imports escape the sandbox layout")
            if root:
                imports.append(root)
                if root in _BANNED_IMPORTS:
                    violate("banned_import", node,
                            f"import from {node.module!r} is forbidden "
                            "in a governed skill")
            for alias in node.names:
                if alias.name in _BANNED_ATTRS or alias.name in _BANNED_CALLS:
                    violate("banned_import_name", node,
                            f"importing {alias.name!r} is forbidden")
        elif isinstance(node, ast.Name):
            if node.id in _BANNED_DUNDERS or node.id == "__builtins__":
                violate("dunder_escape", node,
                        f"access to {node.id} is forbidden")
        elif isinstance(node, ast.Attribute):
            if node.attr in _BANNED_DUNDERS:
                violate("dunder_escape", node,
                        f"access to {node.attr} is forbidden")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id in _BANNED_CALLS:
                    violate("banned_call", node,
                            f"{func.id}() is forbidden in a governed skill")
                elif func.id == "open":
                    _scan_open(node, violate, warnings)
                # getattr/setattr/globals/vars are in _BANNED_CALLS:
                # dynamic attribute access is how static scans get
                # bypassed ("__cl" + "ass__"), so it is refused
                # outright instead of warned about.
            elif isinstance(func, ast.Attribute):
                if func.attr in _BANNED_ATTRS:
                    violate("banned_attribute_call", node,
                            f".{func.attr}() is forbidden in a "
                            "governed skill")
                elif func.attr == "open" and isinstance(
                        func.value, ast.Name) and func.value.id in (
                        "os", "io"):
                    violate("banned_attribute_call", node,
                            f"{func.value.id}.open() is forbidden; use "
                            "open() with a literal relative path")
    return {"ok": not violations, "violations": violations,
            "warnings": warnings, "imports": sorted(set(imports))}


def _scan_open(node: ast.Call, violate, warnings) -> None:
    mode = "r"
    mode_node = node.args[1] if len(node.args) > 1 else None
    for keyword in node.keywords:
        if keyword.arg == "mode":
            mode_node = keyword.value
    if mode_node is not None:
        if isinstance(mode_node, ast.Constant) and isinstance(
                mode_node.value, str):
            mode = mode_node.value
        else:
            violate("open_dynamic_mode", node,
                    "open() with a non-literal mode is forbidden")
            return
    writing = any(flag in mode for flag in "wax+")
    path_node = node.args[0] if node.args else None
    if path_node is None:
        violate("open_no_path", node, "open() without a path")
    elif writing:
        if not _is_safe_relative_literal(path_node):
            violate("open_write_outside", node,
                    "open() for writing is only allowed with a literal "
                    "relative path inside the sandbox (no absolute "
                    "paths, no '..', no computed paths)")
    elif isinstance(path_node, ast.Constant) and isinstance(
            path_node.value, str) and not _is_safe_relative_literal(path_node):
        violate("open_read_outside", node,
                "open() of an absolute/traversing path is forbidden")
    elif not isinstance(path_node, ast.Constant):
        # A computed read path is an any-file read (the caller's
        # argument could be the owner's database): refuse, do not
        # merely warn.  Literal relative reads stay allowed.
        violate("open_dynamic_path", node,
                "open() read of a computed path is forbidden; use a "
                "literal relative path inside the sandbox")


def _validate_origin(origin: str, dependencies: list[str],
                     imports: list[str], wraps_external: bool,
                     external_dependency: str | None,
                     known_skills: Iterable[str] = ()) -> str:
    """No fake independence: wrappers cannot be labelled eve-built."""
    if origin not in ORIGINS:
        raise SkillFactoryError(
            f"origin must be one of {ORIGINS}, got {origin!r}")
    stdlib = _stdlib_names()
    known = set(known_skills)
    external = sorted(
        {d.split(".")[0] for d in dependencies}
        | {i.split(".")[0] for i in imports})
    external = [e for e in external if e not in stdlib and e not in known
                and e != "skill"]
    if wraps_external or external_dependency:
        if origin == "eve-built":
            raise SkillFactoryError(
                "a skill that wraps an external dependency cannot be "
                "marked 'eve-built'; record it honestly as "
                "'external-wrapper'")
        if origin == "stdlib":
            raise SkillFactoryError(
                "a skill that wraps an external dependency is not a "
                "'stdlib' skill; use 'external-wrapper'")
    if external and origin == "eve-built":
        raise SkillFactoryError(
            f"skill depends on non-stdlib module(s) {external}, so it "
            "cannot be marked 'eve-built'; use 'external-wrapper'")
    if external and origin == "stdlib":
        raise SkillFactoryError(
            f"skill depends on non-stdlib module(s) {external}, so it "
            "is not a 'stdlib' skill; use 'external-wrapper'")
    return origin


@dataclass
class TestResult:
    name: str
    version: str
    passed: bool
    returncode: int | None
    timed_out: bool
    duration_seconds: float
    stdout: str
    stderr: str

    def to_dict(self) -> dict:
        return {
            "name": self.name, "version": self.version,
            "passed": self.passed, "returncode": self.returncode,
            "timed_out": self.timed_out,
            "duration_seconds": round(self.duration_seconds, 3),
            "stdout": self.stdout, "stderr": self.stderr,
        }


_BENCHMARK_RUNNER = '''
import json, sys, time, traceback
sys.path.insert(0, ".")
import skill as skill_module

with open("benchmark_cases.json", encoding="utf-8") as fh:
    payload = json.load(fh)
results = []
for case in payload["cases"]:
    repeats = max(1, int(payload.get("repeats", 1)))
    passed, error, actual = True, None, None
    start = time.perf_counter()
    try:
        for _ in range(repeats):
            if case.get("snippet"):
                namespace = {"skill": skill_module}
                namespace.update(vars(skill_module))
                exec(case["snippet"], namespace)
                actual = None
            else:
                fn = getattr(skill_module, case["function"])
                actual = fn(*case.get("args", []),
                            **case.get("kwargs", {}))
                if "expected" in case and actual != case["expected"]:
                    passed = False
                    error = "expected %r, got %r" % (case["expected"],
                                                     actual)
                    break
    except Exception:
        passed = False
        error = traceback.format_exc(limit=3)[-1000:]
    duration = (time.perf_counter() - start) / repeats
    try:
        json.dumps(actual)
        shown = actual
    except (TypeError, ValueError):
        shown = repr(actual)[:200]
    results.append({"name": case.get("name", case.get("function",
                    "snippet")), "passed": passed,
                    "duration_seconds": duration, "error": error,
                    "actual": shown,
                    "weight": float(case.get("weight", 1))})
print("EVE_BENCHMARK_JSON:" + json.dumps(results))
'''


class SkillFactory:
    """Versioned, approval-gated skill creation under ``root_dir``."""

    def __init__(self, root_dir: str | Path,
                 clock: Callable[[], float] = time.time) -> None:
        self.root = Path(root_dir).expanduser()
        self.skills_dir = self.root / "skills"
        self.backups_dir = self.root / "backups"
        self.registry_path = self.root / "registry.json"
        self._clock = clock
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        if not self.registry_path.exists():
            self._save_registry({"skills": {}, "pending": {}})

    # -- registry ---------------------------------------------------------
    def _load_registry(self) -> dict:
        try:
            data = json.loads(
                self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"skills": {}, "pending": {}}
        if not isinstance(data, dict) or not isinstance(
                data.get("skills"), dict):
            return {"skills": {}, "pending": {}}
        data.setdefault("pending", {})
        return data

    def _save_registry(self, registry: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.registry_path)  # atomic on same filesystem

    @staticmethod
    def _entry(registry: dict, name: str) -> dict:
        entry = registry["skills"].setdefault(
            name, {"active": None, "history": []})
        # Backfill newer fields so old registries keep working.
        entry.setdefault("versions", [])
        entry.setdefault("version_details", {})
        entry.setdefault("dependencies", [])
        entry.setdefault("origin", None)
        entry.setdefault("decisions", [])
        entry.setdefault("backups", [])
        return entry

    def _sync_registry(self, name: str, manifest: dict) -> None:
        registry = self._load_registry()
        entry = self._entry(registry, name)
        versions = self.list_versions(name)
        entry["versions"] = versions
        entry["version_details"][manifest["version"]] = {
            "origin": manifest.get("origin"),
            "dependencies": manifest.get("dependencies", []),
            "sha256": manifest.get("sha256"),
            "status": manifest.get("status"),
        }
        entry["dependencies"] = manifest.get("dependencies", [])
        entry["origin"] = manifest.get("origin")
        self._save_registry(registry)

    # -- paths --------------------------------------------------------------
    def _version_dir(self, name: str, version: str) -> Path:
        _check_name(name)
        _check_version(version)
        path = (self.skills_dir / name / f"v{version}").resolve()
        if self.skills_dir.resolve() not in path.parents:
            raise ValueError("skill path escapes the sandbox directory")
        return path

    def _sandbox_path(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts).resolve()
        if self.root.resolve() not in path.parents \
                and path != self.root.resolve():
            raise ValueError("path escapes the factory sandbox directory")
        return path

    # -- listing ------------------------------------------------------------
    def list_skills(self) -> list[str]:
        if not self.skills_dir.exists():
            return []
        return sorted(p.name for p in self.skills_dir.iterdir()
                      if p.is_dir() and _NAME_RE.match(p.name))

    def list_versions(self, name: str) -> list[str]:
        _check_name(name)
        skill_dir = self.skills_dir / name
        if not skill_dir.is_dir():
            return []
        versions = [p.name[1:] for p in skill_dir.iterdir()
                    if p.is_dir() and p.name.startswith("v")
                    and _VERSION_RE.match(p.name[1:])]
        return sorted(versions, key=_check_version)

    def _next_version(self, name: str) -> str:
        versions = self.list_versions(name)
        if not versions:
            return "0.1.0"
        major, minor, patch = _check_version(versions[-1])
        return f"{major}.{minor}.{patch + 1}"

    def _latest_version(self, name: str) -> str:
        versions = self.list_versions(name)
        if not versions:
            raise KeyError(f"no such skill: {name}")
        return versions[-1]

    def active_version(self, name: str) -> str | None:
        _check_name(name)
        entry = self._load_registry()["skills"].get(name) or {}
        return entry.get("active")

    # -- stage 1: need analysis ---------------------------------------------
    def analyze_need(self, capability, existing_tools=None) -> dict:
        """Gap report; defaults to this factory's own skills as tools."""
        if existing_tools is None:
            existing_tools = []
            for name in self.list_skills():
                try:
                    manifest = self.get_manifest(name)
                except (KeyError, ValueError, OSError):
                    continue
                existing_tools.append({
                    "name": name,
                    "capabilities": manifest.get("capabilities") or [name],
                    "description": manifest.get("description", ""),
                })
        return analyze_need(capability, existing_tools)

    # -- stage 2/3 records (pending before build, manifest after) -----------
    def _pending(self, registry: dict, name: str) -> dict:
        return registry.setdefault("pending", {}).setdefault(
            name, {"research": [], "design": None, "need": None})

    def _resolve_skill_ref(self, skill, version=None):
        """Accept 'name', ('name', 'x.y.z'), or a manifest-like dict."""
        if isinstance(skill, dict):
            return skill.get("name"), version or skill.get("version")
        if isinstance(skill, (tuple, list)) and len(skill) == 2:
            return skill[0], version or skill[1]
        return skill, version

    def attach_research(self, skill, sources, version=None) -> dict:
        """Attach research notes with mandatory license provenance.

        Works before the skill is built (stored as a pending record and
        folded into the manifest by ``build_skill``) or on an existing
        version (appended to its manifest).  Missing/unknown license
        is rejected and nothing is recorded.
        """
        name, version = self._resolve_skill_ref(skill, version)
        _check_name(name)
        clean = validate_research(sources)
        stamp = float(self._clock())
        for source in clean:
            source["attached_at"] = stamp
        if version or self.list_versions(name):
            version = version or self._latest_version(name)
            manifest = self.get_manifest(name, version)
            existing = manifest.get("research") or []
            seen = {(s.get("title"), s.get("url")) for s in existing}
            manifest["research"] = existing + [
                s for s in clean if (s["title"], s["url"]) not in seen]
            self._write_manifest(self._version_dir(name, version), manifest)
            self._sync_registry(name, manifest)
            return {"name": name, "version": version,
                    "research": manifest["research"]}
        registry = self._load_registry()
        pending = self._pending(registry, name)
        seen = {(s.get("title"), s.get("url"))
                for s in pending["research"]}
        pending["research"] += [s for s in clean
                                if (s["title"], s["url"]) not in seen]
        self._save_registry(registry)
        return {"name": name, "version": None,
                "research": pending["research"], "pending": True}

    def design_skill(self, name: str, spec: dict,
                     allowed_permissions: Iterable | None = (),
                     version: str | None = None) -> dict:
        """Record a validated design; permission expansion is refused."""
        _check_name(name)
        design = validate_design(spec, allowed_permissions)
        if version or self.list_versions(name):
            version = version or self._latest_version(name)
            manifest = self.get_manifest(name, version)
            manifest["design"] = design
            manifest["dependencies"] = _validate_dependencies(
                list(manifest.get("dependencies") or [])
                + design["dependencies"])
            manifest["permissions"] = design["permissions"]
            _validate_origin(manifest.get("origin") or DEFAULT_ORIGIN,
                             manifest["dependencies"],
                             (manifest.get("safety_scan") or {})
                             .get("imports", []),
                             bool(manifest.get("wraps_external")),
                             manifest.get("external_dependency"),
                             self.list_skills())
            self._write_manifest(self._version_dir(name, version), manifest)
            self._sync_registry(name, manifest)
            return {"name": name, "version": version, "design": design}
        registry = self._load_registry()
        self._pending(registry, name)["design"] = design
        self._save_registry(registry)
        return {"name": name, "version": None, "design": design,
                "pending": True}

    # Backwards-friendly alias: recording a design spec.
    record_design = design_skill

    def record_need(self, name: str, capability,
                    existing_tools=None) -> dict:
        """Run need analysis and keep it as the skill's pending record."""
        _check_name(name)
        report = self.analyze_need(capability, existing_tools)
        registry = self._load_registry()
        self._pending(registry, name)["need"] = report
        self._save_registry(registry)
        return report

    # -- stage 4: build in sandbox -------------------------------------------
    def create_skill(self, name: str, code: str, test_code: str,
                     description: str = "", version: str | None = None,
                     capabilities: tuple[str, ...] | list[str] = (),
                     permissions: tuple[str, ...] | list[str] = (),
                     origin: str = DEFAULT_ORIGIN,
                     dependencies: Iterable[str] | None = None,
                     research=None, design: dict | None = None,
                     allowed_permissions: Iterable | None = None,
                     need: dict | None = None,
                     wraps_external: bool = False,
                     external_dependency: str | None = None) -> dict:
        """Write a new immutable skill version; returns its manifest.

        The skill starts as ``draft`` — creating it never activates it.
        Code is safety-scanned before anything is written; a rejected
        skill leaves no directory behind.
        """
        _check_name(name)
        if not code or not code.strip():
            raise ValueError("skill code must not be empty")
        if not test_code or not test_code.strip():
            raise ValueError(
                "test_code must not be empty: an untested skill can "
                "never be activated")
        # Fold in pending stage records (research/design/need).
        registry = self._load_registry()
        pending = (registry.get("pending") or {}).get(name) or {}
        if research is None and pending.get("research"):
            research = pending["research"]
        if design is None and pending.get("design"):
            design = pending["design"]
            if allowed_permissions is None:
                allowed_permissions = design.get("allowed_permissions", [])
        if need is None and pending.get("need"):
            need = pending["need"]

        clean_research = validate_research(research) if research else []
        clean_design = None
        design_deps: list[str] = []
        if design is not None:
            clean_design = validate_design(
                design, allowed_permissions
                if allowed_permissions is not None else ())
            design_deps = clean_design["dependencies"]
            if clean_design.get("origin") and origin == DEFAULT_ORIGIN:
                origin = clean_design["origin"]
            if not permissions:
                permissions = clean_design["permissions"]
        elif permissions:
            # Permissions without a design still cannot expand beyond
            # what the caller allowed (default: nothing).
            validate_design(
                {"inputs": ["input"], "outputs": ["output"],
                 "permissions": list(permissions)},
                allowed_permissions if allowed_permissions is not None
                else ())
        deps = _validate_dependencies(
            list(dependencies or []) + design_deps)
        if external_dependency:
            deps = _validate_dependencies(deps + [external_dependency])

        scan = safety_scan(code)
        test_scan = safety_scan(test_code)
        for label, result in (("skill code", scan),
                              ("test code", test_scan)):
            if not result["ok"]:
                details = "; ".join(
                    f"line {v['line']}: {v['message']}"
                    for v in result["violations"])
                raise SkillFactoryError(
                    f"{label} rejected by safety scan: {details}")
        # Detected imports are real dependencies; record them honestly.
        detected = [i for i in scan["imports"] if i != "skill"]
        deps = _validate_dependencies(deps + detected)
        _validate_origin(origin, deps, scan["imports"], wraps_external,
                         external_dependency, self.list_skills())

        version = version or self._next_version(name)
        version_dir = self._version_dir(name, version)
        if version_dir.exists():
            raise FileExistsError(
                f"{name} v{version} already exists; versions are "
                "immutable — create a new version instead")
        version_dir.mkdir(parents=True)
        try:
            (version_dir / "skill.py").write_text(code, encoding="utf-8")
            (version_dir / "test_skill.py").write_text(
                test_code, encoding="utf-8")
            digest = hashlib.sha256(
                (code + "\0" + test_code).encode("utf-8")).hexdigest()
            manifest = {
                "name": name, "version": version,
                "description": description,
                "status": "draft", "entry": "skill.py",
                "tests": "test_skill.py", "sha256": digest,
                "capabilities": list(capabilities),
                "permissions": list(permissions),
                "origin": origin,
                "wraps_external": bool(wraps_external
                                       or external_dependency),
                "external_dependency": external_dependency,
                "dependencies": deps,
                "research": clean_research,
                "design": clean_design,
                "need": need,
                "safety_scan": scan,
                "benchmark": None,
                "created_at": float(self._clock()), "last_test": None,
            }
            self._write_manifest(version_dir, manifest)
        except BaseException:
            shutil.rmtree(version_dir, ignore_errors=True)
            raise
        self._sync_registry(name, manifest)
        # Pending stage records are now folded in; clear them so the
        # next version does not silently inherit stale provenance.
        registry = self._load_registry()
        if name in (registry.get("pending") or {}):
            del registry["pending"][name]
            self._save_registry(registry)
        return dict(manifest)

    def build_skill(self, name: str, code: str, test_code: str,
                    description: str = "", version: str | None = None,
                    capabilities: tuple[str, ...] | list[str] = (),
                    permissions: tuple[str, ...] | list[str] = (),
                    origin: str = DEFAULT_ORIGIN,
                    dependencies: Iterable[str] | None = None,
                    research=None, design: dict | None = None,
                    allowed_permissions: Iterable | None = None,
                    need: dict | None = None,
                    wraps_external: bool = False,
                    external_dependency: str | None = None,
                    require_design: bool = False,
                    require_research: bool = False) -> dict:
        """Governed build: scan first, write only inside the sandbox.

        Same as :meth:`create_skill`, plus optional stage gates:
        ``require_design``/``require_research`` refuse to build until
        those records exist (passed in or attached while pending).
        The returned manifest records which stages are present, so a
        skill built without research/design says so plainly.
        """
        _check_name(name)
        pending = (self._load_registry().get("pending") or {}).get(name) \
            or {}
        if require_design and design is None and not pending.get("design"):
            raise SkillFactoryError(
                f"{name}: a validated design record is required before "
                "building (design_skill first)")
        if require_research and research is None \
                and not pending.get("research"):
            raise SkillFactoryError(
                f"{name}: research notes with license provenance are "
                "required before building (attach_research first)")
        manifest = self.create_skill(
            name, code, test_code, description=description,
            version=version, capabilities=capabilities,
            permissions=permissions, origin=origin,
            dependencies=dependencies, research=research, design=design,
            allowed_permissions=allowed_permissions, need=need,
            wraps_external=wraps_external,
            external_dependency=external_dependency)
        manifest["pipeline"] = self.pipeline_status(
            name, manifest["version"])
        return manifest

    def pipeline_status(self, name: str,
                        version: str | None = None) -> dict:
        """Which factory stages are recorded for a skill version."""
        manifest = self.get_manifest(name, version)
        stages = {
            "need_analysis": bool(manifest.get("need")),
            "research": bool(manifest.get("research")),
            "design": bool(manifest.get("design")),
            "safety_scan": bool((manifest.get("safety_scan") or {})
                                .get("ok")),
            "sandbox_test": bool((manifest.get("last_test") or {})
                                 .get("passed")),
            "benchmark": bool(manifest.get("benchmark")),
        }
        return {"name": name, "version": manifest["version"],
                "origin": manifest.get("origin"), "stages": stages,
                "missing": [k for k, done in stages.items() if not done],
                "status": manifest.get("status")}

    # -- manifest -------------------------------------------------------------
    @staticmethod
    def _write_manifest(version_dir: Path, manifest: dict) -> None:
        (version_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8")

    def get_manifest(self, name: str, version: str | None = None) -> dict:
        version = version or self._latest_version(name)
        path = self._version_dir(name, version) / "manifest.json"
        if not path.is_file():
            raise KeyError(f"no such skill version: {name} v{version}")
        return json.loads(path.read_text(encoding="utf-8"))

    def dependency_report(self, name: str,
                          version: str | None = None) -> dict:
        manifest = self.get_manifest(name, version)
        stdlib = _stdlib_names()
        known = set(self.list_skills())
        report = []
        for dep in manifest.get("dependencies", []):
            root = dep.split(".")[0]
            kind = ("stdlib" if root in stdlib else
                    "factory-skill" if root in known else "external")
            report.append({"dependency": dep, "kind": kind})
        return {"name": name, "version": manifest["version"],
                "origin": manifest.get("origin"),
                "dependencies": report,
                "external": [r["dependency"] for r in report
                             if r["kind"] == "external"]}

    # -- subprocess plumbing --------------------------------------------------
    @staticmethod
    def _minimal_env() -> dict:
        # No inherited PYTHONPATH/secrets; -I also ignores user
        # site-packages and PYTHON* variables.
        env = {"PATH": os.environ.get("PATH", ""),
               "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if sys.platform.startswith("win"):  # interpreter needs these
            for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
        return env

    def _run_subprocess(self, argv: list[str], cwd: Path,
                        timeout: float) -> dict:
        # Bounded output + process-group kill: capture_output=True
        # would let a printing-loop skill OOM the parent (8 GB PC).
        from eve.security import run_bounded
        return run_bounded(argv, cwd=cwd, env=self._minimal_env(),
                           timeout=timeout)

    # -- stage 5: sandbox tests -------------------------------------------------
    def run_tests(self, name: str, version: str | None = None,
                  timeout: float = 10.0) -> TestResult:
        """Run the skill's tests in an isolated subprocess with timeout.

        The result is recorded in the manifest; only a recorded pass
        makes the version eligible for (approved) activation.
        """
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        version = version or self._latest_version(name)
        version_dir = self._version_dir(name, version)
        if not (version_dir / "test_skill.py").is_file():
            raise KeyError(f"no such skill version: {name} v{version}")
        # discover (not a bare module name): with -I the cwd is not on
        # sys.path, but discover inserts the start/top dir, so
        # `import skill` resolves inside the sandbox only.
        run = self._run_subprocess(
            [sys.executable, "-I", "-m", "unittest", "discover",
             "-s", ".", "-t", ".", "-p", "test_skill.py", "-v"],
            version_dir, timeout)
        result = TestResult(
            name=name, version=version,
            passed=(run["returncode"] == 0 and not run["timed_out"]),
            returncode=run["returncode"], timed_out=run["timed_out"],
            duration_seconds=run["duration_seconds"],
            stdout=run["stdout"][-4000:], stderr=run["stderr"][-4000:])
        manifest = self.get_manifest(name, version)
        manifest["last_test"] = {
            "passed": result.passed, "returncode": result.returncode,
            "timed_out": result.timed_out, "at": float(self._clock()),
        }
        if manifest["status"] == "draft":
            manifest["status"] = "tested" if result.passed else "draft"
        self._write_manifest(version_dir, manifest)
        self._sync_registry(name, manifest)
        return result

    def run_sandbox_test(self, name: str, version: str | None = None,
                         snippet: str | None = None,
                         timeout: float = 10.0) -> dict:
        """Run a test snippet against the skill in a sandbox copy.

        Without ``snippet`` this is :meth:`run_tests`.  With one, the
        snippet (safety-scanned first; a rejected snippet is never
        executed) runs in a throwaway directory under the factory root
        containing only a copy of ``skill.py`` — the immutable version
        directory is not touched.  Pass/fail/timeout are reported
        honestly and recorded as ``last_sandbox_test``.
        """
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        version = version or self._latest_version(name)
        version_dir = self._version_dir(name, version)
        if not (version_dir / "skill.py").is_file():
            raise KeyError(f"no such skill version: {name} v{version}")
        if snippet is None:
            result = self.run_tests(name, version, timeout=timeout)
            return {**result.to_dict(), "kind": "unittest"}
        if not snippet.strip():
            raise SkillFactoryError("test snippet must not be empty")
        scan = safety_scan(snippet)
        if not scan["ok"]:
            details = "; ".join(
                f"line {v['line']}: {v['message']}"
                for v in scan["violations"])
            raise SkillFactoryError(
                f"test snippet rejected by safety scan: {details}")
        self.root.mkdir(parents=True, exist_ok=True)
        sandbox = Path(tempfile.mkdtemp(prefix=".sandbox-run-",
                                        dir=str(self.root)))
        try:
            if self.root.resolve() not in sandbox.resolve().parents:
                raise SkillFactoryError("sandbox escaped the factory root")
            shutil.copy2(version_dir / "skill.py", sandbox / "skill.py")
            (sandbox / "snippet.py").write_text(snippet, encoding="utf-8")
            run = self._run_subprocess(
                [sys.executable, "-I", "-c",
                 "import runpy, sys; sys.path.insert(0, '.'); "
                 "runpy.run_path('snippet.py', run_name='__main__')"],
                sandbox, timeout)
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)
        outcome = {
            "name": name, "version": version, "kind": "snippet",
            "passed": run["returncode"] == 0 and not run["timed_out"],
            "returncode": run["returncode"],
            "timed_out": run["timed_out"],
            "duration_seconds": round(run["duration_seconds"], 3),
            "stdout": run["stdout"][-4000:],
            "stderr": run["stderr"][-4000:],
        }
        manifest = self.get_manifest(name, version)
        manifest["last_sandbox_test"] = {
            "passed": outcome["passed"],
            "returncode": outcome["returncode"],
            "timed_out": outcome["timed_out"],
            "at": float(self._clock())}
        self._write_manifest(version_dir, manifest)
        return outcome

    # Alias matching the stage name.
    sandbox_test = run_sandbox_test

    # -- stage 6: benchmark + compare -------------------------------------------
    def benchmark_skill(self, name: str, cases,
                        version: str | None = None,
                        timeout: float = 30.0,
                        repeats: int = 5) -> dict:
        """Run timed cases against a skill version in a sandbox copy.

        Each case is ``{"name": ..., "function": "add", "args": [...],
        "kwargs": {...}, "expected": ..., "weight": 1}`` or
        ``{"name": ..., "snippet": "assert add(2, 3) == 5"}``.
        Score = ``accuracy * 100 - min(mean_ms / 10, 10)``: correctness
        dominates, speed breaks ties, and the formula is recorded with
        the result so a comparison can be audited.  A case that raises
        or returns the wrong value fails honestly; it does not crash
        the benchmark.
        """
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if repeats < 1:
            raise ValueError("repeats must be at least 1")
        if not isinstance(cases, (list, tuple)) or not cases:
            raise SkillFactoryError(
                "benchmark cases must be a non-empty list")
        clean_cases = []
        for i, case in enumerate(cases):
            if not isinstance(case, dict):
                raise SkillFactoryError(f"benchmark case #{i} must be a dict")
            if case.get("snippet"):
                scan = safety_scan(str(case["snippet"]))
                if not scan["ok"]:
                    raise SkillFactoryError(
                        f"benchmark case #{i} snippet rejected by "
                        "safety scan")
                clean = {"name": str(case.get("name") or f"case-{i}"),
                         "snippet": str(case["snippet"])}
            elif case.get("function"):
                clean = {"name": str(case.get("name")
                                     or case["function"]),
                         "function": str(case["function"]),
                         "args": list(case.get("args") or []),
                         "kwargs": dict(case.get("kwargs") or {})}
                if "expected" in case:
                    clean["expected"] = case["expected"]
            else:
                raise SkillFactoryError(
                    f"benchmark case #{i} needs 'function' or 'snippet'")
            clean["weight"] = float(case.get("weight", 1))
            if clean["weight"] <= 0:
                raise SkillFactoryError(
                    f"benchmark case #{i} weight must be positive")
            try:
                json.dumps(clean)
            except (TypeError, ValueError) as exc:
                raise SkillFactoryError(
                    f"benchmark case #{i} is not JSON-serializable: {exc}")
            clean_cases.append(clean)

        version = version or self._latest_version(name)
        version_dir = self._version_dir(name, version)
        if not (version_dir / "skill.py").is_file():
            raise KeyError(f"no such skill version: {name} v{version}")
        self.root.mkdir(parents=True, exist_ok=True)
        sandbox = Path(tempfile.mkdtemp(prefix=".benchmark-run-",
                                        dir=str(self.root)))
        try:
            shutil.copy2(version_dir / "skill.py", sandbox / "skill.py")
            (sandbox / "benchmark_cases.json").write_text(
                json.dumps({"cases": clean_cases, "repeats": repeats}),
                encoding="utf-8")
            (sandbox / "runner.py").write_text(_BENCHMARK_RUNNER,
                                               encoding="utf-8")
            run = self._run_subprocess(
                [sys.executable, "-I", "runner.py"], sandbox, timeout)
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)

        case_results: list[dict] = []
        for line in run["stdout"].splitlines():
            if line.startswith("EVE_BENCHMARK_JSON:"):
                try:
                    case_results = json.loads(
                        line[len("EVE_BENCHMARK_JSON:"):])
                except ValueError:
                    case_results = []
        total_weight = sum(c["weight"] for c in clean_cases)
        passed_weight = sum(r.get("weight", 1) for r in case_results
                            if r.get("passed"))
        accuracy = passed_weight / total_weight if total_weight else 0.0
        durations = [float(r.get("duration_seconds") or 0)
                     for r in case_results]
        mean_seconds = (sum(durations) / len(durations)
                        if durations else 0.0)
        score = round(accuracy * 100
                      - min(mean_seconds * 1000 / 10, 10), 4)
        benchmark = {
            "name": name, "version": version,
            "cases": case_results,
            "passed_count": sum(1 for r in case_results if r.get("passed")),
            "total": len(clean_cases),
            "accuracy": round(accuracy, 4),
            "mean_duration_seconds": round(mean_seconds, 6),
            "total_duration_seconds": round(sum(durations), 6),
            "score": score,
            "score_formula": "accuracy*100 - min(mean_ms/10, 10)",
            "repeats": repeats,
            "passed": bool(case_results)
                      and all(r.get("passed") for r in case_results)
                      and not run["timed_out"],
            "timed_out": run["timed_out"],
            "returncode": run["returncode"],
            "stderr": run["stderr"][-2000:],
            "at": float(self._clock()),
        }
        manifest = self.get_manifest(name, version)
        manifest["benchmark"] = benchmark
        self._write_manifest(version_dir, manifest)
        self._sync_registry(name, manifest)
        return benchmark

    def _parse_ref(self, ref, name_hint: str | None = None):
        """Accept (name, version), {'name','version'}, 'name@version',
        'name:version', or a bare version with ``name_hint``."""
        if isinstance(ref, dict):
            return ref.get("name") or name_hint, ref.get("version")
        if isinstance(ref, (tuple, list)) and len(ref) == 2:
            return ref[0], ref[1]
        if isinstance(ref, str):
            for sep in ("@", ":"):
                if sep in ref:
                    left, _, right = ref.partition(sep)
                    return left, right
            if _VERSION_RE.match(ref) and name_hint:
                return name_hint, ref
            return ref, None
        raise SkillFactoryError(f"cannot parse skill reference: {ref!r}")

    def compare(self, candidate, incumbent, name: str | None = None,
                cases=None, approved: bool = False,
                margin: float = 0.5, timeout: float = 30.0) -> dict:
        """Replace-or-keep decision, recorded either way.

        Replace only if the candidate (same skill, different version)
        has a recorded passing test run *and* a benchmark score better
        than the incumbent's by more than ``margin``.  Missing tests or
        benchmarks keep the incumbent — absence of evidence is not
        evidence of improvement.  With ``cases`` both versions are
        benchmarked first on identical cases.  The actual swap still
        needs ``approved=True`` (nothing self-activates); without it
        the decision is a recorded recommendation and ``replaced`` is
        False.  An approved replace backs up the incumbent first.
        """
        cand_name, cand_version = self._parse_ref(candidate, name)
        inc_name, inc_version = self._parse_ref(incumbent, name)
        _check_name(cand_name)
        if cand_name != inc_name:
            raise SkillFactoryError(
                "compare only replaces a version of the same skill: "
                f"{cand_name!r} vs {inc_name!r}")
        name = cand_name
        cand_version = cand_version or self._latest_version(name)
        inc_version = inc_version or self.active_version(name) \
            or self._latest_version(name)
        if cases is not None:
            self.benchmark_skill(name, cases, version=cand_version,
                                 timeout=timeout)
            self.benchmark_skill(name, cases, version=inc_version,
                                 timeout=timeout)
        cand = self.get_manifest(name, cand_version)
        inc = self.get_manifest(name, inc_version)
        cand_bench = cand.get("benchmark") or {}
        inc_bench = inc.get("benchmark") or {}
        cand_score = cand_bench.get("score")
        inc_score = inc_bench.get("score")
        tests_passed = bool((cand.get("last_test") or {}).get("passed"))

        if cand_version == inc_version:
            decision, reason = "keep_incumbent", \
                "candidate is the incumbent version"
        elif not tests_passed:
            decision, reason = "keep_incumbent", \
                "candidate has no recorded passing test run"
        elif cand_score is None or inc_score is None:
            decision, reason = "keep_incumbent", \
                "benchmark missing for candidate or incumbent; " \
                "run benchmark_skill on both (or pass cases=)"
        elif cand_score - inc_score > margin:
            decision = "replace"
            reason = (f"candidate score {cand_score} beats incumbent "
                      f"{inc_score} by {cand_score - inc_score:.4f} "
                      f"(> margin {margin}) and its tests pass")
        else:
            decision = "keep_incumbent"
            reason = (f"candidate score {cand_score} is not measurably "
                      f"better than incumbent {inc_score} "
                      f"(margin {margin})")

        replaced = False
        backup = None
        if decision == "replace" and approved:
            outcome = self.activate(name, cand_version, approved=True)
            replaced = outcome["active"] == cand_version
            backup = outcome.get("backup")
        record = {
            "name": name, "candidate": cand_version,
            "incumbent": inc_version, "decision": decision,
            "replaced": replaced,
            "pending_approval": decision == "replace" and not approved,
            "candidate_score": cand_score, "incumbent_score": inc_score,
            "margin": margin, "candidate_tests_passed": tests_passed,
            "reason": reason, "backup": backup,
            "at": float(self._clock()),
        }
        registry = self._load_registry()
        self._entry(registry, name)["decisions"].append(record)
        self._save_registry(registry)
        return record

    # Alias matching the intent.
    compare_and_replace = compare

    def compare_versions(self, name: str, candidate_version: str,
                         incumbent_version: str | None = None,
                         **kwargs) -> dict:
        return self.compare((name, candidate_version),
                            (name, incumbent_version), name=name, **kwargs)

    # -- stage 7: backup / activate / rollback ----------------------------------
    def backup_skill(self, name: str, version: str | None = None,
                     reason: str = "manual") -> dict:
        """Copy a version's files under backups/; returns the record."""
        version = version or self.active_version(name) \
            or self._latest_version(name)
        version_dir = self._version_dir(name, version)
        if not (version_dir / "skill.py").is_file():
            raise KeyError(f"no such skill version: {name} v{version}")
        manifest = self.get_manifest(name, version)
        stamp = time.strftime("%Y%m%d-%H%M%S",
                              time.gmtime(float(self._clock())))
        base = f"{stamp}-v{version}"
        backup_id, counter = base, 1
        target = self._sandbox_path("backups", name, backup_id)
        while target.exists():
            counter += 1
            backup_id = f"{base}-{counter}"
            target = self._sandbox_path("backups", name, backup_id)
        target.mkdir(parents=True)
        for filename in ("skill.py", "test_skill.py", "manifest.json"):
            source = version_dir / filename
            if source.is_file():
                shutil.copy2(source, target / filename)
        record = {"backup_id": backup_id, "name": name,
                  "version": version, "reason": reason,
                  "sha256": manifest.get("sha256"),
                  "path": str(target), "at": float(self._clock())}
        (target / "backup.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8")
        registry = self._load_registry()
        self._entry(registry, name)["backups"].append(record)
        self._save_registry(registry)
        return record

    def _restore_backup(self, name: str, version: str) -> dict | None:
        """Restore a version's files from its newest backup, if any.

        The backup is hash-verified against its own manifest before
        anything is overwritten; a corrupt backup restores nothing.
        """
        registry = self._load_registry()
        entry = registry["skills"].get(name) or {}
        candidates = [b for b in entry.get("backups", [])
                      if b.get("version") == version]
        if not candidates:
            return None
        record = candidates[-1]
        folder = Path(record["path"])
        if self.root.resolve() not in folder.resolve().parents:
            raise SkillFactoryError(
                "backup path escapes the factory root; refusing restore")
        code_path, test_path = folder / "skill.py", folder / "test_skill.py"
        if not code_path.is_file() or not test_path.is_file():
            raise SkillFactoryError(
                f"backup {record['backup_id']} is incomplete; "
                "refusing restore")
        code = code_path.read_text(encoding="utf-8")
        test_code = test_path.read_text(encoding="utf-8")
        digest = hashlib.sha256(
            (code + "\0" + test_code).encode("utf-8")).hexdigest()
        if record.get("sha256") and digest != record["sha256"]:
            raise SkillFactoryError(
                f"backup {record['backup_id']} hash mismatch; "
                "refusing to restore corrupt files")
        version_dir = self._version_dir(name, version)
        version_dir.mkdir(parents=True, exist_ok=True)
        for filename, content in (("skill.py", code),
                                  ("test_skill.py", test_code)):
            tmp = version_dir / (filename + ".tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, version_dir / filename)
        return record

    def _set_active(self, name: str, version: str | None,
                    action: str) -> dict:
        registry = self._load_registry()
        entry = self._entry(registry, name)
        previous = entry.get("active")
        entry["active"] = version
        entry["history"].append({
            "action": action, "from": previous, "to": version,
            "at": float(self._clock())})
        entry["versions"] = self.list_versions(name)
        self._save_registry(registry)
        for candidate in self.list_versions(name):
            manifest = self.get_manifest(name, candidate)
            if candidate == version:
                manifest["status"] = "active"
            elif manifest["status"] == "active":
                manifest["status"] = "superseded"
            self._write_manifest(
                self._version_dir(name, candidate), manifest)
            self._sync_registry(name, manifest)
        return {"name": name, "active": version, "previous": previous,
                "action": action}

    def activate(self, name: str, version: str | None = None,
                 approved: bool = False) -> dict:
        """Activate a version — approval *and* passing tests required.

        Replacing a currently active version backs the incumbent up
        first, so rollback can restore its exact files.
        """
        if not approved:
            raise PermissionError(
                "activation requires explicit approval (approved=True); "
                "nothing self-activates")
        version = version or self._latest_version(name)
        manifest = self.get_manifest(name, version)
        last_test = manifest.get("last_test") or {}
        if not last_test.get("passed"):
            raise RuntimeError(
                f"{name} v{version} has no recorded passing test run; "
                "run_tests() must pass before activation")
        previous = self.active_version(name)
        backup = None
        if previous and previous != version:
            backup = self.backup_skill(name, previous,
                                       reason="before_replace")
        outcome = self._set_active(name, version, "activate")
        outcome["backup"] = backup["path"] if backup else None
        return outcome

    def rollback(self, name: str, approved: bool = False) -> dict:
        """Return to the version active before the current one.

        Restores that version's files from its pre-replace backup when
        one exists (hash-verified), so rollback repairs even a
        tampered/corrupted version directory.
        """
        if not approved:
            raise PermissionError(
                "rollback requires explicit approval (approved=True)")
        _check_name(name)
        entry = self._load_registry()["skills"].get(name) or {}
        current = entry.get("active")
        previous = None
        for record in reversed(entry.get("history", [])):
            if record.get("to") == current and record.get("from"):
                previous = record["from"]
                break
        if previous is None:
            raise RuntimeError(
                f"{name} has no previous active version to roll back to")
        restored = self._restore_backup(name, previous)
        outcome = self._set_active(name, previous, "rollback")
        outcome["restored_from_backup"] = \
            restored["path"] if restored else None
        outcome["restored_files"] = bool(restored)
        return outcome

    def deactivate(self, name: str, approved: bool = False) -> dict:
        if not approved:
            raise PermissionError(
                "deactivation requires explicit approval (approved=True)")
        _check_name(name)
        if self.active_version(name) is None:
            raise RuntimeError(f"{name} is not active")
        return self._set_active(name, None, "deactivate")

    def describe(self, name: str) -> dict:
        _check_name(name)
        entry = self._load_registry()["skills"].get(name) or {}
        return {
            "name": name, "active": entry.get("active"),
            "origin": entry.get("origin"),
            "dependencies": entry.get("dependencies", []),
            "versions": [self.get_manifest(name, v)
                         for v in self.list_versions(name)],
            "history": entry.get("history", []),
            "decisions": entry.get("decisions", []),
            "backups": entry.get("backups", []),
        }

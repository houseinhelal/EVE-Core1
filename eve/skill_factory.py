"""SkillFactory — create, test, version, and (only with approval)
activate small skills, each in its own sandbox directory.

Layout under the factory root::

    <root>/registry.json                 active version + history per skill
    <root>/skills/<name>/v<version>/
        skill.py                         the skill code (immutable)
        test_skill.py                    its unittest suite (immutable)
        manifest.json                    name/version/hash/status/last test

Rules enforced here:

- A version, once created, is never overwritten; a change is a new
  version.  Names/versions are validated so they cannot escape the
  sandbox directory (no path traversal).
- Tests run in an isolated subprocess (``python -I -m unittest``,
  minimal environment, cwd = the version directory) with a timeout.
  Honest limit: this is process isolation, not an OS security sandbox —
  test code still runs as the same OS user.  That is exactly why
  activation is approval-gated and nothing auto-activates.
- ``activate`` requires ``approved=True`` *and* a recorded passing
  test run for that exact version.  ``rollback`` (also approval-gated)
  returns to the previously active version.
- No network, no external actions; the factory only writes under its
  root directory.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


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


class SkillFactory:
    """Versioned, approval-gated skill creation under ``root_dir``."""

    def __init__(self, root_dir: str | Path,
                 clock: Callable[[], float] = time.time) -> None:
        self.root = Path(root_dir).expanduser()
        self.skills_dir = self.root / "skills"
        self.registry_path = self.root / "registry.json"
        self._clock = clock
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        if not self.registry_path.exists():
            self._save_registry({"skills": {}})

    # -- registry ---------------------------------------------------------
    def _load_registry(self) -> dict:
        try:
            data = json.loads(
                self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"skills": {}}
        if not isinstance(data, dict) or not isinstance(
                data.get("skills"), dict):
            return {"skills": {}}
        return data

    def _save_registry(self, registry: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.registry_path)  # atomic on same filesystem

    def _entry(self, registry: dict, name: str) -> dict:
        return registry["skills"].setdefault(
            name, {"active": None, "history": []})

    # -- paths --------------------------------------------------------------
    def _version_dir(self, name: str, version: str) -> Path:
        _check_name(name)
        _check_version(version)
        path = (self.skills_dir / name / f"v{version}").resolve()
        if self.skills_dir.resolve() not in path.parents:
            raise ValueError("skill path escapes the sandbox directory")
        return path

    # -- create ---------------------------------------------------------------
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

    def create_skill(self, name: str, code: str, test_code: str,
                     description: str = "", version: str | None = None,
                     capabilities: tuple[str, ...] | list[str] = (),
                     permissions: tuple[str, ...] | list[str] = ()) -> dict:
        """Write a new immutable skill version; returns its manifest.

        The skill starts as ``draft`` — creating it never activates it.
        """
        _check_name(name)
        if not code or not code.strip():
            raise ValueError("skill code must not be empty")
        if not test_code or not test_code.strip():
            raise ValueError(
                "test_code must not be empty: an untested skill can "
                "never be activated")
        version = version or self._next_version(name)
        version_dir = self._version_dir(name, version)
        if version_dir.exists():
            raise FileExistsError(
                f"{name} v{version} already exists; versions are "
                "immutable — create a new version instead")
        version_dir.mkdir(parents=True)
        (version_dir / "skill.py").write_text(code, encoding="utf-8")
        (version_dir / "test_skill.py").write_text(
            test_code, encoding="utf-8")
        digest = hashlib.sha256(
            (code + "\0" + test_code).encode("utf-8")).hexdigest()
        manifest = {
            "name": name, "version": version, "description": description,
            "status": "draft", "entry": "skill.py",
            "tests": "test_skill.py", "sha256": digest,
            "capabilities": list(capabilities),
            "permissions": list(permissions),
            "created_at": float(self._clock()), "last_test": None,
        }
        self._write_manifest(version_dir, manifest)
        registry = self._load_registry()
        self._entry(registry, name)
        self._save_registry(registry)
        return dict(manifest)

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

    def _latest_version(self, name: str) -> str:
        versions = self.list_versions(name)
        if not versions:
            raise KeyError(f"no such skill: {name}")
        return versions[-1]

    def active_version(self, name: str) -> str | None:
        _check_name(name)
        entry = self._load_registry()["skills"].get(name) or {}
        return entry.get("active")

    # -- test -------------------------------------------------------------------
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
        # Minimal environment: no inherited PYTHONPATH/secrets; -I also
        # ignores user site-packages and PYTHON* variables.
        env = {"PATH": os.environ.get("PATH", ""),
               "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if sys.platform.startswith("win"):  # interpreter needs these
            for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
        start = time.monotonic()
        timed_out = False
        try:
            # discover (not a bare module name): with -I the cwd is not
            # on sys.path, but discover inserts the start/top dir, so
            # `import skill` resolves inside the sandbox only.
            proc = subprocess.run(
                [sys.executable, "-I", "-m", "unittest", "discover",
                 "-s", ".", "-t", ".", "-p", "test_skill.py", "-v"],
                cwd=str(version_dir), env=env, capture_output=True,
                text=True, timeout=timeout)
            returncode, stdout, stderr = (
                proc.returncode, proc.stdout, proc.stderr)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            returncode = None
            stdout = (exc.stdout or b"").decode("utf-8", "replace") \
                if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = (exc.stderr or b"").decode("utf-8", "replace") \
                if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        result = TestResult(
            name=name, version=version,
            passed=(returncode == 0 and not timed_out),
            returncode=returncode, timed_out=timed_out,
            duration_seconds=time.monotonic() - start,
            stdout=stdout[-4000:], stderr=stderr[-4000:])
        manifest = self.get_manifest(name, version)
        manifest["last_test"] = {
            "passed": result.passed, "returncode": returncode,
            "timed_out": timed_out, "at": float(self._clock()),
        }
        if manifest["status"] == "draft":
            manifest["status"] = "tested" if result.passed else "draft"
        self._write_manifest(version_dir, manifest)
        return result

    # -- activate / rollback ------------------------------------------------------
    def _set_active(self, name: str, version: str | None,
                    action: str) -> dict:
        registry = self._load_registry()
        entry = self._entry(registry, name)
        previous = entry.get("active")
        entry["active"] = version
        entry["history"].append({
            "action": action, "from": previous, "to": version,
            "at": float(self._clock())})
        self._save_registry(registry)
        for candidate in self.list_versions(name):
            manifest = self.get_manifest(name, candidate)
            if candidate == version:
                manifest["status"] = "active"
            elif manifest["status"] == "active":
                manifest["status"] = "superseded"
            self._write_manifest(
                self._version_dir(name, candidate), manifest)
        return {"name": name, "active": version, "previous": previous,
                "action": action}

    def activate(self, name: str, version: str | None = None,
                 approved: bool = False) -> dict:
        """Activate a version — approval *and* passing tests required."""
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
        return self._set_active(name, version, "activate")

    def rollback(self, name: str, approved: bool = False) -> dict:
        """Return to the version active before the current one."""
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
        return self._set_active(name, previous, "rollback")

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
            "versions": [self.get_manifest(name, v)
                         for v in self.list_versions(name)],
            "history": entry.get("history", []),
        }

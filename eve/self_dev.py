"""Governed self-development pipeline: propose, prove, ask, then apply.

EVE may audit herself and prepare tool/update proposals, and may read
free public sources for research. She may NEVER apply a change to
herself on her own. Every change walks one state machine, persisted
in SQLite so a restart cannot forget where a proposal stands:

    draft -> sandbox_passed -> approved -> applied -> rolled_back
          -> sandbox_failed        -> rejected
          (amend sends draft/sandbox_failed back to draft)

Gates, in order:
1. Proposal: file contents are validated (relative paths only, no
   secrets, no touching the governor modules themselves), size-capped,
   and fingerprinted (sha256 digest over title/kind/files/base hashes).
2. Sandbox: the whole tree is copied to a temp folder, the proposal
   is applied THERE, and the test suite runs there with a timeout and
   a scrubbed environment. The real tree is not touched. Honest limit:
   this is an isolated copy, not an OS-level security sandbox -- code
   under test still runs as this user, so proposals must come from
   EVE/owner, never from downloaded code (research below is read-only
   text and is never executed or written to disk as code).
3. Owner approval: only from sandbox_passed, and the owner approves
   the exact digest they reviewed. A different digest is refused, and
   approval expires (default 7 days).
4. Apply: only from approved, only if every target file still matches
   the hash it had when the proposal was made (stale proposals are
   refused), with a full backup + manifest written first and atomic
   per-file replacement. A mid-apply failure restores the backup.
5. Rollback: only from applied; restores originals and deletes files
   the proposal created. Refuses if files were edited after apply,
   unless the owner forces it.

Zero budget: standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --- policy constants -------------------------------------------------------

MAX_FILES = 50
MAX_FILE_BYTES = 512_000
MAX_TOTAL_BYTES = 2_000_000
DEFAULT_SANDBOX_TIMEOUT = 300.0
DEFAULT_APPROVAL_TTL_DAYS = 7

# The governor cannot be rewritten by the governed: a proposal that
# touches these is refused outright; changing them is a manual,
# owner-reviewed edit outside this pipeline.
PROTECTED_PATHS = {
    "eve/self_dev.py",
    "eve/evolve.py",
    "tests/test_self_dev.py",
    "tests/test_evolve.py",
}
_ALLOWED_SUFFIXES = {".py", ".md", ".txt", ".json", ".toml", ".ini",
                     ".cfg", ".bat", ".html", ".css", ".js"}
_FORBIDDEN_PARTS = {".git", "__pycache__", ".venv", "venv",
                    "node_modules", ".pytest_cache", "data"}
_SECRET_NAME = re.compile(
    r"(^\.env($|\.)|credentials?|secrets?|\.pem$|\.key$|id_rsa)",
    re.IGNORECASE)
# Warned about in the sandbox report, not auto-blocked: legitimate
# modules (live_data) use the network. The owner sees these before
# approving; that visibility is the point.
_RISKY_PATTERNS = {
    "os.system": "تشغيل أوامر نظام",
    "subprocess": "تشغيل عمليات خارجية",
    "eval(": "eval",
    "exec(": "exec",
    "urllib.request": "طلبات شبكة",
    "socket": "اتصالات شبكة خام",
    "shutil.rmtree": "حذف مجلدات",
    "os.remove": "حذف ملفات",
    "os.unlink": "حذف ملفات",
}

STATUSES = ("draft", "sandbox_passed", "sandbox_failed", "approved",
            "rejected", "applied", "rolled_back")
_TRANSITIONS = {
    "draft": {"sandbox_passed", "sandbox_failed", "rejected"},
    "sandbox_failed": {"draft", "sandbox_passed", "sandbox_failed",
                       "rejected"},
    "sandbox_passed": {"approved", "rejected", "sandbox_failed"},
    "approved": {"applied", "rejected"},
    "rejected": set(),
    "applied": {"rolled_back"},
    "rolled_back": set(),
}

# Read-only research: free, keyless, text/metadata only. Anything not
# on this list is refused, and fetched text is returned as notes --
# never executed, never saved as code.
_RESEARCH_SOURCES = {
    "wikipedia_ar": ("ar.wikipedia.org",
                     "/api/rest_v1/page/summary/{topic}"),
    "wikipedia_en": ("en.wikipedia.org",
                     "/api/rest_v1/page/summary/{topic}"),
    "pypi": ("pypi.org", "/pypi/{topic}/json"),
}
_MAX_RESEARCH_BYTES = 200_000


class SelfDevError(Exception):
    """A governance rule refused the operation. Message is for the owner."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_relpath(raw: str) -> str:
    """Return the normalized relative path or raise SelfDevError."""
    if not isinstance(raw, str) or not raw.strip():
        raise SelfDevError("مسار الملف فاضي.")
    path = raw.strip().replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise SelfDevError(f"المسار لازم يبقى نسبي جوه المشروع: {raw}")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise SelfDevError(f"مسار ممنوع (خروج بره المشروع): {raw}")
    if _FORBIDDEN_PARTS.intersection(parts):
        raise SelfDevError(f"المجلد ده مش قابل للتعديل من التطوير الذاتي: {raw}")
    normalized = "/".join(parts)
    if normalized in PROTECTED_PATHS:
        raise SelfDevError(
            f"{normalized} محمي: قواعد الحوكمة نفسها ما تتعدلش من جواها، "
            "ده تعديل يدوي بمراجعتك.")
    if _SECRET_NAME.search(parts[-1]):
        raise SelfDevError(f"ملفات الأسرار/المفاتيح ممنوعة هنا: {raw}")
    if Path(normalized).suffix.lower() not in _ALLOWED_SUFFIXES:
        raise SelfDevError(f"نوع الملف ده مش مسموح في الاقتراحات: {raw}")
    return normalized


def _validate_files(files: dict) -> dict[str, str]:
    if not isinstance(files, dict):
        raise SelfDevError("الملفات لازم تبقى قاموس مسار -> محتوى.")
    if len(files) > MAX_FILES:
        raise SelfDevError(f"الاقتراح فيه ملفات كتير (الحد {MAX_FILES}).")
    clean: dict[str, str] = {}
    total = 0
    for raw_path, content in files.items():
        path = _validate_relpath(raw_path)
        if path in clean:
            raise SelfDevError(f"المسار مكرر في الاقتراح: {path}")
        if not isinstance(content, str):
            raise SelfDevError(f"محتوى {path} لازم يبقى نص.")
        size = len(content.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise SelfDevError(f"{path} أكبر من الحد المسموح.")
        total += size
        if "\x00" in content:
            raise SelfDevError(f"{path} فيه بايتات ثنائية، مرفوض.")
        clean[path] = content
    if total > MAX_TOTAL_BYTES:
        raise SelfDevError("حجم الاقتراح الكلي أكبر من الحد المسموح.")
    return clean


@dataclass
class Proposal:
    id: str
    title: str
    reason: str
    kind: str
    status: str
    files: dict = field(default_factory=dict)
    base_hashes: dict = field(default_factory=dict)  # path -> hash|None
    digest: str = ""
    research_refs: list = field(default_factory=list)
    sandbox: dict = field(default_factory=dict)
    approver: str = ""
    approved_digest: str = ""
    approved_at: str = ""
    backup_dir: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self, include_files: bool = False) -> dict:
        data = {
            "id": self.id, "title": self.title, "reason": self.reason,
            "kind": self.kind, "status": self.status,
            "paths": sorted(self.files), "digest": self.digest,
            "research_refs": self.research_refs, "sandbox": self.sandbox,
            "approver": self.approver, "approved_at": self.approved_at,
            "backup_dir": self.backup_dir,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }
        if include_files:
            data["files"] = self.files
            data["base_hashes"] = self.base_hashes
        return data


def _digest(title: str, kind: str, files: dict, base_hashes: dict) -> str:
    canonical = json.dumps(
        {"title": title, "kind": kind,
         "files": {p: _sha256_text(files[p]) for p in sorted(files)},
         "base": {p: base_hashes.get(p) for p in sorted(files)}},
        sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SelfDevPipeline:
    """One governed pipeline over one project tree.

    ``root`` is the project folder; state lives in ``db_path``
    (default ``<root>/data/self_dev.db``; ``":memory:"`` for tests).
    ``test_command`` overrides the sandbox test runner (list of argv;
    run with the sandbox copy as cwd). Default: pytest if importable,
    else unittest discovery -- both stdlib/zero-budget friendly.
    """

    def __init__(self, root: str = ".", db_path: str | None = None,
                 test_command: list[str] | None = None,
                 sandbox_timeout: float = DEFAULT_SANDBOX_TIMEOUT,
                 approval_ttl_days: float = DEFAULT_APPROVAL_TTL_DAYS):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise SelfDevError(f"مجلد المشروع مش موجود: {root}")
        self.test_command = test_command
        self.sandbox_timeout = float(sandbox_timeout)
        self.approval_ttl = timedelta(days=approval_ttl_days)
        if db_path is None:
            db_file = self.root / "data" / "self_dev.db"
            db_file.parent.mkdir(parents=True, exist_ok=True)
            db_path = str(db_file)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS self_dev_proposals (
                    id TEXT PRIMARY KEY, title TEXT, reason TEXT,
                    kind TEXT, status TEXT, files_json TEXT,
                    base_hashes_json TEXT, digest TEXT,
                    research_json TEXT, sandbox_json TEXT,
                    approver TEXT, approved_digest TEXT,
                    approved_at TEXT, backup_dir TEXT,
                    created_at TEXT, updated_at TEXT);
                CREATE TABLE IF NOT EXISTS self_dev_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    proposal_id TEXT, event TEXT, detail TEXT, at TEXT);
                """)

    # -- plumbing -----------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SelfDevPipeline":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _event(self, proposal_id: str, event: str, detail: str = "") -> None:
        self._conn.execute(
            "INSERT INTO self_dev_events (proposal_id, event, detail, at)"
            " VALUES (?, ?, ?, ?)",
            (proposal_id, event, detail, _now().isoformat()))

    def _save(self, proposal: Proposal, event: str, detail: str = "") -> None:
        proposal.updated_at = _now().isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO self_dev_proposals VALUES"
                " (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (proposal.id, proposal.title, proposal.reason,
                 proposal.kind, proposal.status,
                 json.dumps(proposal.files, ensure_ascii=False),
                 json.dumps(proposal.base_hashes),
                 proposal.digest,
                 json.dumps(proposal.research_refs, ensure_ascii=False),
                 json.dumps(proposal.sandbox, ensure_ascii=False),
                 proposal.approver, proposal.approved_digest,
                 proposal.approved_at, proposal.backup_dir,
                 proposal.created_at, proposal.updated_at))
            self._event(proposal.id, event, detail)

    def get(self, proposal_id: str) -> Proposal:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM self_dev_proposals WHERE id = ?",
                (proposal_id,)).fetchone()
        if row is None:
            raise SelfDevError(f"مفيش اقتراح بالرقم ده: {proposal_id}")
        return Proposal(
            id=row["id"], title=row["title"], reason=row["reason"],
            kind=row["kind"], status=row["status"],
            files=json.loads(row["files_json"]),
            base_hashes=json.loads(row["base_hashes_json"]),
            digest=row["digest"],
            research_refs=json.loads(row["research_json"]),
            sandbox=json.loads(row["sandbox_json"]),
            approver=row["approver"] or "",
            approved_digest=row["approved_digest"] or "",
            approved_at=row["approved_at"] or "",
            backup_dir=row["backup_dir"] or "",
            created_at=row["created_at"], updated_at=row["updated_at"])

    def list_proposals(self, status: str | None = None) -> list[Proposal]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM self_dev_proposals"
                + (" WHERE status = ?" if status else "")
                + " ORDER BY created_at",
                (status,) if status else ()).fetchall()
        return [self.get(row["id"]) for row in rows]

    def events(self, proposal_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT event, detail, at FROM self_dev_events"
                " WHERE proposal_id = ? ORDER BY seq",
                (proposal_id,)).fetchall()
        return [dict(row) for row in rows]

    def _transition(self, proposal: Proposal, new_status: str) -> None:
        allowed = _TRANSITIONS.get(proposal.status, set())
        if new_status not in allowed:
            raise SelfDevError(
                f"الانتقال من {proposal.status} لـ {new_status} ممنوع. "
                "الترتيب: مسودة -> اختبار معزول ناجح -> موافقتك -> تطبيق.")
        proposal.status = new_status

    def _current_hash(self, relpath: str) -> str | None:
        target = self.root / relpath
        if target.is_symlink():
            raise SelfDevError(f"{relpath} رابط رمزي، مرفوض لأمان التطبيق.")
        if not target.is_file():
            return None
        try:
            text = target.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as error:
            raise SelfDevError(f"{relpath} مش ملف نصي قابل للقراءة: {error}")
        # Normalized line endings: a Windows checkout flipping CRLF
        # must not make every proposal look stale.
        return _sha256_text(text.replace("\r\n", "\n"))

    def _check_base_fresh(self, proposal: Proposal) -> None:
        for path in proposal.files:
            if self._current_hash(path) != proposal.base_hashes.get(path):
                raise SelfDevError(
                    f"{path} اتغير من ساعة ما الاقتراح اتعمل، فالاقتراح "
                    "بقى قديم. اعمل اقتراح جديد على الحالة الحالية.")

    # -- 1. proposal --------------------------------------------------------

    def create_proposal(self, title: str, reason: str, files: dict,
                        kind: str = "update",
                        research_refs: list | None = None) -> Proposal:
        """Create a draft. Empty ``files`` = an idea from the self-audit;
        it cannot pass the sandbox or be applied until amended with
        real file contents."""
        if not str(title).strip():
            raise SelfDevError("الاقتراح لازم له عنوان.")
        clean = _validate_files(files or {})
        base_hashes = {path: self._current_hash(path) for path in clean}
        now = _now().isoformat()
        proposal = Proposal(
            id=uuid.uuid4().hex[:12], title=str(title).strip(),
            reason=str(reason), kind=str(kind), status="draft",
            files=clean, base_hashes=base_hashes,
            research_refs=list(research_refs or []),
            created_at=now, updated_at=now)
        proposal.digest = _digest(proposal.title, proposal.kind,
                                  clean, base_hashes)
        self._save(proposal, "created", proposal.title)
        return proposal

    def prepare_tool_proposal(self, name: str, code: str,
                              test_code: str, reason: str = "",
                              research_refs: list | None = None) -> Proposal:
        """Scaffold a new-tool proposal: eve/<name>.py + its test.

        A tool without a test is not proposed at all -- the sandbox
        gate would have nothing proving the new tool works."""
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", str(name)):
            raise SelfDevError("اسم الأداة لازم حروف صغيرة وشرطات سفلية.")
        if (self.root / "eve" / f"{name}.py").exists():
            raise SelfDevError(f"الأداة {name} موجودة أصلًا، ده تحديث مش أداة جديدة.")
        if "def test" not in test_code:
            raise SelfDevError("اقتراح أداة جديدة لازم معاه اختبار حقيقي.")
        return self.create_proposal(
            title=f"أداة جديدة: {name}",
            reason=reason or "أداة مقترحة من فحص EVE لنفسها.",
            files={f"eve/{name}.py": code,
                   f"tests/test_{name}.py": test_code},
            kind="tool", research_refs=research_refs)

    def amend_proposal(self, proposal_id: str, files: dict) -> Proposal:
        """Attach/replace file contents on a draft or failed proposal.
        Any previous sandbox result and approval are wiped: changed
        content must re-prove itself and be re-approved."""
        proposal = self.get(proposal_id)
        if proposal.status not in ("draft", "sandbox_failed"):
            raise SelfDevError(
                f"التعديل مسموح بس في المسودة أو بعد فشل الاختبار، "
                f"مش في حالة {proposal.status}.")
        clean = _validate_files(files or {})
        proposal.files = clean
        proposal.base_hashes = {path: self._current_hash(path)
                                for path in clean}
        proposal.digest = _digest(proposal.title, proposal.kind,
                                  clean, proposal.base_hashes)
        proposal.sandbox = {}
        proposal.approver = proposal.approved_digest = ""
        proposal.approved_at = ""
        if proposal.status != "draft":
            self._transition(proposal, "draft")
        self._save(proposal, "amended", f"{len(clean)} files")
        return proposal

    # -- 2. sandbox ---------------------------------------------------------

    def _sandbox_command(self) -> list[str]:
        if self.test_command:
            return list(self.test_command)
        import importlib.util
        if importlib.util.find_spec("pytest") is not None:
            return [sys.executable, "-m", "pytest", "-q",
                    "-p", "no:cacheprovider", "tests"]
        return [sys.executable, "-m", "unittest", "discover",
                "-s", "tests", "-t", "."]

    def run_sandbox(self, proposal_id: str,
                    timeout: float | None = None) -> Proposal:
        """Apply the proposal to a temp copy and run the tests there.

        The real tree is never touched here. Failure (syntax, tests,
        timeout, stale base, empty proposal) lands in sandbox_failed
        and blocks approval."""
        proposal = self.get(proposal_id)
        if proposal.status not in ("draft", "sandbox_failed",
                                   "sandbox_passed"):
            raise SelfDevError(
                f"الاختبار المعزول مش متاح في حالة {proposal.status}.")
        result: dict = {"ran_at": _now().isoformat(), "warnings": []}
        for path, content in proposal.files.items():
            for pattern, label in _RISKY_PATTERNS.items():
                if pattern in content:
                    result["warnings"].append(f"{path}: {label} ({pattern})")
        try:
            if not proposal.files:
                raise SelfDevError(
                    "اقتراح فكرة من غير ملفات: ضيف محتوى الملفات الأول "
                    "(amend) قبل الاختبار.")
            self._check_base_fresh(proposal)
            for path, content in proposal.files.items():
                if path.endswith(".py"):
                    compile(content, path, "exec")  # syntax gate
            result.update(self._run_in_temp_copy(
                proposal, timeout or self.sandbox_timeout))
        except SelfDevError as error:
            result.update(ok=False, error=str(error))
        except SyntaxError as error:
            result.update(ok=False,
                          error=f"خطأ صياغة: {error.filename}:{error.lineno} {error.msg}")
        proposal.sandbox = result
        self._transition(proposal, "sandbox_passed" if result.get("ok")
                         else "sandbox_failed")
        self._save(proposal, proposal.status,
                   str(result.get("error", ""))[:300])
        return proposal

    def _run_in_temp_copy(self, proposal: Proposal,
                          timeout: float) -> dict:
        ignore = shutil.ignore_patterns(
            ".git", "__pycache__", ".pytest_cache", ".venv", "venv",
            "node_modules", "data", "*.db", "*.pyc", "dist", "build")
        with tempfile.TemporaryDirectory(prefix="eve-sandbox-") as tmp:
            sandbox = Path(tmp) / "tree"
            shutil.copytree(self.root, sandbox, ignore=ignore)
            for path, content in proposal.files.items():
                target = sandbox / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
            # Scrubbed environment: no inherited secrets/keys reach
            # code under test; only what Python/Windows need to start.
            env = {key: os.environ[key] for key in
                   ("PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP",
                    "LANG", "LC_ALL") if key in os.environ}
            env.update(PYTHONPATH=str(sandbox),
                       PYTHONDONTWRITEBYTECODE="1",
                       PYTHONIOENCODING="utf-8")
            command = self._sandbox_command()
            try:
                proc = subprocess.run(
                    command, cwd=sandbox, env=env, timeout=timeout,
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace")
            except subprocess.TimeoutExpired:
                return {"ok": False,
                        "error": f"الاختبارات عدت الحد الزمني ({timeout} ثانية) واتوقفت."}
            except OSError as error:
                return {"ok": False, "error": f"تشغيل الاختبارات فشل: {error}"}
            output = (proc.stdout + "\n" + proc.stderr).strip()
            return {"ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "command": " ".join(command),
                    "output_tail": output[-4000:],
                    **({} if proc.returncode == 0 else
                       {"error": "الاختبارات فشلت في النسخة المعزولة."})}

    # -- 3. owner approval gate --------------------------------------------

    def approve(self, proposal_id: str, approver: str,
                approved_digest: str, note: str = "") -> Proposal:
        """Owner approval of the EXACT reviewed content.

        There is deliberately no auto-approve path anywhere in this
        module: approval requires a named approver and the digest of
        the sandbox-passed proposal, so what was tested is what gets
        applied, byte for byte."""
        proposal = self.get(proposal_id)
        if proposal.status != "sandbox_passed":
            raise SelfDevError(
                "الموافقة ممكنة بس بعد نجاح الاختبار المعزول، "
                f"والحالة دلوقتي {proposal.status}.")
        if not str(approver).strip():
            raise SelfDevError("الموافقة لازم باسم صاحبها (المالك).")
        if approved_digest != proposal.digest:
            raise SelfDevError(
                "بصمة المحتوى اللي وافقت عليها مش هي بصمة الاقتراح الحالي، "
                "فالموافقة مرفوضة. راجع الاقتراح الحالي ووافق على بصمته.")
        proposal.approver = str(approver).strip()
        proposal.approved_digest = approved_digest
        proposal.approved_at = _now().isoformat()
        self._transition(proposal, "approved")
        self._save(proposal, "approved",
                   f"{proposal.approver}: {note}"[:300])
        return proposal

    def reject(self, proposal_id: str, by: str, note: str = "") -> Proposal:
        proposal = self.get(proposal_id)
        self._transition(proposal, "rejected")
        self._save(proposal, "rejected", f"{by}: {note}"[:300])
        return proposal

    # -- 4. apply with backup ----------------------------------------------

    def _backup(self, proposal: Proposal) -> Path:
        stamp = _now().strftime("%Y%m%d-%H%M%S")
        folder = (self.root / "data" / "self_dev_backups"
                  / f"{proposal.id}-{stamp}")
        counter = 1
        while folder.exists():
            counter += 1
            folder = folder.with_name(f"{proposal.id}-{stamp}-{counter}")
        folder.mkdir(parents=True)
        manifest = {"proposal_id": proposal.id, "digest": proposal.digest,
                    "applied_at": _now().isoformat(), "files": {}}
        for path in proposal.files:
            source = self.root / path
            existed = source.is_file()
            if existed:
                saved = folder / path
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, saved)
            manifest["files"][path] = {
                "existed": existed,
                "base_hash": proposal.base_hashes.get(path),
                "new_hash": _sha256_text(proposal.files[path]),
            }
        (folder / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8")
        return folder

    def _restore(self, proposal: Proposal, folder: Path) -> None:
        manifest = json.loads(
            (folder / "manifest.json").read_text(encoding="utf-8"))
        for path, info in manifest["files"].items():
            target = self.root / path
            if info["existed"]:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(folder / path, target)
            else:
                target.unlink(missing_ok=True)

    def apply(self, proposal_id: str) -> Proposal:
        """Apply an approved proposal. Never callable into effect
        without the approval gate: status, digest, freshness of the
        base files, and approval expiry are all re-checked here."""
        proposal = self.get(proposal_id)
        if proposal.status != "approved":
            raise SelfDevError(
                "التطبيق ممنوع من غير موافقة المالك بعد اختبار معزول ناجح، "
                f"والحالة دلوقتي {proposal.status}. مفيش تطبيق تلقائي أبدًا.")
        if proposal.approved_digest != proposal.digest or _digest(
                proposal.title, proposal.kind, proposal.files,
                proposal.base_hashes) != proposal.digest:
            raise SelfDevError("محتوى الاقتراح اتغير بعد الموافقة، التطبيق مرفوض.")
        approved_at = datetime.fromisoformat(proposal.approved_at)
        if _now() - approved_at > self.approval_ttl:
            raise SelfDevError(
                "الموافقة عدت مدتها، لازم اختبار وموافقة جداد قبل التطبيق.")
        self._check_base_fresh(proposal)
        folder = self._backup(proposal)
        proposal.backup_dir = str(folder)
        try:
            for path, content in proposal.files.items():
                target = self.root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    dir=target.parent, prefix=".eve-apply-")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8",
                                   newline="\n") as handle:
                        handle.write(content)
                    os.replace(tmp_name, target)  # atomic per file
                except BaseException:
                    Path(tmp_name).unlink(missing_ok=True)
                    raise
        except BaseException as error:
            self._restore(proposal, folder)
            self._save(proposal, "apply_failed_restored", str(error)[:300])
            raise SelfDevError(
                f"التطبيق فشل في النص واسترجعت النسخة الاحتياطية: {error}")
        self._transition(proposal, "applied")
        self._save(proposal, "applied", f"backup={folder}")
        return proposal

    # -- 5. rollback --------------------------------------------------------

    def rollback(self, proposal_id: str, force: bool = False) -> Proposal:
        proposal = self.get(proposal_id)
        if proposal.status != "applied":
            raise SelfDevError(
                f"الاسترجاع ممكن بس بعد تطبيق فعلي، والحالة {proposal.status}.")
        folder = Path(proposal.backup_dir)
        if not (folder / "manifest.json").is_file():
            raise SelfDevError("النسخة الاحتياطية مش موجودة، الاسترجاع مستحيل بأمان.")
        if not force:
            for path, content in proposal.files.items():
                if self._current_hash(path) != _sha256_text(content):
                    raise SelfDevError(
                        f"{path} اتعدل بعد التطبيق، فالاسترجاع هيضيع "
                        "التعديل ده. أكد بـ force لو ده قصدك فعلًا.")
        self._restore(proposal, folder)
        self._transition(proposal, "rolled_back")
        self._save(proposal, "rolled_back", f"force={force}")
        return proposal

    # -- research (read-only) ----------------------------------------------

    def research(self, topic: str, source: str = "wikipedia_ar",
                 fetcher=None, timeout: float = 8.0) -> dict:
        """Read a free public source for notes. Read-only by design:
        allowlisted hosts, size cap, text excerpt returned -- nothing
        is downloaded as code, saved, or executed. ``fetcher(url) ->
        dict`` is injectable for offline tests, mirroring live_data's
        honest-error pattern."""
        if source not in _RESEARCH_SOURCES:
            return {"error": f"مصدر البحث ده مش مسموح: {source}. "
                             f"المسموح: {', '.join(sorted(_RESEARCH_SOURCES))}"}
        topic = str(topic).strip()
        if not topic or len(topic) > 120:
            return {"error": "موضوع البحث فاضي أو طويل زيادة."}
        host, template = _RESEARCH_SOURCES[source]
        url = "https://" + host + template.format(
            topic=urllib.parse.quote(topic.replace(" ", "_"), safe=""))
        try:
            data = fetcher(url) if fetcher else self._fetch_json(url, timeout)
        except Exception as error:  # network/source failure: say so
            return {"error": f"مش قادر أبحث دلوقتي: {error}",
                    "topic": topic, "source": host}
        if source == "pypi":
            info = data.get("info", {}) if isinstance(data, dict) else {}
            excerpt = str(info.get("summary") or "")[:1000]
            title = str(info.get("name") or topic)
        else:
            excerpt = str(data.get("extract") or "")[:2000] \
                if isinstance(data, dict) else ""
            title = str(data.get("title") or topic) \
                if isinstance(data, dict) else topic
        if not excerpt:
            return {"error": "المصدر رجع من غير محتوى مفيد.",
                    "topic": topic, "source": host}
        return {"topic": topic, "title": title, "excerpt": excerpt,
                "source": host, "url": url,
                "fetched_at": _now().isoformat(),
                "note": "بحث للقراءة بس: مفيش كود اتنزل أو اتنفذ."}

    @staticmethod
    def _fetch_json(url: str, timeout: float) -> dict:
        # Same pattern as eve.live_data._get_json: capped body, JSON
        # object only, honest failure upstream.
        request = urllib.request.Request(
            url, headers={"User-Agent": "EVE-Core1 (zero-budget research)"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(_MAX_RESEARCH_BYTES + 1)
        if len(body) > _MAX_RESEARCH_BYTES:
            raise ValueError("response too large")
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("unexpected response shape")
        return data


def audit_and_prepare(root: str = ".", db_path: str | None = None,
                      limit: int = 10) -> dict:
    """Self-audit -> draft idea proposals (deduplicated by title).

    This is as far as EVE goes alone: drafts with no file contents.
    Turning one into a change still needs amended contents, a passed
    sandbox, and the owner's approval of the exact digest."""
    from eve.evolve import audit_self  # local: evolve re-exports us

    audit = audit_self(root=root, run_tests=False)
    created, existing = [], []
    with SelfDevPipeline(root=root, db_path=db_path) as pipeline:
        open_titles = {p.title for p in pipeline.list_proposals()
                       if p.status in ("draft", "sandbox_failed",
                                       "sandbox_passed", "approved")}
        for item in audit.improvements[:limit]:
            if item.title in open_titles:
                existing.append(item.title)
                continue
            proposal = pipeline.create_proposal(
                title=item.title, reason=item.reason, files={},
                kind=item.kind)
            created.append(proposal.to_dict())
    return {"healthy": audit.healthy, "report": audit.report,
            "created_drafts": created, "already_open": existing,
            "note": "مسودات بس: مفيش أي تغيير هيتطبق من غير اختبار "
                    "معزول ناجح وموافقتك على بصمة المحتوى."}

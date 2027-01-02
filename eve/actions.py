"""External execution with approval gates.

EVE prepares actions; the owner approves; only then does anything
touch the outside world. Local safe actions (writing a prepared
file, opening a link) execute after approval. Money, accounts, and
publishing stay approval-per-step forever — that is a feature.

Hardening (stress/security pass): only http(s) links may be opened,
file names cannot escape the work folder on Windows or POSIX,
hostile payloads fail as a frank error instead of crashing, the
queue is safe to share between threads, and a corrupted database
file is set aside (never deleted) so EVE can start again.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

_MAX_PAYLOAD_CHARS = 1_000_000
_MAX_NAME_CHARS = 120
# Windows device names: writing to them does not create a normal file.
_RESERVED_STEMS = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{digit}" for prefix in ("com", "lpt") for digit in range(1, 10)
}

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS actions ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, "
    "description TEXT, payload TEXT, status TEXT DEFAULT 'pending')"
)


@dataclass
class PendingAction:
    id: int
    kind: str
    description: str
    payload: str
    status: str = "pending"


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    conn.commit()
    return conn


def _connect_with_recovery(db_path: str) -> sqlite3.Connection:
    try:
        return _connect(db_path)
    except sqlite3.DatabaseError:
        if db_path == ":memory:" or not Path(db_path).exists():
            raise
        # Corrupted file: keep it for the owner, start a fresh queue.
        aside = Path(f"{db_path}.corrupt-{int(time.time())}")
        Path(db_path).rename(aside)
        return _connect(db_path)


class ActionQueue:
    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.Lock()
        self._conn = _connect_with_recovery(db_path)

    def close(self) -> None:
        self._conn.close()

    def propose(self, kind: str, description: str, payload: str) -> int:
        if not str(kind).strip() or not str(description).strip():
            raise ValueError("an action needs a kind and a description")
        if not isinstance(payload, str):
            raise ValueError("payload must be text")
        if len(payload) > _MAX_PAYLOAD_CHARS:
            raise ValueError("payload too large")
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO actions (kind, description, payload) "
                "VALUES (?, ?, ?)",
                (kind, description, payload),
            )
            self._conn.commit()
            return int(cursor.lastrowid)

    def pending(self) -> list[PendingAction]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM actions WHERE status = 'pending' ORDER BY id"
            ).fetchall()
        return [PendingAction(**dict(row)) for row in rows]

    def approve(self, action_id: int, workdir: str = ".") -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
            if row is None or row["status"] != "pending":
                return {"error": "الإجراء مش موجود أو اتنفذ قبل كده."}
            action = PendingAction(**dict(row))
            result = self._execute(action, workdir)
            status = "done" if "error" not in result else "failed"
            self._conn.execute(
                "UPDATE actions SET status = ? WHERE id = ?",
                (status, action_id))
            self._conn.commit()
            return result

    def reject(self, action_id: int) -> dict:
        with self._lock:
            # Only a pending action can be rejected; reporting
            # success for done/missing actions hides real state.
            cursor = self._conn.execute(
                "UPDATE actions SET status = 'rejected'"
                " WHERE id = ? AND status = 'pending'",
                (action_id,))
            self._conn.commit()
            if cursor.rowcount == 0:
                return {"error": "الإجراء مش موجود أو اتحسم قبل كده."}
        return {"rejected": action_id}

    @staticmethod
    def _safe_name(raw: str) -> str | None:
        # Strip any directory part, POSIX or Windows style alike.
        name = raw.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].strip()
        if not name or name in (".", "..") or len(name) > _MAX_NAME_CHARS:
            return None
        if name.split(".", 1)[0].lower() in _RESERVED_STEMS:
            return None
        if any(ord(char) < 32 for char in name):
            return None
        # NTFS alternate data streams ("file.txt:hidden") and
        # trailing dot/space (Windows silently strips them, so the
        # file written is not the name approved).
        if ":" in name or name != name.rstrip(". "):
            return None
        return name

    @staticmethod
    def _execute(action: PendingAction, workdir: str) -> dict:
        if action.kind == "write_file":
            raw_name, _, content = action.payload.partition("\n")
            name = ActionQueue._safe_name(raw_name)
            if name is None:
                return {"error": "اسم الملف مش صالح أو خطر، ما اتكتبش حاجة."}
            target = Path(workdir) / name  # name only: no path escape
            if target.is_symlink() or target.exists():
                # is_symlink first: a dangling symlink reports
                # exists()==False but write_text would follow it
                # outside the work folder.
                # Never silently clobber an existing file (it could
                # be EVE's own database or code).
                return {"error": f"الملف {name} موجود أصلًا، "
                                  "مش هكتب فوقه. اختار اسم تاني."}
            try:
                target.write_text(content, encoding="utf-8")
            except OSError as error:
                return {"error": f"ما قدرتش أكتب الملف: {error}"}
            return {"written": str(target)}
        if action.kind == "open_link":
            parsed = urlparse(action.payload.strip())
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return {"error": "الرابط ده مش http/https، مش هفتحه. "
                                 "روابط الملفات والأوامر مرفوضة."}
            webbrowser.open(action.payload.strip())
            return {"opened": action.payload.strip()}
        return {
            "error": (
                f"نوع الإجراء '{action.kind}' محتاج تنفيذ يدوي منك "
                "(فلوس/حسابات/نشر). EVE جهزت كل حاجة، الخطوة الأخيرة بتاعتك."
            )
        }

"""External execution with approval gates.

EVE prepares actions; the owner approves; only then does anything
touch the outside world. Local safe actions (writing a prepared
file, opening a link) execute after approval. Money, accounts, and
publishing stay approval-per-step forever — that is a feature.
"""

from __future__ import annotations

import sqlite3
import webbrowser
from dataclasses import dataclass
from pathlib import Path


@dataclass
class PendingAction:
    id: int
    kind: str
    description: str
    payload: str
    status: str = "pending"


class ActionQueue:
    def __init__(self, db_path: str = ":memory:"):
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS actions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, "
            "description TEXT, payload TEXT, status TEXT DEFAULT 'pending')"
        )
        self._conn.commit()

    def propose(self, kind: str, description: str, payload: str) -> int:
        cursor = self._conn.execute(
            "INSERT INTO actions (kind, description, payload) VALUES (?, ?, ?)",
            (kind, description, payload),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def pending(self) -> list[PendingAction]:
        rows = self._conn.execute(
            "SELECT * FROM actions WHERE status = 'pending' ORDER BY id"
        ).fetchall()
        return [PendingAction(**dict(row)) for row in rows]

    def approve(self, action_id: int, workdir: str = ".") -> dict:
        row = self._conn.execute(
            "SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
        if row is None or row["status"] != "pending":
            return {"error": "الإجراء مش موجود أو اتنفذ قبل كده."}
        action = PendingAction(**dict(row))
        result = self._execute(action, workdir)
        status = "done" if "error" not in result else "failed"
        self._conn.execute(
            "UPDATE actions SET status = ? WHERE id = ?", (status, action_id))
        self._conn.commit()
        return result

    def reject(self, action_id: int) -> dict:
        self._conn.execute(
            "UPDATE actions SET status = 'rejected' WHERE id = ?",
            (action_id,))
        self._conn.commit()
        return {"rejected": action_id}

    @staticmethod
    def _execute(action: PendingAction, workdir: str) -> dict:
        if action.kind == "write_file":
            name, _, content = action.payload.partition("\n")
            target = Path(workdir) / Path(name).name  # no path escape
            target.write_text(content, encoding="utf-8")
            return {"written": str(target)}
        if action.kind == "open_link":
            webbrowser.open(action.payload)
            return {"opened": action.payload}
        return {
            "error": (
                f"نوع الإجراء '{action.kind}' محتاج تنفيذ يدوي منك "
                "(فلوس/حسابات/نشر). EVE جهزت كل حاجة، الخطوة الأخيرة بتاعتك."
            )
        }

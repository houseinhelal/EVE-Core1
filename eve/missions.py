"""v0.8 — real missions for the owner, all four, governed and free.

A. Tasks & personal memory   B. Project/file watcher
C. Programming learning journal   D. Daily habit tracker

Everything is local SQLite (same database file as the event log),
standard library only, zero budget. Mission operations are proposed
through the Critic gate like every other colony action (see
``ColonyRuntime``); this module is the storage + logic layer.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

from eve.core.semantic import SemanticIndex

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT (date('now'))
);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    note TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (date('now'))
);
CREATE TABLE IF NOT EXISTS habits (
    name TEXT NOT NULL,
    day TEXT NOT NULL,
    PRIMARY KEY (name, day)
);
CREATE TABLE IF NOT EXISTS profile (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    root TEXT NOT NULL,
    path TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (root, path)
);
"""

MISSIONS = ("tasks", "watcher", "journal", "habits")


class MissionStore:
    def __init__(self, db_path: str | Path = ":memory:") -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.executescript(_SCHEMA)
        except sqlite3.DatabaseError:
            self._conn.close()
            target = Path(db_path)
            if str(target) != ':memory:' and target.exists():
                target.rename(target.with_suffix(
                    f'.corrupt-{int(time.time())}'))
            self._conn = sqlite3.connect(str(target), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "MissionStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- A. Tasks -----------------------------------------------------
    def add_task(self, text: str) -> dict:
        priority = 1 if text.strip().startswith("!") else 0
        text = text.strip().lstrip("!").strip()
        if not text:
            raise ValueError("task text must be non-empty")
        cursor = self._conn.execute(
            "INSERT INTO tasks (text, priority) VALUES (?, ?)", (text, priority)
        )
        self._conn.commit()
        return {"id": cursor.lastrowid, "text": text, "priority": priority}

    def open_tasks(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM tasks WHERE done = 0 ORDER BY priority DESC, id"
        ).fetchall()
        return [dict(row) for row in rows]

    def complete_task(self, task_id: int) -> bool:
        cursor = self._conn.execute(
            "UPDATE tasks SET done = 1 WHERE id = ? AND done = 0", (task_id,)
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def search_memory(self, query: str, limit: int = 3) -> list[dict]:
        """Semantic search across open tasks and journal entries."""
        index = SemanticIndex()
        for task in self.open_tasks():
            index.add(task["text"], correlation_id=f"task:{task['id']}")
        for entry in self.journal_entries():
            index.add(
                f"{entry['topic']}: {entry['note']}",
                correlation_id=f"journal:{entry['id']}",
            )
        return [
            {"source": r.correlation_id, "text": r.text, "score": round(r.score, 4)}
            for r in index.search(query, limit=limit)
        ]

    # --- B. Watcher ---------------------------------------------------
    def watch(self, root: str | Path) -> dict:
        """Snapshot a folder and diff against the previous snapshot."""
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"not a directory: {root}")
        current: dict[str, str] = {}
        for path in sorted(root.rglob("*")):
            if "__pycache__" in path.parts:
                continue
            if ".git" in path.parts or ".pytest_cache" in path.parts:
                continue
            # Never follow symlinks out of the watched tree, and a
            # file vanishing/changing mid-scan must not crash EVE.
            if path.is_symlink() or not path.is_file():
                continue
            rel = str(path.relative_to(root))
            try:
                stat = path.stat()
                if stat.st_size <= 5_000_000:
                    hasher = hashlib.sha256()
                    with path.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(65536), b""):
                            hasher.update(chunk)
                    digest = hasher.hexdigest()
                else:
                    digest = f"large:{stat.st_size}:{stat.st_mtime_ns}"
            except OSError:
                continue
            current[rel] = digest
        rows = self._conn.execute(
            "SELECT path, digest FROM snapshots WHERE root = ?", (str(root),)
        ).fetchall()
        previous = {row["path"]: row["digest"] for row in rows}
        diff = {
            "root": str(root),
            "baseline": not previous,
            "added": sorted(set(current) - set(previous)),
            "modified": sorted(
                p for p in current if p in previous and current[p] != previous[p]
            ),
            "deleted": sorted(set(previous) - set(current)),
            "files": len(current),
        }
        self._conn.execute("DELETE FROM snapshots WHERE root = ?", (str(root),))
        self._conn.executemany(
            "INSERT INTO snapshots (root, path, digest) VALUES (?, ?, ?)",
            [(str(root), path, digest) for path, digest in current.items()],
        )
        self._conn.commit()
        return diff

    def guard(self, root: str | Path) -> dict:
        """Guardian checks over any project folder (no test run)."""
        from eve.guardian.checks import run_all_checks

        findings = run_all_checks(Path(root), run_tests=False)
        return {
            "root": str(root),
            "errors": sum(1 for f in findings if f.severity == "error"),
            "warnings": sum(1 for f in findings if f.severity == "warning"),
            "findings": [f.to_dict() for f in findings],
        }

    # --- C. Learning journal ------------------------------------------
    def add_journal(self, topic: str, note: str) -> dict:
        if not topic.strip() or not note.strip():
            raise ValueError("journal entry needs a topic and a note")
        cursor = self._conn.execute(
            "INSERT INTO journal (topic, note) VALUES (?, ?)",
            (topic.strip(), note.strip()),
        )
        self._conn.commit()
        return {"id": cursor.lastrowid, "topic": topic.strip()}

    def journal_entries(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM journal ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def quiz(self) -> dict | None:
        """Least-recently-added entry as a recall question (deterministic
        rotation by entry count, so it cycles through the journal)."""
        entries = self.journal_entries()
        if not entries:
            return None
        # Rotate: pick by day-of-year so the question changes daily.
        entry = entries[date.today().timetuple().tm_yday % len(entries)]
        return {"id": entry["id"], "topic": entry["topic"], "note": entry["note"]}

    @staticmethod
    def check_answer(note: str, answer: str) -> float:
        index = SemanticIndex()
        index.add(note)
        results = index.search(answer, limit=1, min_score=0.0)
        return round(results[0].score, 4) if results else 0.0

    # --- Owner profile: EVE learning who Housein is -------------------
    def set_profile(self, key: str, value: str) -> None:
        if not key.strip() or not value.strip():
            raise ValueError("profile key and value must be non-empty")
        self._conn.execute(
            "INSERT INTO profile (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key.strip(), value.strip()),
        )
        self._conn.commit()

    def profile(self) -> dict:
        rows = self._conn.execute("SELECT key, value FROM profile").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def infer(self) -> list[str]:
        """Connect what EVE knows into frank observations."""
        notes = []
        profile = self.profile()
        tasks = self.open_tasks()
        if profile.get("goal") and tasks:
            notes.append(
                f"هدفك '{profile['goal']}' وعندك {len(tasks)} مهمة "
                "مفتوحة؛ رتبهم على الهدف ده.")
        stats = self.habit_stats()
        strong = [row["name"] for row in stats if row["streak"] >= 7]
        if strong:
            notes.append(
                "عادات ثابتة بقالها أسبوع+: " + "، ".join(strong)
                + ". دي قوتك، ابنِ عليها.")
        if len(tasks) >= 10:
            notes.append(
                "مهام مفتوحة كتير؛ بصراحة، قلل أو رتب بالأولوية "
                "بدل ما تزود.")
        return notes

    # --- D. Habits ------------------------------------------------------
    def log_habit(self, name: str, day: str | None = None) -> dict:
        name = name.strip().lower()
        if not name:
            raise ValueError("habit name must be non-empty")
        day = day or date.today().isoformat()
        # Validate BEFORE inserting: an invalid day used to be stored
        # and then crash habit_streak, poisoning the table forever.
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError) as error:
            raise ValueError(f"habit day must be YYYY-MM-DD: {day!r}") from error
        self._conn.execute(
            "INSERT OR IGNORE INTO habits (name, day) VALUES (?, ?)", (name, day)
        )
        self._conn.commit()
        return {"name": name, "day": day, "streak": self.habit_streak(name, day)}

    def habit_streak(self, name: str, until: str | None = None) -> int:
        rows = self._conn.execute(
            "SELECT day FROM habits WHERE name = ?", (name.strip().lower(),)
        ).fetchall()
        days = {row["day"] for row in rows}
        try:
            cursor = date.fromisoformat(until or date.today().isoformat())
        except (TypeError, ValueError) as error:
            raise ValueError(f"until must be YYYY-MM-DD: {until!r}") from error
        streak = 0
        while cursor.isoformat() in days:
            streak += 1
            cursor -= timedelta(days=1)
        return streak

    def habit_stats(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT name, COUNT(*) AS total, MAX(day) AS last FROM habits"
            " GROUP BY name ORDER BY name"
        ).fetchall()
        return [
            {
                "name": row["name"],
                "total_days": row["total"],
                "last": row["last"],
                "streak": self.habit_streak(row["name"]),
            }
            for row in rows
        ]

"""Automatic backup of EVE's memory: never lose her mind."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


def backup_memory(db_path: str, backup_dir: str = "data/backups",
                  keep: int = 7) -> dict:
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
        # keep=0 kept everything while claiming 0; keep=-1 deleted
        # the backup it had just made. Both are data-loss bugs.
        return {"error": "عدد النسخ المحفوظة لازم يبقى 1 على الأقل."}
    source = Path(db_path)
    if not source.is_file():
        return {"error": f"قاعدة البيانات مش موجودة: {db_path}"}
    folder = Path(backup_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"eve-memory-{stamp}.db"
    counter = 1
    while target.exists():  # two backups in one second must not collide
        counter += 1
        target = folder / f"eve-memory-{stamp}-{counter}.db"
    try:
        # SQLite online backup: safe even while EVE is running.
        # closing() matters: a sqlite3 connection used as a context
        # manager commits but does NOT close, leaking the handle
        # (and locking the file on Windows).
        with closing(sqlite3.connect(source)) as src, \
                closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
    except sqlite3.Error as error:
        target.unlink(missing_ok=True)
        return {"error": f"النسخ الاحتياطي فشل: {error}"}
    # Sort by mtime, not name: a same-second "-2" suffix sorts
    # before ".db", so name order deleted the newest backup.
    backups = sorted(folder.glob("eve-memory-*.db"),
                     key=lambda path: (path.stat().st_mtime, path.name))
    for old in backups[:-keep] if len(backups) > keep else []:
        old.unlink(missing_ok=True)
    return {"backup": str(target), "kept": min(len(backups), keep),
            "note": "ذاكرة EVE محفوظة، آخر نسخ محفوظة تلقائيًا."}

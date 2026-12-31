"""Automatic backup of EVE's memory: never lose her mind."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


def backup_memory(db_path: str, backup_dir: str = "data/backups",
                  keep: int = 7) -> dict:
    source = Path(db_path)
    if not source.is_file():
        return {"error": f"قاعدة البيانات مش موجودة: {db_path}"}
    folder = Path(backup_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"eve-memory-{stamp}.db"
    # SQLite online backup: safe even while EVE is running.
    with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    backups = sorted(folder.glob("eve-memory-*.db"))
    for old in backups[:-keep] if len(backups) > keep else []:
        old.unlink()
    return {"backup": str(target), "kept": min(len(backups), keep),
            "note": "ذاكرة EVE محفوظة، آخر نسخ محفوظة تلقائيًا."}

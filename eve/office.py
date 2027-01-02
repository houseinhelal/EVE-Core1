"""Files, research, and accounting — organized, documented, exact."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from datetime import date
from collections import Counter
from pathlib import Path


def organize_report(root: str) -> dict:
    """What is in this folder: types, sizes, duplicates."""
    base = Path(root)
    if not base.exists():
        return {"error": f"المجلد مش موجود: {root}"}
    by_suffix: Counter = Counter()
    hashes: dict[str, list[str]] = {}
    total = 0
    for path in base.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            size = path.stat().st_size
            by_suffix[path.suffix.lower() or "(بدون امتداد)"] += 1
            total += size
            if size <= 5_000_000:
                hasher = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(65536), b""):
                        hasher.update(chunk)
                hashes.setdefault(hasher.hexdigest(), []).append(str(path))
        except OSError:
            continue  # vanished/unreadable mid-scan: skip, never crash
    duplicates = [group for group in hashes.values() if len(group) > 1]
    return {"files": sum(by_suffix.values()), "total_bytes": total,
            "by_type": dict(by_suffix), "duplicate_groups": duplicates,
            "verdict": f"{len(duplicates)} مجموعة ملفات مكررة."
                       if duplicates else "مفيش تكرار، المجلد منظم."}


def research_outline(topic: str, sources: list[str] | None = None) -> dict:
    """A research structure with sources kept explicit."""
    return {
        "topic": topic,
        "structure": [
            "المقدمة: المشكلة وأهميتها",
            "أسئلة البحث",
            "ما قاله السابقون (مراجعة مصادر)",
            "المنهج: ازاي هتجمع وتحلل",
            "النتائج",
            "المناقشة: معناها وحدودها",
            "الخلاصة والتوصيات",
            "المراجع",
        ],
        "sources": sources or [],
        "note": "EVE تساعدك تبني بحثك وتوثقه، وكل معلومة بمصدرها؛ "
                "اللي مش متأكدة منه هتقوله.",
    }


class Ledger:
    """Exact accounting: every number traceable to an entry."""

    def __init__(self, db_path: str = ":memory:"):
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS ledger ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, "
            "kind TEXT, category TEXT, amount REAL, note TEXT)")
        self._conn.commit()

    def record(self, kind: str, category: str, amount: float,
               day: str, note: str = "") -> int:
        if kind not in ("income", "expense"):
            raise ValueError("kind must be income or expense")
        if not category.strip():
            raise ValueError("ledger category must be non-empty")
        # NaN used to be stored as NULL and silently dropped from
        # totals; a negative "expense" quietly became income.
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("ledger amount must be a finite number > 0")
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError) as error:
            raise ValueError(f"ledger day must be YYYY-MM-DD: {day!r}") from error
        cursor = self._conn.execute(
            "INSERT INTO ledger (day, kind, category, amount, note) "
            "VALUES (?, ?, ?, ?, ?)", (day, kind, category, amount, note))
        self._conn.commit()
        return int(cursor.lastrowid)

    def close(self) -> None:
        self._conn.close()

    def report(self, month: str | None = None) -> dict:
        query = "SELECT kind, SUM(amount) AS total FROM ledger"
        params: tuple = ()
        if month:
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise ValueError(f"month must be YYYY-MM: {month!r}")
            # substr equality, not LIKE: "%" as a month used to
            # match every entry ever recorded.
            query += " WHERE substr(day, 1, 7) = ?"
            params = (month,)
        rows = self._conn.execute(query + " GROUP BY kind", params).fetchall()
        totals = {row["kind"]: row["total"] or 0.0 for row in rows}
        income = totals.get("income", 0.0)
        expense = totals.get("expense", 0.0)
        return {"income": income, "expense": expense,
                "net": round(income - expense, 2),
                "verdict": "صافي ربح." if income >= expense
                           else "بصراحة: المصروف أكبر من الدخل."}


def analyze_file(path: str, max_bytes: int = 2_000_000) -> dict:
    """Real, bounded analysis of one local file (read-only).

    Returns counts/hash/preview actually computed from the bytes on
    disk; a missing/unreadable file is an honest error, never a
    sample substituted for the owner's file.
    """
    target = Path(str(path or "").strip().strip('"\'')).expanduser()
    if not target.is_file():
        return {"ok": False, "path": str(target),
                "error": f"الملف مش موجود عندي: {target}"}
    try:
        size = target.stat().st_size
        with target.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as error:
        return {"ok": False, "path": str(target),
                "error": f"ما قدرتش أقرا الملف: {error}"}
    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    words = re.findall(r"[^\W_]+", text, re.UNICODE)
    result = {
        "ok": True, "path": str(target), "name": target.name,
        "suffix": target.suffix.lower() or "(بدون امتداد)",
        "size_bytes": size, "truncated": truncated,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "lines": len(lines), "words": len(words),
        "characters": len(text),
        "top_words": Counter(w.lower() for w in words
                             if len(w) > 2).most_common(8),
        "preview": "\n".join(lines[:5])[:800],
    }
    if target.suffix.lower() == ".csv" and lines:
        result["csv_columns"] = lines[0].count(",") + 1
        result["csv_rows"] = max(0, len(lines) - 1)
    if target.suffix.lower() == ".json":
        try:
            import json
            data = json.loads(text)
            result["json_type"] = type(data).__name__
            if isinstance(data, dict):
                result["json_keys"] = list(data)[:20]
            elif isinstance(data, list):
                result["json_items"] = len(data)
        except ValueError as error:
            result["json_error"] = str(error)
    top = "، ".join(f"{w} ({n})" for w, n in result["top_words"])
    result["summary"] = (
        f"حللت الملف «{result['name']}» فعليًا من القرص: "
        f"{size} بايت، {result['lines']} سطر، {result['words']} كلمة، "
        f"{result['characters']} حرف، النوع {result['suffix']}، "
        f"بصمته sha256 {result['sha256'][:16]}…"
        + (" (قريت أول 2MB بس عشان الحجم)" if truncated else "")
        + (f". أكتر كلمات متكررة: {top}." if top else ".")
        + (f" صفوف CSV: {result['csv_rows']} وأعمدة: "
           f"{result['csv_columns']}." if "csv_rows" in result else "")
        + (f" مفاتيح JSON: {result.get('json_keys')}."
           if result.get("json_keys") else "")
        + (f"\nأول سطور:\n{result['preview']}" if result["preview"]
           else "\nالملف فاضي أو مفيهوش نص مقروء."))
    return result

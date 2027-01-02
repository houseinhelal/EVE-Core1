"""EVE's antivirus: scan, explain, quarantine only with approval.

Heuristics + fingerprints, honestly labeled: this catches known
patterns and suspicious behavior markers in files; it is a layer of
defense, not a replacement for a full commercial antivirus. EVE
never deletes files on her own — quarantine is an approved action.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

# Behavior markers commonly abused by malware (heuristic, not proof).
_PATTERNS = [
    (r"powershell.*-enc(odedcommand)?", "أمر PowerShell مشفر، إخفاء مقصود"),
    (r"Invoke-Expression|iex\s*\(", "تنفيذ كود من مصدر خارجي"),
    (r"curl.+\|\s*(sh|bash)", "تحميل وتشغيل مباشر من الإنترنت"),
    (r"eval\s*\(\s*base64|base64_decode\s*\(.*eval", "كود مخفي بترميز"),
    (r"socket\.connect\(.+subprocess|reverse.?shell", "اتصال عكسي مشبوه"),
    (r"os\.system\(.+rm\s+-rf", "أمر حذف خطير"),
    (r"cryptominer|xmrig|stratum\+tcp", "تعدين عملات خفي"),
    (r"keylogger|GetAsyncKeyState", "تسجيل ضربات لوحة المفاتيح"),
    (r"ransom|encrypt.*files.*bitcoin", "علامات فيروس فدية"),
]

_EXECUTABLE_SUFFIXES = {".exe", ".dll", ".bat", ".ps1", ".vbs", ".scr",
                        ".com", ".msi", ".jar"}


def scan_file(path: str) -> dict:
    target = Path(path)
    if not target.is_file():
        return {"error": f"الملف مش موجود: {path}"}
    # Stream the hash: a multi-GB file must not fill the owner's RAM.
    hasher = hashlib.sha256()
    size = 0
    head = b""
    try:
        with target.open("rb") as handle:
            while chunk := handle.read(1_048_576):
                if not head:
                    head = chunk[:2_000_000]
                hasher.update(chunk)
                size += len(chunk)
    except OSError as error:
        return {"error": f"ما قدرتش أقرأ الملف: {error}"}
    digest = hasher.hexdigest()
    text = head.decode("utf-8", errors="ignore")
    hits = [reason for pattern, reason in _PATTERNS
            if re.search(pattern, text, re.IGNORECASE)]
    risk = "عالي" if len(hits) >= 2 else "متوسط" if hits else "منخفض"
    notes = []
    if target.suffix.lower() in _EXECUTABLE_SUFFIXES:
        notes.append("ملف قابل للتنفيذ، ما تشغلوش من مصدر مش موثوق")
    if target.name.count(".") >= 2 and \
            target.suffix.lower() in _EXECUTABLE_SUFFIXES:
        notes.append("امتداد مزدوج، حيلة تنكر معروفة")
    return {
        "path": str(target), "sha256": digest,
        "size_bytes": size, "risk": risk,
        "suspicious_signs": hits, "notes": notes,
        "verdict": (
            "خطر: ما تشغلوش، واعزله بعد موافقتك."
            if risk == "عالي" else
            "مشبوه: اتأكد من مصدره قبل أي تشغيل."
            if risk == "متوسط" else
            "ما فيش علامات معروفة، وده مش ضمان نظافة كامل."
        ),
    }


def scan_folder(root: str, limit: int = 500) -> dict:
    base = Path(root)
    if not base.exists():
        return {"error": f"المجلد مش موجود: {root}"}
    results = []
    scanned = 0
    for path in sorted(base.rglob("*")):
        if scanned >= max(0, limit):
            break
        # Never follow symlinks out of the folder being scanned.
        if path.is_file() and not path.is_symlink():
            scanned += 1
            report = scan_file(str(path))
            if report.get("risk") in ("عالي", "متوسط"):
                results.append(report)
    return {
        "folder": str(base), "suspicious": results, "scanned": scanned,
        "verdict": (
            f"{len(results)} ملف مشبوه محتاج قرارك."
            if results else "المجلد نظيف من العلامات المعروفة."
        ),
    }

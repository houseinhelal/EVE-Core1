"""EVE's authorized security lab: offensive skill, defensive purpose.

Housein's rule: cybersecurity is defensive AND offensive, but the
purpose is never harm. In practice that means ethical hacking:

- Testing is allowed only on systems the owner owns or is explicitly
  authorized to test (his PC, his files, a local lab, CTF targets).
- This module enforces that in code: targets must be localhost or
  explicitly declared owned assets. Anything else is refused, with
  the reason stated frankly.
- Findings come with fixes. The point is to find the hole before a
  criminal does, then close it.

Standard library only, zero budget.
"""

from __future__ import annotations

import math
import socket
import stat
from pathlib import Path

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def authorize_target(host: str, owned_assets: set[str] | None = None) -> dict:
    """The gate every offensive technique must pass first."""
    owned = {asset.strip().lower() for asset in (owned_assets or set())}
    host = host.strip().lower().strip("[]")
    if host in _LOCAL_HOSTS:
        return {"allowed": True, "reason": "جهازك المحلي، الاختبار مسموح"}
    if host in owned:
        return {"allowed": True,
                "reason": "أصل معلن إنه بتاعك، الاختبار المصرح مسموح"}
    return {
        "allowed": False,
        "reason": (
            "مرفوض بصراحة: الهدف مش جهازك ولا أصل معلن ملكك. "
            "الهجومي عند EVE للاختبار المصرح بس، مش لأذية حد."
        ),
    }


def scan_local_services(host: str = "127.0.0.1",
                        ports: tuple[int, ...] = (22, 80, 443, 3306,
                                                   5432, 6379, 8080,
                                                   27017),
                        owned_assets: set[str] | None = None) -> dict:
    """Which doors are open on your own machine — and should they be?"""
    gate = authorize_target(host, owned_assets)
    host = str(host).strip().strip("[]")
    if not gate["allowed"]:
        return {"refused": True, "reason": gate["reason"]}
    open_ports = []
    # "::1" is an authorized local host but needs an AF_INET6 socket;
    # the default AF_INET socket crashed with gaierror. Invalid ports
    # crashed with OverflowError instead of being reported.
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for port in ports:
        if not isinstance(port, int) or isinstance(port, bool) \
                or not 1 <= port <= 65535:
            continue
        try:
            with socket.socket(family) as sock:
                sock.settimeout(0.25)
                if sock.connect_ex((host, port)) == 0:
                    open_ports.append(port)
        except OSError:
            continue
    notes = {
        22: "SSH مفتوح: اتأكد إنه بمفتاح مش كلمة سر",
        3306: "MySQL مكشوف: اقفله على الشبكة الداخلية بس",
        5432: "PostgreSQL مكشوف: اقفله على الشبكة الداخلية بس",
        6379: "Redis مكشوف: خطر معروف، اقفله أو حط كلمة سر قوية",
        27017: "MongoDB مكشوف: خطر معروف، فعّل المصادقة",
    }
    return {
        "host": host,
        "open_ports": open_ports,
        "warnings": [notes[p] for p in open_ports if p in notes],
        "verdict": (
            "فيه خدمات مفتوحة محتاجة مراجعة." if open_ports
            else "مفيش خدمات مكشوفة من اللي اتفحصت. كويس."
        ),
    }


def audit_file_permissions(root: str) -> dict:
    """Find world-writable files in your own folder: an open door."""
    base = Path(root)
    if not base.exists():
        return {"error": f"المجلد مش موجود: {root}"}
    risky = []
    checked = 0
    for path in base.rglob("*"):
        if checked >= 5000:
            break
        if path.is_file() and not path.is_symlink():
            checked += 1
            try:
                mode = path.stat().st_mode
            except OSError:
                continue
            if mode & stat.S_IWOTH:
                risky.append(str(path))
    return {
        "checked": str(base),
        "world_writable": risky[:50],
        "verdict": (
            f"{len(risky)} ملف أي حد يقدر يعدل عليه. اقفل الصلاحيات."
            if risky else "مفيش ملفات مفتوحة للكل. كويس."
        ),
    }


def simulate_password_attack(entropy_bits: float) -> dict:
    """How long would an attacker need? Simulation, not an attack."""
    # Clamp hostile/absurd inputs instead of overflowing or lying.
    if not math.isfinite(entropy_bits):
        entropy_bits = 512.0 if entropy_bits > 0 else 0.0
    entropy_bits = max(0.0, min(512.0, float(entropy_bits)))
    guesses_per_second = 10_000_000_000  # modern offline cracking rig
    seconds = (2.0 ** entropy_bits) / guesses_per_second / 2  # average
    if seconds < 60:
        human = f"{seconds:.1f} ثانية"
    elif seconds < 3600:
        human = f"{seconds / 60:.1f} دقيقة"
    elif seconds < 86400 * 365:
        human = f"{seconds / 86400:.1f} يوم"
    elif math.isinf(seconds):
        human = "أكتر من عمر الكون بمراحل"
    else:
        human = f"{seconds / (86400 * 365):,.0f} سنة"
    return {
        "entropy_bits": entropy_bits,
        "estimated_crack_time": human,
        "note": "محاكاة بهجوم تخمين حديث، عشان تعرف قوتك قبل ما حد يجرب.",
    }

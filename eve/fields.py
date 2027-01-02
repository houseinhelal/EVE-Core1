"""EVE's field capabilities: cybersecurity (defensive), physics,
engineering.

Honest scope, stated to the owner: EVE cannot swallow "all the
world's data" on a zero budget, and it will not attack other people.
What it can do is carry curated, practical expertise and execute it
locally on request:

- Cybersecurity = defense: password strength, suspicious-link
  analysis, file fingerprinting, a plain-language protection audit.
- Physics = real formulas with units, computed, not guessed.
- Engineering = practical calculations (loads, beams, Ohm's law,
  gear ratios) with the formula shown.

Every answer shows its reasoning so the owner can trust or challenge
it. Standard library only.
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from urllib.parse import urlparse


# --- Cybersecurity (defensive only) ----------------------------------

def password_strength(password: str) -> dict:
    """Estimate strength; never store or echo the password itself."""
    length = len(password)
    classes = sum(
        bool(re.search(pattern, password))
        for pattern in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]")
    )
    pool = (26 if re.search(r"[a-z]", password) else 0) + \
        (26 if re.search(r"[A-Z]", password) else 0) + \
        (10 if re.search(r"\d", password) else 0) + \
        (33 if re.search(r"[^A-Za-z0-9]", password) else 0)
    entropy = length * math.log2(pool) if pool else 0.0
    common = password.lower() in {
        "password", "123456", "12345678", "qwerty", "admin",
        "letmein", "iloveyou", "111111", "abc123",
    }
    # pool**length wildly overstates repeated/sequential passwords:
    # "aaaaaaaaaaaaaa" scored 65.8 bits ("medium"). Cap those.
    if length > 1 and len(set(password)) == 1:
        entropy = math.log2(pool) if pool else 0.0
    elif length >= 4 and all(
        ord(b) - ord(a) == 1 for a, b in zip(password, password[1:])
    ):
        entropy = min(entropy, 20.0)
    if common or entropy < 28:
        level, advice = "ضعيفة جدًا", "غيّرها فورًا، دي تتكسر في ثواني."
    elif entropy < 50:
        level, advice = "ضعيفة", "طوّلها وخليها جملة من كلمات ما لهاش علاقة ببعض."
    elif entropy < 75:
        level, advice = "متوسطة", "كويسة، والأقوى تبقى أطول مع رموز."
    else:
        level, advice = "قوية", "دي صعبة جدًا في الكسر بالتخمين."
    return {"entropy_bits": round(entropy, 1), "length": length,
            "character_classes": classes, "level": level, "advice": advice}


_SUSPICIOUS_TLDS = {"zip", "mov", "xyz", "top", "click", "loan", "work"}
_BRANDS = ("google", "facebook", "microsoft", "apple", "amazon",
           "paypal", "whatsapp", "instagram", "bank")


def analyze_url(url: str) -> dict:
    """Flag phishing signs in a link, with reasons in plain Arabic."""
    text = str(url).strip()
    if not text:
        return {"host": "", "reasons": ["الرابط فاضي أصلًا"],
                "verdict": "خطر: ما تفتحوش وما تدخلش أي بيانات."}
    # Dangerous schemes must be named, not disguised: prefixing
    # "javascript:alert(1)" with https:// made it look like a host
    # named "javascript" with no warning signs at all.
    scheme = text.split(":", 1)[0].lower() if ":" in text else ""
    if scheme and scheme not in ("http", "https") and "://" not in text:
        return {"host": "",
                "reasons": [f"نوع رابط '{scheme}:' مش رابط موقع، "
                            "ده ممكن ينفذ كود"],
                "verdict": "خطر: ما تفتحوش وما تدخلش أي بيانات."}
    candidate = text if "://" in text else f"https://{text}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    reasons: list[str] = []
    if not host:
        reasons.append("مفيش اسم موقع واضح في الرابط")
    if parsed.scheme != "https":
        reasons.append("مش https، يعني الاتصال مش مشفر")
    if "xn--" in host:
        reasons.append("اسم موقع مرمّز (punycode)، ممكن يكون تقليد بصري")
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        reasons.append("العنوان أرقام IP مش اسم موقع، علامة خطر معروفة")
    if "@" in candidate.split("://", 1)[-1].split("/", 1)[0]:
        reasons.append("فيه @ في العنوان، حيلة لإخفاء الموقع الحقيقي")
    if host.count(".") >= 3:
        reasons.append("نطاقات فرعية كتير، أسلوب شائع في التصيد")
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    if tld in _SUSPICIOUS_TLDS:
        reasons.append(f"امتداد .{tld} بيستخدم كتير في الروابط الخبيثة")
    lookalike = (host.replace("1", "l").replace("0", "o")
                 .replace("3", "e").replace("5", "s"))
    if lookalike != host and any(brand in lookalike for brand in _BRANDS):
        reasons.append("أرقام بدل حروف في اسم علامة مشهورة، تقليد تصيد كلاسيكي")
    # Brand impersonation: the brand as a whole label, or glued with
    # a hyphen/digit (paypal-secure, google-login). A plain substring
    # check flagged legitimate sites like bankofamerica.com ("bank").
    labels = host.split(".")
    legit = any(host == f"{brand}.com" or host.endswith(f".{brand}.com")
                for brand in _BRANDS)
    if not legit:
        for brand in _BRANDS:
            if any(
                label == brand
                or label.startswith(f"{brand}-")
                or label.endswith(f"-{brand}")
                or (brand in label and any(ch.isdigit() for ch in label))
                for label in labels
            ):
                reasons.append(f"بيقلد اسم {brand} بس مش موقعه الرسمي")
                break
    if "-" in host and any(brand in host for brand in _BRANDS) and not legit:
        reasons.append("شرطات مع اسم علامة مشهورة، تقليد كلاسيكي")
    verdict = (
        "خطر: ما تفتحوش وما تدخلش أي بيانات."
        if len(reasons) >= 2 else
        "مشبوه: اتأكد من المصدر قبل ما تفتحه."
        if reasons else
        "ما فيش علامات خطر واضحة، بس ده مش ضمان أمان كامل."
    )
    return {"host": host, "reasons": reasons, "verdict": verdict}


def file_fingerprint(path: str) -> dict:
    """SHA-256 of a file: prove it is the same file, detect tampering."""
    target = Path(path)
    if not target.is_file():
        return {"error": f"الملف مش موجود: {path}"}
    hasher = hashlib.sha256()
    size = 0
    try:
        with target.open("rb") as handle:  # streamed: big files, small RAM
            for chunk in iter(lambda: handle.read(65536), b""):
                hasher.update(chunk)
                size += len(chunk)
    except OSError as error:
        return {"error": f"ما قدرتش أقرأ الملف: {error}"}
    return {"path": str(target), "size_bytes": size,
            "sha256": hasher.hexdigest()}


def protection_audit() -> list[str]:
    """Plain-language checklist EVE walks the owner through."""
    return [
        "كلمات سر مختلفة لكل حساب، وطويلة",
        "تحقق بخطوتين (2FA) على الإيميل والبنوك",
        "تحديثات النظام والمتصفح شغالة تلقائيًا",
        "نسخة احتياطية من ملفاتك المهمة في مكان تاني",
        "ما تفتحش روابط أو مرفقات من مصدر مش متأكد منه",
        "اقفل الجهاز بكلمة سر أو بصمة لما تسيبه",
    ]


# --- Physics ----------------------------------------------------------

def physics(name: str, **values: float) -> dict:
    """Real formulas, computed with units shown."""
    formulas = {
        "kinetic_energy": (
            lambda v: 0.5 * v["mass"] * v["velocity"] ** 2,
            "KE = ½·m·v²", "joule"),
        "potential_energy": (
            lambda v: v["mass"] * 9.81 * v["height"],
            "PE = m·g·h", "joule"),
        "force": (lambda v: v["mass"] * v["acceleration"],
                  "F = m·a", "newton"),
        "velocity": (lambda v: v["distance"] / v["time"],
                     "v = d/t", "m/s"),
        "power": (lambda v: v["energy"] / v["time"], "P = E/t", "watt"),
        "ohm_current": (lambda v: v["voltage"] / v["resistance"],
                        "I = V/R", "ampere"),
    }
    if name not in formulas:
        return {"error": f"معادلة مش معروفة: {name}",
                "known": sorted(formulas)}
    compute, formula, unit = formulas[name]
    if any(not isinstance(v, (int, float)) or isinstance(v, bool)
           or not math.isfinite(v) for v in values.values()):
        return {"error": "بيانات ناقصة أو غلط: أرقام حقيقية بس",
                "formula": formula}
    try:
        result = compute(values)
    except (KeyError, ZeroDivisionError, OverflowError, ValueError) as error:
        return {"error": f"بيانات ناقصة أو غلط: {error}", "formula": formula}
    return {"result": round(result, 6), "unit": unit, "formula": formula}


# --- Engineering ------------------------------------------------------

def engineering(name: str, **values: float) -> dict:
    """Practical engineering calculations with formulas shown."""
    formulas = {
        # Simply supported beam, center point load: M = P·L/4
        "beam_moment": (lambda v: v["load"] * v["length"] / 4,
                        "M = P·L/4", "newton·meter"),
        # Stress = force / area
        "stress": (lambda v: v["force"] / v["area"],
                   "σ = F/A", "pascal"),
        # Gear ratio
        "gear_ratio": (lambda v: v["driven_teeth"] / v["driver_teeth"],
                       "ratio = driven/driver", "ratio"),
        # Electrical power
        "electric_power": (lambda v: v["voltage"] * v["current"],
                           "P = V·I", "watt"),
        # Torque
        "torque": (lambda v: v["force"] * v["radius"],
                   "τ = F·r", "newton·meter"),
    }
    if name not in formulas:
        return {"error": f"حساب مش معروف: {name}",
                "known": sorted(formulas)}
    compute, formula, unit = formulas[name]
    if any(not isinstance(v, (int, float)) or isinstance(v, bool)
           or not math.isfinite(v) for v in values.values()):
        return {"error": "بيانات ناقصة أو غلط: أرقام حقيقية بس",
                "formula": formula}
    try:
        result = compute(values)
    except (KeyError, ZeroDivisionError, OverflowError, ValueError) as error:
        return {"error": f"بيانات ناقصة أو غلط: {error}", "formula": formula}
    return {"result": round(result, 6), "unit": unit, "formula": formula}


def security_headers(headers: dict) -> dict:
    """Grade a site's protective headers (your own site audit)."""
    lowered = {key.lower() for key in headers}
    checks = {
        "strict-transport-security": "بيفرض HTTPS",
        "content-security-policy": "بيمنع حقن أكواد غريبة",
        "x-content-type-options": "بيمنع تخمين نوع الملفات",
        "x-frame-options": "بيمنع تضمين موقعك في صفحات خادعة",
    }
    missing = [f"{name} ({why})" for name, why in checks.items()
               if name not in lowered]
    return {"present": len(checks) - len(missing), "of": len(checks),
            "missing": missing,
            "verdict": "حماية قوية." if not missing else
                       "فيه طبقات حماية ناقصة، ضيفها."}


def projectile_range(speed: float, angle_degrees: float) -> dict:
    """Physics: how far a projectile flies."""
    import math as _math

    if not (_math.isfinite(speed) and _math.isfinite(angle_degrees)):
        return {"error": "بيانات ناقصة أو غلط: أرقام حقيقية بس"}
    radians = _math.radians(angle_degrees)
    distance = speed ** 2 * _math.sin(2 * radians) / 9.81
    return {"result": round(distance, 2), "unit": "meter",
            "formula": "R = v²·sin(2θ)/g"}


def concrete_volume(length: float, width: float, depth: float) -> dict:
    """Engineering: concrete needed for a slab, with waste margin."""
    if any(not math.isfinite(v) or v < 0 for v in (length, width, depth)):
        return {"error": "الأبعاد لازم تبقى أرقام موجبة."}
    volume = length * width * depth
    return {"volume_m3": round(volume, 3),
            "with_waste_m3": round(volume * 1.1, 3),
            "note": "زودنا 10% هالك، ده الطبيعي في الموقع."}

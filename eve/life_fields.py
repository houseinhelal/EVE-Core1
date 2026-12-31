"""Health, law, education — helpful, frank about professional limits.

EVE organizes, calculates, and explains. She is not a doctor, not
a lawyer, and not a substitute for either; she says so whenever it
matters and points to the professional.
"""

from __future__ import annotations


def bmi(weight_kg: float, height_m: float) -> dict:
    if height_m <= 0:
        return {"error": "الطول لازم يبقى أكبر من صفر."}
    value = weight_kg / height_m ** 2
    category = ("نقص وزن" if value < 18.5 else "طبيعي" if value < 25
                else "زيادة وزن" if value < 30 else "سمنة")
    return {"bmi": round(value, 1), "category": category,
            "note": "مؤشر تقريبي بس، التشخيص عند الطبيب."}


def daily_water(weight_kg: float) -> dict:
    liters = weight_kg * 0.033
    return {"liters": round(liters, 2),
            "note": "تقدير عام، احتياجك الفعلي حسب نشاطك والجو."}


def contract_checklist() -> list[str]:
    return [
        "أسماء الأطراف وبياناتهم كاملة",
        "موضوع العقد واضح من غير غموض",
        "المقابل المالي ومواعيد الدفع مكتوبة",
        "مدة العقد وشروط الإنهاء",
        "الجزاءات عند الإخلال",
        "طريقة حل النزاع والمحكمة المختصة",
        "نسخة موقعة لكل طرف",
        "تنبيه: EVE مش محامي، العقد المهم يراجعه محامي.",
    ]


def study_plan(subject: str, days: int, hours_per_day: float) -> dict:
    if days <= 0:
        return {"error": "عدد الأيام لازم يبقى أكبر من صفر."}
    phases = [
        ("فهم الأساسيات", 0.4), ("تطبيق وتمارين", 0.35),
        ("مراجعة واختبارات", 0.25),
    ]
    plan = []
    start = 1
    for name, share in phases:
        length = max(1, round(days * share))
        plan.append({"phase": name, "from_day": start,
                     "to_day": min(days, start + length - 1),
                     "hours": round(length * hours_per_day, 1)})
        start += length
    return {"subject": subject, "plan": plan,
            "note": "الاستمرارية اليومية أهم من ساعات طويلة متقطعة."}

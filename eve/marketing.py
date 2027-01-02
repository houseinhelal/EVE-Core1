"""EVE's marketing & content field.

Frank marketing: simulate the funnel before spending, measure
whether a test result is real or noise, and plan content that
serves the owner's product — no vanity metrics, no promised
virality. EVE prepares campaigns and content; publishing or
spending on ads needs the owner's approval. Standard library only.
"""

from __future__ import annotations

import math
import random
import statistics


def funnel(budget: float, cpc: float, conversion_rate: float,
           price: float) -> dict:
    """Clicks -> sales -> revenue, with the break-even stated."""
    if not all(math.isfinite(v) for v in (budget, cpc, conversion_rate, price)) \
            or budget < 0 or price < 0 or not 0 <= conversion_rate <= 1:
        return {"error": "أرقام القمع غلط: ميزانية وسعر موجبين ونسبة تحويل 0..1."}
    if cpc <= 0:
        return {"error": "تكلفة النقرة لازم تبقى أكبر من صفر."}
    clicks = budget / cpc
    sales = clicks * conversion_rate
    revenue = sales * price
    return {
        "clicks": round(clicks, 1), "expected_sales": round(sales, 2),
        "expected_revenue": round(revenue, 2),
        "profit_before_product_cost": round(revenue - budget, 2),
        "break_even_conversion": round(cpc / price, 4) if price else None,
        "verdict": (
            "بصراحة: الإعلان بيخسر قبل تكلفة المنتج أصلًا."
            if revenue < budget else
            "الأرقام ماشية على الورق، المحاكاة والميدان هيحكموا."
        ),
    }


def simulate_campaign(budget: float, cpc: float,
                      conversion_rate: float, price: float,
                      product_cost: float, runs: int = 4000,
                      seed: int = 42) -> dict:
    if not all(math.isfinite(v) for v in
               (budget, cpc, conversion_rate, price, product_cost)) \
            or budget < 0 or cpc <= 0 or not 0 <= conversion_rate <= 1:
        return {"error": "أرقام محاكاة الحملة غلط."}
    if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1:
        return {"error": "عدد المحاكاة لازم يبقى موجب."}
    runs = min(runs, 100_000)
    rng = random.Random(seed)
    profits = []
    for _ in range(runs):
        actual_cpc = max(0.01, rng.gauss(cpc, cpc * 0.3))
        actual_cr = max(0.0, rng.gauss(conversion_rate,
                                        conversion_rate * 0.4))
        sales = budget / actual_cpc * actual_cr
        profits.append(sales * (price - product_cost) - budget)
    profits.sort()
    wins = sum(1 for value in profits if value > 0)
    return {
        "profit_probability": round(wins / runs, 4),
        "median_profit": round(statistics.median(profits), 2),
        "bad_case_profit": round(profits[runs // 10], 2),
        "verdict": (
            f"احتمال الحملة تكسب {wins / runs:.0%} في {runs} محاكاة. "
            "ابدأ صغير، وقيس، وبعدين كبر اللي أثبت نفسه."
        ),
    }


def ab_test(visitors_a: int, conversions_a: int,
            visitors_b: int, conversions_b: int) -> dict:
    """Is B really better, or is it noise? Two-proportion z-test."""
    if min(visitors_a, visitors_b) <= 0:
        return {"error": "محتاج زوار في النسختين عشان أحكم."}
    if not (0 <= conversions_a <= visitors_a
            and 0 <= conversions_b <= visitors_b):
        return {"error": "التحويلات ما ينفعش تبقى أكتر من الزوار أو سالبة."}
    rate_a = conversions_a / visitors_a
    rate_b = conversions_b / visitors_b
    pooled = (conversions_a + conversions_b) / (visitors_a + visitors_b)
    standard_error = math.sqrt(
        pooled * (1 - pooled) * (1 / visitors_a + 1 / visitors_b)
    )
    z = (rate_b - rate_a) / standard_error if standard_error else 0.0
    significant = abs(z) >= 1.96
    return {
        "rate_a": round(rate_a, 4), "rate_b": round(rate_b, 4),
        "z_score": round(z, 2), "significant": significant,
        "verdict": (
            "الفرق حقيقي إحصائيًا، اعتمد الفائز."
            if significant else
            "بصراحة: الفرق ده ممكن يكون صدفة. كمّل الاختبار قبل ما تقرر."
        ),
    }


def content_plan(product: str, days: int = 7) -> list[str]:
    """A week of content angles for the owner's product."""
    angles = [
        f"المشكلة اللي بيحلها {product} في حياة العميل",
        f"قبل وبعد: الفرق اللي بيعمله {product}",
        f"أكتر سؤال بيتسأل عن {product} وإجابته الصريحة",
        f"ليه {product} مش مناسب لكل الناس (صراحة تبني ثقة)",
        f"ازاي تستخدم {product} صح في ٣ خطوات",
        f"رأي عميل حقيقي في {product} من غير تجميل",
        f"عرض الأسبوع على {product} وسببه الحقيقي",
    ]
    days = max(0, min(int(days), 366))
    return [angles[day % len(angles)] for day in range(days)]


def headline_score(headline: str) -> dict:
    """Score a headline on clarity, curiosity, and specificity."""
    words = headline.split()
    score = 0
    notes = []
    if 4 <= len(words) <= 12:
        score += 3
    else:
        notes.append("الطول المثالي من ٤ لـ١٢ كلمة")
    if any(char.isdigit() for char in headline):
        score += 2
    else:
        notes.append("رقم محدد بيزود المصداقية")
    if "؟" in headline or "?" in headline:
        score += 2
    benefit_words = ("وفر", "اكسب", "احمي", "سهل", "سريع", "مجاني", "حل")
    if any(word in headline for word in benefit_words):
        score += 3
    else:
        notes.append("اذكر فايدة واضحة للعميل")
    return {"score": score, "out_of": 10, "notes": notes}

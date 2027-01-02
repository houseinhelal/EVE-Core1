"""EVE's e-commerce brain: analyze, simulate, plan — honestly.

Housein's goal: EVE finds what earns, and executes the steps while
he sits. Frank limits, enforced in the design:

- No income is ever promised. Most stores lose money; EVE's job is
  to simulate before spending so losses are small and known upfront.
- EVE analyzes and prepares everything (opportunity scoring, unit
  economics, pricing, listing drafts, step plan). Spending the
  owner's money, opening accounts in his name, or signing with
  suppliers always needs his explicit approval per step.
- A product is only "good" if the numbers survive fees, shipping,
  ads, returns, and bad-case simulation — not because it trends.

Standard library only, zero budget.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass


@dataclass
class ProductIdea:
    name: str
    cost: float            # supplier price per unit
    price: float           # selling price
    shipping: float = 0.0
    platform_fee_rate: float = 0.15
    ad_cost_per_sale: float = 0.0
    return_rate: float = 0.05
    demand_score: float = 5.0       # 0..10 observed demand
    competition_score: float = 5.0  # 0..10, higher = harder


def unit_economics(idea: ProductIdea) -> dict:
    if not all(math.isfinite(v) for v in (
            idea.cost, idea.price, idea.shipping, idea.platform_fee_rate,
            idea.ad_cost_per_sale, idea.return_rate)):
        return {"error": "أرقام المنتج لازم تبقى حقيقية ومحدودة.",
                "profit_per_sale": 0.0, "margin": 0.0}
    fee = idea.price * idea.platform_fee_rate
    expected_return_cost = idea.return_rate * (idea.cost + idea.shipping)
    profit = (idea.price - idea.cost - idea.shipping - fee
              - idea.ad_cost_per_sale - expected_return_cost)
    margin = profit / idea.price if idea.price else 0.0
    break_even_roas = (idea.price / profit) if profit > 0 else None
    return {
        "profit_per_sale": round(profit, 2),
        "margin": round(margin, 4),
        "platform_fee": round(fee, 2),
        "break_even_roas": round(break_even_roas, 2) if break_even_roas else None,
        "verdict": (
            "بصراحة: كل عملية بيع بتخسر. ما تبدأش."
            if profit <= 0 else
            "هامش ضعيف، غلطة واحدة في الإعلانات تاكله."
            if margin < 0.15 else
            "هامش محترم على الورق، المحاكاة هتقول الحقيقة."
        ),
    }


def simulate_product(idea: ProductIdea, units: int = 100,
                     runs: int = 4000, seed: int = 42) -> dict:
    """Monte Carlo over demand, ads, and returns before any money moves."""
    if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1 \
            or not isinstance(units, int) or isinstance(units, bool) \
            or units < 0:
        return {"error": "عدد الوحدات أو المحاكاة غلط."}
    runs = min(runs, 100_000)
    rng = random.Random(seed)
    economics = unit_economics(idea)
    if "error" in economics:
        return {"name": idea.name, "unit_economics": economics,
                "error": economics["error"]}
    profits = []
    for _ in range(runs):
        sell_through = max(0.0, min(1.0, rng.gauss(
            idea.demand_score / 10 - idea.competition_score / 25, 0.2)))
        sold = units * sell_through
        ad_multiplier = max(0.5, rng.gauss(1.0, 0.4))
        return_rate = max(0.0, rng.gauss(idea.return_rate, 0.03))
        per_sale = (
            idea.price - idea.cost - idea.shipping
            - idea.price * idea.platform_fee_rate
            - idea.ad_cost_per_sale * ad_multiplier
            - return_rate * (idea.cost + idea.shipping)
        )
        unsold_cost = (units - sold) * idea.cost * 0.5  # salvage half
        profits.append(sold * per_sale - unsold_cost)
    profits.sort()
    wins = sum(1 for value in profits if value > 0)
    return {
        "name": idea.name,
        "unit_economics": economics,
        "profit_probability": round(wins / runs, 4),
        "median_profit": round(statistics.median(profits), 2),
        "bad_case_profit": round(profits[runs // 10], 2),
        "verdict": (
            f"احتمال الربح {wins / runs:.0%} في {runs} محاكاة. "
            "مش وعد بدخل، دي احتمالية قبل ما تصرف مليم."
        ),
    }


def rank_ideas(ideas: list[ProductIdea]) -> list[dict]:
    """Analyze the market shortlist; best simulated odds first."""
    results = [simulate_product(idea) for idea in ideas]
    return sorted(results, key=lambda r: -r["profit_probability"])


def execution_plan(idea: ProductIdea) -> list[str]:
    """Every step, with the owner's approval gates marked."""
    return [
        "1. تحليل السوق والمنافسين (EVE تنفذ)",
        "2. محاكاة الربح والخسارة قبل أي صرف (EVE تنفذ)",
        "3. اختيار مورد وعينة للتجربة (محتاج موافقتك على الصرف)",
        "4. فتح حساب بيع باسمك (انت بس اللي تقدر، EVE تجهز كل حاجة)",
        "5. كتابة صفحة المنتج والصور والوصف (EVE تنفذ)",
        "6. تسعير وإطلاق تجريبي صغير (محتاج موافقتك على الميزانية)",
        "7. قياس النتائج: نكبر اللي بيكسب ونقفل اللي بيخسر (EVE تنفذ)",
        "8. ضرائب وشحن ومرتجعات (EVE تتابع، وانت تعتمد)",
    ]


def niche_score(demand: float, competition: float, margin: float,
                shipping_ease: float, repeat_buying: float) -> dict:
    """Score a niche 0..100 before spending; frank about weak spots."""
    # Inputs are documented 0..10; unclamped values produced scores
    # above 100 (or negative) while claiming "of 100".
    def clamp10(value: float) -> float:
        return max(0.0, min(10.0, value)) if math.isfinite(value) else 0.0

    demand, competition, margin, shipping_ease, repeat_buying = (
        clamp10(demand), clamp10(competition), clamp10(margin),
        clamp10(shipping_ease), clamp10(repeat_buying))
    parts = {
        "الطلب": demand * 3,
        "قلة المنافسة": (10 - competition) * 2,
        "الهامش": margin * 2.5,
        "سهولة الشحن": shipping_ease * 1.5,
        "تكرار الشراء": repeat_buying * 1,
    }
    total = round(sum(parts.values()), 1)
    weakest = min(parts, key=parts.get)
    return {
        "score": total, "of": 100, "parts": parts,
        "weakest_point": weakest,
        "verdict": (
            "نيش قوي يستاهل تجربة صغيرة محسوبة."
            if total >= 70 else
            "متوسط، التجربة الصغيرة بس هي اللي تحكم."
            if total >= 50 else
            "بصراحة: نيش ضعيف، الكسب السريع هنا وهم غالبًا."
        ),
        "note": "مفيش كسب سريع مضمون في التجارة؛ فيه تجارب صغيرة "
                "محسوبة بتكبر اللي يثبت نفسه.",
    }

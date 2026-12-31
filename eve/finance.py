"""EVE's money & business field.

Frank finance: real formulas, simulations before advice, and no
promises. EVE computes budgets, compound growth, loan cost,
break-even, and ROI, and simulates savings goals under uncertainty
so the owner sees a probability, not a sales pitch. It does not
trade, invest, or move money — it informs the owner's decision.
Standard library only, zero budget.
"""

from __future__ import annotations

import random
import statistics


def budget(income: float, expenses: dict[str, float]) -> dict:
    total = sum(expenses.values())
    remaining = income - total
    biggest = max(expenses, key=expenses.get) if expenses else None
    return {
        "income": income, "total_expenses": round(total, 2),
        "remaining": round(remaining, 2),
        "savings_rate": round(remaining / income, 4) if income else 0.0,
        "biggest_expense": biggest,
        "verdict": (
            "بصراحة: مصاريفك أكبر من دخلك، وده طريق دين مش ادخار."
            if remaining < 0 else
            "بتوفر أقل من 10%، أي ظرف هيهزك." if income and remaining / income < 0.10 else
            "نسبة ادخار محترمة، استمر."
        ),
    }


def compound_growth(principal: float, annual_rate: float,
                    years: float, monthly_add: float = 0.0) -> dict:
    monthly_rate = annual_rate / 12
    balance = principal
    for _ in range(int(years * 12)):
        balance = balance * (1 + monthly_rate) + monthly_add
    contributed = principal + monthly_add * int(years * 12)
    return {
        "final": round(balance, 2), "contributed": round(contributed, 2),
        "growth": round(balance - contributed, 2),
        "note": "بافتراض عائد ثابت، والسوق الحقيقي مش ثابت أبدًا.",
    }


def loan_cost(principal: float, annual_rate: float, months: int) -> dict:
    monthly_rate = annual_rate / 12
    if monthly_rate == 0:
        payment = principal / months
    else:
        payment = principal * monthly_rate / (1 - (1 + monthly_rate) ** -months)
    total = payment * months
    return {
        "monthly_payment": round(payment, 2),
        "total_paid": round(total, 2),
        "total_interest": round(total - principal, 2),
        "verdict": (
            f"هتدفع {round(total - principal, 2)} زيادة فوق أصل القرض. "
            "شوف الرقم ده قبل ما توقع."
        ),
    }


def break_even(fixed_costs: float, price: float,
               variable_cost: float) -> dict:
    margin = price - variable_cost
    if margin <= 0:
        return {"error": "بصراحة: كل عملية بيع بتخسرك، مفيش نقطة تعادل."}
    units = fixed_costs / margin
    return {"units_needed": round(units, 2),
            "margin_per_unit": round(margin, 2),
            "note": f"لازم تبيع {units:,.0f} وحدة عشان تغطي تكاليفك بس."}


def roi(gain: float, cost: float) -> dict:
    if cost == 0:
        return {"error": "التكلفة صفر؟ الرقم ده مش منطقي."}
    value = (gain - cost) / cost
    return {"roi": round(value, 4), "roi_percent": round(value * 100, 2)}


def simulate_savings_goal(goal: float, monthly_save: float,
                          months: int, annual_return: float = 0.05,
                          volatility: float = 0.15,
                          runs: int = 4000, seed: int = 42) -> dict:
    """Probability of reaching the goal when returns are uncertain."""
    rng = random.Random(seed)
    finals = []
    for _ in range(runs):
        balance = 0.0
        for _ in range(months):
            monthly = rng.gauss(annual_return / 12, volatility / (12 ** 0.5))
            balance = balance * (1 + monthly) + monthly_save
        finals.append(balance)
    finals.sort()
    reached = sum(1 for value in finals if value >= goal)
    return {
        "goal": goal,
        "success_probability": round(reached / runs, 4),
        "median_final": round(statistics.median(finals), 2),
        "bad_case_final": round(finals[runs // 10], 2),
        "verdict": (
            f"احتمال توصل لهدفك {reached / runs:.0%} في {runs} محاكاة. "
            "مش وعد، دي احتمالية على افتراضات معلنة."
        ),
    }

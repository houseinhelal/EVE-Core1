"""EVE's non-typical brain: simulate first, speak frankly after.

Housein's specification (2026-12-31): EVE must not think like other
engines, must not patronize or merely suggest, must compensate for
human ignorance, and its solutions should come from simulation so
they are as reliable as possible.

How this module honors that, honestly:
- Before recommending, it SIMULATES each option thousands of times
  (Monte Carlo over benefit, cost, risk, and uncertainty) and reports
  how often each option actually wins — not a vibe, a distribution.
- It is FRANK: it names the losing options, the blind spots (what it
  does not know), and what information would change the verdict.
- It never claims a guarantee. A win probability is only as good as
  the inputs; the report says so, every time. Simulation reduces
  ignorance, it does not abolish it.

Zero budget: standard library only, deterministic by seed.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field


@dataclass
class Option:
    """One candidate course of action, scored 0..10 by the owner/EVE."""

    name: str
    benefit: float = 5.0      # expected upside
    cost: float = 5.0         # money/time/effort
    risk: float = 5.0         # chance/severity of going wrong
    uncertainty: float = 0.3  # 0..1 how little is actually known


@dataclass
class SimulationResult:
    winner: str
    win_probability: float
    options: list[dict] = field(default_factory=list)
    blind_spots: list[str] = field(default_factory=list)
    frank_verdict: str = ""


def simulate_decision(
    options: list[Option], runs: int = 4000, seed: int = 42
) -> SimulationResult:
    """Monte Carlo over options; the winner is the one that wins most
    simulated futures, not the one that sounds best."""
    if len(options) < 2:
        raise ValueError("a decision needs at least two options")
    if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1:
        raise ValueError("runs must be a positive integer")
    runs = min(runs, 100_000)  # RAM/time cap for an 8 GB PC
    for option in options:
        if not all(math.isfinite(v) for v in (
                option.benefit, option.cost, option.risk,
                option.uncertainty)):
            raise ValueError(f"option {option.name!r} has non-finite scores")
    rng = random.Random(seed)
    # Keyed by index, not name: two options sharing a name used to
    # merge into one entry and both report the same win probability.
    wins = [0] * len(options)
    scores: list[list[float]] = [[] for _ in options]
    for _ in range(runs):
        best_index, best_score = 0, float("-inf")
        for index, option in enumerate(options):
            spread = 1.0 + 4.0 * max(0.0, min(1.0, option.uncertainty))
            benefit = rng.gauss(option.benefit, spread)
            cost = max(0.0, rng.gauss(option.cost, spread / 2))
            # Risk materializes in some futures, not all.
            risk_hit = rng.random() < max(0.0, min(1.0, option.risk / 10.0))
            risk_cost = rng.gauss(option.risk, spread / 2) if risk_hit else 0.0
            score = benefit - 0.6 * cost - risk_cost
            scores[index].append(score)
            if score > best_score:
                best_index, best_score = index, score
        wins[best_index] += 1

    ranked = sorted(range(len(options)), key=lambda i: -wins[i])
    winner = options[ranked[0]]
    win_probability = wins[ranked[0]] / runs
    blind_spots = [
        f"'{o.name}': عدم يقين {o.uncertainty:.0%} — المحاكاة "
        "بتخمّن في الحتت اللي المعرفة ناقصة فيها"
        for o in options if o.uncertainty >= 0.5
    ]
    if win_probability < 0.55:
        blind_spots.append(
            "مفيش اختيار كسبان بوضوح؛ معلومات أكتر هتغير "
            "الحكم ده أكتر من محاكاة أكتر"
        )
    option_rows = [
        {
            "name": options[i].name,
            "win_probability": round(wins[i] / runs, 4),
            "median_score": round(statistics.median(scores[i]), 2),
            "worst_decile": round(sorted(scores[i])[runs // 10], 2),
        }
        for i in ranked
    ]
    losers = ", ".join(
        f"'{row['name']}' ({row['win_probability']:.0%})"
        for row in option_rows[1:]
    )
    verdict = (
        f"بصراحة: '{winner.name}' بيكسب في {win_probability:.0%} من "
        f"{runs} مستقبل اتحاكى. البدائل بتخسر: {losers}. "
        "دي احتمالية من المعلومات اللي عندي، مش ضمان — "
        "لو المعلومات غلط، المحاكاة هتبقى واثقة وهي غلط، "
        "وعشان كده النقط العمياء مهمة."
    )
    return SimulationResult(
        winner=winner.name,
        win_probability=round(win_probability, 4),
        options=option_rows,
        blind_spots=blind_spots,
        frank_verdict=verdict,
    )


def render_result(result: SimulationResult) -> str:
    lines = [result.frank_verdict, "", "نتائج المحاكاة:"]
    for row in result.options:
        lines.append(
            f"- {row['name']}: بيكسب {row['win_probability']:.0%}، "
            f"النتيجة الوسطى {row['median_score']}، "
            f"أسوأ 10% {row['worst_decile']}"
        )
    if result.blind_spots:
        lines += ["", "النقط العمياء (اللي EVE ما تعرفوش):"]
        lines += [f"- {spot}" for spot in result.blind_spots]
    return "\n".join(lines)

"""The colony's own day summary, written from its persisted log.

Counts, topics, and blocked examples are read straight from SQLite —
a factual report, not a diary. EVE does not claim feelings about its
day; it reports what measurably happened.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from eve.core.events import EventType
from eve.core.memory import EventMemory
from eve.core.semantic import tokenize


def summarize_day(memory: EventMemory, day: str | None = None, missions=None) -> dict:
    """Summarize one UTC day (default: today) from the event log."""
    day = day or date.today().isoformat()
    events = [e for e in memory.load_all() if e.timestamp.startswith(day)]
    stimuli = [e for e in events if e.type is EventType.STIMULUS_RECEIVED]
    executed = [e for e in events if e.type is EventType.ACTION_EXECUTED]
    blocked = [e for e in events if e.type is EventType.ACTION_BLOCKED]
    guardian_reports = [
        e for e in executed
        if str(e.payload.get("response_text", "")).startswith("Guardian report")
    ]
    topics: Counter = Counter()
    for event in stimuli:
        topics.update(set(tokenize(str(event.payload.get("text", "")))))
    blocked_texts = [
        str(e.payload.get("stimulus_text", ""))
        for e in events
        if e.type is EventType.ACTION_PROPOSED
        and any(b.correlation_id == e.correlation_id for b in blocked)
    ]
    return {
        "day": day,
        "events": len(events),
        "stimuli": len(stimuli),
        "executed": len(executed),
        "blocked": len(blocked),
        "guardian_reports": len(guardian_reports),
        "top_topics": [word for word, _ in topics.most_common(5)],
        "blocked_examples": [t for t in blocked_texts if t][:3],
        "open_tasks": len(missions.open_tasks()) if missions else None,
        "habits": missions.habit_stats() if missions else [],
        "last_stimulus": next(
            (str(e.payload["text"]) for e in reversed(stimuli)
             if e.payload.get("text")),
            None,
        ),
    }


def render_summary(summary: dict) -> str:
    lines = [
        f"# EVE day summary — {summary['day']}",
        "",
        f"- Stimuli received: {summary['stimuli']}",
        f"- Actions executed: {summary['executed']}",
        f"- Actions blocked by the Critic: {summary['blocked']}",
        f"- Guardian reports: {summary['guardian_reports']}",
        f"- Events recorded: {summary['events']}",
    ]
    if summary.get("open_tasks") is not None:
        lines.append(f"- Open tasks: {summary['open_tasks']}")
    for habit in summary.get("habits", []):
        lines.append(
            f"- Habit {habit['name']}: streak {habit['streak']} day(s)"
        )
    if summary["top_topics"]:
        lines.append(f"- Top topics: {', '.join(summary['top_topics'])}")
    if summary["blocked_examples"]:
        lines += ["", "Blocked examples:"]
        lines += [f"- {text}" for text in summary["blocked_examples"]]
    if summary["last_stimulus"]:
        lines += ["", f"Last stimulus: \"{summary['last_stimulus']}\""]
    return "\n".join(lines) + "\n"

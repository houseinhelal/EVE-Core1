"""Periodic reports: EVE summarizes your week without being asked."""

from __future__ import annotations


def weekly_report(store) -> str:
    profile = store.profile()
    tasks = store.open_tasks()
    habits = store.habit_stats()
    inferences = store.infer()
    lines = ["# تقرير EVE الأسبوعي", ""]
    if profile.get("name"):
        lines.append(f"أهلًا {profile['name']}.")
    if profile.get("goal"):
        lines.append(f"هدفك: {profile['goal']}")
    lines.append(f"مهام مفتوحة: {len(tasks)}")
    for task in tasks[:5]:
        lines.append(f"- {task['title']}")
    if habits:
        lines.append("عاداتك:")
        for habit in habits:
            lines.append(f"- {habit['name']}: سلسلة {habit['streak']} يوم")
    if inferences:
        lines.append("ملاحظاتي الصريحة:")
        lines.extend(f"- {note}" for note in inferences)
    return "\n".join(lines)

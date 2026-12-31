"""EVE's brain as conductor: one registry, every tool reachable.

The audit found real tools that speech could not reach. The
orchestrator registers every capability, reports which are wired,
plans multi-step work, and health-checks the whole colony.
Governance is unchanged: the Critic still gates every action.
"""

from __future__ import annotations

import importlib


TOOLS = {
    "brain": "محاكاة القرارات",
    "understand": "فهم المصري",
    "missions": "مهام وعادات ودفتر تعلم",
    "fields": "أمن سيبراني وفيزياء وهندسة",
    "lab": "مختبر اختبار مصرح لأجهزتك",
    "finance": "فلوس وقروض وادخار",
    "commerce": "تجارة إلكترونية ومنتجات",
    "marketing": "تسويق وحملات ومحتوى",
    "digital_income": "قنوات وعمولات وخدمات عن بعد",
    "builder": "بناء مشاريع بلغات متعددة",
    "coder": "هياكل برمجية ومراجعة كود",
    "antivirus": "فحص ملفات مشبوهة",
    "office": "ملفات وأبحاث ومحاسبة",
    "life_fields": "صحة وقانون وتعليم",
    "live_data": "بيانات حية مجانية",
    "actions": "تنفيذ محكوم بموافقتك",
    "daemon": "صاحية دايمًا وتنبيهات",
    "evolve": "تطوير ذاتي مقترح",
    "backup": "نسخ احتياطي للذاكرة",
    "voice": "سمع وكلام",
    "gui": "واجهة الكمبيوتر",
}


# Explicit imports so frozen builds (PyInstaller) bundle every tool.
from eve import (  # noqa: F401
    actions, antivirus, backup, brain, builder, calls, coder,
    commerce, daemon, digital_income, evolve, fields, finance, gui,
    lab, life_fields, live_data, marketing, missions, office,
    understand, voice, commands,
)


def health() -> dict:
    """Import every tool; report anything broken, frankly."""
    broken = []
    for name in TOOLS:
        try:
            importlib.import_module(f"eve.{name}")
        except Exception as error:  # report, never hide
            broken.append({"tool": name, "error": str(error)})
    return {
        "tools": len(TOOLS), "healthy": len(TOOLS) - len(broken),
        "broken": broken,
        "verdict": "المخ بيدير كل الأدوات، وكله سليم."
                   if not broken else
                   f"فيه {len(broken)} أداة عطلانة، لازم تتصلح.",
    }


def plan(goal: str) -> list[str]:
    """Break a goal into governed steps across tools."""
    steps = [f"افهم الهدف: {goal}", "حاكي الخطة والمخاطر (brain)"]
    keywords = {
        "متجر": "commerce + builder + marketing",
        "قناة": "digital_income + marketing",
        "برنامج": "builder + coder",
        "موقع": "builder + coder",
        "فلوس": "finance + commerce",
        "حماية": "fields + antivirus + lab",
        "بحث": "office",
        "مذاكرة": "life_fields + missions",
    }
    for word, tools in keywords.items():
        if word in goal:
            steps.append(f"شغّل الأدوات: {tools}")
            break
    steps += [
        "اعرض الخطة على الناقد قبل أي تنفيذ",
        "موافقتك قبل الفلوس أو الحسابات أو النشر",
        "نفذ، اختبر، وسجل النتيجة في الذاكرة",
    ]
    return steps

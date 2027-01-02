"""EVE's brain as conductor: one registry, every tool reachable.

v0.27: every sidebar button runs its tool's real action through
``run_tool`` and returns that tool's real output — no canned prompts,
no generic errors. ``self_check`` exercises every tool with a safe
probe (no network requirement, no writes outside a temp folder, no
apps opened, nothing spoken) and names any broken tool frankly.
``plan_steps`` decomposes a goal across tools in dependency order,
marking approval gates. Optional local Ollama (small ~3B model for
8GB RAM) is probed on localhost only and never downloaded; when it
is absent EVE falls back to her offline brain. Governance is
unchanged: the Critic still gates every external action.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import tempfile
import urllib.request
from pathlib import Path

from eve.commands import normalize_arabic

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
from eve import (  # noqa: F401,E402
    actions, antivirus, backup, brain, builder, calls, coder,
    commerce, daemon, digital_income, evolve, fields, finance, gui,
    lab, life_fields, live_data, marketing, missions, office,
    understand, voice, commands, voice_core, skill_factory,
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


# --- Planning: goal -> ordered steps, each owned by a real tool ------
# (keywords in normalized Arabic, tool, action, needs_approval)
_PLAN_RULES: list[tuple[tuple[str, ...], str, str, bool]] = [
    (("متجر", "منتج", "ابيع", "تجاره", "تجارة", "دروب", "عموله", "عمولة"),
     "commerce", "حاكي ربح المنتج بعد التكلفة والشحن والإعلانات والمرتجعات", False),
    (("متجر", "موقع", "صفحه هبوط", "صفحة"),
     "builder", "ابني هيكل المتجر/الموقع واختبره قبل أي نشر", False),
    (("قناه", "قناة", "يوتيوب", "تيك توك", "محتوي", "محتوى", "فيديو"),
     "digital_income", "خطة قناة ومحتوى ومحاكاة دخل صريحة من غير وعود", False),
    (("تسويق", "اعلان", "إعلان", "حمله", "حملة", "عملاء", "متجر", "قناه", "قناة", "منتج"),
     "marketing", "خطة محتوى وحملة، ومحاكاة قمع البيع قبل صرف مليم", False),
    (("برنامج", "تطبيق", "ابني", "كود", "موقع", "لعبه", "لعبة"),
     "coder", "هيكل المشروع ومراجعة الكود واختباراته", False),
    (("برنامج", "تطبيق", "موقع", "ابني"),
     "builder", "توليد ملفات المشروع كاملة للتسليم بموافقتك", False),
    (("فلوس", "قرض", "ادخار", "اوفر", "أوفر", "ميزانيه", "ميزانية", "دين", "استثمار"),
     "finance", "احسب وحاكي بالأرقام قبل أي التزام مالي", False),
    (("حمايه", "حماية", "فيروس", "اختراق", "باسورد", "كلمه السر", "كلمة السر", "رابط مشبوه"),
     "fields", "قائمة حماية وفحص روابط وكلمات سر", False),
    (("حمايه", "حماية", "فيروس", "ملف مشبوه"),
     "antivirus", "افحص الملفات المشبوهة، والعزل بموافقتك بس", False),
    (("جهازي", "شبكه", "شبكة", "منافذ", "اختبار اختراق"),
     "lab", "افحص منافذ جهازك انت بس، الاختبار المصرح", False),
    (("بحث", "ملفات", "حسابات", "محاسبه", "محاسبة", "تنظيم", "نظم"),
     "office", "هيكل بحث أو تنظيم ملفات أو دفتر حسابات دقيق", False),
    (("مذاكره", "مذاكرة", "دراسه", "دراسة", "صحه", "صحة", "وزن", "عقد"),
     "life_fields", "خطة مذاكرة أو حسابات صحة أو قائمة مراجعة عقد", False),
    (("طقس", "دولار", "سعر", "عمله", "عملة"),
     "live_data", "هات البيانات الحية من مصدر مجاني، أو قول إنها مش متاحة", False),
    (("قرار", "اختار", "انهي", "أنهي", "محاكاه", "محاكاة"),
     "brain", "حاكي الاختيارات واعرض الاحتمالات بصراحة", False),
    (("عاده", "عادة", "روتين", "التزام"),
     "missions", "سجل العادة وتابع السلسلة في الذاكرة", False),
]


def plan_steps(goal: str) -> list[dict]:
    """Decompose a goal into ordered, tool-owned, governed steps."""
    text = normalize_arabic(goal)
    steps: list[dict] = [
        {"tool": "understand", "action": f"افهم الهدف بالمصري: {goal}",
         "needs_approval": False},
        {"tool": "brain", "action": "حاكي الخطة والمخاطر قبل التنفيذ",
         "needs_approval": False},
    ]
    seen = {"understand", "brain"}
    for keywords, tool, action, approval in _PLAN_RULES:
        if tool in seen:
            continue
        if any(normalize_arabic(word) in text for word in keywords):
            steps.append({"tool": tool, "action": action,
                          "needs_approval": approval})
            seen.add(tool)
    if len(steps) == 2:  # nothing matched: still a real, honest plan
        steps.append({"tool": "missions",
                      "action": "سجل الهدف مهمة واكسره لخطوات صغيرة معاك",
                      "needs_approval": False})
    steps += [
        {"tool": "actions",
         "action": "اعرض الخطة على الناقد قبل أي تنفيذ خارجي",
         "needs_approval": False},
        {"tool": "actions",
         "action": "موافقتك قبل الفلوس أو الحسابات أو النشر أو الحذف",
         "needs_approval": True},
        {"tool": "missions",
         "action": "نفذ، اختبر، وسجل النتيجة في الذاكرة",
         "needs_approval": False},
    ]
    return steps


def plan(goal: str) -> list[str]:
    """Backwards-compatible text plan (governed, tool-named)."""
    return [
        f"{step['action']} ({step['tool']})"
        + (" — محتاجة موافقتك" if step["needs_approval"] else "")
        for step in plan_steps(goal)
    ]


def render_plan(goal: str) -> str:
    lines = [f"خطة محكومة لهدفك: {goal}"]
    for index, step in enumerate(plan_steps(goal), 1):
        gate = " ⛔ بموافقتك" if step["needs_approval"] else ""
        lines.append(
            f"{index}. [{TOOLS[step['tool']]}] {step['action']}{gate}")
    lines.append("قولي «نفذي الخطة» وأنا أشغل الخطوات الآمنة "
                 "(محاكاة وخطط) وأقف عند أي خطوة محتاجة موافقتك.")
    return "\n".join(lines)


# --- Real tool actions: what each sidebar button actually runs -------
def _missions_output(runtime) -> str:
    store = runtime.missions if runtime is not None else missions.MissionStore()
    tasks = store.open_tasks()
    habits = store.habit_stats()
    journal = store.journal_entries()
    lines = [f"مهام مفتوحة: {len(tasks)}"]
    lines += [f"- #{t['id']} {t['text']}" for t in tasks[:5]]
    lines.append(f"عادات متسجلة: {len(habits)}")
    lines += [f"- {h['name']}: سلسلة {h['streak']} يوم" for h in habits[:5]]
    lines.append(f"دفتر التعلم: {len(journal)} ملحوظة")
    lines.append("قولي «فكرني بكذا» أو «سجل عادة كذا» وأنا أسجل فورًا.")
    return "\n".join(lines)


def _backup_output(runtime, check: bool) -> str:
    db_path = str(getattr(runtime, "db_path", ":memory:")) if runtime else ":memory:"
    if not check and db_path != ":memory:" and Path(db_path).is_file():
        folder = str(Path(db_path).parent / "backups")
        result = backup.backup_memory(db_path, backup_dir=folder)
        if "error" in result:
            raise RuntimeError(result["error"])
        return (f"عملت نسخة احتياطية حقيقية من ذاكرتي دلوقتي: "
                f"{result['backup']} (محفوظ آخر {result['kept']} نسخ). "
                f"{result['note']}")
    # Session memory lives in RAM (or this is a self-check probe):
    # prove the backup machinery on a temp copy, claim nothing more.
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.db"
        import sqlite3
        with sqlite3.connect(probe) as conn:
            conn.execute("CREATE TABLE t (x TEXT)")
            conn.execute("INSERT INTO t VALUES ('eve')")
        result = backup.backup_memory(str(probe), backup_dir=tmp)
        ok = "backup" in result and Path(result["backup"]).is_file()
    counts = ""
    if runtime is not None:
        counts = (f" ذاكرة الجلسة دي فيها {runtime.status()['events_remembered']} "
                  f"حدث و{len(runtime.missions.open_tasks())} مهمة مفتوحة.")
    if not ok:
        raise RuntimeError("النسخ الاحتياطي التجريبي فشل")
    return ("جربت آلية النسخ الاحتياطي على نسخة مؤقتة ونجحت." + counts +
            " على جهازك الحقيقي ذاكرتي ملف، والزرار ده بيعمل نسخة "
            "فعلية منه في مجلد backups جنبه (آخر 7 نسخ).")


def _antivirus_output(argument: str, check: bool) -> str:
    path = argument.strip().strip('"')
    if path and Path(path).exists():
        if Path(path).is_dir():
            result = antivirus.scan_folder(path)
            if "error" in result:
                raise RuntimeError(result["error"])
            names = "؛ ".join(r["path"] for r in result["suspicious"][:5])
            return f"فحصت المجلد {path}: {result['verdict']}" + (
                f" المشبوه: {names}" if names else "") + \
                " مش همسح حاجة من غير موافقتك."
        result = antivirus.scan_file(path)
        if "error" in result:
            raise RuntimeError(result["error"])
        signs = "؛ ".join(result["suspicious_signs"]) or "لا علامات معروفة"
        return (f"فحصت {path}: الخطر {result['risk']}. {result['verdict']} "
                f"العلامات: {signs}. الحجم {result['size_bytes']} بايت.")
    # No path given: prove the scanner on a harmless temp sample.
    with tempfile.TemporaryDirectory() as tmp:
        sample = Path(tmp) / "sample.txt"
        sample.write_text("powershell -enc AAAA\nInvoke-Expression x\n",
                          encoding="utf-8")
        result = antivirus.scan_file(str(sample))
    return (f"شغلت الفاحص على ملف تجريبي فيه علامات خطر معروفة: "
            f"اكتشفها ودرجة الخطر «{result['risk']}» "
            f"({'; '.join(result['suspicious_signs'])}). "
            "عشان أفحص ملفك الحقيقي قولي: افحص ملف <المسار>، "
            "ومش همسح ولا أعزل حاجة من غير موافقتك.")


def _actions_output(runtime, check: bool) -> str:
    if check:
        queue = actions.ActionQueue(":memory:")
        action_id = queue.propose("write_file", "فحص ذاتي", "probe.txt\nx")
        pending = len(queue.pending())
        queue.reject(action_id)
        return (f"جربت قائمة التنفيذ المحكوم: اقترحت إجراء #{action_id}، "
                f"ظهر في الانتظار ({pending})، ورفضته من غير تنفيذ. "
                "كده أي فلوس أو نشر أو حذف بيقف عند موافقتك.")
    db_path = str(getattr(runtime, "db_path", ":memory:")) if runtime else ":memory:"
    queue = actions.ActionQueue(db_path)
    pending = queue.pending()
    if not pending:
        return ("مفيش إجراءات مستنية موافقتك دلوقتي. أي خطوة فيها فلوس "
                "أو حسابات أو نشر أو حذف هتقف هنا الأول لحد ما توافق "
                "بنفسك — ده أمان مقصود مش تعطيل.")
    lines = [f"إجراءات مستنية موافقتك: {len(pending)}"]
    lines += [f"- #{a.id} [{a.kind}] {a.description}" for a in pending[:10]]
    return "\n".join(lines)


def _live_data_output(check: bool) -> str:
    result = live_data.weather()
    if "error" in result:
        # Offline is a fact to report, not a broken tool.
        return ("حاولت أجيب طقس القاهرة الحي من open-meteo.com، "
                "بس مفيش اتصال دلوقتي، فمش هخترع رقم. "
                "أول ما النت يرجع قولي «طقس القاهرة» أو «سعر الدولار».")
    return (f"طقس القاهرة دلوقتي: {result['temperature_c']} درجة، "
            f"رياح {result['wind_kmh']} كم/ساعة "
            f"(المصدر {result['source']}، اتجاب {result['fetched_at']}).")


def _daemon_output(runtime) -> str:
    import shutil
    import sys
    if sys.platform.startswith("win"):
        engine = "Windows SAPI"
    else:
        engine = next((e for e in ("espeak", "spd-say", "say")
                       if shutil.which(e)), None)
    notes = []
    if runtime is not None:
        tasks = runtime.missions.open_tasks()
        priority = [t for t in tasks if t.get("priority")]
        notes.append(f"مهام مفتوحة {len(tasks)}"
                     + (f"، منها أولوية: {priority[0]['text']}" if priority else ""))
        streaks = [h for h in runtime.missions.habit_stats() if h["streak"]]
        notes.append(f"عادات بسلسلة شغالة: {len(streaks)}")
    voice_note = (f"محرك الصوت المتاح: {engine}." if engine else
                  "مفيش محرك صوت على الجهاز ده، هنكمل كتابة.")
    return ("أنا صاحية وبفحص اللي يستاهل انتباهك: "
            + ("؛ ".join(notes) + ". " if notes else "")
            + voice_note
            + " التنبيهات بتشتغل وEVE مفتوحة على جهازك؛ "
              "مش هقدر أنبهك والجهاز مقفول، بصراحة.")


def _tool_output(tool: str, runtime, argument: str, check: bool) -> str:
    if tool == "brain":
        options = [brain.Option("الشغل", 7, 4, 4, 0.5),
                   brain.Option("الدراسة", 8, 6, 3, 0.5)]
        return ("حاكيت قرار كمثال (الشغل ولا الدراسة):\n"
                + brain.render_result(brain.simulate_decision(options))
                + "\nقولي «اختار بين كذا ولا كذا» وأنا أحاكي قرارك الحقيقي.")
    if tool == "understand":
        samples = ["فكرني اشتري كشكول", "ايه مهامي", "سجل عادة رياضة",
                   "اختار بين الشغل ولا الدراسة"]
        lines = []
        for sample in samples:
            intent = understand.parse_intent(sample)
            lines.append(f"- «{sample}» ← قصدك: {intent.kind if intent else '؟'}")
        return ("أنا بفهمك بالمصري من غير أوامر. جربت فهمي دلوقتي:\n"
                + "\n".join(lines)
                + "\nكلمني عادي: فكرني، احسب، ابني لي، اعملي خطة…")
    if tool == "missions":
        return _missions_output(runtime)
    if tool == "fields":
        items = "\n".join(f"- {i}" for i in fields.protection_audit())
        demo = fields.physics("kinetic_energy", mass=2, velocity=3)
        return (f"قائمة الحماية الأساسية:\n{items}\n"
                f"ومثال حساب فيزياء حقيقي: {demo['formula']} = "
                f"{demo['result']} {demo['unit']}. "
                "ابعتلي رابط مشبوه أو كلمة سر بعد نقطتين وأنا أفحصها.")
    if tool == "lab":
        report = lab.scan_local_services()
        if report.get("refused"):
            raise RuntimeError(report["reason"])
        warnings = "؛ ".join(report["warnings"]) or "لا تحذيرات"
        return (f"فحصت منافذ جهازك المحلي (المصرح بس): {report['verdict']} "
                f"منافذ مفتوحة: {report['open_ports'] or 'لا شيء'}. {warnings}")
    if tool == "finance":
        result = finance.simulate_savings_goal(100000, 3000, 36)
        return (f"محاكاة ادخار كمثال (هدف 100000، توفير 3000 شهريًا، 36 شهر): "
                f"{result['verdict']} النتيجة الوسطى {result['median_final']}، "
                f"أسوأ 10% {result['bad_case_final']}. "
                "قولي أرقامك: هدف ادخار كام، هتوفر كام، في كام شهر.")
    if tool == "commerce":
        idea = commerce.ProductIdea("منتج مثال", cost=200, price=500,
                                    shipping=50, ad_cost_per_sale=60)
        result = commerce.simulate_product(idea)
        econ = result["unit_economics"]
        return (f"محاكاة منتج كمثال بأرقام افتراضية (سعر 500، تكلفة 200، "
                f"شحن 50، إعلان 60): ربح البيع الواحدة "
                f"{econ['profit_per_sale']}، هامش {econ['margin']:.0%}. "
                f"{result['verdict']} الربح الوسيط {result['median_profit']}. "
                "قولي سعر منتجك وتكلفته والشحن وأنا أحسبه هو، "
                "ومفيش ربح مضمون أبدًا.")
    if tool == "marketing":
        plan_lines = marketing.content_plan("منتجك", days=7)
        funnel = marketing.funnel(1000, 5, 0.02, 500)
        return ("خطة محتوى 7 أيام لمنتجك:\n"
                + "\n".join(f"- {d}" for d in plan_lines)
                + f"\nومحاكاة قمع كمثال (ميزانية 1000): نقرات "
                  f"{funnel['clicks']}، مبيعات متوقعة {funnel['expected_sales']}، "
                  f"{funnel['verdict']} قولي المنتج والميزانية وأنا أظبطها عليك.")
    if tool == "digital_income":
        niche = argument.strip() or "المونتاج"
        channel = digital_income.channel_plan(niche)
        sim = digital_income.simulate_channel()
        week = digital_income.content_calendar(niche, 3)
        topics = "؛ ".join(item["topic"] for item in week)
        return (f"خطة قناة {niche}: {channel['cadence']}. "
                f"ركائز المحتوى: {'؛ '.join(channel['pillars'])}. "
                f"أول محتوى: {topics}. {sim['verdict']} "
                f"الدخل الوسيط المتوقع في {sim['months']} شهور: "
                f"{sim['median_income']} (محاكاة، مش وعد).")
    if tool == "builder":
        result = builder.build_project("متجري", "website")
        if "error" in result:
            raise RuntimeError(result["error"])
        return (f"{result['delivery']} الملفات اللي اتولدت: "
                f"{', '.join(result['files'])}. "
                "قولي «ابني لي موقع/برنامج/تطبيق اسمه كذا» وأنا أبنيه، "
                "والكتابة على جهازك بموافقتك.")
    if tool == "coder":
        review = coder.review_code("def f(x=[]):\n    return eval(x)\n")
        scaffold = coder.scaffold_project("مشروعي", "python-cli")
        issues = "؛ ".join(f"سطر {f['line']}: {f['issue']}"
                           for f in review["findings"])
        return (f"راجعت كود تجريبي فيه عيوب مقصودة: {review['verdict']} "
                f"{issues}. وهيكل مشروع بايثون جاهز: "
                f"{', '.join(scaffold['files'])}. {scaffold['note']}")
    if tool == "antivirus":
        return _antivirus_output(argument, check)
    if tool == "office":
        outline = office.research_outline("الذكاء الاصطناعي")
        ledger = office.Ledger()
        ledger.record("income", "مثال", 1000, "2027-01-01")
        ledger.record("expense", "مثال", 400, "2027-01-02")
        report = ledger.report()
        steps = "\n".join(f"- {s}" for s in outline["structure"])
        return (f"هيكل بحث عن الذكاء الاصطناعي:\n{steps}\n{outline['note']}\n"
                f"ودفتر حسابات كمثال: دخل {report['income']}، "
                f"مصروف {report['expense']}، صافي {report['net']}.")
    if tool == "life_fields":
        result = life_fields.bmi(70, 1.75)
        study = life_fields.study_plan("المادة", 30, 2)
        phases = "؛ ".join(f"{p['phase']} (يوم {p['from_day']}-{p['to_day']})"
                           for p in study["plan"])
        return (f"مثال مؤشر كتلة (70 كجم، 175 سم): {result['bmi']} "
                f"({result['category']}). {result['note']} "
                f"وخطة مذاكرة 30 يوم: {phases}. "
                "قولي وزنك وطولك، أو «خطة مذاكرة» بعدد الأيام.")
    if tool == "live_data":
        return _live_data_output(check)
    if tool == "actions":
        return _actions_output(runtime, check)
    if tool == "daemon":
        return _daemon_output(runtime)
    if tool == "evolve":
        return evolve.daily_self_report(live=False)
    if tool == "backup":
        return _backup_output(runtime, check)
    if tool == "voice":
        from eve.voice_core import pipeline_report
        report = pipeline_report(runtime)
        stages = "، ".join(
            f"{stage['stage']}: {stage['status']}"
            for stage in report["stages"])
        result = voice.listen()
        base = (f"السمع متاح بمحرك {result['engine']}: {result['how']}"
                if result.get("available") else result["reason"])
        return (f"{base} حالة خط الصوت (Voice Core): {stages}. "
                "المحادثة المستمرة والمقاطعة جاهزة في العقل، "
                "وجودة السمع والصوت حسب محركات جهازك. "
                "قولي «ابدئي مكالمة» ونتكلم.")
    if tool == "gui":
        view = gui.ColonyView()
        active = view.activate_for("ابني لي موقع")
        positions = view.positions()
        from eve import __version__
        return (f"الواجهة الحية شغالة (نسخة {__version__}): "
                f"{len(positions)} خلية أدوات بتدور حوالين النواة، "
                f"وخلية «{view.label(active)}» بتنور لما أشتغل عليها. "
                "الزرار اللي دوست عليه ده نفسه دليل إنها واصلة بالمخ.")
    raise KeyError(f"أداة مش معروفة: {tool}")


def run_tool(tool: str, runtime=None, argument: str = "",
             check: bool = False) -> dict:
    """Run one tool's real action; failures name the tool, never hide."""
    label = TOOLS.get(tool, tool)
    try:
        output = _tool_output(tool, runtime, argument, check)
        if not output or not str(output).strip():
            raise RuntimeError("الأداة رجعت رد فاضي")
        return {"tool": tool, "label": label, "ok": True,
                "output": str(output), "error": None}
    except Exception as error:
        return {"tool": tool, "label": label, "ok": False, "output": "",
                "error": f"{type(error).__name__}: {error}"}


def self_check(runtime=None) -> dict:
    """Exercise every tool with a safe probe and name the broken ones."""
    from eve import __version__
    from eve.build_info import build_info
    results = [run_tool(tool, runtime=runtime, check=True) for tool in TOOLS]
    broken = [{"tool": r["tool"], "label": r["label"], "error": r["error"]}
              for r in results if not r["ok"]]
    return {
        "version": __version__,
        "build_sha": build_info()["build_sha"],
        "build": build_info()["build"],
        "tools": len(TOOLS),
        "healthy": len(TOOLS) - len(broken),
        "broken": broken,
        "results": results,
        "verdict": (f"فحصت كل أدواتي واحدة واحدة ({len(TOOLS)} أداة) "
                    "وكله شغال بجد، مش مجرد أزرار."
                    if not broken else
                    f"فيه {len(broken)} أداة عطلانة: "
                    + "؛ ".join(f"{b['label']} ({b['error']})" for b in broken)),
    }


def render_self_check(report: dict) -> str:
    lines = [f"فحص ذاتي شامل — نسخة {report['version']}",
             report["verdict"]]
    for result in report["results"]:
        mark = "✅" if result["ok"] else "❌"
        first = (result["output"].splitlines() or [result["error"] or ""])[0]
        lines.append(f"{mark} {result['label']}: {first[:110]}")
    return "\n".join(lines)


def execute_plan(goal: str, runtime=None) -> str:
    """Run the plan's safe (simulation/planning) steps for real and
    stop, explicitly, at anything needing the owner's approval."""
    steps = plan_steps(goal)
    done, stopped = [], []
    for step in steps:
        if step["needs_approval"]:
            stopped.append(step["action"])
            continue
        if step["tool"] in ("understand", "brain", "actions", "missions"):
            continue  # framing/governance steps, not tool runs
        result = run_tool(step["tool"], runtime=runtime)
        mark = "✅" if result["ok"] else "❌"
        first = (result["output"].splitlines()
                 or [result["error"] or ""])[0]
        done.append(f"{mark} [{result['label']}] {first[:160]}")
    lines = [f"نفذت الخطوات الآمنة من خطة: {goal}"] + (
        done or ["الخطة دي مفيهاش أداة محاكاة آمنة أشغلها لوحدي، "
                 "محتاجة تفاصيل منك الأول."])
    if stopped:
        lines.append("وقفت عند اللي محتاج موافقتك: " + "؛ ".join(stopped))
    lines.append("مفيش فلوس اتصرفت ولا حاجة اتنشرت ولا اتمسحت.")
    return "\n".join(lines)


# --- Optional local Ollama: small model, localhost, graceful absence -
_OLLAMA_PREFERRED = ("llama3.2:3b", "qwen2.5:3b", "qwen2.5:1.5b",
                     "llama3.2:1b", "gemma2:2b", "phi3:mini")
_MAX_MODEL_BYTES = 3_800_000_000  # fits 8GB RAM beside Windows + EVE


def _ollama_host() -> str:
    return os.environ.get("EVE_OLLAMA_HOST", "http://127.0.0.1:11434")


def _get_json(url: str, timeout: float, opener) -> dict:
    request = urllib.request.Request(url)
    with opener(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def ollama_status(timeout: float = 0.8, opener=None) -> dict:
    """Probe localhost Ollama; never downloads, never raises."""
    opener = opener or urllib.request.urlopen
    if os.environ.get("EVE_OLLAMA") == "0":
        return {"available": False, "model": None,
                "reason": "النموذج المحلي مقفول من الإعدادات (EVE_OLLAMA=0)."}
    try:
        data = _get_json(f"{_ollama_host()}/api/tags", timeout, opener)
    except Exception:
        return {"available": False, "model": None,
                "reason": "مفيش Ollama شغال على الجهاز ده، "
                          "فأنا شغالة بمخي المحلي من غير نت."}
    models = data.get("models") or []
    names = [str(m.get("name", "")) for m in models]
    forced = os.environ.get("EVE_OLLAMA_MODEL")
    if forced:
        if forced in names:
            return {"available": True, "model": forced, "reason": ""}
        return {"available": False, "model": None,
                "reason": f"النموذج المطلوب {forced} مش متثبت، "
                          "ومش هنزل حاجة من غير ما تقولي."}
    for preferred in _OLLAMA_PREFERRED:
        if preferred in names:
            return {"available": True, "model": preferred, "reason": ""}
    small = [m for m in models
             if 0 < int(m.get("size") or 0) <= _MAX_MODEL_BYTES]
    if small:
        return {"available": True, "model": str(small[0].get("name")),
                "reason": ""}
    if names:
        return {"available": False, "model": None,
                "reason": "النماذج المتثبتة أكبر من اللي تستحمله "
                          "ذاكرة 8 جيجا براحتها، فمش هشغلها."}
    return {"available": False, "model": None,
            "reason": "Ollama موجود بس مفيش نموذج صغير متثبت، "
                      "ومش هنزل حاجة من غير ما تقولي."}


def ollama_chat(prompt: str, history: list | None = None,
                timeout: float = 30.0, opener=None) -> str | None:
    """Ask the local small model; None on any failure (offline brain
    takes over). Localhost only, small context for 8GB RAM."""
    opener = opener or urllib.request.urlopen
    status = ollama_status(opener=opener)
    if not status["available"]:
        return None
    context = ""
    if history:
        context = "\n".join(f"{who}: {text}" for who, text in history[-6:])
    full = (
        "انت EVE، وكيل مستقل على جهاز حسين بأدوات حقيقية وإنترنت "
        "وبحث بمصادر وصنع أدوات في sandbox، مش Q&A بس ومش نص بس؛ "
        "نفذي المهام بالأدوات وكملّي من نتائجها، وابحثي تلقائيًا "
        "للمعلومة الحديثة/غير المؤكدة. ممنوع تقولي ما تقدريش تتصفحي "
        "أو تنفذي. الموافقة بس قبل فلوس/نشر/حذف/إرسال/عقود. "
        "بتتكلمي مصري بسيط وصريح، وما توعديش بدخل أو ربح.\n"
        + (f"كلامنا اللي فات:\n{context}\n" if context else "")
        + f"حسين: {prompt}\nEVE:")
    body = json.dumps({
        "model": status["model"], "prompt": full, "stream": False,
        "options": {"num_ctx": 2048, "num_predict": 300,
                    "temperature": 0.4},
    }).encode("utf-8")
    request = urllib.request.Request(
        f"{_ollama_host()}/api/generate", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with opener(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    text = str(data.get("response") or "").strip()
    return text or None


_BRAIN_KEYWORDS = {
    "commerce": ("منتج", "بيع", "زبون", "عميل", "سوق", "سعر"),
    "marketing": ("اعلان", "إعلان", "تسويق", "محتوي", "محتوى", "حمله", "حملة"),
    "digital_income": ("قناه", "قناة", "يوتيوب", "تيك توك", "افلييت", "عموله", "عمولة"),
    "finance": ("فلوس", "قرض", "ادخار", "ميزانيه", "ميزانية", "دين"),
    "builder": ("برنامج", "موقع", "تطبيق", "مشروع", "ابني", "ابنيلي"),
    "fields": ("حمايه", "حماية", "هاكر", "فيزياء", "هندسه", "هندسة"),
    "antivirus": ("فيروس", "ملف مشبوه"),
    "office": ("بحث", "ملفات", "حسابات", "محاسبه", "محاسبة"),
    "life_fields": ("صحه", "صحة", "وزن", "قانون", "عقد", "مذاكره", "مذاكرة"),
    "missions": ("مهمه", "مهمة", "عاده", "عادة", "اتعلم", "أتعلم"),
    "brain": ("قرار", "اختار", "محاكاه", "محاكاة", "مخاطر"),
}


def brain_respond(text: str, runtime=None) -> str:
    """The brain answers first and uses its tools under its hand.

    Every message reaches the brain: it picks the relevant tools,
    runs them, and answers conversationally with their real output.
    Unknown topics get an honest brain reply with a concrete next
    step, never a dead-end template.
    """
    norm = normalize_arabic(text)
    chosen = [tool for tool, words in _BRAIN_KEYWORDS.items()
              if any(w in norm for w in words)][:2]
    if chosen:
        parts = []
        for tool in chosen:
            result = run_tool(tool, runtime=runtime, argument=text)
            if result["ok"]:
                parts.append(f"[{result['label']}]\n{result['output']}")
            else:
                parts.append(f"أداة {result['label']} عطلانة بصراحة: {result['error']}")
        return ("سمعتك يا حسين، وشغلت أدواتي على طلبك:\n\n"
                + "\n\n".join(parts)
                + "\n\nقولي أكمل في أنهي اتجاه، وأنا أنفذ خطوة بخطوة.")
    return (f"سمعتك يا حسين: «{text}». دي مش محتاجة أداة معينة من أدواتي، "
            "فخليني أرد عليك كمخ: قولي الهدف اللي عايز توصله من الكلام ده، "
            "وأنا أقسّمه لخطوات وأشغل الأدوات المناسبة وأحاكي النتيجة قبل التنفيذ. "
            "ولو عايز تبدأ فورًا، قولي «اعملي خطة» وبعدها هدفك.")

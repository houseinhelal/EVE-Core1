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
import time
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

#: Declared permissions/risk per tool. ``run_tool`` enforces these
#: when the caller passes ``allowed_permissions``; the default
#: (owner pressed the button / asked in chat) is unrestricted local
#: use, but the declaration is always reported in the result so no
#: tool's reach is hidden. Permissions are capabilities, not proof
#: a given call used them (a demo probe writes only to temp).
PERMISSIONS = frozenset({
    "compute", "read_local", "write_local", "network",
    "scan_local", "speak_listen", "governance"})
TOOL_SPECS = {
    "brain": {"permissions": ("compute",), "risk": "low"},
    "understand": {"permissions": ("compute",), "risk": "low"},
    "missions": {"permissions": ("read_local",), "risk": "low"},
    "fields": {"permissions": ("compute",), "risk": "low"},
    "lab": {"permissions": ("scan_local",), "risk": "medium"},
    "finance": {"permissions": ("compute",), "risk": "low"},
    "commerce": {"permissions": ("compute",), "risk": "low"},
    "marketing": {"permissions": ("compute",), "risk": "low"},
    "digital_income": {"permissions": ("compute",), "risk": "low"},
    "builder": {"permissions": ("compute", "write_local"),
                "risk": "medium"},
    "coder": {"permissions": ("compute",), "risk": "low"},
    "antivirus": {"permissions": ("read_local",), "risk": "medium"},
    "office": {"permissions": ("compute", "read_local"),
               "risk": "low"},
    "life_fields": {"permissions": ("compute",), "risk": "low"},
    "live_data": {"permissions": ("network",), "risk": "low"},
    "actions": {"permissions": ("governance", "read_local"),
                "risk": "medium"},
    "daemon": {"permissions": ("read_local",), "risk": "low"},
    "evolve": {"permissions": ("compute", "read_local"),
               "risk": "low"},
    "backup": {"permissions": ("read_local", "write_local"),
               "risk": "medium"},
    "voice": {"permissions": ("speak_listen",), "risk": "medium"},
    "gui": {"permissions": ("compute",), "risk": "low"},
}
MAX_ARGUMENT_CHARS = 20_000


def validate_registry() -> dict:
    """Registry integrity: every tool labelled, spec'd, with known
    permissions and a risk level; no orphan specs. Import health is
    health()'s job; this catches declaration drift."""
    problems = []
    for name, label in TOOLS.items():
        if not str(label).strip():
            problems.append(f"{name}: empty label")
        spec = TOOL_SPECS.get(name)
        if spec is None:
            problems.append(f"{name}: missing TOOL_SPECS entry")
            continue
        unknown = set(spec.get("permissions") or ()) - PERMISSIONS
        if unknown:
            problems.append(f"{name}: unknown permissions {sorted(unknown)}")
        if not spec.get("permissions"):
            problems.append(f"{name}: no permissions declared")
        if spec.get("risk") not in ("low", "medium", "high"):
            problems.append(f"{name}: bad risk {spec.get('risk')!r}")
    for name in TOOL_SPECS:
        if name not in TOOLS:
            problems.append(f"{name}: spec without a tool")
    return {"ok": not problems, "tools": len(TOOLS),
            "problems": problems}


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
# Argument contract (all tools):
# - argument supplied with the needed slots -> run on *those* values.
# - argument supplied but slots missing -> needs_input question,
#   never a demo dressed as the owner's result.
# - no argument (sidebar button) or check=True (self-check probe) ->
#   a demo is allowed, but only labelled "مثال توضيحي بس".
_EXAMPLE_PREFIX = "مثال توضيحي بس — دي مش نتيجتك ولا أرقامك:\n"


class _NeedsInput(Exception):
    def __init__(self, missing, question, slots=None):
        super().__init__(question)
        self.missing = list(missing)
        self.question = question
        self.slots = dict(slots or {})


def _is_demo(argument: str, check: bool) -> bool:
    return bool(check) or not str(argument or "").strip()


def _example(text: str):
    return _EXAMPLE_PREFIX + text, {"status": "example",
                                    "example": True, "slots": {}}


def _real(text: str, slots: dict | None = None):
    return text, {"status": "ok", "example": False,
                  "slots": dict(slots or {})}


def _fmt(value) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else str(round(number, 2))


def _labelled_number(norm: str, labels) -> float | None:
    """Number after a label: «سعره 500» / «ميزانية الإعلان 1000»."""
    for label in labels:
        folded = normalize_arabic(label)
        match = re.search(
            r"(?<!\w)" + re.escape(folded) +
            r"(?!\s+(?:الشحن|الاعلان|الإعلان))(?!\w)"
            r"\s*(?:ب|به|هو|هي|يساوي)?\s*(\d+(?:\.\d+)?)", norm)
        if match:
            return float(match.group(1))
    return None


_GENERIC_WORDS = frozenset(normalize_arabic(w) for w in (
    "اعملي", "اعمل", "اعمليلي", "عايز", "عاوز", "عايزة", "لي", "ليا",
    "خطة", "خطه", "حملة", "حمله", "محتوى", "تسويق", "إعلان", "اعلان",
    "إلكتروني", "الكتروني", "اونلاين", "منتج", "منتجي", "منتجك",
    "حاجة", "خدمة", "جديد", "جديدة", "اي", "أي", "ده", "دي", "عن",
    "على", "ل", "لل", "في", "من", "ابني", "ابنيلي", "مشروع", "برنامج",
    "تطبيق", "موقع", "بحث", "ملفات", "حسابات", "محاسبة", "تنظيم",
    "نظم", "هيكل", "قناة", "يوتيوب", "تيك", "توك", "فلوس", "ادخار",
    "ميزانية", "تجارة", "متجر", "ابيع", "بيع", "قرار", "اختار",
))


def _slot_text(norm: str, extra_remove=()) -> str:
    """Remaining meaningful words after removing triggers/numbers."""
    remove = _GENERIC_WORDS | {normalize_arabic(w)
                               for w in extra_remove}
    words = [w for w in norm.split()
             if w not in remove and not re.fullmatch(r"\d+(?:\.\d+)?", w)]
    return " ".join(words).strip()


def _clean_name(text: str) -> str:
    """Slot value (product/topic/name): drop framing words and
    numbers, keep the value's own words (متجر النور stays whole).
    A value made only of generic words is no value at all."""
    framing = {normalize_arabic(w) for w in (
        "اعملي", "اعمل", "عايز", "عاوز", "لي", "ليا", "خطة", "حملة",
        "محتوى", "اسمه", "اسمها", "عن", "على", "ل", "لل")}
    words = [w for w in text.split()
             if w not in framing
             and not re.fullmatch(r"\d+(?:\.\d+)?", w)]
    if not words or all(w in _GENERIC_WORDS for w in words):
        return ""
    # Attached preposition: لمنتج/لقهوة/للطاقة -> منتج/قهوة/الطاقة,
    # but never strip a real first letter (ليمون، لحم، لبن).
    if len(words) > 1 and words[0].startswith("ل") \
            and len(words[0]) >= 4 \
            and words[0] not in ("ليمون", "لحم", "لبن", "لوز", "ليلي"):
        words[0] = words[0][2:] if words[0].startswith("لل") \
            else words[0][1:]
        if words[0] in _GENERIC_WORDS:
            words = words[1:]
    return " ".join(words).strip()


def _cut_at(text: str, markers) -> str:
    for marker in markers:
        folded = normalize_arabic(marker)
        match = re.search(r"(?<!\w)" + re.escape(folded) + r"(?!\w)",
                          text)
        if match:
            text = text[:match.start()].strip()
    return text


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


def _backup_output(runtime, check: bool):
    db_path = str(getattr(runtime, "db_path", ":memory:")) if runtime else ":memory:"
    if not check and db_path != ":memory:" and Path(db_path).is_file():
        folder = str(Path(db_path).parent / "backups")
        result = backup.backup_memory(db_path, backup_dir=folder)
        if "error" in result:
            raise RuntimeError(result["error"])
        return _real(f"عملت نسخة احتياطية حقيقية من ذاكرتي دلوقتي: "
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
    return _example(
        "جربت آلية النسخ الاحتياطي على نسخة مؤقتة ونجحت." + counts +
        " على جهازك الحقيقي ذاكرتي ملف، والزرار ده بيعمل نسخة "
        "فعلية منه في مجلد backups جنبه (آخر 7 نسخ).")


def _antivirus_output(argument: str, check: bool):
    path = argument.strip().strip('"')
    if path and not _is_demo(argument, check):
        if not Path(path).exists():
            # A named-but-missing file is not a demo scan.
            raise _NeedsInput(
                ["path"],
                f"الملف ده مش موجود عندي: {path}. ما فحصتش حاجة "
                "بداله. اتأكد من المسار وقوله تاني، أو ابعت الملف.")
        if Path(path).is_dir():
            result = antivirus.scan_folder(path)
            if "error" in result:
                raise RuntimeError(result["error"])
            names = "؛ ".join(r["path"] for r in result["suspicious"][:5])
            return _real(f"فحصت المجلد {path}: {result['verdict']}" + (
                f" المشبوه: {names}" if names else "") +
                " مش همسح حاجة من غير موافقتك.", {"path": path})
        result = antivirus.scan_file(path)
        if "error" in result:
            raise RuntimeError(result["error"])
        signs = "؛ ".join(result["suspicious_signs"]) or "لا علامات معروفة"
        return _real(
            f"فحصت {path}: الخطر {result['risk']}. {result['verdict']} "
            f"العلامات: {signs}. الحجم {result['size_bytes']} بايت.",
            {"path": path})
    if argument.strip() and not check:
        raise _NeedsInput(
            ["path"], "أفحص أنهي ملف؟ قولي المسار الكامل للملف "
                      "المشبوه وأنا أفحصه هو، مش ملف تجريبي.")
    with tempfile.TemporaryDirectory() as tmp:
        sample = Path(tmp) / "sample.txt"
        sample.write_text("powershell -enc AAAA\nInvoke-Expression x\n",
                          encoding="utf-8")
        result = antivirus.scan_file(str(sample))
    return _example(
        f"شغلت الفاحص على ملف تجريبي فيه علامات خطر معروفة: "
        f"اكتشفها ودرجة الخطر «{result['risk']}» "
        f"({'; '.join(result['suspicious_signs'])}). "
        "عشان أفحص ملفك الحقيقي قولي: افحص ملف <المسار>، "
        "ومش همسح ولا أعزل حاجة من غير موافقتك.")


def _actions_output(runtime, check: bool):
    if check:
        queue = actions.ActionQueue(":memory:")
        action_id = queue.propose("write_file", "فحص ذاتي", "probe.txt\nx")
        pending = len(queue.pending())
        queue.reject(action_id)
        return _example(
            f"جربت قائمة التنفيذ المحكوم: اقترحت إجراء #{action_id}، "
            f"ظهر في الانتظار ({pending})، ورفضته من غير تنفيذ. "
            "كده أي فلوس أو نشر أو حذف بيقف عند موافقتك.")
    db_path = str(getattr(runtime, "db_path", ":memory:")) if runtime else ":memory:"
    queue = actions.ActionQueue(db_path)
    pending = queue.pending()
    if not pending:
        return _real("مفيش إجراءات مستنية موافقتك دلوقتي. أي خطوة فيها فلوس "
                     "أو حسابات أو نشر أو حذف هتقف هنا الأول لحد ما توافق "
                     "بنفسك — ده أمان مقصود مش تعطيل.")
    lines = [f"إجراءات مستنية موافقتك: {len(pending)}"]
    lines += [f"- #{a.id} [{a.kind}] {a.description}" for a in pending[:10]]
    return _real("\n".join(lines))


def _live_data_output(argument: str, check: bool):
    if _is_demo(argument, check):
        return _example(
            "أقدر أجيب بيانات حية مجانية: سعر الدولار مقابل الجنيه، "
            "أو طقس القاهرة دلوقتي. قولي «سعر الدولار» أو «طقس "
            "القاهرة» وأنا أجيب الرقم الحقيقي من مصدره، مش مثال.")
    norm = normalize_arabic(argument)
    wants_dollar = any(w in norm for w in (
        "دولار", "dollar", "usd", "سعر العمله", "عمله"))
    wants_weather = any(w in norm for w in (
        "طقس", "حراره", "درجه الحراره", "الجو"))
    if not wants_dollar and not wants_weather:
        raise _NeedsInput(
            ["kind"],
            "أجيب لك أنهي بيانات حية: سعر الدولار ولا طقس القاهرة؟ "
            "قولي واحدة منهم وأنا أجيبها من مصدرها دلوقتي.")
    parts, kinds = [], []
    if wants_dollar:
        kinds.append("دولار")
        result = live_data.exchange_rate("USD", "EGP")
        if "error" in result:
            parts.append("حاولت أجيب سعر الدولار الحي من "
                         "open.er-api.com، بس المصدر ما ردش دلوقتي، "
                         "فمش هخترع رقم. جرّب تاني لما النت يرجع.")
        else:
            parts.append(
                f"سعر الدولار دلوقتي: {_fmt(result['rate'])} جنيه "
                f"({result['pair']}، المصدر {result['source']}، "
                f"اتجاب {result['fetched_at']}).")
    if wants_weather:
        kinds.append("طقس")
        result = live_data.weather()
        if "error" in result:
            parts.append("حاولت أجيب طقس القاهرة الحي من "
                         "open-meteo.com، بس مفيش اتصال دلوقتي، "
                         "فمش هخترع رقم. جرّب تاني لما النت يرجع.")
        else:
            parts.append(
                f"طقس القاهرة دلوقتي: {result['temperature_c']} درجة، "
                f"رياح {result['wind_kmh']} كم/ساعة "
                f"(المصدر {result['source']}، اتجاب "
                f"{result['fetched_at']}).")
    return _real("\n".join(parts), {"kind": " و".join(kinds)})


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


def _marketing_output(argument: str, check: bool):
    if _is_demo(argument, check):
        plan_lines = marketing.content_plan("منتج مثال", days=7)
        funnel = marketing.funnel(1000, 5, 0.02, 500)
        return _example(
            "خطة محتوى 7 أيام لمنتج مثال:\n"
            + "\n".join(f"- {d}" for d in plan_lines)
            + f"\nومحاكاة قمع بأرقام مثال (ميزانية 1000): نقرات "
              f"{funnel['clicks']}، مبيعات متوقعة "
              f"{funnel['expected_sales']}، {funnel['verdict']} "
              "قولي منتجك الحقيقي وأنا أعملها عليه هو.")
    norm = normalize_arabic(argument)
    budget = _labelled_number(norm, ("ميزانية الإعلان", "ميزانية",
                                     "ميزانيه"))
    match = re.search(
        r"(?:تسويق|اعلان|حمله|محتوي)(?:ي|يا)?\s+"
        r"(?:(?:لمنتج|لخدمه|ل|لل|عن|علي)\s+)?(?:(?:منتج|خدمه)\s+)?(.+)", norm)
    product = match.group(1) if match else _slot_text(norm)
    product = _cut_at(product, ("ميزانية", "بميزانية", "سعره", "سعر",
                                "بكام", "كام"))
    product = _clean_name(product)
    slots = {"budget": budget} if budget is not None else {}
    if not product:
        raise _NeedsInput(
            ["product"],
            "أعمل تسويق لإيه بالظبط؟ قولي اسم المنتج أو الخدمة "
            "(مثال: «تسويق عسل طبيعي»)، ولو في ميزانية إعلان "
            "قولي رقمها، وأنا أعمل الخطة على منتجك انت مش مثال.",
            slots)
    slots["product"] = product
    plan_lines = marketing.content_plan(product, days=7)
    text = (f"خطة محتوى 7 أيام لمنتجك «{product}»:\n"
            + "\n".join(f"- {d}" for d in plan_lines))
    cpc = _labelled_number(norm, ("تكلفة النقرة", "تكلفه النقره",
                                  "النقرة", "cpc"))
    conversion = _labelled_number(
        norm, ("نسبة التحويل", "نسبه التحويل", "تحويل"))
    price = _labelled_number(norm, ("سعر البيع", "سعره", "سعر"))
    if conversion is not None and conversion > 1:
        conversion = conversion / 100
    funnel_slots = {"budget": budget, "cpc": cpc,
                    "conversion_rate": conversion, "price": price}
    if all(v is not None for v in funnel_slots.values()):
        funnel = marketing.funnel(budget, cpc, conversion, price)
        if "error" in funnel:
            raise _NeedsInput(["funnel_numbers"], funnel["error"],
                              slots)
        slots.update(funnel_slots)
        text += (f"\nومحاكاة قمع بأرقامك (ميزانية {_fmt(budget)}، "
                 f"نقرة {_fmt(cpc)}، تحويل {conversion:.0%}، "
                 f"سعر {_fmt(price)}): نقرات {funnel['clicks']}، "
                 f"مبيعات متوقعة {funnel['expected_sales']}، "
                 f"{funnel['verdict']}")
    elif budget is not None:
        text += (f"\nميزانية الإعلان اللي قلتها {_fmt(budget)}، بس "
                 "عشان أحاكي القمع بأرقامك محتاج كمان سعر البيع "
                 "وتكلفة النقرة ونسبة التحويل — مش هخترعهم.")
    else:
        text += ("\nلو قلت لي ميزانية الإعلان وسعر البيع وتكلفة "
                 "النقرة ونسبة التحويل، أحاكي لك القمع بأرقامك "
                 "قبل ما تصرف مليم.")
    return _real(text, slots)


def _commerce_output(argument: str, check: bool):
    if _is_demo(argument, check):
        idea = commerce.ProductIdea("منتج مثال", cost=200, price=500,
                                    shipping=50, ad_cost_per_sale=60)
        result = commerce.simulate_product(idea)
        econ = result["unit_economics"]
        return _example(
            f"محاكاة منتج بأرقام افتراضية (سعر 500، تكلفة 200، "
            f"شحن 50، إعلان 60): ربح البيع الواحدة "
            f"{econ['profit_per_sale']}، هامش {econ['margin']:.0%}. "
            f"{result['verdict']} الربح الوسيط {result['median_profit']}. "
            "قولي سعر منتجك وتكلفته والشحن وأنا أحسبه هو، "
            "ومفيش ربح مضمون أبدًا.")
    norm = normalize_arabic(argument)
    price = _labelled_number(norm, ("سعر البيع", "سعره", "بيتباع",
                                    "ابيع ب", "سعر"))
    cost = _labelled_number(norm, ("تكلفة الشراء", "تكلفته",
                                   "بشتريه", "تكلفة", "شراء"))
    shipping = _labelled_number(norm, ("تكلفة الشحن", "الشحن", "شحن"))
    ad = _labelled_number(norm, ("تكلفة الإعلان", "إعلان لكل بيعة",
                                 "اعلان", "إعلان"))
    slots = {k: v for k, v in (("price", price), ("cost", cost),
                               ("shipping", shipping), ("ad", ad))
             if v is not None}
    missing = [k for k in ("price", "cost") if slots.get(k) is None]
    if missing:
        names = {"price": "سعر البيع", "cost": "تكلفة الشراء"}
        raise _NeedsInput(
            missing,
            "عشان أحسب منتجك انت مش مثال، محتاج "
            + " و".join(names[k] for k in missing)
            + " (مثال: «منتج سعره 500 تكلفته 200 شحن 50 إعلان 60»). "
              "الشحن والإعلان لو ما قلتهمش هحسبهم صفر وأقولك.",
            slots)
    match = re.search(
        r"(?:منتج|ابيع|بيع)\s+(.+?)(?=\s+(?:سعره|سعر|تكلفته|تكلفه|"
        r"شحن|اعلان)\b|$)", norm)
    name = _clean_name(match.group(1)) if match else ""
    name = name or "منتجك"
    assumed = [label for label, value in
               (("الشحن", shipping), ("الإعلان", ad)) if value is None]
    idea = commerce.ProductIdea(
        name, cost=cost, price=price, shipping=shipping or 0.0,
        ad_cost_per_sale=ad or 0.0)
    result = commerce.simulate_product(idea)
    econ = result["unit_economics"]
    slots.update({"product": name, "shipping": shipping or 0.0,
                  "ad": ad or 0.0})
    text = (f"محاكاة «{name}» بأرقامك (سعر {_fmt(price)}، تكلفة "
            f"{_fmt(cost)}، شحن {_fmt(shipping or 0)}، إعلان "
            f"{_fmt(ad or 0)}): ربح البيع الواحدة "
            f"{econ['profit_per_sale']}، هامش {econ['margin']:.0%}. "
            f"{result['verdict']} الربح الوسيط "
            f"{result['median_profit']}. ومفيش ربح مضمون أبدًا.")
    if assumed:
        text += (" افترضت " + " و".join(assumed)
                 + " بصفر لأنك ما قلتهمش؛ قولي أرقامهم وأعيد الحساب.")
    return _real(text, slots)


def _finance_output(argument: str, check: bool):
    if _is_demo(argument, check):
        result = finance.simulate_savings_goal(100000, 3000, 36)
        return _example(
            f"محاكاة ادخار بأرقام مثال (هدف 100000، توفير 3000 "
            f"شهريًا، 36 شهر): {result['verdict']} النتيجة الوسطى "
            f"{result['median_final']}، أسوأ 10% "
            f"{result['bad_case_final']}. قولي أرقامك: هدف ادخار "
            "كام، هتوفر كام، في كام شهر.")
    norm = normalize_arabic(argument)
    months_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:شهر|شهور|اشهر)", norm)
    years_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:سنه|سنين|عام|اعوام)",
                            norm)
    months = (int(float(months_match.group(1))) if months_match else
              int(float(years_match.group(1)) * 12) if years_match
              else None)
    if "قرض" in norm:
        principal = _labelled_number(
            norm, ("قيمة القرض", "قرض", "اصل القرض", "المبلغ"))
        rate = _labelled_number(
            norm, ("نسبة الفايدة", "الفايدة", "فايدة", "فائده"))
        slots = {k: v for k, v in (("principal", principal),
                                   ("annual_rate", rate),
                                   ("months", months))
                 if v is not None}
        missing = [k for k in ("principal", "annual_rate", "months")
                   if slots.get(k) is None]
        if missing:
            raise _NeedsInput(
                missing,
                "عشان أحسب القرض بأرقامك محتاج قيمة القرض ونسبة "
                "الفايدة السنوية والمدة بالشهور (مثال: «قرض 100000 "
                "فايدة 20 في المية على 36 شهر»).", slots)
        annual = rate / 100 if rate > 1 else rate
        slots["annual_rate"] = annual
        result = finance.loan_cost(principal, annual, months)
        if "error" in result:
            raise _NeedsInput(["loan_numbers"], result["error"], slots)
        return _real(
            f"حساب قرضك (قيمة {_fmt(principal)}، فايدة "
            f"{annual:.0%} سنويًا، {months} شهر): القسط الشهري "
            f"{result['monthly_payment']}، إجمالي اللي هتدفعه "
            f"{result['total_paid']}. {result['verdict']}", slots)
    goal = _labelled_number(norm, ("هدف الادخار", "هدف ادخار",
                                   "ادخار", "هدف", "اجمع",
                                   "عايز اجمع"))
    monthly = _labelled_number(
        norm, ("اوفر كل شهر", "توفير شهري", "هوفر", "اوفر",
               "ادخر شهريا", "شهريا", "كل شهر"))
    slots = {k: v for k, v in (("goal", goal),
                               ("monthly_save", monthly),
                               ("months", months)) if v is not None}
    missing = [k for k in ("goal", "monthly_save", "months")
               if slots.get(k) is None]
    if missing:
        names = {"goal": "هدف الادخار كام", "monthly_save":
                 "هتوفر كام كل شهر", "months": "في كام شهر"}
        raise _NeedsInput(
            missing,
            "عشان أحاكي ادخارك انت مش مثال، قولي "
            + "، و".join(names[k] for k in missing)
            + " (مثال: «هدف ادخار 100000 هوفر 3000 كل شهر في 36 شهر»).",
            slots)
    result = finance.simulate_savings_goal(goal, monthly, months)
    if "error" in result:
        raise _NeedsInput(["savings_numbers"], result["error"], slots)
    return _real(
        f"محاكاة ادخارك (هدف {_fmt(goal)}، توفير {_fmt(monthly)} "
        f"شهريًا، {months} شهر): {result['verdict']} النتيجة الوسطى "
        f"{result['median_final']}، أسوأ 10% "
        f"{result['bad_case_final']}.", slots)


def _office_output(argument: str, check: bool):
    if _is_demo(argument, check):
        outline = office.research_outline("الذكاء الاصطناعي")
        ledger = office.Ledger()
        ledger.record("income", "مثال", 1000, "2027-01-01")
        ledger.record("expense", "مثال", 400, "2027-01-02")
        report = ledger.report()
        steps = "\n".join(f"- {s}" for s in outline["structure"])
        return _example(
            f"هيكل بحث عن الذكاء الاصطناعي:\n{steps}\n{outline['note']}\n"
            f"ودفتر حسابات بأرقام مثال: دخل {report['income']}، "
            f"مصروف {report['expense']}، صافي {report['net']}. "
            "قولي موضوع بحثك أو أرقام حساباتك وأنا أعملها عليهم.")
    norm = normalize_arabic(argument)
    income = _labelled_number(norm, ("دخل", "ايراد", "إيراد"))
    expense = _labelled_number(norm, ("مصروف", "مصروفات", "صرفت"))
    if income is not None or expense is not None:
        if income is None or expense is None:
            raise _NeedsInput(
                ["income" if income is None else "expense"],
                "عشان أعمل دفتر حساباتك محتاج الدخل والمصروف "
                "(مثال: «حسابات دخل 5000 مصروف 2000»).",
                {k: v for k, v in (("income", income),
                                   ("expense", expense))
                 if v is not None})
        ledger = office.Ledger()
        ledger.record("income", "دخل", income, "2027-01-01")
        ledger.record("expense", "مصروف", expense, "2027-01-01")
        report = ledger.report()
        return _real(
            f"دفتر حساباتك بأرقامك: دخل {_fmt(income)}، مصروف "
            f"{_fmt(expense)}، صافي {report['net']}.",
            {"topic": "حسابات", "income": income, "expense": expense})
    match = re.search(
        r"(?:بحث|هيكل بحث|موضوع|ابحث)\s+(?:عن)?\s*(.+)", norm)
    topic = _clean_name(match.group(1)) if match else _slot_text(norm)
    if not topic:
        raise _NeedsInput(
            ["topic"],
            "أعمل هيكل بحث عن أنهي موضوع؟ قولي الموضوع (مثال: "
            "«بحث عن الطاقة الشمسية»)، أو قولي أرقام الدخل "
            "والمصروف لو عايز دفتر حسابات.")
    outline = office.research_outline(topic)
    steps = "\n".join(f"- {s}" for s in outline["structure"])
    return _real(f"هيكل بحث عن «{topic}»:\n{steps}\n{outline['note']}",
                 {"topic": topic})


def _builder_output(argument: str, check: bool):
    if _is_demo(argument, check):
        result = builder.build_project("متجر مثال", "website")
        if "error" in result:
            raise RuntimeError(result["error"])
        return _example(
            f"{result['delivery']} الملفات اللي اتولدت: "
            f"{', '.join(result['files'])}. قولي «ابني لي موقع اسمه "
            "كذا» وأنا أبنيه باسمه الحقيقي، والكتابة على جهازك "
            "بموافقتك.")
    norm = normalize_arabic(argument)
    kind = None
    for words, value in (
            (("اندرويد", "android"), "android"),
            (("c++", "سي بلس"), "cpp"),
            (("جافاسكريبت", "javascript", "node"), "javascript"),
            (("بايثون", "python"), "python"),
            (("موقع", "ويب", "website", "صفحه هبوط"), "website")):
        if any(normalize_arabic(w) in norm for w in words):
            kind = value
            break
    match = re.search(
        r"(?:اسمه|اسمها|يسمي|اسم المشروع|اسم الموقع|اسم التطبيق|"
        r"اسم البرنامج)\s+(.+)", norm)
    name = ""
    if match:
        name = _cut_at(match.group(1),
                       ("عشان", "الغرض", "بلغه", "بايثون", "موقع"))
        name = _clean_name(name)
    if not name:
        candidate = _slot_text(norm, extra_remove=(
            "اندرويد", "بايثون", "جافاسكريبت", "ويب", "صفحه", "هبوط"))
        if candidate and not candidate.startswith(
                ("ل", "عشان", "للبيع", "لبيع")):
            name = candidate
    slots = {k: v for k, v in (("name", name or None), ("kind", kind))
             if v}
    missing = [k for k in ("name", "kind") if not slots.get(k)]
    if missing:
        raise _NeedsInput(
            missing,
            "أبني لك إيه وباسم إيه؟ قولي النوع والاسم (مثال: "
            "«ابني موقع اسمه متجر النور» أو «ابني برنامج بايثون "
            "اسمه حاسبة»)، وأنا أبنيه باسمه الحقيقي مش اسم مثال.",
            slots)
    result = builder.build_project(name, kind, purpose=argument)
    if "error" in result:
        raise RuntimeError(result["error"])
    return _real(
        f"بنيت «{name}» (النوع: {kind}). {result['delivery']} "
        f"الملفات اللي اتولدت: {', '.join(result['files'])}. "
        "الكتابة على جهازك بموافقتك.", slots)


def _tool_output(tool: str, runtime, argument: str, check: bool):
    """(output, meta) — meta: status ok|example, slots actually used.

    Missing slots raise _NeedsInput; run_tool turns that into a
    needs_input result instead of a demo.
    """
    demo = _is_demo(argument, check)
    if tool == "brain":
        if demo:
            options = [brain.Option("الشغل", 7, 4, 4, 0.5),
                       brain.Option("الدراسة", 8, 6, 3, 0.5)]
            return _example(
                "حاكيت قرار بأرقام مثال (الشغل ولا الدراسة):\n"
                + brain.render_result(brain.simulate_decision(options))
                + "\nقولي «اختار بين كذا ولا كذا» وأنا أسألك عن "
                  "معاييرك وأحاكي قرارك الحقيقي.")
        match = re.search(r"بين\s+(.+?)\s+ولا\s+(.+)",
                          normalize_arabic(argument))
        if not match:
            raise _NeedsInput(
                ["options"],
                "أحاكي أنهي قرار؟ قولي «اختار بين كذا ولا كذا» "
                "وأنا أسألك عن مكسب وتكلفة ومخاطرة كل اختيار.")
        first, second = match.group(1).strip(), match.group(2).strip()
        raise _NeedsInput(
            ["criteria"],
            f"قرارك بين «{first}» و«{second}» وصلني. عشان المحاكاة "
            "تبقى بأرقامك مش مثال، قولي لكل اختيار: مكسبه كام، "
            "تكلفته كام، مخاطره كام، واحتمال نجاحه كام في المية.",
            {"options": [first, second]})
    if tool == "understand":
        if demo:
            samples = ["فكرني اشتري كشكول", "ايه مهامي",
                       "سجل عادة رياضة", "اختار بين الشغل ولا الدراسة"]
            lines = []
            for sample in samples:
                intent = understand.parse_intent(sample)
                lines.append(
                    f"- «{sample}» ← قصدك: "
                    f"{intent.kind if intent else '؟'}")
            return _example(
                "أنا بفهمك بالمصري من غير أوامر. جربت فهمي على "
                "جمل مثال:\n" + "\n".join(lines)
                + "\nكلمني عادي: فكرني، احسب، ابني لي، اعملي خطة…")
        intent = understand.parse_intent(argument)
        return _real(
            f"فهمت كلامك «{argument}»: قصدك "
            f"{intent.kind if intent else 'مش واضح لسه، قوله بطريقة تانية'}.",
            {"text": argument})
    if tool == "missions":
        return _real(_missions_output(runtime))
    if tool == "fields":
        items = "\n".join(f"- {i}" for i in fields.protection_audit())
        if demo:
            physics = fields.physics("kinetic_energy", mass=2,
                                     velocity=3)
            return _example(
                f"قائمة الحماية الأساسية:\n{items}\n"
                f"ومثال حساب فيزياء: {physics['formula']} = "
                f"{physics['result']} {physics['unit']}. ابعتلي رابط "
                "مشبوه أو كلمة سر بعد نقطتين وأنا أفحصها هي.")
        url_match = re.search(r"https?://\S+", argument)
        if url_match:
            result = fields.analyze_url(url_match.group(0))
            reasons = "؛ ".join(result["reasons"]) or "لا علامات خطر"
            return _real(
                f"فحصت الرابط اللي بعته ({result['host']}): "
                f"{result['verdict']} الأسباب: {reasons}.",
                {"url": url_match.group(0)})
        password_match = re.search(
            r"(?:كلمة السر|كلمه السر|باسورد|password)\s*[:：]\s*(\S+)",
            argument)
        if password_match:
            result = fields.password_strength(password_match.group(1))
            return _real(
                f"فحصت كلمة السر اللي بعتها من غير ما أخزنها أو "
                f"أكررها: قوتها {result['level']} "
                f"({result['entropy_bits']} بت، طولها "
                f"{result['length']}). {result['advice']}",
                {"password_checked": True})
        return _real(f"قائمة الحماية الأساسية:\n{items}\n"
                     "ابعتلي رابط مشبوه أو كلمة سر بعد نقطتين "
                     "وأنا أفحصها هي.")
    if tool == "lab":
        report = lab.scan_local_services()
        if report.get("refused"):
            raise RuntimeError(report["reason"])
        warnings = "؛ ".join(report["warnings"]) or "لا تحذيرات"
        return _real(
            f"فحصت منافذ جهازك المحلي (المصرح بس): {report['verdict']} "
            f"منافذ مفتوحة: {report['open_ports'] or 'لا شيء'}. {warnings}")
    if tool == "finance":
        return _finance_output(argument, check)
    if tool == "commerce":
        return _commerce_output(argument, check)
    if tool == "marketing":
        return _marketing_output(argument, check)
    if tool == "digital_income":
        if demo:
            niche = "المونتاج"
            channel = digital_income.channel_plan(niche)
            sim = digital_income.simulate_channel()
            week = digital_income.content_calendar(niche, 3)
            topics = "؛ ".join(item["topic"] for item in week)
            return _example(
                f"خطة قناة {niche} كمثال: {channel['cadence']}. "
                f"ركائز المحتوى: {'؛ '.join(channel['pillars'])}. "
                f"أول محتوى: {topics}. {sim['verdict']} الدخل "
                f"الوسيط المتوقع في {sim['months']} شهور: "
                f"{sim['median_income']} (محاكاة مثال، مش وعد). "
                "قولي مجال قناتك الحقيقي وأنا أعملها عليه.")
        niche = _slot_text(normalize_arabic(argument),
                           extra_remove=("دخل", "ديجيتال", "افلييت",
                                         "عموله", "خدمات"))
        if not niche:
            raise _NeedsInput(
                ["niche"],
                "أعمل خطة قناة في أنهي مجال؟ قولي المجال (مثال: "
                "«قناة طبخ») وأنا أعمل الخطة عليه هو مش مثال.")
        channel = digital_income.channel_plan(niche)
        sim = digital_income.simulate_channel()
        week = digital_income.content_calendar(niche, 3)
        topics = "؛ ".join(item["topic"] for item in week)
        return _real(
            f"خطة قناة {niche}: {channel['cadence']}. ركائز "
            f"المحتوى: {'؛ '.join(channel['pillars'])}. أول محتوى: "
            f"{topics}. {sim['verdict']} الدخل الوسيط المتوقع في "
            f"{sim['months']} شهور: {sim['median_income']} "
            "(محاكاة على افتراضات معلنة، مش وعد).",
            {"niche": niche})
    if tool == "builder":
        return _builder_output(argument, check)
    if tool == "coder":
        if demo:
            review = coder.review_code(
                "def f(x=[]):\n    return eval(x)\n")
            scaffold = coder.scaffold_project("مشروع مثال",
                                              "python-cli")
            issues = "؛ ".join(
                f"سطر {f['line']}: {f['issue']}"
                for f in review["findings"])
            return _example(
                f"راجعت كود مثال فيه عيوب مقصودة: {review['verdict']} "
                f"{issues}. وهيكل مشروع بايثون كمثال: "
                f"{', '.join(scaffold['files'])}. {scaffold['note']} "
                "ابعتلي كودك الحقيقي وأنا أراجعه هو.")
        if "def " in argument or "class " in argument \
                or "import " in argument:
            review = coder.review_code(argument)
            issues = "؛ ".join(
                f"سطر {f['line']}: {f['issue']}"
                for f in review["findings"]) or "لا ملحوظات"
            return _real(f"راجعت الكود اللي بعته: {review['verdict']} "
                         f"{issues}.", {"code": argument[:80]})
        raise _NeedsInput(
            ["code"],
            "أراجع أنهي كود؟ ابعت الكود نفسه وأنا أراجعه، "
            "مش كود مثال.")
    if tool == "antivirus":
        return _antivirus_output(argument, check)
    if tool == "office":
        return _office_output(argument, check)
    if tool == "life_fields":
        if demo:
            result = life_fields.bmi(70, 1.75)
            study = life_fields.study_plan("مادة مثال", 30, 2)
            phases = "؛ ".join(
                f"{p['phase']} (يوم {p['from_day']}-{p['to_day']})"
                for p in study["plan"])
            return _example(
                f"مؤشر كتلة بأرقام مثال (70 كجم، 175 سم): "
                f"{result['bmi']} ({result['category']}). "
                f"{result['note']} وخطة مذاكرة مثال 30 يوم: "
                f"{phases}. قولي وزنك وطولك، أو «خطة مذاكرة» "
                "بعدد الأيام والمادة.")
        norm = normalize_arabic(argument)
        weight = _labelled_number(norm, ("وزني", "وزن"))
        height = _labelled_number(norm, ("طولي", "طول"))
        if weight is not None and height is not None:
            height_m = height / 100 if height > 3 else height
            result = life_fields.bmi(weight, height_m)
            return _real(
                f"مؤشر كتلتك بأرقامك (وزن {_fmt(weight)} كجم، طول "
                f"{_fmt(height)}): {result['bmi']} "
                f"({result['category']}). {result['note']}",
                {"weight": weight, "height": height})
        raise _NeedsInput(
            ["weight", "height"] if "وزن" in norm or "صحه" in norm
            else ["details"],
            "قولي وزنك وطولك عشان أحسب مؤشر كتلتك انت، أو قولي "
            "المادة وعدد أيام المذاكرة عشان أعمل خطة مذاكرة حقيقية.")
    if tool == "live_data":
        return _live_data_output(argument, check)
    if tool == "actions":
        return _actions_output(runtime, check)
    if tool == "daemon":
        return _real(_daemon_output(runtime))
    if tool == "evolve":
        return _real(evolve.daily_self_report(live=False))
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
        return _real(
            f"{base} حالة خط الصوت (Voice Core): {stages}. "
            "المحادثة المستمرة والمقاطعة جاهزة في العقل، "
            "وجودة السمع والصوت حسب محركات جهازك. "
            "قولي «ابدئي مكالمة» ونتكلم.")
    if tool == "gui":
        view = gui.ColonyView()
        active = view.activate_for("ابني لي موقع")
        positions = view.positions()
        from eve import __version__
        return _real(
            f"الواجهة الحية شغالة (نسخة {__version__}): "
            f"{len(positions)} خلية أدوات بتدور حوالين النواة، "
            f"وخلية «{view.label(active)}» بتنور لما أشتغل عليها. "
            "الزرار اللي دوست عليه ده نفسه دليل إنها واصلة بالمخ.")
    raise KeyError(f"أداة مش معروفة: {tool}")


def run_tool(tool: str, runtime=None, argument: str = "",
             check: bool = False,
             allowed_permissions=None) -> dict:
    """Run one tool's real action; failures name the tool, never hide.

    Result adds ``status`` ("ok"/"example"/"needs_input"/"error"/
    "invalid_tool"/"invalid_argument"/"permission_denied"),
    ``needs_input`` + ``missing`` when the argument lacked slots
    (output is then the question, ok stays True so callers show it),
    ``example`` for labelled check/button demos, ``slots`` with the
    values actually used, declared ``permissions``/``risk``, and
    measured ``duration_ms``.

    Validation happens before dispatch: unknown tool, non-string or
    oversized argument, and — when ``allowed_permissions`` is given
    — any tool needing a permission outside that set is refused
    without running. Default ``None`` keeps owner-initiated local
    use working exactly as before.
    """
    started = time.perf_counter()

    def finish(result: dict) -> dict:
        result["duration_ms"] = round(
            (time.perf_counter() - started) * 1000, 3)
        spec = TOOL_SPECS.get(tool) if isinstance(tool, str) else None
        result["permissions"] = list(spec["permissions"]) if spec else []
        result["risk"] = spec["risk"] if spec else None
        return result

    label = TOOLS.get(tool, tool) if isinstance(tool, str) else str(tool)
    base = {"tool": tool, "label": label, "needs_input": False,
            "missing": [], "example": False, "slots": {}}
    if not isinstance(tool, str) or tool not in TOOLS:
        return finish({**base, "ok": False, "output": "",
                       "error": f"أداة مش معروفة: {tool!r}. "
                                f"المعروف: {', '.join(sorted(TOOLS))}",
                       "status": "invalid_tool"})
    if not isinstance(argument, str):
        return finish({**base, "ok": False, "output": "",
                       "error": "argument must be a string",
                       "status": "invalid_argument"})
    if len(argument) > MAX_ARGUMENT_CHARS:
        return finish({**base, "ok": False, "output": "",
                       "error": f"argument too long "
                                f"({len(argument)} > {MAX_ARGUMENT_CHARS})",
                       "status": "invalid_argument"})
    if allowed_permissions is not None:
        needed = set(TOOL_SPECS[tool]["permissions"])
        denied = needed - set(allowed_permissions)
        if denied:
            return finish({**base, "ok": False, "output": "",
                           "error": "أذونات ناقصة لتشغيل الأداة: "
                                    + ", ".join(sorted(denied)),
                           "status": "permission_denied"})
    try:
        output, meta = _tool_output(tool, runtime, argument, check)
        if not output or not str(output).strip():
            raise RuntimeError("الأداة رجعت رد فاضي")
        return finish({"tool": tool, "label": label, "ok": True,
                       "output": str(output), "error": None,
                       "status": meta.get("status", "ok"),
                       "needs_input": False, "missing": [],
                       "example": bool(meta.get("example")),
                       "slots": meta.get("slots", {})})
    except _NeedsInput as need:
        return finish({"tool": tool, "label": label, "ok": True,
                       "output": need.question, "error": None,
                       "status": "needs_input", "needs_input": True,
                       "missing": need.missing, "example": False,
                       "slots": need.slots})
    except Exception as error:
        return finish({"tool": tool, "label": label, "ok": False,
                       "output": "",
                       "error": f"{type(error).__name__}: {error}",
                       "status": "error", "needs_input": False,
                       "missing": [], "example": False, "slots": {}})


def self_check(runtime=None) -> dict:
    """Exercise every tool with a safe probe and name the broken ones."""
    from eve import __version__
    from eve.build_info import build_info
    started = time.perf_counter()
    results = [run_tool(tool, runtime=runtime, check=True) for tool in TOOLS]
    broken = [{"tool": r["tool"], "label": r["label"], "error": r["error"]}
              for r in results if not r["ok"]]
    slowest = max(results, key=lambda r: r.get("duration_ms", 0),
                  default=None)
    return {
        "registry": validate_registry(),
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        "slowest_tool": ({"tool": slowest["tool"],
                          "duration_ms": slowest["duration_ms"]}
                         if slowest else None),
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
        # The goal is the argument: tools run on its slots or ask
        # for the missing ones — never on button-demo values.
        result = run_tool(step["tool"], runtime=runtime,
                          argument=goal)
        mark = ("❔" if result.get("needs_input")
                else "✅" if result["ok"] else "❌")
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
# ONE detector: eve.model_provider.OllamaProvider owns probing, RAM
# sizing, preference (qwen2.5:3b first) and embedding exclusion.
# ollama_status() below is only a thin, cached view of that probe so
# the UI, the runtime and the brain can never disagree about whether
# a model is available or which one it is. The shared provider also
# carries the probe TTL (15 s negative / 60 s positive).


def _ollama_host() -> str:
    return os.environ.get("EVE_OLLAMA_HOST", "http://127.0.0.1:11434")


_STATUS_PROVIDER = None
_STATUS_PROVIDER_KEY = None
_STATUS_OPENER_REF = None  # keeps a custom opener's id() unique


def ollama_status(timeout: float = 0.8, opener=None) -> dict:
    """Probe localhost Ollama via the single provider detector.

    Never downloads, never raises. Returns {available, model, mode,
    reason, embedding_model, models}: ``mode`` is "model" only when
    a fitting *chat* model is really there (embedding-only installs
    report "offline"), ``reason`` always says why in Arabic, and
    ``models`` lists chat models only. Repeated calls reuse one
    provider, so its probe TTL applies across callers.
    """
    global _STATUS_PROVIDER, _STATUS_PROVIDER_KEY, _STATUS_OPENER_REF
    from eve.model_provider import OllamaProvider

    host = _ollama_host()
    key = (host,
           os.environ.get("EVE_OLLAMA"), os.environ.get("EVE_OLLAMA_MODEL"),
           os.environ.get("EVE_OLLAMA_ALLOW_REMOTE"),
           os.environ.get("EVE_RAM_GB"),
           id(opener) if opener is not None else None)
    if _STATUS_PROVIDER is None or key != _STATUS_PROVIDER_KEY:
        _STATUS_PROVIDER = OllamaProvider(
            host=host, opener=opener, probe_timeout=timeout)
        _STATUS_PROVIDER_KEY = key
        _STATUS_OPENER_REF = opener
    else:
        _STATUS_PROVIDER.probe_timeout = max(
            0.05, min(float(timeout), 5.0))
    try:
        probe = _STATUS_PROVIDER.probe()
    except Exception:  # probe() is not supposed to raise; stay frank
        return {"available": False, "model": None, "mode": "offline",
                "embedding_model": None, "models": [],
                "reason": "مفيش Ollama شغال على الجهاز ده، "
                          "فأنا شغالة بمخي المحلي من غير نت."}
    chat_models = [m["name"] for m in probe.get("model_details") or []
                   if m.get("kind") == "chat"]
    return {"available": bool(probe.get("available")),
            "model": probe.get("model"),
            "mode": probe.get("mode") or (
                "model" if probe.get("available") else "offline"),
            "reason": probe.get("reason") or "",
            "embedding_model": probe.get("embedding_model"),
            "models": chat_models}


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

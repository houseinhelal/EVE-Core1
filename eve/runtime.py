"""Continuous operation: the colony lives between stimuli.

Until v0.5 EVE ran one CLI cycle and stopped. The runtime keeps one
colony alive for a whole session: stimuli arrive over time, memory and
semantic recall accumulate, and the session can report its own status
from the persisted log. Every stimulus still passes the full governed
cycle and the Critic gate — continuity changes lifetime, not governance.

Local and zero budget: a stdin/stdout session, no server, no service.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from eve.core.colony import Colony
from eve.core.events import Event, EventType
from eve.missions import MissionStore

_COMMANDS = (
    "/status", "/memory", "/summary",
    "/task <text>", "/tasks", "/done <id>", "/find <query>",
    "/watch <path>", "/guard <path>",
    "/learn <topic>: <note>", "/journal", "/quiz", "/answer <text>",
    "/habit <name>", "/habits",
    "/help", "/quit", "/exit",
)


@dataclass
class SessionStats:
    cycles: int = 0
    executed: int = 0
    blocked: int = 0
    started_at: float = field(default_factory=time.monotonic)

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self.started_at


class ColonyRuntime:
    """One living colony session over a persistent memory database."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.colony = Colony(db_path=db_path)
        self.missions = MissionStore(db_path)
        self.stats = SessionStats()
        self._pending_quiz: dict | None = None
        self._last_topic: str = ""
        self._call = None
        self._in_call_turn = False

    def handle(self, text: str) -> str:
        """Process one line; never crash on the owner."""
        try:
            return self._handle(text)
        except Exception as error:  # frank, not silent
            return (f"حصل عطل داخلي وأنا بنفذ طلبك ({type(error).__name__}). "
                    "طلبك ما اتنفذش، جرب تاني أو قوله بصيغة تانية.")

    def _handle(self, text: str) -> str:
        line = text.strip()
        if not line:
            return ""
        if line.startswith("/"):
            return self._command(line)
        if line in ("وإيه كمان", "وبعدين", "كمل", "ايه كمان") and self._last_topic:
            return (f"آخر موضوع كنا فيه: {self._last_topic}. "
                    "قولي عايز تكمل فيه ازاي، أو افتح موضوع جديد.")
        from eve.commands import handle_command

        command_reply = handle_command(line)
        if command_reply is not None:
            self._last_topic = line
            return command_reply
        understood = self._understand(line)
        if understood is not None:
            self._last_topic = line
            return understood
        result = self.colony.run_cycle(line)
        self.stats.cycles += 1
        if result.response is not None:
            self.stats.executed += 1
            if result.response.startswith("Received:"):
                return ("سجلتها في ذاكرتي، بس بصراحة مش فاهمة قصدك "
                        "بالظبط. جرب تقولها كطلب واضح، زي: فكرني بكذا، "
                        "أو ايه مهامي، أو احسب كذا، أو ابني لي موقع.")
            return result.response
        self.stats.blocked += 1
        return ("الناقد وقف الطلب ده لأنه تنفيذ خارجي غير محكوم. "
                "أنا ما بنفذش حذف أو تصرف في ملفاتك من غير موافقة "
                "واضحة وخطوة محددة.")

    def _understand(self, line: str) -> str | None:
        """Plain Egyptian Arabic -> mission, no commands needed."""
        from eve.understand import parse_decision_options, parse_intent

        field_reply = self._fields(line)
        if field_reply is not None:
            return field_reply
        intent = parse_intent(line)
        if intent is None:
            return None
        store = self.missions
        if intent.kind == "task" and intent.argument:
            return self._governed_mission(
                "tasks", f"add task: {intent.argument}",
                lambda: f"تمام، سجلتها مهمة #{store.add_task(intent.argument)['id']}: {intent.argument}",
            )
        if intent.kind == "tasks":
            return self._command("/tasks")
        if intent.kind == "summary":
            return self._command("/summary")
        if intent.kind == "habits":
            return self._command("/habits")
        if intent.kind == "habit" and intent.argument:
            return self._command(f"/habit {intent.argument}")
        if intent.kind == "learn" and intent.argument:
            topic = intent.argument.split(" ")[0]
            return self._governed_mission(
                "journal", f"journal entry: {topic}",
                lambda: f"تمام، حفظتها في دفتر التعلم: {intent.argument}"
                if store.add_journal(topic, intent.argument) else "",
            )
        if intent.kind == "profile":
            key, _, value = intent.argument.partition("=")
            return self._governed_mission(
                "tasks", f"remember profile {key}",
                lambda: (store.set_profile(key, value),
                         f"تمام، حفظتها عنك: {key} = {value}. "
                         "كل ما أعرفك أكتر، أفهمك أسرع.")[1],
            )
        if intent.kind == "decision":
            names = parse_decision_options(line)
            if len(names) >= 2:
                return self._decide(names)
            return (
                "بصراحة: محتاج الاختيارات واضحة عشان أحاكيها. "
                "قولي مثلًا: اختار بين الشغل ولا الدراسة."
            )
        if intent.kind == "recall":
            hits = store.search_memory(intent.argument or line)
            if hits:
                return "فاكر: " + "؛ ".join(h["text"] for h in hits)
            return "بصراحة: مش فاكر حاجة قريبة من دي لسه."
        return None

    def _fields(self, line: str) -> str | None:
        """Cybersecurity/physics/engineering requests in plain Arabic."""
        import re

        from eve import fields

        url = re.search(r"(https?://\S+|www\.\S+)", line)
        if url and any(w in line for w in ("رابط", "لينك", "مشبوه", "آمن", "امن")):
            report = fields.analyze_url(url.group(1))
            reasons = "؛ ".join(report["reasons"]) or "لا علامات خطر واضحة"
            return f"{report['verdict']}\nالأسباب: {reasons}"
        if "كلمة السر" in line or "الباسورد" in line:
            match = re.search(r"[:：]\s*(\S+)", line)
            if not match:
                return ("قولي كلمة السر بعد نقطتين عشان أقيس قوتها، "
                        "ومش هحفظها ولا هكررها.")
            report = fields.password_strength(match.group(1))
            return (f"قوتها: {report['level']} "
                    f"({report['entropy_bits']} بت، طول {report['length']}). "
                    f"{report['advice']}")
        if any(w in line for w in ("افحصي نفسك", "طوري نفسك", "تطوير ذاتي")):
            from eve.evolve import daily_self_report

            return daily_self_report(live=False)
        if "قرض" in line:
            from eve import finance

            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)]
            if len(nums) >= 3:
                r = finance.loan_cost(nums[0], nums[1] / 100, int(nums[2]))
                return (f"القسط الشهري {r['monthly_payment']}، "
                        f"الإجمالي {r['total_paid']}. {r['verdict']}")
            return "قولي: قرض كام، فايدة كام في المية، على كام شهر."
        if "هدف ادخار" in line or "أوفر" in line:
            from eve import finance

            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)]
            if len(nums) >= 3:
                r = finance.simulate_savings_goal(nums[0], nums[1], int(nums[2]))
                return (f"{r['verdict']} النتيجة الوسطى {r['median_final']}، "
                        f"أسوأ 10% {r['bad_case_final']}.")
            return "قولي: هدف ادخار كام، هتوفر كام شهريًا، في كام شهر."
        if "افحص جهازي" in line or "اختبر جهازي" in line:
            from eve import lab

            report = lab.scan_local_services()
            warnings = "؛ ".join(report["warnings"]) or "لا تحذيرات"
            return (f"{report['verdict']} "
                    f"منافذ مفتوحة: {report['open_ports'] or 'لا شيء'}. "
                    f"{warnings}")
        if "احميني" in line or "حماية" in line and "قائمة" in line:
            items = "\n".join(f"- {i}" for i in fields.protection_audit())
            return f"قائمة الحماية الأساسية:\n{items}"
        if any(w in line for w in ("ابدئي مكالمة", "كلميني صوت",
                                   "محادثة صوتية")):
            from eve.calls import VoiceConversation

            self._call = VoiceConversation(self)
            return self._call.start()
        if (self._call is not None and self._call.active
                and not self._in_call_turn):
            self._in_call_turn = True
            try:
                result = self._call.say(line)
            finally:
                self._in_call_turn = False
            if not self._call.active:
                self._call = None
            return result.get("reply", "")
        if "اتصلي ب" in line or "كلمي " in line and "تليفون" in line:
            from eve.calls import prepare_phone_call

            plan = prepare_phone_call("جهة الاتصال", line)
            needs = "؛ ".join(plan["needs"])
            return (f"جهزت سيناريو المكالمة. {plan['note']} "
                    f"المطلوب: {needs}.")
        if "تقرير أسبوعي" in line or "تقرير الأسبوع" in line:
            from eve.reports import weekly_report

            return weekly_report(self.missions)
        if any(w in line for w in ("أدواتك", "قدراتك", "بتعرفي تعملي ايه",
                                   "صحتك", "حالتك")):
            from eve.orchestrator import TOOLS, health

            report = health()
            names = "، ".join(TOOLS.values())
            from eve import __version__

            detail = ""
            if report["broken"]:
                detail = " العطلان: " + "؛ ".join(
                    f"{b['tool']} ({b['error']})" for b in report["broken"])
            return (f"{report['verdict']} عندي {report['tools']} أداة: "
                    f"{names}.{detail} (نسخة {__version__})")
        if line.startswith("خطة ") or "اعملي خطة" in line:
            from eve.orchestrator import plan

            goal = line.replace("اعملي خطة", "").replace("خطة", "").strip()
            steps = "\n".join(f"{i}. {s}" for i, s in enumerate(plan(goal), 1))
            return f"خطة محكومة:\n{steps}"
        if "فيروس" in line or "افحص ملف" in line:
            return ("قولي مسار الملف أو المجلد وأنا أفحصه بعلامات "
                    "الفيروسات المعروفة، ومش همسح حاجة من غير موافقتك.")
        if "نسخة احتياطية" in line or "احفظي ذاكرتك" in line:
            return ("ذاكرتي بتتحفظ بنسخ احتياطية دوارة تلقائيًا، "
                    "آخر 7 نسخ محفوظة.")
        if "منتج" in line and any(w in line for w in ("ربح", "ابيع", "تجارة")):
            return ("قولي سعر البيع والتكلفة والشحن، وأنا أحسب الهامش "
                    "وأحاكي الربح قبل ما تصرف مليم.")
        if "طقس" in line or "الجو" in line:
            from eve.live_data import weather

            report = weather()
            if "error" in report:
                return report["error"]
            return (f"طقس القاهرة دلوقتي: {report['temperature_c']} درجة، "
                    f"رياح {report['wind_kmh']} كم/ساعة "
                    f"({report['source']}).")
        if any(w in line for w in ("ابني لي", "ابنيلي", "اعملي موقع",
                                   "اعمل لي موقع", "ابني موقع")):
            from eve.builder import build_project

            language = ("website" if "موقع" in line else
                        "android" if "أندرويد" in line or "اندرويد" in line
                        else "python")
            name_match = re.search(r"اسمه\s+(\S+)", line)
            name = name_match.group(1) if name_match else "مشروعي"
            result = build_project(name, language)
            return (f"{result['delivery']} "
                    f"الملفات: {', '.join(result['files'])}. "
                    "الكتابة على جهازك بموافقتك.")
        if any(w in line for w in ("قناة", "محتوى", "تسويق بالعمولة",
                                   "دخل ديجيتال", "خدمات عن بعد")):
            from eve.digital_income import (channel_plan, content_calendar,
                                            simulate_channel)

            niche = "التقنية"
            for word in ("عن", "في"):
                if word in line:
                    niche = line.split(word)[-1].strip() or niche
                    break
            plan = channel_plan(niche)
            sim = simulate_channel()
            week = content_calendar(niche, 3)
            topics = "؛ ".join(item["topic"] for item in week)
            return (f"خطة قناة {niche}: {plan['cadence']}. "
                    f"أول محتوى: {topics}. {sim['verdict']} "
                    f"الدخل الوسيط المتوقع في {sim['months']} شهور: "
                    f"{sim['median_income']} (محاكاة، مش وعد).")
        if "بحث عن" in line or "هيكل بحث" in line:
            from eve.office import research_outline

            topic = line.split("عن")[-1].strip() or line
            outline = research_outline(topic)
            steps = "\n".join(f"- {s}" for s in outline["structure"])
            return f"هيكل بحث عن {topic}:\n{steps}\n{outline['note']}"
        if "مؤشر كتلة" in line or "وزني" in line and "طولي" in line:
            from eve.life_fields import bmi

            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)]
            if len(nums) >= 2:
                height = nums[1] / 100 if nums[1] > 3 else nums[1]
                report = bmi(nums[0], height)
                return (f"مؤشر كتلة جسمك {report['bmi']} "
                        f"({report['category']}). {report['note']}")
            return "قولي وزنك بالكيلو وطولك بالسنتيمتر."
        if "خطة مذاكرة" in line or "خطة دراسة" in line:
            from eve.life_fields import study_plan

            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)]
            days = int(nums[0]) if nums else 30
            plan = study_plan("المادة", days, 2)
            phases = "؛ ".join(
                f"{p['phase']} من يوم {p['from_day']} ليوم {p['to_day']}"
                for p in plan["plan"])
            return f"خطة {days} يوم: {phases}. {plan['note']}"
        numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)]
        if "طاقة حركة" in line and len(numbers) >= 2:
            r = fields.physics("kinetic_energy", mass=numbers[0],
                               velocity=numbers[1])
            return f"{r['formula']} = {r['result']} {r['unit']}"
        if "القوة" in line and len(numbers) >= 2 and "احسب" in line:
            r = fields.physics("force", mass=numbers[0],
                               acceleration=numbers[1])
            return f"{r['formula']} = {r['result']} {r['unit']}"
        if "تيار" in line and len(numbers) >= 2:
            r = fields.physics("ohm_current", voltage=numbers[0],
                               resistance=numbers[1])
            return f"{r['formula']} = {r['result']} {r['unit']}"
        if "عزم" in line and len(numbers) >= 2:
            r = fields.engineering("torque", force=numbers[0],
                                   radius=numbers[1])
            return f"{r['formula']} = {r['result']} {r['unit']}"
        return None

    def _decide(self, names: list[str]) -> str:
        """Simulate the options before speaking. Inputs are honestly
        uncertain until Housein supplies real numbers."""
        from eve.brain import Option, render_result, simulate_decision

        options = []
        for name in names:
            hits = self.missions.search_memory(name)
            relevance = hits[0]["score"] if hits else 0.0
            options.append(
                Option(
                    name=name,
                    benefit=5.0 + 3.0 * relevance,
                    cost=5.0,
                    risk=5.0,
                    uncertainty=0.65,
                )
            )
        result = simulate_decision(options)
        return (
            render_result(result)
            + "\n\nتنبيه صريح: دي محاكاة بمعلومات ناقصة. "
            "لو قلت لي تكلفة ومخاطرة كل اختيار، النتيجة تبقى أدق بكتير."
        )

    def _governed_mission(self, mission: str, description: str, action):
        """Propose a mission operation through the Critic gate; run it
        only if approved. The verdict is recorded as events."""
        proposal = Event(
            type=EventType.ACTION_PROPOSED,
            source="runtime",
            payload={
                "action_kind": "mission",
                "mission": mission,
                "response_text": description,
                "confidence": 0.95,
                "external": False,
                "self_modification": False,
                "rationale": "owner-requested mission operation",
            },
        )
        self.colony.bus.publish(proposal)
        events = [
            e for e in self.colony.log
            if e.correlation_id == proposal.correlation_id
        ]
        if any(e.type is EventType.ACTION_EXECUTED for e in events):
            self.stats.executed += 1
            return action()
        self.stats.blocked += 1
        reasons = next(
            (e.payload.get("reasons", []) for e in events
             if e.type is EventType.ACTION_BLOCKED),
            ["no reason recorded"],
        )
        return f"Blocked by the Critic: {'; '.join(reasons)}"

    def _command(self, line: str) -> str:
        parts = line.split(None, 1)
        command = parts[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""
        store = self.missions
        try:
            if command == "/status":
                s = self.status()
                return (
                    f"uptime {s['uptime_seconds']:.0f}s | cycles {s['cycles']} "
                    f"(executed {s['executed']}, blocked {s['blocked']}) | "
                    f"events remembered {s['events_remembered']} | "
                    f"stimuli remembered {s['stimuli_remembered']}"
                )
            if command == "/memory":
                stimuli = [
                    str(e.payload.get("text", ""))
                    for e in self.colony.memory.load_all()
                    if e.type is EventType.STIMULUS_RECEIVED
                ]
                if not stimuli:
                    return "No stimuli remembered yet."
                return "\n".join(f"- {text}" for text in stimuli[-10:])
            if command == "/summary":
                from eve.summary import render_summary, summarize_day

                return render_summary(
                    summarize_day(self.colony.memory, missions=store)
                ).rstrip()
            # A. Tasks
            if command == "/task":
                return self._governed_mission(
                    "tasks", f"add task: {args}",
                    lambda: f"Task #{store.add_task(args)['id']} added.",
                )
            if command == "/tasks":
                tasks = store.open_tasks()
                if not tasks:
                    return "No open tasks. 🎉"
                return "\n".join(
                    f"#{t['id']} {'[!] ' if t['priority'] else ''}{t['text']}"
                    for t in tasks
                )
            if command == "/done":
                return self._governed_mission(
                    "tasks", f"complete task {args}",
                    lambda: "Done. ✅" if store.complete_task(int(args))
                    else "No open task with that id.",
                )
            if command == "/find":
                hits = store.search_memory(args)
                if not hits:
                    return "Nothing similar in tasks or journal."
                return "\n".join(
                    f"[{h['source']}] {h['text']} ({h['score']:.2f})"
                    for h in hits
                )
            # B. Watcher
            if command == "/watch":
                def _watch():
                    diff = store.watch(args or ".")
                    if diff["baseline"]:
                        return f"Baseline saved: {diff['files']} files in {diff['root']}."
                    lines = [f"{diff['files']} files watched in {diff['root']}."]
                    for label in ("added", "modified", "deleted"):
                        if diff[label]:
                            lines.append(f"{label}: " + ", ".join(diff[label]))
                    if len(lines) == 1:
                        lines.append("No changes since last watch.")
                    return "\n".join(lines)

                return self._governed_mission(
                    "watcher", f"watch folder: {args or '.'}", _watch
                )
            if command == "/guard":
                def _guard():
                    report = store.guard(args or ".")
                    lines = [
                        f"Guardian on {report['root']}: "
                        f"{report['errors']} error(s), "
                        f"{report['warnings']} warning(s)."
                    ]
                    lines += [
                        f"- [{f['severity']}] {f['path']}: {f['message']}"
                        for f in report["findings"][:10]
                    ]
                    return "\n".join(lines)

                return self._governed_mission(
                    "watcher", f"guard folder: {args or '.'}", _guard
                )
            # C. Journal
            if command == "/learn":
                topic, _, note = args.partition(":")
                return self._governed_mission(
                    "journal", f"journal entry: {topic.strip()}",
                    lambda: f"Learned #{store.add_journal(topic, note)['id']}: {topic.strip()}",
                )
            if command == "/journal":
                entries = store.journal_entries()
                if not entries:
                    return "Journal is empty. Use /learn <topic>: <note>."
                return "\n".join(
                    f"#{e['id']} {e['topic']}: {e['note']}" for e in entries
                )
            if command == "/quiz":
                self._pending_quiz = store.quiz()
                if not self._pending_quiz:
                    return "Journal is empty — nothing to quiz yet."
                return (
                    f"Quiz: what did you learn about "
                    f"'{self._pending_quiz['topic']}'? Answer with /answer <text>."
                )
            if command == "/answer":
                if not self._pending_quiz:
                    return "No quiz pending. Start with /quiz."
                score = store.check_answer(self._pending_quiz["note"], args)
                note = self._pending_quiz["note"]
                self._pending_quiz = None
                verdict = "Correct! 🎉" if score >= 0.35 else "Not quite."
                return f"{verdict} (similarity {score:.2f}) Note was: {note}"
            # D. Habits
            if command == "/habit":
                def _habit():
                    result = store.log_habit(args)
                    return (
                        f"Habit '{result['name']}' logged for {result['day']}. "
                        f"Streak: {result['streak']} day(s). 🔥"
                    )

                return self._governed_mission(
                    "habits", f"log habit: {args}", _habit
                )
            if command == "/habits":
                stats = store.habit_stats()
                if not stats:
                    return "No habits yet. Use /habit <name>."
                return "\n".join(
                    f"{h['name']}: {h['total_days']} day(s), "
                    f"streak {h['streak']}, last {h['last']}"
                    for h in stats
                )
            if command in ("/quit", "/exit"):
                return "Session ended. Memory persists in the database."
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
        return "Commands: " + ", ".join(_COMMANDS) + " — anything else is a stimulus."

    def status(self) -> dict:
        memory = self.colony.memory
        return {
            "uptime_seconds": round(self.stats.uptime_seconds, 2),
            "cycles": self.stats.cycles,
            "executed": self.stats.executed,
            "blocked": self.stats.blocked,
            "events_remembered": memory.count(),
            "stimuli_remembered": memory.count_by_type(EventType.STIMULUS_RECEIVED),
        }

    def run_repl(
        self,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> SessionStats:
        """Interactive session loop; injectable I/O keeps it testable."""
        output_fn("EVE colony session — type a stimulus, /help, or /quit.")
        while True:
            try:
                line = input_fn("eve> ")
            except (EOFError, KeyboardInterrupt):
                output_fn(self._command("/quit"))
                break
            reply = self.handle(line)
            if reply:
                output_fn(reply)
            if line.strip().lower() in ("/quit", "/exit"):
                break
        return self.stats

    def close(self) -> None:
        self.missions.close()
        self.colony.close()

    def __enter__(self) -> "ColonyRuntime":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

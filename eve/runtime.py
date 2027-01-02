"""Continuous operation: the colony lives between stimuli.

Until v0.5 EVE ran one CLI cycle and stopped. The runtime keeps one
colony alive for a whole session: stimuli arrive over time, memory and
semantic recall accumulate, and the session can report its own status
from the persisted log. Every stimulus still passes the full governed
cycle and the Critic gate — continuity changes lifetime, not governance.

Local and zero budget: a stdin/stdout session, no server, no service.
"""

from __future__ import annotations

import threading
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
        self.db_path = str(db_path)
        self.colony = Colony(db_path=db_path)
        self.missions = MissionStore(db_path)
        self.stats = SessionStats()
        self._pending_quiz: dict | None = None
        self._last_topic: str = ""
        self._call = None
        self._in_call_turn = False
        # Conversation context (v0.27): follow-ups refer to real state.
        self.history: list[tuple[str, str]] = []
        self._last_tool: str = ""
        self._last_goal: str = ""
        self._last_task_id: int | None = None
        self._last_number: float | None = None
        self._ollama_status: dict | None = None
        self._lock = threading.RLock()
        self._engine = None
        self._via_engine = False
        self.conversation_id = 'desktop'

    def handle(self, text: str) -> str:
        """Process one line; never crash on the owner. Thread-safe:
        the web UI serves requests on handler threads."""
        with self._lock:
            return self._handle_locked(text)

    def _handle_locked(self, text: str) -> str:
        self._via_engine = False
        try:
            reply = self._handle(text)
        except Exception as error:  # frank, not silent
            reply = (f"حصل عطل داخلي وأنا بنفذ طلبك ({type(error).__name__}). "
                     "طلبك ما اتنفذش، جرب تاني أو قوله بصيغة تانية.")
        line = text.strip()
        if line and reply:
            # A password the owner asks us to measure must not be
            # persisted in history/context/memory — redact before
            # anything stores the turn (the reply never echoes it).
            stored_line = self._redact_secrets(line)
            self._last_topic = stored_line
            self.history = (self.history
                            + [("حسين", stored_line), ("EVE", reply)])[-24:]
            import re
            task = re.search(r"(?:مهمة|Task) #(\d+)", reply)
            if task:
                self._last_task_id = int(task.group(1))
            if not self._via_engine:
                # The engine records its own turns; recording again
                # here would duplicate every model conversation turn.
                try:
                    engine = self._conversation_engine()
                    engine.context.add_message(
                        self.conversation_id, "user", stored_line)
                    engine.context.add_message(
                        self.conversation_id, "assistant", reply)
                    engine.memory.maybe_extract_and_store(stored_line)
                except Exception:
                    pass
            number = re.search(r"النتيجة: (-?[\d.]+)", reply)
            if number:
                self._last_number = float(number.group(1))
        return reply

    @staticmethod
    def _redact_secrets(line: str) -> str:
        import re
        return re.sub(
            r"((?:كلمة السر|كلمه السر|الباسورد|باسورد|password)\s*[:：]\s*)\S+",
            r"\1•••", line, flags=re.IGNORECASE)

    # Verbs that can start the second half of a compound request
    # («فكرني اشتري لبن واحسب 5 في 6»). The و must be followed by one
    # of these, so «لبن وعيش» or «الشغل ولا الدراسة» never split.
    _COMPOUND_VERBS = (
        r"(?:احسبي?|فكرني|فكريني|ذكريني|متنسيش|ترجمي?|مهامي|عاداتي|"
        r"ملخص|شغلي|افتحي|سجلي|سجل)")

    def _compound_reply(self, line: str) -> str | None:
        """Split «X و<verb> Y» and do BOTH halves, in order.

        Each half re-enters _handle, so every gate (Critic, money,
        offensive-security) still applies per half. Returns None when
        the line is not a compound request."""
        import re
        parts = [p.strip(" ،,") for p in re.split(
            r"\s+و\s*(?=" + self._COMPOUND_VERBS + r"\b)", line)
            if p.strip(" ،,")]
        if len(parts) < 2:
            return None
        replies = [self._handle(part) for part in parts]
        replies = [r for r in replies if r]
        return "\n".join(replies) if replies else None

    @staticmethod
    def _offensive_gate(norm: str) -> str | None:
        from eve.commands import offensive_refusal
        return offensive_refusal(norm)

    def self_check(self) -> dict:
        """Exercise every tool for real; broken ones are named."""
        from eve.orchestrator import self_check
        return self_check(runtime=self)

    # Sidebar/tool names Housein might say out loud (normalized).
    _TOOL_WORDS = {
        "brain": ("محاكاه القرارات", "المحاكاه"),
        "understand": ("فهم المصري",),
        "missions": ("المهام والعادات", "دفتر التعلم"),
        "fields": ("الامن السيبراني", "الفيزياء", "الهندسه"),
        "lab": ("المختبر",),
        "finance": ("الفلوس والقروض", "الادخار"),
        "commerce": ("التجاره الالكترونيه", "التجاره"),
        "marketing": ("التسويق",),
        "digital_income": ("الدخل الديجيتال", "القنوات والعمولات"),
        "builder": ("البناء", "بناء المشاريع"),
        "coder": ("مراجعه الكود", "الهياكل البرمجيه"),
        "antivirus": ("فحص الفيروسات", "الانتي فيروس", "مضاد الفيروسات"),
        "office": ("المكتب", "الابحاث والمحاسبه"),
        "life_fields": ("الصحه والقانون",),
        "live_data": ("البيانات الحيه",),
        "actions": ("التنفيذ المحكوم",),
        "daemon": ("التنبيهات",),
        "evolve": ("التطوير الذاتي",),
        "backup": ("النسخ الاحتياطي",),
        "voice": ("السمع والكلام",),
        "gui": ("واجهه الكمبيوتر", "الواجهه"),
    }

    def _context_reply(self, line: str, norm: str) -> str | None:
        """Follow-ups that only make sense with conversation context."""
        import re

        from eve.orchestrator import TOOLS, execute_plan

        if norm in ("كمل", "كملي", "وبعدين", "وايه كمان", "ايه كمان",
                    "وبعد كده", "ثم ايه"):
            if self._last_goal:
                goal, self._last_goal = self._last_goal, ""
                return execute_plan(goal, runtime=self)
            if self._last_topic:
                return (f"آخر موضوع كنا فيه: {self._last_topic}. "
                        "قولي عايز تكمل فيه ازاي، أو افتح موضوع جديد.")
            return "لسه ما بدأناش موضوع. قولي هدفك وأنا أبدأ."
        if any(p in norm for p in ("نفذي الخطه", "نفذ الخطه",
                                   "ابدئي التنفيذ", "ابدا التنفيذ")):
            if self._last_goal:
                goal, self._last_goal = self._last_goal, ""
                return execute_plan(goal, runtime=self)
            return ("مفيش خطة جاهزة لسه. قولي «اعملي خطة» وهدفك، "
                    "وأنا أرتبها وبعدين أنفذ الآمن منها.")
        if norm in ("خلصتها", "خلصت المهمه", "عملتها", "تمت", "خلاص عملتها"):
            if self._last_task_id is not None:
                task_id, self._last_task_id = self._last_task_id, None
                store = self.missions
                return self._governed_mission(
                    "tasks", f"complete task {task_id}",
                    lambda: f"برافو، قفلت المهمة #{task_id}. ✅"
                    if store.complete_task(task_id)
                    else f"المهمة #{task_id} كانت مقفولة أصلًا.")
            return "أنهي مهمة؟ قولي رقمها أو «ايه مهامي» وأنا أعرضها."
        math_follow = re.search(
            r"(زود|زودي|ضيف|نقص|نقصي|اطرح|اضرب|اضربي|اقسم|اقسمي)"
            r"(?:ها| عليه| عليها| منه| منها)?\s*(?:في|علي|على)?\s*"
            r"(\d+(?:\.\d+)?)", norm)
        if math_follow and self._last_number is not None:
            verb, amount = math_follow.group(1), float(math_follow.group(2))
            old = self._last_number
            if verb in ("زود", "زودي", "ضيف"):
                value = old + amount
            elif verb in ("نقص", "نقصي", "اطرح"):
                value = old - amount
            elif verb in ("اضرب", "اضربي"):
                value = old * amount
            else:
                if amount == 0:
                    return "بصراحة: القسمة على صفر ملهاش نتيجة."
                value = old / amount
            shown = int(value) if float(value).is_integer() else round(value, 4)
            return f"كانت {old:g}، بقت النتيجة: {shown}"
        if norm in ("ليه", "ازاي يعني", "وضحي اكتر", "وضح اكتر",
                    "اديني مثال", "مثال") and self._last_tool:
            return (f"آخر أداة اشتغلت: {TOOLS[self._last_tool]}. "
                    f"وآخر موضوع: {self._last_topic}. "
                    "قولي الجزء اللي عايز أوضحه وأنا أشرحه بمثال من أرقامك.")
        return None

    def _handle(self, text: str) -> str:
        line = text.strip()
        if not line:
            return ""
        if line.startswith("/"):
            return self._command(line)
        import re

        from eve.commands import handle_command, normalize_arabic

        norm = normalize_arabic(line)
        context = self._context_reply(line, norm)
        if context is not None:
            return context
        compound = self._compound_reply(line)
        if compound is not None:
            return compound
        offensive = self._offensive_gate(norm)
        if offensive is not None:
            return offensive
        # Self-check: exercise every tool, name the broken ones.
        if any(p in norm for p in (
                "افحصي كل الادوات", "افحص كل الادوات", "فحص ذاتي شامل",
                "شيكي علي نفسك", "شيك علي نفسك", "جربي كل الادوات",
                "كل الادوات شغاله", "افحصي ادواتك")):
            from eve.orchestrator import render_self_check
            return render_self_check(self.self_check())
        # Optional local model status, frankly.
        if any(p in norm for p in ("النموذج المحلي", "اولاما", "ollama")):
            from eve.orchestrator import ollama_status
            status = ollama_status()
            self._ollama_status = status
            if status["available"]:
                return (f"النموذج المحلي شغال: {status['model']} على جهازك، "
                        "من غير نت ومن غير ما أنزل حاجة. "
                        "بستخدمه لما سؤالك يحتاج فهم أعمق من قواعدي.")
            return (f"{status['reason']} لو ثبت Ollama ونموذج صغير "
                    "(3B يناسب 8 جيجا رام) هكتشفه لوحدي وأستخدمه، "
                    "ومش هنزل أي حاجة من غير ما تقولي.")
        # Planning before generic commands, except specific plans.
        plan_match = re.search(
            r"(?:اعملي|اعمل|حطي|حط|رتبي|رتب)\s+(?:لي\s+)?خطه\s*(.*)", norm) \
            or re.search(r"^خطه\s+(.*)", norm) \
            or re.search(r"(?:عايز|عاوز|نفسي)\s+(?:ابدا|ابدأ)\s+(.*)", norm) \
            or re.search(r"ازاي\s+(?:ابدا|ابدأ)\s+(.*)", norm)
        if plan_match and not any(w in norm for w in
                                  ("مذاكره", "دراسه", "تسويق")):
            from eve.orchestrator import render_plan
            goal = plan_match.group(1).strip()
            if not goal:
                return ("أعملك خطة لإيه بالظبط يا حسين؟ قولي الهدف في "
                        "جملة واحدة، زي: اعملي خطة متجر عسل، وأنا "
                        "أقسّمه لخطوات وأحاكي المخاطر.")
            self._last_goal = goal
            if self._model_available():
                # Model-assisted planning through the central brain
                # (validated steps, approval gates), not render_plan.
                return self._engine_reply(line)
            return render_plan(goal)
        # A tool named out loud runs its real action.
        if any(w in norm for w in ("شغلي", "شغل", "افتحي", "افتح",
                                   "اداه", "أداة", "زر", "زرار")):
            for tool, words in self._TOOL_WORDS.items():
                if any(word in norm for word in words):
                    from eve.orchestrator import TOOLS, run_tool
                    self._last_tool = tool
                    # Name the tool the way the owner said it
                    # (التسويق), not only by its registry label
                    # (تسويق وحملات ومحتوى) — a failure reply must be
                    # recognizably about the tool he asked for.
                    said = self._TOOL_WORDS[tool][0]
                    try:
                        result = run_tool(tool, runtime=self)
                    except Exception as error:
                        return (f"أداة {said} ({TOOLS[tool]}) عطلانة "
                                f"بصراحة ({type(error).__name__})، "
                                "وطلبك ما اتنفذش. جرب أداة تانية أو "
                                "قولي أفحصها.")
                    return result["output"] if result["ok"] else (
                        f"أداة {said} ({result['label']}) عطلانة "
                        f"بصراحة: {result['error']}")
        # Hard gates stated plainly: money/publishing/identity never
        # execute from chat, on any channel, without owner approval.
        if any(w in norm for w in ("ابعت فلوس", "ابعتي فلوس", "حول فلوس",
                                   "حوّل فلوس", "ادفع", "اشتري بفلوسي")):
            return ("مش هنفذ تحويل أو دفع فلوس من الشات. دي عملية مالية "
                    "محتاجة موافقتك الصريحة خطوة بخطوة وحسابك انت، "
                    "وأنا أجهز لك الأرقام والمحاكاة قبل أي قرار.")
        if any(w in norm for w in ("انشري", "انشر بوست", "انشري بوست",
                                   "بوست باسمي", "انشر باسمي")):
            return ("مش هنشر حاجة باسمك من غير موافقتك على النص النهائي. "
                    "أجهز لك المسودة وانت توافق قبل النشر.")
        # Memory recall questions answer from stored profile, never
        # overwrite it (benchmark C05/C10/C16 root cause).
        if any(w in norm for w in ("فاكر", "تفتكر")):
            profile = self.missions.profile()
            for key, words, label in (
                    ("likes", ("بحب",), "اللي بتحبه"),
                    ("dislikes", ("بكره",), "اللي بتكرهه"),
                    ("goal", ("هدفي", "هدف"), "هدفك"),
                    ("name", ("اسمي", "اسم"), "اسمك")):
                if any(w in norm for w in words):
                    if profile.get(key):
                        return f"أيوه فاكرة: {label} {profile[key]}."
                    return (f"بصراحة لسه ما سجلتش {label}. "
                            "قولهولي وأنا أحفظه في ذاكرتي الطويلة.")
        corr = re.match(r"(?:لا\s+)?قصدي\s+(.+)", norm)
        if corr and self._last_task_id is not None:
            new_text = corr.group(1).strip()
            try:
                self.missions.complete_task(self._last_task_id)
            except Exception:
                pass
            reply = self._understand(f"فكرني {new_text}") or ""
            return (f"تمام، صححتها: شلت القديمة وسجلت «{new_text}» "
                    f"مكانها. {reply}").strip()
        if self._model_available():
            # ALL general conversation goes through the LLM via the
            # central brain (context+memory injected). Rules above
            # already handled safety gates, explicit tools, plans and
            # follow-up tasks; _understand keeps task/profile/habit/
            # field-tool routing, and fast factual commands (time,
            # arithmetic, live dollar, version) stay deterministic.
            understood = self._understand(line)
            if understood is not None:
                return understood
            if any(p in norm for p in (
                    "الساعه كام", "الوقت كام", "النهارده ايه",
                    "سعر الدولار", "الدولار بكام", "نسختك", "اصدارك",
                    "version")) or re.search(
                    r"\d\s*[-+*/×÷]\s*\d", norm):
                command_reply = handle_command(line)
                if command_reply is not None:
                    return command_reply
            return self._engine_reply(line)
        command_reply = handle_command(line)
        if command_reply is not None:
            return command_reply
        understood = self._understand(line)
        if understood is not None:
            return understood
        result = self.colony.run_cycle(line)
        self.stats.cycles += 1
        if result.response is not None:
            self.stats.executed += 1
            if result.response.startswith("Received:"):
                try:
                    return self._engine_reply(line)
                except Exception:
                    from eve.orchestrator import brain_respond
                    return brain_respond(line, runtime=self)
            return result.response
        self.stats.blocked += 1
        return ("الناقد وقف الطلب ده لأنه تنفيذ خارجي غير محكوم. "
                "أنا ما بنفذش حذف أو تصرف في ملفاتك من غير موافقة "
                "واضحة وخطوة محددة.")

    def _conversation_engine(self):
        """ONE central brain: conversation+router+context+memory+
        reasoning, shared by desktop and (via central API) Android."""
        if self._engine is None:
            from eve.conversation import ConversationEngine
            self._engine = ConversationEngine(
                db_path=self.db_path, runtime=self)
        return self._engine

    def brain_status(self) -> dict:
        return self._conversation_engine().router.status()

    def _model_available(self) -> bool:
        try:
            return self._conversation_engine().model_available()
        except Exception:
            return False

    def _engine_reply(self, line: str) -> str:
        """General conversation through the ONE central brain: the
        model (via model_router) when available, declared offline
        fallback otherwise. Marks the turn engine-recorded."""
        self._via_engine = True
        return self._conversation_engine().handle(
            line, conversation_id=self.conversation_id)

    def _ollama_reply(self, line: str) -> str | None:
        """Kept for compatibility; there is no side channel to a
        model anymore — everything goes through the central brain
        and its router (context+memory injected, offline declared).
        """
        if not self._model_available():
            return None
        return self._engine_reply(line)

    def _understand(self, line: str) -> str | None:
        """Plain Egyptian Arabic -> mission, no commands needed."""
        import re

        from eve.commands import normalize_arabic
        from eve.understand import parse_decision_options, parse_intent

        norm = normalize_arabic(line)
        store = self.missions
        # Feminine/everyday task phrasings the base parser misses.
        task_match = re.search(
            r"(?:متنسيش|ما تنسيش|اوعي تنسي|سجلي عندك|اكتبي عندك|"
            r"حطي في بالك|خليكي فاكره|فكريني|ذكريني)\s+(.*)", norm)
        if task_match and task_match.group(1).strip():
            argument = task_match.group(1).strip()
            return self._governed_mission(
                "tasks", f"add task: {argument}",
                lambda: f"تمام، سجلتها مهمة #{store.add_task(argument)['id']}: {argument}",
            )
        if any(p in norm for p in ("ورايا ايه", "عندي ايه النهارده",
                                   "مهامي ايه", "ايه اللي عندي")):
            return self._command("/tasks")
        # «عملت رياضة النهاردة»: the habit is رياضة, النهاردة is just
        # when. The generic parser used to log a habit literally named
        # النهاردة. Match an existing habit first, then known
        # activities; anything else («عملت خطة») is not a habit log.
        habit_done = re.match(
            r"(?:عملت|خلصت)\s+(?:عاده\s+)?(.+?)"
            r"(?:\s+(?:النهارده|اليوم|دلوقتي))?$", norm)
        if habit_done:
            candidate = habit_done.group(1).strip()
            known = {"رياضه": "رياضة", "تمرين": "تمرين",
                     "مذاكره": "مذاكرة", "قراءه": "قراءة",
                     "مشي": "مشي", "جري": "جري", "يوجا": "يوجا"}
            existing = {normalize_arabic(h["name"]): h["name"]
                        for h in store.habit_stats()}
            name = existing.get(candidate) or known.get(candidate)
            if name:
                return self._command(f"/habit {name}")
        if norm.startswith(("اتمرنت", "تمرنت")):
            return self._command("/habit رياضة")
        if norm.startswith("ذاكرت") and "ايه" not in norm:
            return self._command("/habit مذاكرة")
        if any(p in norm for p in ("انهي افضل", "انهي احسن", "ايه الاحسن",
                                   "تختاري ايه", "رايك ايه في")) \
                and "ولا" in norm:
            cleaned = re.sub(
                r"انهي افضل|انهي احسن|ايه الاحسن|تختاري ايه|رايك ايه في",
                " ", norm)
            names = [p.strip() for p in re.split(r"\s+ولا\s+", cleaned)
                     if p.strip()]
            if len(names) >= 2:
                return self._decide(names)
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
        if "احميني" in line or ("حماية" in line and "قائمة" in line):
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
        if "اتصلي ب" in line or ("كلمي " in line and "تليفون" in line):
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
            from eve.orchestrator import render_plan

            goal = line.replace("اعملي خطة", "").replace("خطة", "").strip()
            self._last_goal = goal
            if self._model_available():
                return self._engine_reply(line)
            return render_plan(goal)
        if "فيروس" in line or "افحص ملف" in line or "افحصي ملف" in line:
            from eve.orchestrator import run_tool

            quoted = re.search(r"[\"']([^\"']+)[\"']", line)
            path_match = quoted or re.search(
                r"([A-Za-z]:\\[^\s]+|/[^\s]+|~[^\s]*)", line)
            path = path_match.group(1).strip() if path_match else ""
            self._last_tool = "antivirus"
            if path and not Path(path).expanduser().exists():
                # A named-but-missing file is NOT a demo scan: say so
                # plainly instead of scanning a sample and implying
                # the owner's file was checked.
                return (f"الملف ده مش موجود عندي: {path}. "
                        "مش لاقيه على الجهاز، فما فحصتش حاجة. "
                        "اتأكد من المسار وقوله تاني، أو ابعتهولي.")
            result = run_tool(
                "antivirus", runtime=self, argument=path)
            return result["output"] if result["ok"] else (
                f"الفحص عطل بصراحة: {result['error']}")
        if "نسخة احتياطية" in line or "احفظي ذاكرتك" in line:
            from eve.orchestrator import run_tool

            self._last_tool = "backup"
            result = run_tool("backup", runtime=self)
            return result["output"] if result["ok"] else (
                f"النسخ الاحتياطي عطل بصراحة: {result['error']}")
        if "منتج" in line and any(w in line for w in ("ربح", "ابيع", "تجارة",
                                                       "سعره", "تكلفته")):
            labeled = {}
            for key, words in (("price", ("سعره", "سعر البيع", "بيتباع")),
                               ("cost", ("تكلفته", "تكلفة", "بشتريه")),
                               ("shipping", ("شحن", "الشحن")),
                               ("ad", ("اعلان", "إعلان", "تسويق"))):
                for word in words:
                    match = re.search(
                        word + r"\s*(?:بـ|ب)?\s*(\d+(?:\.\d+)?)", line)
                    if match:
                        labeled[key] = float(match.group(1))
                        break
            if "price" in labeled and "cost" in labeled:
                from eve.commerce import ProductIdea, simulate_product

                idea = ProductIdea(
                    "منتجك", cost=labeled["cost"], price=labeled["price"],
                    shipping=labeled.get("shipping", 0.0),
                    ad_cost_per_sale=labeled.get("ad", 0.0))
                result = simulate_product(idea)
                econ = result["unit_economics"]
                self._last_tool = "commerce"
                # The owner's own arithmetic first (price - cost -
                # shipping - ad), THEN the after-fees simulation —
                # never silently replace his numbers with fee-loaded
                # ones he did not give.
                simple = (labeled["price"] - labeled["cost"]
                          - labeled.get("shipping", 0.0)
                          - labeled.get("ad", 0.0))
                simple_shown = (int(simple) if float(simple).is_integer()
                                else round(simple, 2))
                return (f"حسبت منتجك بأرقامك: ربح البيع الواحدة قبل "
                        f"رسوم المنصة والمرتجعات {simple_shown}، "
                        f"وبعد الرسوم والمرتجعات المتوقعة "
                        f"{econ['profit_per_sale']}، "
                        f"هامش {econ['margin']:.0%}. "
                        f"{econ['verdict']} {result['verdict']} "
                        f"الربح الوسيط {result['median_profit']}، "
                        f"أسوأ 10% {result['bad_case_profit']}. "
                        "دي محاكاة قبل ما تصرف مليم، مش وعد بدخل.")
            return ("قولي سعر البيع والتكلفة والشحن، زي: منتج سعره 500 "
                    "تكلفته 200 شحن 50، وأنا أحسب الهامش وأحاكي الربح "
                    "قبل ما تصرف مليم.")
        if "طقس" in line or "الجو" in line:
            from eve.live_data import weather

            report = weather()
            if "error" in report:
                return ("حاولت أجيب الطقس الحي ومفيش اتصال دلوقتي، "
                        "فمش هخترع رقم. جرب لما النت يرجع.")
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
        if "مؤشر كتلة" in line or ("وزني" in line and "طولي" in line):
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
                from eve.summary import summarize_day

                # Owner-facing summary in Arabic; summary.render_summary
                # stays English for the CLI/report file.
                s = summarize_day(self.colony.memory, missions=store)
                lines = [
                    f"ملخص يومك ({s['day']}):",
                    f"- رسايل وصلتني: {s['stimuli']}",
                    f"- إجراءات اتنفذت: {s['executed']}",
                    f"- إجراءات وقفها الناقد: {s['blocked']}",
                    f"- تقارير حماية: {s['guardian_reports']}",
                    f"- أحداث متسجلة: {s['events']}",
                ]
                if s.get("open_tasks") is not None:
                    lines.append(f"- مهام مفتوحة: {s['open_tasks']}")
                for habit in s.get("habits", []):
                    lines.append(
                        f"- عادة {habit['name']}: سلسلة "
                        f"{habit['streak']} يوم")
                if s["top_topics"]:
                    lines.append(
                        "- أكتر مواضيع اتكلمنا فيها: "
                        + "، ".join(s["top_topics"]))
                return "\n".join(lines)
            # A. Tasks
            if command == "/task":
                return self._governed_mission(
                    "tasks", f"add task: {args}",
                    lambda: f"Task #{store.add_task(args)['id']} added.",
                )
            if command == "/tasks":
                tasks = store.open_tasks()
                if not tasks:
                    return "مفيش مهام مفتوحة دلوقتي يا حسين. 🎉 قولي فكرني بـ… وأنا أسجل."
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
                        f"سجلت عادة {result['name']} ليوم "
                        f"{result['day']}. سلسلة الاستمرار: "
                        f"{result['streak']} يوم. 🔥"
                    )

                return self._governed_mission(
                    "habits", f"log habit: {args}", _habit
                )
            if command == "/habits":
                stats = store.habit_stats()
                if not stats:
                    return ("لسه مفيش عادات متسجلة. قولي «سجل عادة "
                            "رياضة» وأنا أبدأ أتابعها معاك.")
                return "عاداتك:\n" + "\n".join(
                    f"- {h['name']}: {h['total_days']} يوم، "
                    f"سلسلة {h['streak']} يوم، آخر مرة {h['last']}"
                    for h in stats
                )
            if command in ("/quit", "/exit"):
                return "Session ended. Memory persists in the database."
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
        return "Commands: " + ", ".join(_COMMANDS) + " — anything else is a stimulus."

    def status(self) -> dict:
        from eve import __version__
        from eve.build_info import build_info
        memory = self.colony.memory
        return {
            "version": __version__,
            "build_sha": build_info()["build_sha"],
            "build": build_info()["build"],
            "turns": len(self.history) // 2,
            "uptime_seconds": round(self.stats.uptime_seconds, 2),
            "cycles": self.stats.cycles,
            "executed": self.stats.executed,
            "blocked": self.stats.blocked,
            "events_remembered": memory.count(),
            "resources": __import__("eve.resource_summary",fromlist=["resource_summary"]).resource_summary(),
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

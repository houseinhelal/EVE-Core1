"""ConversationEngine: EVE's one central brain in conversation.

Ties ModelRouter + ContextManager + MemorySystem + ReasoningEngine +
tool selection into a single turn pipeline, usable identically by
desktop and Android (the coordinator wires transports; this module is
transport-free). Speech-act classification and reference resolution
are transparent rules over normalized Egyptian Arabic + real context
state — declared, not pretend semantics. Ordinary chat goes to the
local model when one is really available; otherwise the offline brain
answers from memory/context/tools and the result dict declares
``mode: "offline"``. Ambiguity earns exactly one clarifying question
that names the ambiguous part — never a repeated generic template.
"""

from __future__ import annotations

import re

from eve.commands import normalize_arabic
from eve.context_manager import ContextManager
from eve.memory_system import MemorySystem
from eve.model_router import ModelRouter
from eve.reasoning import ReasoningEngine, Step, TaskPlan

_FOLLOW_UPS = {
    "كمل": "continue", "كملي": "continue", "وبعدين": "continue",
    "ايه كمان": "continue", "وايه كمان": "continue",
    "ليه": "why", "ليه كده": "why", "ازاي": "why",
    "اعمل كده": "do_it", "اعملي كده": "do_it", "نفذ كده": "do_it",
    "غير دي": "change", "غير ده": "change", "بدل دي": "change",
}
_CANCEL = ("وقف", "وقفي", "الغي", "إلغي", "بلاش", "خلاص وقف", "استنى وقف")
_APPROVAL = ("موافق", "تمام موافق", "ايوه موافق", "ماشي موافق", "اوكي")
_GREETINGS = ("ازيك", "ازيك يا ايف", "اهلا", "أهلا", "سلام", "السلام عليكم",
              "صباح الخير", "مساء الخير", "هاي", "hello", "hi")
_QUESTION_STARTS = ("ايه", "إيه", "ليه", "ازاي", "إزاي", "امتى", "فين",
                    "مين", "كام", "هل", "انهي", "أنهي", "ايه هي", "ما هي")
_REQUEST_VERBS = ("اعمل", "اعملي", "ابني", "ابنيلي", "اكتب", "اكتبي",
                  "احسب", "احسبي", "شغل", "شغلي", "هات", "هاتي", "دور",
                  "خطط", "نفذ", "نفذي", "جهز", "حضر", "راجع", "افحص",
                  "ساعدني", "عايز", "محتاج", "ابدا", "ابدأ")
_CORRECTION = ("اصلاح", "إصلاح", "صلح", "صلحي", "غلط", "مش كده", "قصدي",
               "الصح", "تصحيح", "عدل", "عدلي")
_OBJECTION = ("مش موافق", "لا مش عايز", "مش عايز كده", "اعترض",
              "مش مقتنع", "لا بلاش كده")
_VAGUE = ("اعملها", "اعمل حاجه", "اعمل حاجة", "خلصها", "ظبطها", "دي",
          "ده", "كده")

_TOPIC_TOOLS = {
    "تسويق الكتروني": "marketing", "تسويق إلكتروني": "marketing",
    "تسويق": "marketing", "تجاره الكترونيه": "commerce",
    "تجارة إلكترونية": "commerce", "تجاره": "commerce",
    "دخل ديجيتال": "digital_income", "قناه يوتيوب": "digital_income",
    "فلوس": "finance", "ميزانيه": "finance", "برمجه": "coder",
    "امن سيبراني": "fields", "أمن سيبراني": "fields",
}
_TOOL_KEYWORDS = {
    "marketing": ("تسويق", "اعلان", "إعلان", "حمله", "حملة", "عملاء"),
    "commerce": ("منتج", "متجر", "ابيع", "دروب", "عموله", "عمولة", "زبون"),
    "digital_income": ("قناه", "قناة", "يوتيوب", "تيك توك", "افلييت"),
    "finance": ("فلوس", "قرض", "ادخار", "ميزانيه", "ميزانية", "دين"),
    "builder": ("ابني برنامج", "ابني موقع", "ابني تطبيق", "مشروع برمجي"),
    "coder": ("كود", "برمجه", "برمجة", "بايثون"),
    "fields": ("حمايه", "حماية", "هاكر", "فيزياء", "هندسه", "هندسة"),
    "antivirus": ("فيروس", "ملف مشبوه"),
    "office": ("بحث", "ملفات", "حسابات", "محاسبه", "محاسبة"),
    "life_fields": ("صحه", "صحة", "وزن", "عقد", "مذاكره", "مذاكرة"),
    "missions": ("مهمه", "مهمة", "عاده", "عادة", "فكرني"),
    "brain": ("قرار", "اختار", "محاكاه", "محاكاة", "مخاطر"),
    "live_data": ("طقس", "سعر الدولار", "دولار"),
}
_SYSTEM_PROMPT = (
    "انت EVE، مساعد حسين، بتتكلمي مصري بسيط وصريح من غير مجاملة. "
    "ما توعديش بدخل أو ربح، وما تنفذيش فلوس أو نشر أو حذف من غير موافقته. "
    "لو مش متأكدة قولي كده. رد قصير وعملي، وارجعي لسياق كلامنا وذاكرتك.")


def classify_speech_act(text: str, has_context: bool = False) -> dict:
    """{act, follow_up} — transparent rules, context-aware for the
    short follow-ups that only mean something after a previous turn."""
    norm = normalize_arabic(text)
    if not norm:
        return {"act": "unknown", "follow_up": None}
    if norm in _FOLLOW_UPS:
        return {"act": "follow_up", "follow_up": _FOLLOW_UPS[norm]}
    if norm in _CANCEL or norm.startswith(("وقف ", "الغي ")):
        return {"act": "cancel", "follow_up": None}
    if any(norm == normalize_arabic(w) or norm.startswith(
            normalize_arabic(w) + " ") for w in _OBJECTION):
        return {"act": "objection", "follow_up": None}
    if norm in _APPROVAL:
        return {"act": "approval", "follow_up": None}
    if norm in [normalize_arabic(g) for g in _GREETINGS]:
        return {"act": "greeting", "follow_up": None}
    if re.search(r"(الهدف هو|هدفي)\s+\S+", norm):
        return {"act": "goal_statement", "follow_up": None}
    if any(normalize_arabic(w) in norm for w in _CORRECTION):
        return {"act": "correction", "follow_up": None}
    if norm in _VAGUE:
        return {"act": "clarification_needed", "follow_up": None}
    if "؟" in text or "?" in text or norm.split()[0] in [
            normalize_arabic(w) for w in _QUESTION_STARTS]:
        return {"act": "question", "follow_up": None}
    if any(norm.startswith(normalize_arabic(v)) for v in _REQUEST_VERBS):
        return {"act": "request", "follow_up": None}
    if len(norm.split()) <= 3:
        return {"act": "topic" if has_context or norm in
                [normalize_arabic(t) for t in _TOPIC_TOOLS]
                else "statement", "follow_up": None}
    return {"act": "statement", "follow_up": None}


def select_tools(text: str, limit: int = 2) -> list[str]:
    norm = normalize_arabic(text)
    return [tool for tool, words in _TOOL_KEYWORDS.items()
            if any(normalize_arabic(w) in norm for w in words)][:limit]


class ConversationEngine:
    """One brain, any transport. ``tool_runner(tool, argument)`` must
    return orchestrator.run_tool's dict shape; default uses it lazily
    (with ``runtime`` if the coordinator passes one)."""

    def __init__(self, db_path: str = ":memory:", router=None,
                 context=None, memory=None, reasoning=None,
                 tool_runner=None, runtime=None) -> None:
        self.router = router or ModelRouter()
        self.context = context or ContextManager(db_path)
        self.memory = memory or MemorySystem(
            db_path, embedder=self.router.embedder())
        self.reasoning = reasoning or ReasoningEngine(router=self.router)
        self.runtime = runtime
        self._tool_runner = tool_runner

    # -- plumbing ---------------------------------------------------------
    def _run_tool(self, tool: str, argument: str) -> dict:
        if self._tool_runner is not None:
            return self._tool_runner(tool, argument)
        from eve.orchestrator import run_tool
        return run_tool(tool, runtime=self.runtime, argument=argument)

    @staticmethod
    def _plan_from_dict(data: dict) -> TaskPlan:
        steps = [Step(id=s["id"], action=s["action"], tool=s["tool"],
                      depends_on=list(s.get("depends_on", [])),
                      needs_approval=bool(s.get("needs_approval")),
                      status=s.get("status", "pending"),
                      result=s.get("result", ""),
                      attempts=int(s.get("attempts", 0)))
                 for s in data["steps"]]
        plan = TaskPlan(goal=data["goal"], steps=steps,
                        source=data.get("source", "deterministic-offline"))
        plan.transitions = list(data.get("transitions", ["plan"]))
        plan.replans = int(data.get("replans", 0))
        return plan

    def _execute_pending(self, cid: str, pending: dict,
                         approved: bool) -> tuple[str, dict]:
        plan = self._plan_from_dict(pending["plan"])
        report = self.reasoning.execute(plan, approved=approved)
        if report["state"] == "awaiting_approval":
            self.context.set_slot(cid, "pending",
                                  {"type": "approval",
                                   "goal": plan.goal, "plan": report})
        else:
            self.context.clear_slot(cid, "pending")
        for step in report["steps"]:
            if step["status"] == "done" and step["result"]:
                self.context.add_tool_result(
                    cid, step["tool"], step["result"], ok=True)
        return ReasoningEngine.render(report), report

    def _model_reply(self, cid: str, text: str, ctx: dict) -> str | None:
        if self.router.status().get("mode") != "model":
            return None
        facts = self.memory.recall(text, limit=4, session_id=cid)
        memory_text = "\n".join(f"- {f['text']}" for f in facts)
        system = _SYSTEM_PROMPT
        if ctx["summary"]:
            system += f"\nملخص كلامنا اللي فات: {ctx['summary']}"
        if ctx["goal"]:
            system += f"\nهدف حسين الحالي: {ctx['goal']}"
        if memory_text:
            system += f"\nمن ذاكرتي عنه:\n{memory_text}"
        messages = [{"role": "system", "content": system}]
        messages += ctx["messages"][-8:]
        messages.append({"role": "user", "content": text})
        result = self.router.chat(messages, task="chat")
        if result.get("mode") == "model" and result.get("ok"):
            return result["text"]
        return None

    # -- main turn ------------------------------------------------------------
    def respond(self, text: str,
                conversation_id: str = "default") -> dict:
        cid = self.context.ensure_conversation(conversation_id)
        text = str(text).strip()
        ctx = self.context.build_context(cid, query=text)
        # Only an explicitly set topic counts as a referent — the last
        # user message alone must not invent one («بطاطس» after a
        # clarifying question is still ambiguous).
        topic = str(self.context.get_slot(cid, "topic", "") or "")
        goal = ctx["goal"]
        pending = ctx["pending"] if isinstance(ctx["pending"], dict) \
            else None
        classified = classify_speech_act(
            text, has_context=bool(topic or goal or pending))
        act, follow = classified["act"], classified["follow_up"]
        norm = normalize_arabic(text)
        tools_used: list[str] = []
        plan_report = None
        clarifying = None
        reason = ""

        # Explicit facts/preferences/decisions only — never raw chat.
        stored = self.memory.maybe_extract_and_store(text)
        if act == "goal_statement":
            match = re.search(r"(?:الهدف هو|هدفي)\s+(.+)", norm)
            goal = match.group(1).strip() if match else text
            self.context.set_goal(cid, goal)

        if not text:
            reply = "سمعتك بس الرسالة فاضية. قولي عايز إيه وأنا أبدأ."
            act = "unknown"
        elif act == "cancel":
            self.context.clear_slot(cid, "pending")
            reply = ("تمام، وقفت ومسحت اللي كان مستني موافقتك. "
                     "مش هنفذ حاجة. قولي نبدأ منين لما تحب.")
            reason = "إلغاء صريح منك"
        elif act == "objection":
            self.context.clear_slot(cid, "pending")
            reply = (f"تمام، اعتراضك وصل ووقفت اللي كنت هعمله"
                     + (f" في «{topic}»" if topic else "")
                     + ". قولي الاتجاه اللي يناسبك وأنا أمشي عليه.")
            reason = "اعتراضك على الاتجاه"
        elif act == "greeting":
            profile = self.memory.profile()
            name = ""
            if profile.get("name"):
                found = re.search(r"اسمي\s+(.+)",
                                  normalize_arabic(profile["name"]))
                name = f" يا {found.group(1)}" if found else ""
            reply = f"أهلًا{name}، أنا صاحية وشغالة."
            if goal:
                reply += f" آخر هدف كنا شغالين عليه: {goal}. أكمل فيه ولا نبدأ حاجة جديدة؟"
            elif topic:
                reply += f" آخر موضوع كان «{topic}». نكمل فيه؟"
            else:
                reply += " قولي هدفك النهاردة وأنا أقسّمه لخطوات وأنفذ الآمن منها."
            reason = "تحية + استرجاع آخر سياق"
        elif act == "approval":
            if pending and pending.get("type") in ("approval", "proposal"):
                reply, plan_report = self._execute_pending(
                    cid, pending, approved=True)
                reply = "موافقتك وصلت، نفذت:\n" + reply
                reason = "موافقة على خطة مستنية"
            elif topic:
                plan = self.reasoning.decompose(topic)
                self.context.set_slot(cid, "pending", {
                    "type": "proposal", "goal": topic,
                    "plan": plan.to_dict()})
                reply = ("تمام، موافقتك وصلت. دي خطتي لموضوعنا "
                         f"«{topic}»:\n" + ReasoningEngine.render(plan)
                         + "\nقولي «اعمل كده» وأنا أنفذ الخطوات الآمنة.")
                reason = "موافقة من غير خطة مستنية، فعرضت خطة الموضوع"
            else:
                clarifying = ("موافق على إيه بالظبط؟ لسه مفيش خطة أو "
                              "موضوع مفتوح بينا. قولي الهدف وأنا أجهز خطته.")
                reply = clarifying
                reason = "موافقة من غير مرجع"
        elif act == "follow_up" and follow == "why":
            last = self.context.last_message(cid, role="assistant")
            last_reason = self.context.get_slot(cid, "last_reason", "")
            if last:
                reply = (f"لأن {last_reason}. " if last_reason else "")
                reply += (f"آخر رد مني كان: «{last['content'][:220]}». "
                          "لو شايف الاتجاه غلط قولي أغيّر إيه وأنا أعدّل.")
            else:
                clarifying = "ليه إيه بالظبط؟ لسه ما قلتش حاجة أشرح سببها."
                reply = clarifying
            reason = "سؤال عن سبب آخر رد"
        elif act == "follow_up" and follow in ("continue", "do_it"):
            if pending and pending.get("plan"):
                reply, plan_report = self._execute_pending(
                    cid, pending, approved=(follow == "do_it"))
                reason = "متابعة/تنفيذ الخطة المستنية"
            elif goal or topic:
                target = goal or topic
                plan = self.reasoning.decompose(target)
                self.context.set_slot(cid, "pending", {
                    "type": "proposal", "goal": target,
                    "plan": plan.to_dict()})
                reply = (f"نكمل في «{target}». دي الخطوات:\n"
                         + ReasoningEngine.render(plan)
                         + "\nقولي «اعمل كده» وأنا أنفذ الآمن منها.")
                reason = "متابعة آخر هدف/موضوع"
            else:
                clarifying = ("أكمل في إيه؟ لسه ما بدأناش موضوع. "
                              "قولي الهدف بكلمتين وأنا أبدأ فورًا.")
                reply = clarifying
                reason = "متابعة من غير سياق"
        elif act == "correction" or (act == "follow_up"
                                     and follow == "change"):
            replacement = re.search(
                r"(?:قصدي|الصح(?:\s+ان|\s+إن)?|غير دي ب|بدل دي ب)\s+(.+)",
                norm)
            if replacement:
                new_text = replacement.group(1).strip()
                stored += [self.memory.correct(
                    new_text, subject="goal" if goal else None,
                    kind="goal" if goal else "fact")] \
                    if goal else []
                if goal:
                    self.context.set_goal(cid, new_text)
                reply = (f"اتصلحت. الجديد: «{new_text}»"
                         + (f"، وده بقى الهدف بدل «{goal}»." if goal
                            else ". سجلتها وهنمشي عليها."))
                reason = "تصحيح صريح منك، الجديد يلغي القديم"
            elif topic or goal:
                target = goal or topic
                clarifying = (f"أصلّح/أغيّر إيه بالظبط في «{target}»؟ "
                              "قولي الجزء الغلط والصح بتاعه، وأنا أعدّله فورًا.")
                reply = clarifying
                reason = "طلب إصلاح من غير تحديد الجزء"
            else:
                clarifying = ("أصلّح إيه؟ مفيش موضوع مفتوح بينا لسه. "
                              "قولي الحاجة الغلط فين وأنا أصلحها.")
                reply = clarifying
                reason = "إصلاح من غير مرجع"
        elif act == "goal_statement":
            self.context.set_topic(cid, text)
            plan = self.reasoning.decompose(f"تحقيق هدف: {goal}")
            self.context.set_slot(cid, "pending", {
                "type": "proposal", "goal": goal, "plan": plan.to_dict()})
            reply = (f"سجلت هدفك: {goal}. بصراحة ده هدف مش خطة، "
                     "والربح مش مضمون لأي حد — اللي أقدر أعمله محاكاة "
                     "وخطوات حقيقية من غير وعود.\n"
                     + ReasoningEngine.render(plan)
                     + "\nأول سؤال واحد: هنبيع/نقدم إيه بالظبط؟ "
                       "منتج أو خدمة واحدة نبدأ بيها.")
            self.context.set_slot(cid, "pending_question",
                                  {"about": "product", "goal": goal})
            reason = "هدف صريح اتسجل واتحول لخطة"
        elif "مهامك" in norm or "ادواتك" in norm or "أدواتك" in text:
            try:
                from eve.orchestrator import TOOLS
                labels = list(TOOLS.values())
            except Exception:
                labels = ["تسويق وحملات", "تجارة إلكترونية", "بناء مشاريع",
                          "مهام وعادات", "فحص ملفات مشبوهة"]
            reply = ("مهامي: أفهمك بالمصري، أخطط، أشغّل أدواتي، وأقف عند "
                     "الفلوس والنشر والحذف لحد موافقتك.\nأدواتي: "
                     + "، ".join(labels) + ".")
            if ctx["open_tasks"]:
                reply += "\nمهامك المفتوحة عندي: " + "؛ ".join(
                    str(t) for t in ctx["open_tasks"])
            reason = "سؤال عن المهام والأدوات"
        elif act == "clarification_needed":
            if topic:
                clarifying = (f"قصدك أعمل إيه بالظبط في «{topic}»: "
                              "أكمل الخطة، أغيّرها، ولا أشرحها؟")
            else:
                clarifying = (f"«{text}» قصدك بيها إيه؟ مفيش موضوع "
                              "مفتوح أرجع له. قولي الهدف وأنا أنفذ.")
            reply = clarifying
            reason = "إشارة غامضة من غير مرجع واضح"
        elif (pending_q := self.context.get_slot(cid, "pending_question")) \
                and act in ("topic", "statement") \
                and len(norm.split()) <= 6:
            self.context.clear_slot(cid, "pending_question")
            product = text
            target = (f"بيع منتج {product} بمتجر وتسويق الكتروني "
                      f"عشان هدف: {pending_q.get('goal', goal)}")
            self.context.set_topic(cid, product)
            plan = self.reasoning.decompose(target)
            self.context.set_slot(cid, "pending", {
                "type": "proposal", "goal": target,
                "plan": plan.to_dict()})
            reply = (f"تمام، نبدأ بـ«{product}» عشان هدفك "
                     f"«{pending_q.get('goal', goal)}»:\n"
                     + ReasoningEngine.render(plan)
                     + "\nقولي «اعمل كده» وأنا أشغّل خطوات المحاكاة والتسويق.")
            reason = "إجابة على سؤالي عن المنتج"
        elif act == "topic" or (len(norm.split()) <= 3
                                and norm in [normalize_arabic(t)
                                             for t in _TOPIC_TOOLS]):
            tool = next((t for phrase, t in _TOPIC_TOOLS.items()
                         if normalize_arabic(phrase) == norm), None)
            self.context.set_topic(cid, text)
            if tool:
                result = self._run_tool(tool, text)
                tools_used.append(tool)
                self.context.add_tool_result(
                    cid, tool, result.get("output", ""),
                    ok=bool(result.get("ok")))
                body = (result.get("output") or result.get("error")
                        or "")[:1200]
                reply = (f"تمام، موضوعنا «{text}». شغلت أداة "
                         f"{result.get('label', tool)}:\n{body}\n"
                         "قولي المنتج أو الخدمة والميزانية، وأنا أعملك "
                         "خطة محددة بدل الكلام العام.")
            else:
                reply = (f"تمام، موضوعنا بقى «{text}». "
                         + (f"وده مربوط بهدفك: {goal}. " if goal else "")
                         + "قولي عايز توصّل لإيه فيه، وأنا أقسّمه لخطوات.")
            reason = "موضوع قصير اتفتح واتربط بالسياق"
        elif act == "request" and ("خطه" in norm or "خطة" in text
                                   or "خطط" in norm):
            target = re.sub(r".*?(?:خطه|خطة)\s*", "", norm).strip() \
                or goal or topic or text
            plan = self.reasoning.decompose(target)
            self.context.set_topic(cid, target)
            self.context.set_slot(cid, "pending", {
                "type": "proposal", "goal": target,
                "plan": plan.to_dict()})
            reply = ReasoningEngine.render(plan) + \
                "\nقولي «اعمل كده» وأنا أنفذ الآمن وأقف عند موافقتك."
            reason = "طلب خطة صريح"
        elif act in ("request", "question") and select_tools(text):
            parts = []
            for tool in select_tools(text):
                result = self._run_tool(tool, text)
                tools_used.append(tool)
                self.context.add_tool_result(
                    cid, tool, result.get("output", ""),
                    ok=bool(result.get("ok")))
                body = (result.get("output") or "")[:1200] \
                    if result.get("ok") else \
                    f"عطلانة بصراحة: {result.get('error')}"
                parts.append(f"[{result.get('label', tool)}]\n{body}")
            self.context.set_topic(cid, text)
            reply = ("شغلت أدواتي على طلبك:\n\n" + "\n\n".join(parts)
                     + "\nقولي أكمل في أنهي اتجاه، وأنا أنفذ خطوة بخطوة.")
            reason = "طلب مربوط بأداة حقيقية"
        elif act == "question" and any(
                w in norm for w in ("فاكر", "هدفي ايه", "ايه هدفي",
                                    "قلت لك ايه", "تعرف عني")):
            facts = self.memory.recall(text, limit=5, session_id=cid)
            profile = self.memory.profile()
            if profile or facts:
                lines = [f"- {v}" for v in profile.values()]
                lines += [f"- {f['text']}" for f in facts
                          if f["text"] not in profile.values()]
                reply = "اللي مسجل عندي عنك بجد:\n" + "\n".join(lines[:6])
            else:
                reply = ("بصراحة لسه ما سجلتش عنك حاجة. قولي هدفك أو "
                         "«افتكر إن…» وأنا أسجلها وأفتكرها بعدين.")
            reason = "استرجاع من الذاكرة المسجلة"
        else:
            # Ordinary chat: local model when really available, else
            # the honest offline brain over memory/context.
            model_reply = self._model_reply(cid, text, ctx)
            if model_reply:
                reply = model_reply
                reason = "رد النموذج المحلي"
            else:
                facts = self.memory.recall(text, limit=3, session_id=cid)
                relevant = self.context.relevant_history(cid, text,
                                                         limit=2)
                if facts:
                    reply = ("من اللي مسجل عندي: "
                             + "؛ ".join(f["text"] for f in facts)
                             + ". تحب نبني على ده إزاي؟")
                elif relevant and relevant[0]["score"] > 0.25:
                    reply = (f"ده بيرجع لكلامنا عن "
                             f"«{relevant[0]['content'][:120]}». "
                             "أكمل من هناك ولا قصدك حاجة تانية؟")
                elif len(norm.split()) <= 2:
                    clarifying = (f"قصدك إيه بـ«{text}»؟ لو ده موضوع "
                                  "جديد قولي هدفك منه، ولو تكملة للي "
                                  "فات قولي «كمل».")
                    reply = clarifying
                else:
                    reply = (f"سمعتك: «{text}». أنا شغالة من غير نموذج "
                             "لغوي دلوقتي، فبرد من سياقنا وذاكرتي "
                             "وأدواتي. قولي الهدف اللي عايز توصله من "
                             "ده، وأنا أقسّمه لخطوات وأشغّل الأداة "
                             "المناسبة.")
                reason = "محادثة عادية بالمخ المحلي الأوفلاين"

        # Only a reply actually generated by the model is mode=model;
        # tool/rule replies are deterministic even if a model exists.
        mode = "model" if reason == "رد النموذج المحلي" else "offline"
        self.context.record_turn(cid, text, reply)
        self.context.set_slot(cid, "last_reason", reason)
        return {"reply": reply, "mode": mode, "act": act,
                "follow_up": follow, "conversation_id": cid,
                "tools_used": tools_used, "plan": plan_report,
                "clarifying_question": clarifying,
                "stored_memory": [s["id"] for s in stored],
                "topic": self.context.topic(cid),
                "goal": self.context.goal(cid), "reason": reason}

    def handle(self, text: str, conversation_id: str = "default") -> str:
        """Coordinator convenience: reply text only."""
        return self.respond(text, conversation_id)["reply"]

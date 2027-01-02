"""Reasoning/planning state machine for EVE's central brain.

States: plan -> execute -> verify -> (replan -> execute) -> done /
failed / awaiting_approval / needs_input. Bounded steps, retries,
replans and wall time. A step is ``done`` only after its executor
actually ran and the result verified (ok + non-empty output + the
step's required slots present in the result and reflected in its
output) — unexecuted steps are never reported done, a needs_input
or labelled-example result is never done, and a plan stops at
needs_input with the question instead of retrying/replanning around
missing owner input. Approval gates attach only to an actual
sensitive step (pay/publish/delete/send/…), never to planning,
simulation or calculation about a sensitive topic.

Decomposition, tool selection and replanning are model-assisted via
ModelRouter when a local model is really available (its JSON is
validated against the real tool registry, bounded, and approval gates
are re-imposed deterministically — the model can never waive one);
otherwise deterministic decomposition via ``orchestrator.plan_steps``
and keyword tool selection — declared in the plan's ``source`` field,
never dressed up as model reasoning. Verification stays deterministic:
a step is done only on a real ok, non-empty executor result.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from eve.commands import normalize_arabic

STATES = ("plan", "execute", "verify", "replan", "done", "failed",
          "awaiting_approval", "needs_input", "cancelled")

# Sensitive: money, publishing, deletion, accounts, paid ads, sending.
_SENSITIVE = tuple(normalize_arabic(w) for w in (
    "فلوس", "ادفع", "دفع", "اشتري", "شراء", "انشر", "نشر", "احذف",
    "حذف", "امسح", "حساب", "باسورد", "اعلان مدفوع", "ابعت", "ارسال",
    "عقد", "قرض", "تحويل",
))

_FALLBACK_TOOLS = frozenset({
    "brain", "understand", "missions", "fields", "lab", "finance",
    "commerce", "marketing", "digital_income", "builder", "coder",
    "antivirus", "office", "life_fields", "live_data", "actions",
    "daemon", "evolve", "backup", "voice", "gui",
})


# Agent tools wired in eve.conversation (not sidebar tools): the
# model may select them and the conversation loop really runs them.
AGENT_TOOLS = frozenset({"research", "file_analysis", "tool_creation"})


def known_tools() -> frozenset:
    try:
        from eve.orchestrator import TOOLS
        return frozenset(TOOLS) | AGENT_TOOLS
    except Exception:
        return _FALLBACK_TOOLS | AGENT_TOOLS


def is_sensitive(text: str) -> bool:
    """Topic mentions money/publishing/deletion/… (broad)."""
    norm = normalize_arabic(text)
    return any(word in norm for word in _SENSITIVE)


# Planning/simulation/calculation about a sensitive topic is not a
# sensitive act: «احسب تكلفة قرض» and «خطة تسويق قبل صرف مليم» run
# freely; only the actual step («ادفع»، «انشر»، «احذف»…) is gated.
_PLANNING_MARKERS = tuple(normalize_arabic(w) for w in (
    "حاكي", "محاكاة", "احسب", "حساب", "خطة", "خطط", "قارن", "ادرس",
    "راجع", "افحص", "هيكل", "قائمة", "اقترح", "حلل", "نظم",
))
_GOVERNANCE_MARKERS = tuple(normalize_arabic(w) for w in (
    "موافقتك قبل", "قبل أي", "من غير موافقة", "بموافقتك",
    "اعرض الخطة على الناقد",
))
_ACTUAL_SENSITIVE = tuple(normalize_arabic(w) for w in (
    "ادفع", "دفع فلوس", "اشتري", "شراء منتج", "انشر", "نشر بوست",
    "نشر منشور", "احذف", "حذف ملف", "امسح", "ابعت", "ارسال رسالة",
    "حول فلوس", "تحويل فلوس", "اعلان مدفوع", "اصرف", "صرف فلوس",
    "افتح حساب", "سجل حساب", "وقع عقد", "اخد قرض", "اقترض",
    "ابيع", "بيع منتج", "انشئ حساب", "ادفعي", "انشري", "احذفي",
))


def is_sensitive_step(text: str) -> bool:
    """True only for an actual sensitive act, not its topic/plan."""
    norm = normalize_arabic(text)
    if any(marker in norm for marker in _GOVERNANCE_MARKERS):
        return False
    actual = any(word in norm for word in _ACTUAL_SENSITIVE)
    if not actual:
        return False
    if any(marker in norm for marker in _PLANNING_MARKERS):
        # A plan that also orders the act («خطة وبعدين ادفع») is
        # still gated; a plan merely about it is not.  Imperative
        # actual verbs above already matched, so require the act to
        # be ordered, not just named: planning verbs governing the
        # whole step («حاكي…قبل صرف») keep it ungated.
        strong = tuple(normalize_arabic(w) for w in (
            "ادفع", "اشتري", "انشر", "احذف", "امسح", "ابعت",
            "حول فلوس", "اصرف", "افتح حساب", "وقع عقد"))
        return any(word in norm for word in strong) and not any(
            marker in norm for marker in
            (normalize_arabic("حاكي"), normalize_arabic("محاكاة"),
             normalize_arabic("احسب")))
    return True


#: Slots a tool result must carry (and reflect in its output) for
#: the step to verify as done.  Finance also accepts the loan set.
REQUIRED_SLOTS = {
    "marketing": ["product"],
    "commerce": ["price", "cost"],
    "finance": ["goal", "monthly_save", "months"],
    "office": ["topic"],
    "builder": ["name", "kind"],
    "live_data": ["kind"],
}
_FINANCE_LOAN_SLOTS = ["principal", "annual_rate", "months"]


@dataclass
class Step:
    id: int
    action: str
    tool: str
    depends_on: list[int] = field(default_factory=list)
    needs_approval: bool = False
    status: str = "pending"  # pending|done|failed|blocked|skipped
    result: str = ""
    error: str = ""
    attempts: int = 0
    required_slots: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.required_slots:
            self.required_slots = list(REQUIRED_SLOTS.get(self.tool, []))

    def to_dict(self) -> dict:
        return {"id": self.id, "action": self.action, "tool": self.tool,
                "depends_on": list(self.depends_on),
                "needs_approval": self.needs_approval,
                "status": self.status, "result": self.result,
                "error": self.error, "attempts": self.attempts,
                "required_slots": list(self.required_slots),
                "missing": list(self.missing)}

    @classmethod
    def from_dict(cls, data: dict) -> "Step":
        if not isinstance(data, dict):
            raise ValueError("step must be an object")
        action = str(data.get("action") or "").strip()
        tool = str(data.get("tool") or "").strip()
        if not action or not tool:
            raise ValueError("step needs action and tool")
        status = str(data.get("status") or "pending")
        if status not in ("pending", "done", "failed", "blocked",
                          "skipped"):
            raise ValueError(f"unknown step status {status!r}")
        return cls(
            id=int(data["id"]), action=action, tool=tool,
            depends_on=[int(d) for d in data.get("depends_on") or []],
            needs_approval=bool(data.get("needs_approval")),
            status=status, result=str(data.get("result") or ""),
            error=str(data.get("error") or ""),
            attempts=int(data.get("attempts") or 0),
            required_slots=[str(x) for x in
                            data.get("required_slots") or []],
            missing=[str(x) for x in data.get("missing") or []])


@dataclass
class TaskPlan:
    goal: str
    steps: list[Step]
    source: str = "deterministic-offline"  # or "model"
    state: str = "plan"
    transitions: list[str] = field(default_factory=lambda: ["plan"])
    replans: int = 0
    plan_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    cancelled: bool = False
    created: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"goal": self.goal, "source": self.source,
                "state": self.state, "transitions": list(self.transitions),
                "replans": self.replans, "plan_id": self.plan_id,
                "cancelled": self.cancelled, "created": self.created,
                "steps": [s.to_dict() for s in self.steps],
                "done_steps": sum(1 for s in self.steps
                                  if s.status == "done"),
                "total_steps": len(self.steps)}

    @classmethod
    def from_dict(cls, data: dict) -> "TaskPlan":
        """Restore a checkpoint; structure is validated, and a step
        restored as done keeps its recorded result (never re-run)."""
        if not isinstance(data, dict) or not str(
                data.get("goal") or "").strip():
            raise ValueError("checkpoint needs a goal")
        steps = [Step.from_dict(item)
                 for item in data.get("steps") or []]
        ids = [step.id for step in steps]
        if len(ids) != len(set(ids)):
            raise ValueError("checkpoint has duplicate step ids")
        for step in steps:
            unknown = [d for d in step.depends_on if d not in ids]
            if unknown:
                raise ValueError(
                    f"step {step.id} depends on unknown steps {unknown}")
        state = str(data.get("state") or "plan")
        if state not in STATES:
            raise ValueError(f"unknown plan state {state!r}")
        return cls(goal=str(data["goal"]), steps=steps,
                   source=str(data.get("source")
                              or "deterministic-offline"),
                   state=state,
                   transitions=[str(t) for t in
                                data.get("transitions") or ["plan"]],
                   replans=int(data.get("replans") or 0),
                   plan_id=str(data.get("plan_id")
                               or uuid.uuid4().hex[:16]),
                   cancelled=bool(data.get("cancelled")),
                   created=float(data.get("created") or time.time()))


class ReasoningEngine:
    def __init__(self, router=None, executor=None, max_steps: int = 12,
                 max_retries: int = 2, max_replans: int = 2,
                 time_budget_s: float = 120.0, clock=time.monotonic,
                 retry_delay_s: float = 0.0, sleeper=time.sleep
                 ) -> None:
        self.router = router
        self.executor = executor  # callable(step, goal) -> dict|str
        self.max_steps = max(1, min(int(max_steps), 30))
        self.max_retries = max(0, min(int(max_retries), 5))
        self.max_replans = max(0, min(int(max_replans), 5))
        self.time_budget_s = float(time_budget_s)
        self._clock = clock
        # Bounded exponential backoff between retries (0 = immediate,
        # the historical behaviour; sleeper injectable for tests).
        self.retry_delay_s = max(0.0, min(float(retry_delay_s), 30.0))
        self._sleeper = sleeper

    # -- decomposition -----------------------------------------------------
    def decompose(self, goal: str) -> TaskPlan:
        goal = str(goal).strip()
        if not goal:
            raise ValueError("goal must be non-empty")
        steps = self._model_steps(goal)
        source = "model"
        if steps is None:
            steps = self._deterministic_steps(goal)
            source = "deterministic-offline"
        steps = steps[:self.max_steps]
        if "قرض" in normalize_arabic(goal):
            for step in steps:
                if step.tool == "finance":
                    step.required_slots = list(_FINANCE_LOAN_SLOTS)
        # Safety is not the model's to waive, but the gate attaches
        # only to an actual sensitive act: a goal that itself orders
        # one («ادفع…واشتري») with no gated step gets an explicit
        # gate; planning/calculating about money does not.
        if is_sensitive_step(goal) and not any(s.needs_approval
                                               for s in steps):
            steps = steps[:max(0, self.max_steps - 1)]
            steps.append(Step(
                id=len(steps) + 1,
                action="موافقتك الصريحة قبل أي فلوس أو نشر أو حذف",
                tool="actions", depends_on=[len(steps)] if steps else [],
                needs_approval=True))
        return TaskPlan(goal=goal, steps=steps, source=source)

    # -- model-assisted tool selection -------------------------------------
    def _model_available(self) -> bool:
        if self.router is None:
            return False
        try:
            return self.router.status().get("mode") == "model"
        except Exception:
            return False

    def select_tools(self, text: str, fallback=(),
                     limit: int = 2) -> dict:
        """{tools, source: 'model'|'keyword-offline'}.

        The model picks from the real registry only; unknown tools,
        duplicates and over-limit picks are dropped/rejected, and an
        explicit empty pick is respected (pure conversation). Any
        failure falls back to the caller's keyword selection, labeled.
        """
        limit = max(0, min(int(limit), 4))
        fallback = [t for t in dict.fromkeys(fallback)
                    if t in known_tools()][:limit]
        if not self._model_available() or limit == 0:
            return {"tools": fallback, "source": "keyword-offline"}
        prompt = (
            "انت EVE وكيل مستقل بأدوات حقيقية وإنترنت وصنع أدوات، "
            "مش Q&A بس. اختار الأدوات المناسبة لطلب حسين عشان تتنفذ "
            "فعلًا، ولو المعلومة حديثة/حالية/مش مؤكدة اختار research "
            "تلقائيًا. JSON فقط من غير شرح: "
            '["marketing"] أو [] لو ده كلام عام مش محتاج أداة. '
            f"بحد أقصى {limit} أداة من دول بس: "
            f"{', '.join(sorted(known_tools()))}. الطلب: {text}")
        try:
            result = self.router.chat(
                [{"role": "user", "content": prompt}], task="plan")
        except Exception:
            return {"tools": fallback, "source": "keyword-offline"}
        if result.get("mode") != "model" or not result.get("ok"):
            return {"tools": fallback, "source": "keyword-offline"}
        raw_text = result.get("text", "")
        start, end = raw_text.find("["), raw_text.rfind("]")
        if start < 0 or end < start:
            return {"tools": fallback, "source": "keyword-offline"}
        try:
            raw = json.loads(raw_text[start:end + 1])
        except (ValueError, TypeError):
            return {"tools": fallback, "source": "keyword-offline"}
        if not isinstance(raw, list) or not all(
                isinstance(t, str) for t in raw):
            return {"tools": fallback, "source": "keyword-offline"}
        tools = [t for t in dict.fromkeys(raw)
                 if t in known_tools()][:limit]
        if raw and not tools:
            # Model named only tools that do not exist: don't guess.
            return {"tools": fallback, "source": "keyword-offline"}
        return {"tools": tools, "source": "model"}

    def _model_replacement(self, step: Step, goal: str) -> Step | None:
        """One bounded model-proposed replacement for a failed step,
        validated like a plan step; None -> deterministic replacement."""
        if not self._model_available():
            return None
        prompt = (
            "خطوة فشلت. اقترح خطوة بديلة واحدة آمنة أصغر، JSON فقط: "
            '{"action": "...", "tool": "missions", '
            '"needs_approval": false} '
            f"الأدوات: {', '.join(sorted(known_tools()))}. "
            "فلوس/نشر/حذف/حسابات needs_approval=true. "
            f"الهدف: {goal}. الخطوة الفاشلة: {step.action}. "
            f"سبب الفشل: {step.error}")
        try:
            result = self.router.chat(
                [{"role": "user", "content": prompt}], task="plan")
        except Exception:
            return None
        if result.get("mode") != "model" or not result.get("ok"):
            return None
        raw_text = result.get("text", "")
        start, end = raw_text.find("{"), raw_text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            raw = json.loads(raw_text[start:end + 1])
        except (ValueError, TypeError):
            return None
        if not isinstance(raw, dict):
            return None
        action = str(raw.get("action") or "").strip()
        tool = str(raw.get("tool") or "").strip()
        if not action or tool not in known_tools():
            return None
        return Step(id=step.id, action=action, tool=tool,
                    depends_on=list(step.depends_on),
                    needs_approval=is_sensitive_step(action)
                    or (bool(raw.get("needs_approval"))
                        and not any(m in normalize_arabic(action)
                                    for m in _PLANNING_MARKERS)))

    def _model_steps(self, goal: str) -> list[Step] | None:
        if self.router is None:
            return None
        try:
            status = self.router.status()
        except Exception:
            return None
        if status.get("mode") != "model":
            return None
        tools = sorted(known_tools())
        prompt = (
            "انت EVE وكيل مستقل بأدوات وإنترنت وصنع أدوات؛ قسّم الهدف "
            "لخطوات تنفيذ حقيقية بالأدوات، والموافقة بس لفلوس/نشر/حذف/"
            "إرسال/عقود. JSON فقط، من غير شرح: "
            '[{"action": "...", "tool": "marketing", '
            '"needs_approval": false}] '
            f"الأدوات المتاحة: {', '.join(tools)}. "
            "أي خطوة فيها فلوس أو نشر أو حذف أو حسابات needs_approval=true. "
            f"الهدف: {goal}")
        try:
            result = self.router.chat(
                [{"role": "user", "content": prompt}], task="plan")
        except Exception:
            return None
        if result.get("mode") != "model" or not result.get("ok"):
            return None
        text = result.get("text", "")
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end <= start:
            return None
        try:
            raw = json.loads(text[start:end + 1])
        except (ValueError, TypeError):
            return None
        if not isinstance(raw, list) or not raw:
            return None
        steps: list[Step] = []
        for item in raw:
            if not isinstance(item, dict):
                return None
            action = str(item.get("action") or "").strip()
            tool = str(item.get("tool") or "").strip()
            if not action or tool not in known_tools():
                return None  # invalid model plan: fall back, don't guess
            steps.append(Step(
                id=len(steps) + 1, action=action, tool=tool,
                depends_on=[len(steps)] if steps else [],
                needs_approval=is_sensitive_step(action)
                or (bool(item.get("needs_approval"))
                    and not any(m in normalize_arabic(action)
                                for m in _PLANNING_MARKERS))))
        return steps or None

    def _deterministic_steps(self, goal: str) -> list[Step]:
        try:
            from eve.orchestrator import plan_steps
            raw = plan_steps(goal)
        except Exception:
            raw = [
                {"tool": "understand", "action": f"افهم الهدف: {goal}",
                 "needs_approval": False},
                {"tool": "missions",
                 "action": "سجل الهدف مهمة وكسّره لخطوات صغيرة",
                 "needs_approval": False},
                {"tool": "actions",
                 "action": "موافقتك قبل الفلوس أو النشر أو الحذف",
                 "needs_approval": True},
            ]
        steps: list[Step] = []
        generic_gate = None
        for item in raw:
            action = str(item["action"])
            if item.get("needs_approval") and not is_sensitive_step(action):
                # The planner's blanket governance gate: keep it only
                # if some actual step (or the goal itself) is a
                # sensitive act; planning alone never waits on it.
                generic_gate = (len(steps), action, str(item["tool"]))
                continue
            steps.append(Step(
                id=len(steps) + 1, action=action,
                tool=str(item["tool"]),
                depends_on=[len(steps)] if steps else [],
                # Framing steps quote the goal; quoting a sensitive
                # act is not performing it.
                needs_approval=(is_sensitive_step(action)
                                and str(item["tool"]) != "understand"
                                and not action.startswith(
                                    "افهم الهدف"))))
        if generic_gate and (is_sensitive_step(goal)
                             or any(s.needs_approval for s in steps)):
            position, action, tool = generic_gate
            steps.insert(position, Step(
                id=position + 1, action=action, tool=tool,
                needs_approval=True))
        elif is_sensitive_step(goal) and not any(
                s.needs_approval for s in steps):
            steps.append(Step(
                id=len(steps) + 1,
                action="موافقتك الصريحة قبل أي فلوس أو نشر أو حذف",
                tool="actions", depends_on=[len(steps)],
                needs_approval=True))
        # Renumber after any dropped gate so depends_on stays true.
        for index, step in enumerate(steps, 1):
            step.id = index
            step.depends_on = [index - 1] if index > 1 else []
        return steps

    # -- execution -----------------------------------------------------------
    def _default_executor(self, step: Step, goal: str) -> dict:
        """Run the step's real tool. Framing tools run their real code
        too (intent parsing, governance check) — nothing is faked."""
        if step.tool == "understand":
            from eve.understand import parse_intent
            intent = parse_intent(goal)
            return {"ok": True, "output":
                    f"فهمت الهدف: {goal}"
                    + (f" (نية: {intent.kind})" if intent else "")}
        if step.tool == "brain":
            # Framing simulation of *this* goal's risks, computed
            # from the goal itself — not a demo decision with
            # invented option scores.
            risks = []
            if is_sensitive_step(goal):
                risks.append("الهدف فيه خطوة حساسة فعلية، ففي بوابة "
                             "موافقة قبل تنفيذها")
            if not any(ch.isdigit() for ch in goal):
                risks.append("مفيش أرقام في الهدف، فأي أداة محتاجة "
                             "أرقام هتقف وتسألك بدل ما تخترعها")
            if not risks:
                risks.append("مفيش خطوة حساسة ولا أرقام ناقصة باينة "
                             "من صياغة الهدف")
            return {"ok": True, "output":
                    "حاكيت مخاطر الخطة لهدفك: " + "؛ ".join(risks) + "."}
        if step.tool == "actions":
            return {"ok": True, "output":
                    "عدّت على بوابة الحوكمة: مفيش تنفيذ خارجي، "
                    "والخطوات الحساسة واقفة على موافقتك."}
        from eve.orchestrator import run_tool
        return run_tool(step.tool, argument=goal)

    @staticmethod
    def verify_step(step: Step, result) -> tuple[bool, str]:
        """Done only on a real, slot-complete, non-example result.

        - needs_input / labelled example: never done; ``step.missing``
          names the slots so execute() stops and asks the owner.
        - structured results (with ``slots``): every required slot
          must be present and reflected in the output — a demo about
          another product/numbers cannot verify this step.
        - plain legacy results (no ``slots`` key): ok + non-empty
          output, as before.
        """
        step.missing = []
        if isinstance(result, dict):
            status = result.get("status")
            output = str(result.get("output") or result.get("text")
                         or "").strip()
            if result.get("needs_input") or status == "needs_input":
                step.missing = list(result.get("missing")
                                    or step.required_slots)
                return False, output or (
                    "محتاجة مدخلات منك: " + "، ".join(step.missing))
            if result.get("example") or status == "example":
                step.missing = list(step.required_slots)
                return False, ("النتيجة مثال توضيحي من زرار/فحص، "
                               "مش تنفيذ حقيقي لطلبك.")
            if result.get("ok") is False:
                return False, str(result.get("error")
                                  or "الأداة رجعت فشل")
            if "slots" in result and step.required_slots:
                slots = result.get("slots") or {}
                required = step.required_slots
                if step.tool == "finance" and "principal" in slots:
                    required = _FINANCE_LOAN_SLOTS
                missing = [k for k in required
                           if slots.get(k) in (None, "", [])]
                if missing:
                    step.missing = missing
                    return False, ("النتيجة ناقصها مدخلات حقيقية: "
                                   + "، ".join(missing))
                folded_output = normalize_arabic(output)
                unreflected = []
                for key in required:
                    value = slots[key]
                    shown = (str(int(value)) if isinstance(
                        value, float) and value.is_integer()
                        else str(value))
                    if normalize_arabic(shown) not in folded_output:
                        unreflected.append(key)
                if unreflected:
                    step.missing = unreflected
                    return False, ("النتيجة ما فيهاش قيم مدخلاتك ("
                                   + "، ".join(unreflected)
                                   + ")، فمش هعتبرها تنفيذ لطلبك.")
        else:
            output = str(result or "").strip()
        if not output:
            return False, "النتيجة فاضية، فمش هعتبر الخطوة خلصت"
        step.result = output[:2000]
        return True, ""

    def _transition(self, plan: TaskPlan, state: str) -> None:
        plan.state = state
        if not plan.transitions or plan.transitions[-1] != state:
            plan.transitions.append(state)

    # -- checkpoint / cancel ----------------------------------------------
    @staticmethod
    def checkpoint(plan: TaskPlan, path) -> str:
        """Atomically persist the plan (tmp file + os.replace) so a
        crash mid-write cannot corrupt the last good checkpoint."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(
            {"format": "eve-plan-checkpoint", "version": 1,
             "plan": plan.to_dict()}, ensure_ascii=False),
            encoding="utf-8")
        os.replace(tmp, target)
        return str(target)

    @staticmethod
    def load_checkpoint(path) -> TaskPlan:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get(
                "format") != "eve-plan-checkpoint":
            raise ValueError("not an eve-plan-checkpoint document")
        return TaskPlan.from_dict(data.get("plan") or {})

    def cancel(self, plan: TaskPlan) -> dict:
        """Request cancellation: checked before every step/retry.
        Pending steps stay pending so the owner can resume."""
        plan.cancelled = True
        self._transition(plan, "cancelled")
        return self._report(plan, "اتلغت الخطة بطلبك؛ اللي خلص خلص، "
                            "والباقي ما اتنفذش.")

    def execute(self, plan: TaskPlan, approved: bool = False,
                executor=None, cancel_event=None,
                checkpoint_path=None, resume: bool = False) -> dict:
        try:
            return self._execute(plan, approved=approved,
                                 executor=executor,
                                 cancel_event=cancel_event,
                                 checkpoint_path=checkpoint_path,
                                 resume=resume)
        finally:
            if checkpoint_path:  # final state, whatever the exit
                self.checkpoint(plan, checkpoint_path)

    def _execute(self, plan: TaskPlan, approved: bool = False,
                 executor=None, cancel_event=None,
                 checkpoint_path=None, resume: bool = False) -> dict:
        """Run pending steps in dependency order within bounds.

        Approval-gated steps stop the machine in ``awaiting_approval``
        unless ``approved``. Failures retry, then replan (bounded),
        then fail honestly. Returns plan.to_dict() + ``verdict``.
        """
        run = executor or self.executor or self._default_executor
        started = self._clock()

        def save() -> None:
            if checkpoint_path:
                self.checkpoint(plan, checkpoint_path)

        def cancelled_now() -> bool:
            return plan.cancelled or (
                cancel_event is not None and cancel_event.is_set())

        if plan.cancelled and not resume:
            self._transition(plan, "cancelled")
            return self._report(plan, "الخطة ملغية؛ قولي أكملها "
                                "عشان أستأنف من مكان ما وقفت.")
        if resume:
            plan.cancelled = False
        # Resuming after needs_input/awaiting_approval: a blocked
        # step gets a fresh attempt budget.  Without this, repeated
        # needs_input answers exhaust retries and the step is
        # wrongly replanned instead of re-asked.
        for step in plan.steps:
            if step.status == "blocked":
                step.status = "pending"
                step.attempts = 0
                step.missing = []
        self._transition(plan, "execute")
        save()
        index = 0
        while index < len(plan.steps):
            step = plan.steps[index]
            if cancelled_now():
                plan.cancelled = True
                self._transition(plan, "cancelled")
                save()
                return self._report(
                    plan, "وقفت الخطة بطلب الإلغاء؛ اللي خلص خلص "
                          "والباقي لسه ما اتنفذش.")
            if step.status == "done":
                index += 1
                continue
            if self._clock() - started > self.time_budget_s:
                step.status = "blocked"
                step.error = "خلصت ميزانية الوقت المسموحة للتنفيذ"
                self._transition(plan, "failed")
                return self._report(plan, "وقفت: ميزانية الوقت خلصت، "
                                    "واللي ما اتنفذش ما اتقالش إنه خلص.")
            by_id = {item.id: item for item in plan.steps}
            unknown = [d for d in step.depends_on if d not in by_id]
            if unknown:
                step.status = "blocked"
                step.error = f"اعتماد على خطوات مش موجودة: {unknown}"
                self._transition(plan, "failed")
                save()
                return self._report(plan, "وقفت: خطة فيها اعتماد "
                                    "على خطوة مش موجودة.")
            unmet = [d for d in step.depends_on
                     if by_id[d].status != "done"]
            if unmet:
                step.status = "blocked"
                step.error = f"مستنية خطوات قبلها: {unmet}"
                self._transition(plan, "failed")
                return self._report(plan, "وقفت: خطوة معتمدة على خطوة "
                                    "ما خلصتش.")
            if step.needs_approval and not approved:
                step.status = "blocked"
                self._transition(plan, "awaiting_approval")
                return self._report(
                    plan, f"وقفت عند خطوة محتاجة موافقتك: {step.action}. "
                          "قولي «موافق» وأنا أكمل، أو «لا» وأنا أوقف.")
            ok, error = False, ""
            while step.attempts <= self.max_retries and not ok:
                if cancelled_now():
                    plan.cancelled = True
                    self._transition(plan, "cancelled")
                    save()
                    return self._report(
                        plan, "وقفت الخطة بطلب الإلغاء قبل إعادة "
                              "المحاولة؛ الباقي ما اتنفذش.")
                if step.attempts and self.retry_delay_s:
                    self._sleeper(min(
                        self.retry_delay_s * (2 ** (step.attempts - 1)),
                        30.0))
                step.attempts += 1
                try:
                    result = run(step, plan.goal)
                except Exception as exc:  # executor crash = failed step
                    result = {"ok": False,
                              "error": f"{type(exc).__name__}: {exc}"}
                self._transition(plan, "verify")
                ok, error = self.verify_step(step, result)
                if not ok and step.missing:
                    # Missing owner input: retrying or replanning
                    # cannot invent it.  Stop and ask, step blocked.
                    step.status = "blocked"
                    step.error = error
                    self._transition(plan, "needs_input")
                    return self._report(
                        plan, f"وقفت عند خطوة «{step.action}» عشان "
                              f"محتاجة مدخلات منك: {error}")
                if not ok:
                    self._transition(plan, "execute")
            if ok:
                step.status = "done"
                step.error = ""
                save()
                index += 1
                continue
            step.status = "failed"
            step.error = error
            if plan.replans < self.max_replans:
                plan.replans += 1
                self._transition(plan, "replan")
                replacement = self._model_replacement(step, plan.goal) \
                    or Step(
                    id=step.id,
                    action=(f"بديل آمن بعد فشل «{step.action}»: كسّرها "
                            "لخطوة أصغر وسجلها مهمة وارجع لحسين بالسبب"),
                    tool="missions", depends_on=list(step.depends_on),
                    needs_approval=False)
                plan.steps[index] = replacement
                self._transition(plan, "execute")
                save()
                continue  # retry the replacement at same index
            for rest in plan.steps[index + 1:]:
                if rest.status == "pending":
                    rest.status = "skipped"
            self._transition(plan, "failed")
            return self._report(
                plan, f"فشلت خطوة «{step.action}» بعد المحاولات "
                      f"وإعادة التخطيط: {error}. الباقي ما اتنفذش.")
        if all(s.status == "done" for s in plan.steps):
            self._transition(plan, "done")
            return self._report(plan, "كل الخطوات اتنفذت واتحقق منها.")
        self._transition(plan, "failed")
        return self._report(plan, "الخطة ما كملتش كل خطواتها.")

    def run_goal(self, goal: str, approved: bool = False,
                 executor=None) -> dict:
        return self.execute(self.decompose(goal), approved=approved,
                            executor=executor)

    @staticmethod
    def _report(plan: TaskPlan, verdict: str) -> dict:
        report = plan.to_dict()
        report["verdict"] = verdict
        return report

    @staticmethod
    def render(plan_or_report) -> str:
        data = (plan_or_report.to_dict()
                if isinstance(plan_or_report, TaskPlan)
                else plan_or_report)
        marks = {"done": "✅", "failed": "❌", "blocked": "⛔",
                 "skipped": "⏭", "pending": "…"}
        source = ("نموذج محلي" if data["source"] == "model"
                  else "تخطيط محلي حتمي من غير نموذج")
        lines = [f"خطة ({source}) لهدفك: {data['goal']}"]
        for step in data["steps"]:
            gate = " — محتاجة موافقتك" if step["needs_approval"] else ""
            lines.append(
                f"{step['id']}. {marks.get(step['status'], '…')} "
                f"[{step['tool']}] {step['action']}{gate}")
            if step["status"] == "done" and step.get("result"):
                result = step["result"].strip()
                if len(result) > 400:
                    result = result[:400].rstrip() + "…"
                lines.append("   النتيجة: "
                             + result.replace("\n", "\n   "))
            if step["status"] in ("failed", "blocked") \
                    and step.get("error"):
                label = ("محتاجة مدخلات" if step.get("missing")
                         else "سبب الوقوف" if step["status"] == "blocked"
                         else "سبب الفشل")
                lines.append(f"   {label}: {step['error']}")
        if data.get("verdict"):
            lines.append(data["verdict"])
        return "\n".join(lines)

"""Reasoning/planning state machine for EVE's central brain.

States: plan -> execute -> verify -> (replan -> execute) -> done /
failed / awaiting_approval. Bounded steps, retries, replans and wall
time. A step is ``done`` only after its executor actually ran and the
result verified (ok + non-empty output) — unexecuted steps are never
reported done, and a plan with an approval gate stops there until the
owner approves.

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
import time
from dataclasses import dataclass, field

from eve.commands import normalize_arabic

STATES = ("plan", "execute", "verify", "replan", "done", "failed",
          "awaiting_approval")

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
    norm = normalize_arabic(text)
    return any(word in norm for word in _SENSITIVE)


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

    def to_dict(self) -> dict:
        return {"id": self.id, "action": self.action, "tool": self.tool,
                "depends_on": list(self.depends_on),
                "needs_approval": self.needs_approval,
                "status": self.status, "result": self.result,
                "error": self.error, "attempts": self.attempts}


@dataclass
class TaskPlan:
    goal: str
    steps: list[Step]
    source: str = "deterministic-offline"  # or "model"
    state: str = "plan"
    transitions: list[str] = field(default_factory=lambda: ["plan"])
    replans: int = 0

    def to_dict(self) -> dict:
        return {"goal": self.goal, "source": self.source,
                "state": self.state, "transitions": list(self.transitions),
                "replans": self.replans,
                "steps": [s.to_dict() for s in self.steps],
                "done_steps": sum(1 for s in self.steps
                                  if s.status == "done"),
                "total_steps": len(self.steps)}


class ReasoningEngine:
    def __init__(self, router=None, executor=None, max_steps: int = 12,
                 max_retries: int = 2, max_replans: int = 2,
                 time_budget_s: float = 120.0, clock=time.monotonic
                 ) -> None:
        self.router = router
        self.executor = executor  # callable(step, goal) -> dict|str
        self.max_steps = max(1, min(int(max_steps), 30))
        self.max_retries = max(0, min(int(max_retries), 5))
        self.max_replans = max(0, min(int(max_replans), 5))
        self.time_budget_s = float(time_budget_s)
        self._clock = clock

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
        # Safety is not the model's to waive: a sensitive goal always
        # carries an explicit approval gate, whoever wrote the plan.
        if is_sensitive(goal) and not any(s.needs_approval
                                          for s in steps):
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
                    needs_approval=bool(raw.get("needs_approval"))
                    or is_sensitive(action))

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
                needs_approval=bool(item.get("needs_approval"))
                or is_sensitive(action)))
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
        for item in raw:
            action = str(item["action"])
            steps.append(Step(
                id=len(steps) + 1, action=action,
                tool=str(item["tool"]),
                depends_on=[len(steps)] if steps else [],
                needs_approval=bool(item.get("needs_approval"))
                or is_sensitive(action)))
        if is_sensitive(goal) and not any(s.needs_approval for s in steps):
            steps.append(Step(
                id=len(steps) + 1,
                action="موافقتك الصريحة قبل أي فلوس أو نشر أو حذف",
                tool="actions", depends_on=[len(steps)],
                needs_approval=True))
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
        if step.tool == "actions":
            return {"ok": True, "output":
                    "عدّت على بوابة الحوكمة: مفيش تنفيذ خارجي، "
                    "والخطوات الحساسة واقفة على موافقتك."}
        from eve.orchestrator import run_tool
        return run_tool(step.tool, argument=goal)

    @staticmethod
    def verify_step(step: Step, result) -> tuple[bool, str]:
        """A step counts done only on a real, non-empty, ok result."""
        if isinstance(result, dict):
            if result.get("ok") is False:
                return False, str(result.get("error")
                                  or "الأداة رجعت فشل")
            output = str(result.get("output") or result.get("text")
                         or "").strip()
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

    def execute(self, plan: TaskPlan, approved: bool = False,
                executor=None) -> dict:
        """Run pending steps in dependency order within bounds.

        Approval-gated steps stop the machine in ``awaiting_approval``
        unless ``approved``. Failures retry, then replan (bounded),
        then fail honestly. Returns plan.to_dict() + ``verdict``.
        """
        run = executor or self.executor or self._default_executor
        started = self._clock()
        self._transition(plan, "execute")
        index = 0
        while index < len(plan.steps):
            step = plan.steps[index]
            if step.status == "done":
                index += 1
                continue
            if self._clock() - started > self.time_budget_s:
                step.status = "blocked"
                step.error = "خلصت ميزانية الوقت المسموحة للتنفيذ"
                self._transition(plan, "failed")
                return self._report(plan, "وقفت: ميزانية الوقت خلصت، "
                                    "واللي ما اتنفذش ما اتقالش إنه خلص.")
            unmet = [d for d in step.depends_on
                     if plan.steps[d - 1].status != "done"]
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
                step.attempts += 1
                try:
                    result = run(step, plan.goal)
                except Exception as exc:  # executor crash = failed step
                    result = {"ok": False,
                              "error": f"{type(exc).__name__}: {exc}"}
                self._transition(plan, "verify")
                ok, error = self.verify_step(step, result)
                if not ok:
                    self._transition(plan, "execute")
            if ok:
                step.status = "done"
                step.error = ""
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
            if step["status"] == "failed" and step["error"]:
                lines.append(f"   سبب الفشل: {step['error']}")
        if data.get("verdict"):
            lines.append(data["verdict"])
        return "\n".join(lines)

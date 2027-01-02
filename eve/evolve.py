"""EVE's governed self-development.

Housein's vision: an unmatched mind, always awake, improving
itself and closing its own gaps without costing money, always
informed. Frank engineering of that vision:

- EVE continuously audits herself (guardian checks, test health,
  understanding misses, stale knowledge) and PROPOSES improvements.
- She never rewrites or merges her own code unsupervised. Every
  self-change passes the Critic, the test suite, and the owner's
  approval — the same gate as everything else. Uncontrolled
  self-modification is how assistants become liabilities.
- "Always informed" = scheduled refresh of live data and a daily
  self-report: what she learned, what is weak, what she proposes.

Zero budget: local compute, free public data, owner approval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from eve.guardian.checks import run_all_checks


@dataclass
class Improvement:
    title: str
    reason: str
    priority: int  # 1 highest
    kind: str = "proposal"


@dataclass
class SelfAudit:
    healthy: bool
    findings: int
    improvements: list[Improvement] = field(default_factory=list)
    report: str = ""


def audit_self(root: str = ".", run_tests: bool = True) -> SelfAudit:
    """EVE examines herself and proposes her own upgrades."""
    findings = run_all_checks(Path(root), run_tests=run_tests)
    improvements: list[Improvement] = []
    for finding in findings:
        improvements.append(Improvement(
            title=f"إصلاح: {finding.message}",
            reason=f"{finding.path} — {finding.suggestion}",
            priority=1 if finding.severity == "error" else 2,
            kind="fix",
        ))
    # Structural self-knowledge: which field packs exist, what is thin.
    eve_dir = Path(root) / "eve"
    if eve_dir.exists():
        for module in sorted(eve_dir.glob("*.py")):
            lines = len(module.read_text(encoding="utf-8",
                                         errors="ignore").splitlines())
            if lines < 40 and module.name != "__init__.py":
                improvements.append(Improvement(
                    title=f"تعميق وحدة {module.name}",
                    reason=f"الوحدة {lines} سطر بس، غالبًا سطحية.",
                    priority=3, kind="deepen",
                ))
    healthy = not any(f.severity == "error" for f in findings)
    report = (
        "فحصت نفسي: سليمة، ومفيش أخطاء. " if healthy else
        "فحصت نفسي: فيه مشاكل محتاجة إصلاح، مرتبة تحت. "
    ) + (
        f"عندي {len(improvements)} اقتراح تطوير. "
        "مش هنفذ أي تغيير في نفسي من غير اختبارات وموافقتك — "
        "ده اللي بيخليني أتطور بأمان بدل ما أبقى خطر."
    )
    return SelfAudit(healthy=healthy, findings=len(findings),
                     improvements=sorted(improvements,
                                         key=lambda i: i.priority),
                     report=report)


def daily_self_report(root: str = ".", live: bool = True) -> str:
    """Always informed: self-audit + live snapshot, one report."""
    audit = audit_self(root=root, run_tests=False)
    lines = ["# تقرير EVE عن نفسها", "", audit.report, ""]
    if audit.improvements:
        lines.append("اقتراحات التطوير:")
        lines += [f"- [{item.priority}] {item.title}"
                  for item in audit.improvements[:10]]
    if live:
        from eve.live_data import crypto_price, exchange_rate

        lines += ["", "العالم دلوقتي:"]
        rate = exchange_rate("USD", "EGP")
        lines.append(
            f"- الدولار: {rate['rate']} جنيه ({rate['source']})"
            if "rate" in rate else f"- الدولار: {rate['error']}")
        coin = crypto_price("bitcoin")
        lines.append(
            f"- بيتكوين: {coin['usd']} دولار ({coin['source']})"
            if "usd" in coin else f"- بيتكوين: {coin['error']}")
    return "\n".join(lines)


# Governed self-development pipeline (eve/self_dev.py): EVE audits
# herself and prepares proposals here, but applying any change needs
# a passed sandbox test run plus the owner's approval of the exact
# content digest, then apply-with-backup and rollback. Re-exported so
# callers have one self-development entry point.
from eve.self_dev import (  # noqa: E402,F401
    Proposal,
    SelfDevError,
    SelfDevPipeline,
    audit_and_prepare,
)

"""Always-on EVE: reminders, scheduled checks, optional voice.

The daemon wakes on a schedule, checks what is due (tasks,
habits, guardian), and reports. Voice uses the operating system's
built-in speech where available (Windows SAPI / espeak) — zero
budget, no cloud. When voice is unavailable, EVE says so and
falls back to text.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from datetime import date

from eve.runtime import ColonyRuntime


def speak(text: str) -> dict:
    """Speak via the OS voice if present; honest fallback otherwise."""
    try:
        return _speak(text)
    except Exception as error:  # missing engine etc: never crash the daemon
        return {"spoken": False, "reason": str(error)}


def _speak(text: str) -> dict:
    if sys.platform.startswith("win"):
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Speak('{text.replace(chr(39), chr(39) * 2)}')"
        )
        subprocess.Popen(["powershell", "-Command", script])
        return {"spoken": True, "engine": "Windows SAPI"}
    for engine in ("espeak", "spd-say", "say"):
        if shutil.which(engine):
            # A leading "-" would be parsed as an engine flag, not speech.
            subprocess.Popen([engine, text if not text.startswith("-")
                              else " " + text])
            return {"spoken": True, "engine": engine}
    return {"spoken": False,
            "reason": "مفيش محرك صوت على الجهاز، هنكمل كتابة."}


class EveDaemon:
    """Scheduled wake-ups over the same governed runtime."""

    def __init__(self, db_path: str = "data/eve.db", autonomy=None):
        self.runtime = ColonyRuntime(db_path=db_path)
        self.last_report_day: str | None = None
        # Optional AutonomousCycle (eve.autonomy.build_autonomy):
        # when wired, each tick also runs one budgeted
        # observe->...->learn cycle.  External acts inside it stay
        # approval-gated; the kill switch stops it entirely.
        self.autonomy = autonomy

    def tick(self, today: str | None = None) -> list[str]:
        """One wake-up: what deserves the owner's attention now?"""
        today = today or date.today().isoformat()
        notes: list[str] = []
        open_tasks = self.runtime.missions.open_tasks()
        priority = [t for t in open_tasks if t.get("priority")]
        if priority:
            notes.append(
                f"عندك {len(priority)} مهمة أولوية مفتوحة: "
                + "، ".join(t.get("text") or t.get("title") or str(t.get("id")) for t in priority[:3]))
        stats = self.runtime.missions.habit_stats()
        items = stats.items() if isinstance(stats, dict) else (
            (row.get("name", "?"), row) for row in stats)
        for name, info in items:
            # habit_stats() reports "last", not "last_day": the old
            # key made this reminder fire even after logging today.
            if info.get("last", info.get("last_day")) != today \
                    and info.get("streak", 0) > 0:
                notes.append(
                    f"عادة '{name}' سلسلتها {info['streak']} يوم "
                    "وما اتسجلتش النهاردة لسه.")
        if self.autonomy is not None:
            try:
                result = self.autonomy.run_cycle()
                summary = result["summary"]
                if summary.get("executed") or \
                        summary.get("awaiting_approval"):
                    notes.append(
                        "دورة الاستقلالية: نفذت "
                        f"{summary.get('executed', 0)} مبادرة داخلية، "
                        f"و{summary.get('awaiting_approval', 0)} "
                        "مستنية موافقتك (ما اتنفذتش).")
            except Exception as error:  # daemon must survive a bad cycle
                notes.append(f"دورة الاستقلالية وقفت بخطأ: {error}")
        if self.last_report_day != today:
            self.last_report_day = today
            notes.append(self.runtime.handle("/summary"))
            from eve.evolve import daily_self_report

            notes.append(daily_self_report(live=False))
        return notes

    def run(self, interval_seconds: int = 3600,
            max_ticks: int | None = None,
            output_fn=print) -> None:  # pragma: no cover - long-running
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            for note in self.tick():
                output_fn(note)
            ticks += 1
            if max_ticks is None or ticks < max_ticks:
                time.sleep(interval_seconds)

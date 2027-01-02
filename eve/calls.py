"""Voice conversations and calls with EVE.

Two honest layers:
1. Voice conversation on the PC/phone: EVE listens (OS dictation
   or a free local engine), thinks through the governed runtime,
   and answers out loud (OS voice). This works today, zero budget.
2. Telephone calls: placing real phone calls needs a telephony
   provider account and a number in the owner's name, which costs
   money and identity verification. EVE prepares the call script
   and agenda; dialing stays behind that setup and his approval.
"""

from __future__ import annotations

import shutil
import subprocess
import sys


def speak(text: str) -> dict:
    """Answer out loud via the OS voice; frank text fallback."""
    try:
        if sys.platform.startswith("win"):
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{text.replace(chr(39), chr(39) * 2)}')")
            subprocess.run(["powershell", "-Command", script],
                           timeout=30, check=False)
            return {"spoken": True, "engine": "Windows SAPI"}
        for engine in ("espeak", "spd-say", "say"):
            if shutil.which(engine):
                subprocess.run([engine, text if not text.startswith("-")
                                else " " + text],
                           timeout=30, check=False)
                return {"spoken": True, "engine": engine}
    except Exception as error:
        return {"spoken": False, "reason": str(error)}
    return {"spoken": False,
            "reason": "مفيش محرك صوت على الجهاز، الرد مكتوب بس."}


class VoiceConversation:
    """A call-like session with EVE herself: listen, think, speak."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.active = False
        self.turns: list[tuple[str, str]] = []

    def start(self) -> str:
        self.active = True
        greeting = "أهلًا يا حسين، أنا EVE وسامعاك. قول طلبك."
        speak(greeting)
        return greeting

    def say(self, text: str) -> dict:
        if not self.active:
            return {"error": "المكالمة ما بدأتش، قول ابدئي مكالمة."}
        if any(word in text for word in ("اقفلي", "مع السلامة", "خلاص كده")):
            return {"reply": self.end()}
        reply = self.runtime.handle(text)
        self.turns.append((text, reply))
        voice = speak(reply)
        return {"reply": reply, "spoken": voice["spoken"]}

    def end(self) -> str:
        self.active = False
        farewell = f"مع السلامة يا حسين. اتكلمنا {len(self.turns)} مرة."
        speak(farewell)
        return farewell


def prepare_phone_call(contact: str, purpose: str) -> dict:
    """Prepare a real phone call; dialing needs the owner's setup."""
    return {
        "contact": contact, "purpose": purpose,
        "script": [
            f"التحية والتعريف: أنا EVE، مساعد حسين، بكلمك بخصوص {purpose}",
            "عرض الموضوع بوضوح واختصار",
            "سماع الرد وتسجيل النقاط الأساسية",
            "الاتفاق على الخطوة الجاية والشكر",
        ],
        "needs": [
            "حساب خدمة اتصالات ورقم باسمك (دي بفلوس عادة)",
            "موافقتك على كل مكالمة قبل ما تتعمل",
            "إفصاح إن المتصل مساعد ذكاء اصطناعي، قانونًا وأخلاقيًا",
        ],
        "note": "EVE تجهز المكالمة كاملة، والاتصال الفعلي بعد "
                "إعداد حسابك وموافقتك.",
    }

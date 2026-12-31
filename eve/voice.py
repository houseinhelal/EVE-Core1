"""Voice input: EVE listens where the OS allows, honestly otherwise."""

from __future__ import annotations

import shutil
import sys


def listen() -> dict:
    """Speech-to-text via OS facilities; frank fallback to typing."""
    if sys.platform.startswith("win"):
        return {
            "available": True, "engine": "Windows dictation",
            "how": "اضغط Win+H في نافذة EVE واتكلم، ويندوز هيكتب كلامك.",
        }
    for engine in ("whisper", "vosk-transcriber"):
        if shutil.which(engine):
            return {"available": True, "engine": engine,
                    "how": f"محرك {engine} موجود على الجهاز."}
    return {
        "available": False,
        "reason": "مفيش محرك تعرف صوتي على الجهاز ده. على ويندوز "
                  "استخدم Win+H، أو اكتب لحد ما يتوفر محرك مجاني.",
    }

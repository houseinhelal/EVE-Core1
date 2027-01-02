"""EVE Voice Core (v0.30): EVE's own voice layer, honestly bounded.

What EVE owns here (real code, stdlib only, zero budget):
- WAV signal processing: validation, duration/rate/channels, RMS/peak
  level, silence and clipping detection, and gain normalization.
- Egyptian transcript cleanup before the brain sees the text.
- A female Egyptian voice identity (profile) and best-voice selection
  from whatever voices the OS actually offers.
- A continuous-conversation state machine with barge-in, turn/time
  bounds, and one central brain (``runtime.handle(text)``) shared by
  Windows and Android.

What EVE does NOT own and never claims:
- Microphone capture or speech recognition quality. Capture/STT come
  from the OS (Windows Win+H dictation, Android recognizer via the
  central-brain client) or from free local binaries *if* they are
  installed on the owner's device (whisper / vosk). Detection reports
  exactly what is present; a binary without its model is reported as
  degraded, not ready. No engine found -> text-only, said plainly.
- TTS quality. Speaking uses the OS voice (Windows SAPI, espeak,
  spd-say, say) when present; otherwise the reply is text only.

All subprocess use goes through injectable ``which``/``popen`` seams so
tests mock every external process: no real audio in tests.
"""

from __future__ import annotations

import io
import math
import re
import shutil
import struct
import subprocess
import sys
import time
import unicodedata
import wave
from dataclasses import dataclass, field
from enum import Enum

try:  # Reuse the brain's own Arabic folding so voice and typing agree.
    from .commands import normalize_arabic
except Exception:  # pragma: no cover - standalone import fallback
    try:
        from eve.commands import normalize_arabic  # type: ignore
    except Exception:  # pragma: no cover
        def normalize_arabic(text: str) -> str:
            text = unicodedata.normalize("NFKC", str(text))
            text = re.sub(r"[ً-ٰٟـ]", "", text)
            for src, dst in (("إ", "ا"), ("أ", "ا"), ("آ", "ا"),
                             ("ة", "ه"), ("ى", "ي"), ("ؤ", "و"),
                             ("ئ", "ي")):
                text = text.replace(src, dst)
            text = re.sub(r"[؟?!.،,؛:«»\"']", " ", text)
            return re.sub(r"\s+", " ", text).strip().lower()


# --------------------------------------------------------------------------
# Voice identity: one female Egyptian persona across every engine.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class VoiceProfile:
    """EVE's spoken identity, translated per engine at speak time."""

    name: str = "EVE"
    persona: str = "أنثى مصرية، صريحة ودافية، بتتكلم بالعامية المصرية"
    language: str = "ar-EG"
    gender: str = "female"
    # Engine-neutral knobs; each builder maps them to what it supports.
    rate_wpm: int = 165          # espeak/say words per minute
    sapi_rate: int = 0           # SAPI -10..10
    pitch: int = 60              # espeak 0..99 (50 = neutral)
    espeak_voice: str = "ar+f3"  # Arabic + female variant 3
    preferred_voice_names: tuple = (
        "hoda", "salma", "heba", "zira", "female", "أنثى")
    avoid_voice_names: tuple = ("naayf", "david", "male", "ذكر")

    def __post_init__(self):
        object.__setattr__(self, "rate_wpm",
                           max(80, min(320, int(self.rate_wpm))))
        object.__setattr__(self, "sapi_rate",
                           max(-10, min(10, int(self.sapi_rate))))
        object.__setattr__(self, "pitch",
                           max(0, min(99, int(self.pitch))))

    def as_dict(self) -> dict:
        return {
            "name": self.name, "persona": self.persona,
            "language": self.language, "gender": self.gender,
            "rate_wpm": self.rate_wpm, "sapi_rate": self.sapi_rate,
            "pitch": self.pitch, "espeak_voice": self.espeak_voice,
        }


DEFAULT_PROFILE = VoiceProfile()


def _voice_fields(voice) -> tuple[str, str, str]:
    """(name, culture, gender) from a str or dict voice description."""
    if isinstance(voice, dict):
        return (str(voice.get("name", "")), str(voice.get("culture", "")),
                str(voice.get("gender", "")))
    return str(voice), "", ""


def score_voice(voice, profile: VoiceProfile = DEFAULT_PROFILE) -> int:
    """Rank an OS voice for EVE's identity; higher is a better match."""
    name, culture, gender = _voice_fields(voice)
    hay = f"{name} {culture} {gender}".lower()
    score = 0
    if "ar-eg" in hay or "arabic (egypt" in hay or "مصر" in hay:
        score += 60
    elif culture.lower().startswith("ar") or "arabic" in hay \
            or "العربية" in hay or "عربي" in hay:
        score += 45
    if gender.lower() == "female" or "female" in hay or "أنثى" in hay:
        score += 30
    for i, pref in enumerate(profile.preferred_voice_names):
        if pref in hay:
            score += 20 - i
    for bad in profile.avoid_voice_names:
        if bad in hay and "female" not in hay:
            score -= 40
    return score


def select_voice(voices, profile: VoiceProfile = DEFAULT_PROFILE) -> dict:
    """Pick the best available OS voice; honest when there is none."""
    voices = list(voices or [])
    if not voices:
        return {"selected": None, "score": None,
                "reason": "مفيش أصوات معروضة من النظام، الرد هيبقى نص بس "
                          "لحد ما يتوفر صوت.",
                "candidates": []}
    scored = sorted(
        ({"voice": _voice_fields(v)[0], "score": score_voice(v, profile)}
         for v in voices),
        key=lambda c: c["score"], reverse=True)
    best = scored[0]
    reason = ("أقرب صوت متاح لهوية EVE (أنثى عربية/مصرية)."
              if best["score"] >= 45 else
              "ده أفضل صوت موجود على الجهاز، بس مش عربي/أنثى بالضرورة؛ "
              "الجودة على قد أصوات النظام.")
    return {"selected": best["voice"], "score": best["score"],
            "reason": reason, "candidates": scored}


# --------------------------------------------------------------------------
# Engine detection: report what exists, never invent a microphone.
# --------------------------------------------------------------------------

_CAPTURE_BINARIES = ("arecord", "sox", "rec", "ffmpeg")
_STT_BINARIES = ("whisper-cli", "whisper", "vosk-transcriber")
_TTS_BINARIES = ("espeak-ng", "espeak", "spd-say", "say")


def detect_engines(platform: str | None = None, which=shutil.which) -> dict:
    """Detect local capture/STT/TTS engines without running any of them."""
    platform = platform if platform is not None else sys.platform
    windows = platform.startswith("win")
    capture, stt, tts = [], [], []

    if windows:
        capture.append({
            "name": "Windows dictation (Win+H)", "available": True,
            "implemented_by_eve": False,
            "how": "اضغط Win+H في نافذة EVE واتكلم، ويندوز هيكتب كلامك. "
                   "ده إملاء من ويندوز نفسه، مش تسجيل مايك من EVE.",
        })
        stt.append({
            "name": "Windows dictation (Win+H)", "available": True,
            "implemented_by_eve": False, "needs_model": False,
            "how": "Win+H: ويندوز بيحوّل الكلام لنص وEVE بتستقبل النص.",
        })
        tts.append({
            "name": "Windows SAPI", "available": True,
            "implemented_by_eve": False,
            "how": "صوت ويندوز المثبت على الجهاز عبر PowerShell.",
        })

    for binary in _CAPTURE_BINARIES:
        path = which(binary)
        capture.append({
            "name": binary, "available": bool(path), "path": path,
            "implemented_by_eve": False,
            "how": (f"{binary} موجود؛ EVE تقدر تبني أمر تسجيل WAV بيه."
                    if path else f"{binary} مش مثبت على الجهاز ده."),
        })
    for binary in _STT_BINARIES:
        path = which(binary)
        stt.append({
            "name": binary, "available": bool(path), "path": path,
            "implemented_by_eve": False, "needs_model": True,
            "how": (f"{binary} موجود، بس لسه محتاج ملف موديل عربي على "
                    "الجهاز عشان يشتغل فعليًا." if path else
                    f"{binary} مش مثبت على الجهاز ده."),
        })
    if not windows:
        for binary in _TTS_BINARIES:
            path = which(binary)
            tts.append({
                "name": binary, "available": bool(path), "path": path,
                "implemented_by_eve": False,
                "how": (f"{binary} موجود للنطق المحلي." if path
                        else f"{binary} مش مثبت على الجهاز ده."),
            })

    return {
        "platform": platform,
        "capture": capture, "stt": stt, "tts": tts,
        "android": {
            "name": "Android central-brain client",
            "available": "via_pairing",
            "implemented_by_eve": False,
            "how": "الموبايل عميل رفيع: يسجل/يملي محليًا ويبعت النص أو "
                   "الصوت لعقل EVE المركزي بعد الاقتران، ومفيش عقل "
                   "منفصل على الموبايل.",
        },
        "honest_note": "EVE مش بتدّعي تسجيل مايك أو تعرف صوتي من عندها؛ "
                       "الالتقاط والتعرف من نظام التشغيل أو محرك محلي "
                       "مثبت فعلًا على جهازك.",
    }


def _first_available(entries):
    for entry in entries:
        if entry.get("available") is True:
            return entry
    return None


def pipeline_report(runtime=None, platform: str | None = None,
                    which=shutil.which) -> dict:
    """Per-stage availability: capture->normalize->transcribe->brain->speak."""
    engines = detect_engines(platform=platform, which=which)
    capture = _first_available(engines["capture"])
    stt = _first_available(engines["stt"])
    tts = _first_available(engines["tts"])
    brain_ok = runtime is not None and callable(
        getattr(runtime, "handle", None))

    def stage(name, status, engine, detail):
        return {"stage": name, "status": status, "engine": engine,
                "detail": detail}

    stages = [
        stage("capture",
              ("degraded" if capture and capture["name"] == "ffmpeg"
               else "available" if capture else "unavailable"),
              capture["name"] if capture else None,
              capture["how"] if capture else
              "مفيش وسيلة التقاط صوت على الجهاز ده؛ اكتب أو استخدم "
              "إملاء النظام لو متاح."),
        stage("normalize", "available", "EVE Voice Core",
              "تنظيف WAV (مستوى الصوت/الصمت) وتنظيف النص المصري قبل "
              "العقل — دي شغلانة EVE نفسها."),
        stage("transcribe",
              ("degraded" if stt and stt.get("needs_model")
               else "available" if stt else "unavailable"),
              stt["name"] if stt else None,
              stt["how"] if stt else
              "مفيش محرك تعرف صوتي؛ EVE مش هتخترع نص من صوت."),
        stage("brain",
              "available" if brain_ok else "unavailable",
              "central brain (runtime.handle)" if brain_ok else None,
              "نفس العقل المركزي لويندوز وأندرويد." if brain_ok else
              "العقل المركزي مش موصول في الاستدعاء ده."),
        stage("speak",
              "available" if tts else "unavailable",
              tts["name"] if tts else None,
              tts["how"] if tts else
              "مفيش محرك نطق؛ الرد نص بس، بصراحة."),
    ]
    return {"stages": stages, "engines": engines,
            "voice_profile": DEFAULT_PROFILE.as_dict()}


def build_capture_command(engine: str, output_path: str,
                          seconds: float = 10.0,
                          device: str | None = None) -> dict:
    """Build (never run) a WAV capture command for a present binary.

    16 kHz mono 16-bit: what local STT engines expect, light on 8GB RAM.
    ffmpeg needs an explicit input device, so without one it refuses
    instead of guessing the owner's microphone.
    """
    seconds = max(1.0, min(120.0, float(seconds)))
    if engine == "arecord":
        argv = ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1",
                "-d", str(int(seconds)), output_path]
    elif engine in ("sox", "rec"):
        argv = [engine, "-d", "-r", "16000", "-c", "1", "-b", "16",
                output_path, "trim", "0", str(seconds)]
    elif engine == "ffmpeg":
        if not device:
            return {"available": False, "argv": None,
                    "reason": "ffmpeg محتاج اسم جهاز المايك صراحةً؛ "
                              "EVE مش هتخمّن جهازك."}
        argv = ["ffmpeg", "-y", "-f", "alsa", "-i", device,
                "-t", str(seconds), "-ar", "16000", "-ac", "1",
                output_path]
    else:
        return {"available": False, "argv": None,
                "reason": f"محرك التقاط غير معروف: {engine}"}
    return {"available": True, "argv": argv, "engine": engine,
            "format": "WAV 16kHz mono 16-bit"}


def build_transcribe_command(engine: str, wav_path: str,
                             model_path: str | None = None) -> dict:
    """Build (never run) a local STT command; models are never assumed."""
    if engine in ("whisper-cli", "whisper"):
        if not model_path:
            return {"available": False, "argv": None,
                    "reason": "whisper محتاج ملف موديل على الجهاز؛ "
                              "من غيره مفيش تعرف صوتي فعلي."}
        if engine == "whisper-cli":
            argv = [engine, "-m", model_path, "-f", wav_path,
                    "-l", "ar", "--no-timestamps"]
        else:
            argv = [engine, wav_path, "--language", "ar",
                    "--model", model_path, "--output_format", "txt"]
        return {"available": True, "argv": argv, "engine": engine}
    if engine == "vosk-transcriber":
        if not model_path:
            return {"available": False, "argv": None,
                    "reason": "vosk محتاج موديل عربي على الجهاز؛ "
                              "من غيره مفيش تعرف صوتي فعلي."}
        return {"available": True, "engine": engine,
                "argv": [engine, "-i", wav_path, "-m", model_path]}
    return {"available": False, "argv": None,
            "reason": f"محرك تعرف غير معروف: {engine}"}


# --------------------------------------------------------------------------
# WAV handling: real signal processing EVE owns (stdlib wave only).
# --------------------------------------------------------------------------

def _decode_samples(raw: bytes, sample_width: int) -> list[float]:
    """PCM samples normalized to -1.0..1.0 (8/16/24/32-bit)."""
    if sample_width == 1:  # unsigned 8-bit
        return [(b - 128) / 128.0 for b in raw]
    if sample_width == 2:
        count = len(raw) // 2
        return [s / 32768.0 for s in struct.unpack(f"<{count}h", raw[:count * 2])]
    if sample_width == 3:
        out = []
        for i in range(0, len(raw) - 2, 3):
            value = raw[i] | (raw[i + 1] << 8) | (raw[i + 2] << 16)
            if value & 0x800000:
                value -= 0x1000000
            out.append(value / 8388608.0)
        return out
    if sample_width == 4:
        count = len(raw) // 4
        return [s / 2147483648.0
                for s in struct.unpack(f"<{count}i", raw[:count * 4])]
    raise ValueError(f"عرض عينة غير مدعوم: {sample_width} بايت")


def analyze_wav(data: bytes, silence_threshold: float = 0.01) -> dict:
    """Validate and analyze WAV bytes; never raises on bad input."""
    if not data:
        return {"valid": False, "error": "مفيش بيانات صوت أصلًا."}
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels = wav.getnchannels()
            sample_width = wav.getsampwidth()
            sample_rate = wav.getframerate()
            frames = wav.getnframes()
            raw = wav.readframes(frames)
    except (wave.Error, EOFError, struct.error) as error:
        return {"valid": False,
                "error": f"الملف مش WAV صالح: {error}"}
    if sample_rate <= 0 or channels <= 0:
        return {"valid": False, "error": "بيانات WAV ناقصة (معدل/قنوات)."}
    try:
        samples = _decode_samples(raw, sample_width)
    except ValueError as error:
        return {"valid": False, "error": str(error)}

    duration = frames / float(sample_rate)
    if samples:
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        peak = max(abs(s) for s in samples)
        silent = sum(1 for s in samples
                     if abs(s) < silence_threshold) / len(samples)
        clipped = sum(1 for s in samples if abs(s) >= 0.999) / len(samples)
    else:
        rms = peak = clipped = 0.0
        silent = 1.0
    is_silent = rms < silence_threshold
    if is_silent:
        advice = "الصوت صامت تقريبًا؛ قرّب من المايك واتكلم تاني."
    elif clipped > 0.01:
        advice = "الصوت عالي وبيتقطّع (clipping)؛ بعّد عن المايك شوية."
    elif peak < 0.1:
        advice = "الصوت واطي؛ EVE هترفع مستواه قبل التعرف."
    else:
        advice = "مستوى الصوت كويس للتعرف."
    return {
        "valid": True, "duration_sec": round(duration, 3),
        "sample_rate": sample_rate, "channels": channels,
        "sample_width_bits": sample_width * 8, "frames": frames,
        "rms": round(rms, 6), "peak": round(peak, 6),
        "silence_ratio": round(silent, 4), "is_silent": is_silent,
        "clipped_ratio": round(clipped, 4), "advice": advice,
    }


def normalize_wav(data: bytes, target_peak: float = 0.9,
                  max_gain: float = 10.0) -> dict:
    """Gain-normalize 16-bit WAV bytes toward ``target_peak``.

    Silence is returned untouched (amplifying silence only amplifies
    noise); gain is capped so a whisper never becomes a blast.
    """
    info = analyze_wav(data)
    if not info["valid"]:
        return {"ok": False, "data": None, "gain": 1.0,
                "error": info["error"]}
    if info["is_silent"] or info["peak"] == 0:
        return {"ok": True, "data": data, "gain": 1.0,
                "note": "صمت؛ مفيش رفع مستوى."}
    gain = min(max_gain, target_peak / info["peak"])
    if abs(gain - 1.0) < 0.01:
        return {"ok": True, "data": data, "gain": 1.0,
                "note": "المستوى مظبوط أصلًا."}
    with wave.open(io.BytesIO(data), "rb") as wav:
        params = wav.getparams()
        raw = wav.readframes(wav.getnframes())
    samples = _decode_samples(raw, params.sampwidth)
    scaled = [max(-1.0, min(1.0, s * gain)) for s in samples]
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(params.nchannels)
        wav.setsampwidth(2)
        wav.setframerate(params.framerate)
        wav.writeframes(b"".join(
            struct.pack("<h", int(s * 32767)) for s in scaled))
    return {"ok": True, "data": out.getvalue(), "gain": round(gain, 3),
            "note": f"اترفع/اتظبط مستوى الصوت ×{gain:.2f}."}


# --------------------------------------------------------------------------
# Egyptian speech understanding: clean the transcript before the brain.
# --------------------------------------------------------------------------

# Keys are post-normalize_arabic forms (ة->ه, إ/أ->ا, ى->ي).
_DIALECT_VARIANTS = {
    "عاوز": "عايز", "عاوزه": "عايزه", "عايزين": "عايزين",
    "دلوقت": "دلوقتي", "دلوقتى": "دلوقتي", "هلق": "دلوقتي",
    "علشان": "عشان", "عشان": "عشان", "لاجل": "عشان",
    "ازيك": "ازيك", "ازايك": "ازيك", "ازي": "ازاي",
    "كده": "كده", "كدا": "كده", "هيك": "كده",
    "ايف": "eve", "ايفا": "eve", "ايفي": "eve",
    "افتحيلي": "افتحي", "اعمليلي": "اعملي", "قوللي": "قولي",
    "وريني": "وريني", "شوفلي": "شوفي", "هاتلي": "هاتي",
    "ابعتلي": "ابعتي", "اكتبلي": "اكتبي", "احسبلي": "احسبي",
    "فكرني": "فكرني", "صحيني": "صحيني",
    "مش": "مش", "موش": "مش", "مو": "مش",
    "اوي": "اوي", "قوي": "اوي", "جدا": "اوي",
    "بكره": "بكره",
    "النهارده": "النهارده", "اليوم": "النهارده",
    "ايه": "ايه", "ايش": "ايه", "شو": "ايه",
    "فين": "فين", "وين": "فين",
    "امتى": "امتى", "متى": "امتى",
    "ليه": "ليه", "ليش": "ليه",
}
_FILLERS = {"يعني", "امم", "همم", "ااه", "اه", "اها", "ممم", "اااه",
            "طب", "طيب"}
_END_PHRASES = ("اقفلي", "اقفل", "مع السلامه", "خلاص كده", "كفايه كده",
                "انهي المكالمه", "اقفلي المكالمه")


def clean_transcript(text: str) -> dict:
    """Normalize an Egyptian transcript for the central brain.

    Folds spelling (via ``eve.commands.normalize_arabic``), maps dialect
    variants to the forms the brain knows, drops leading filler words
    and stuttered repeats. Meaningful words are never dropped: fillers
    only come off the front, and only while real words remain.
    """
    original = str(text or "")
    normalized = normalize_arabic(original)
    words = normalized.split()
    removed, replacements = [], {}

    while len(words) > 1 and words[0] in _FILLERS:
        removed.append(words.pop(0))
    cleaned = []
    for word in words:
        mapped = _DIALECT_VARIANTS.get(word, word)
        if mapped != word:
            replacements[word] = mapped
        if cleaned and cleaned[-1] == mapped and mapped not in ("لا",):
            removed.append(word)  # stutter: "افتح افتح" -> "افتح"
            continue
        cleaned.append(mapped)
    result = " ".join(cleaned)
    return {
        "original": original, "normalized": normalized,
        "cleaned": result, "removed_fillers": removed,
        "replacements": replacements,
        "is_end_phrase": any(p in result for p in _END_PHRASES),
        "is_empty": not result,
    }


def normalize_transcript(text: str) -> str:
    """Just the cleaned text, for callers that only need the string."""
    return clean_transcript(text)["cleaned"]


# --------------------------------------------------------------------------
# Speaking: OS voice via subprocess, interruptible, honest fallback.
# --------------------------------------------------------------------------

def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def sapi_voice_enumeration_command() -> list[str]:
    """PowerShell command listing installed SAPI voices (name|culture|gender)."""
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.GetInstalledVoices() | ForEach-Object { "
        "$v = $_.VoiceInfo; "
        "\"$($v.Name)|$($v.Culture.Name)|$($v.Gender)\" }")
    return ["powershell", "-NoProfile", "-Command", script]


def parse_sapi_voices(output: str) -> list[dict]:
    voices = []
    for line in str(output or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if parts and parts[0]:
            voices.append({
                "name": parts[0],
                "culture": parts[1] if len(parts) > 1 else "",
                "gender": parts[2] if len(parts) > 2 else "",
            })
    return voices


def build_speak_command(text: str, profile: VoiceProfile = DEFAULT_PROFILE,
                        platform: str | None = None,
                        which=shutil.which,
                        voice: str | None = None) -> dict:
    """Build (never run) the TTS command for this platform/engine."""
    platform = platform if platform is not None else sys.platform
    text = str(text or "").strip()
    if not text:
        return {"available": False, "argv": None, "engine": None,
                "reason": "مفيش نص يتنطق."}
    safe_text = text if not text.startswith("-") else " " + text

    if platform.startswith("win"):
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Rate = {profile.sapi_rate}; ")
        if voice:
            script += f"$s.SelectVoice({_ps_quote(voice)}); "
        script += f"$s.Speak({_ps_quote(text)})"
        return {"available": True, "engine": "Windows SAPI",
                "argv": ["powershell", "-NoProfile", "-Command", script],
                "voice": voice, "rate_applied": True,
                "pitch_applied": False,
                "note": "SAPI مش بيدعم تغيير طبقة الصوت مباشرة؛ "
                        "الهوية من اختيار الصوت نفسه."}
    for engine in _TTS_BINARIES:
        if not which(engine):
            continue
        if engine in ("espeak-ng", "espeak"):
            argv = [engine, "-v", voice or profile.espeak_voice,
                    "-s", str(profile.rate_wpm),
                    "-p", str(profile.pitch), safe_text]
            return {"available": True, "engine": engine, "argv": argv,
                    "voice": voice or profile.espeak_voice,
                    "rate_applied": True, "pitch_applied": True}
        if engine == "spd-say":
            rate = max(-100, min(100, profile.rate_wpm - 165))
            pitch = max(-100, min(100, (profile.pitch - 50) * 2))
            argv = [engine, "-l", profile.language, "-r", str(rate),
                    "-p", str(pitch), safe_text]
            return {"available": True, "engine": engine, "argv": argv,
                    "voice": voice, "rate_applied": True,
                    "pitch_applied": True}
        if engine == "say":  # macOS
            argv = [engine, "-r", str(profile.rate_wpm)]
            if voice:
                argv += ["-v", voice]
            argv.append(safe_text)
            return {"available": True, "engine": engine, "argv": argv,
                    "voice": voice, "rate_applied": True,
                    "pitch_applied": False}
    return {"available": False, "argv": None, "engine": None,
            "reason": "مفيش محرك نطق على الجهاز ده، الرد مكتوب بس."}


class SpeechHandle:
    """Interruptible handle over one speaking subprocess (barge-in)."""

    def __init__(self, process, engine: str):
        self.process = process
        self.engine = engine
        self.interrupted = False

    def poll(self):
        return self.process.poll()

    def interrupt(self) -> bool:
        """Stop speech now; True if a live process was stopped."""
        if self.process.poll() is not None:
            return False
        self.interrupted = True
        try:
            self.process.terminate()
        except Exception:
            return False
        return True

    def wait(self, timeout: float | None = None) -> dict:
        try:
            code = self.process.wait(timeout=timeout)
            return {"finished": True, "returncode": code,
                    "interrupted": self.interrupted}
        except subprocess.TimeoutExpired:
            self.interrupt()
            try:
                self.process.wait(timeout=2)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            return {"finished": False, "returncode": None,
                    "interrupted": True, "reason": "انتهت مهلة النطق."}


class VoiceSynthesizer:
    """Speaks with EVE's profile through the OS voice, or says it can't."""

    def __init__(self, profile: VoiceProfile = DEFAULT_PROFILE,
                 platform: str | None = None, which=shutil.which,
                 popen=subprocess.Popen, voice: str | None = None):
        self.profile = profile
        self.platform = platform
        self.which = which
        self.popen = popen
        self.voice = voice
        self.current: SpeechHandle | None = None

    def available(self) -> dict:
        built = build_speak_command("اختبار", self.profile,
                                    platform=self.platform,
                                    which=self.which, voice=self.voice)
        return {"available": built["available"],
                "engine": built.get("engine"),
                "reason": built.get("reason")}

    def speak(self, text: str, wait: bool = False,
              timeout: float = 60.0) -> dict:
        built = build_speak_command(text, self.profile,
                                    platform=self.platform,
                                    which=self.which, voice=self.voice)
        if not built["available"]:
            return {"spoken": False, "started": False, "handle": None,
                    "engine": None, "reason": built["reason"],
                    "text_only": True}
        self.interrupt()  # never talk over herself
        try:
            process = self.popen(built["argv"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        except Exception as error:
            return {"spoken": False, "started": False, "handle": None,
                    "engine": built["engine"], "text_only": True,
                    "reason": f"محرك النطق فشل يبدأ: {error}"}
        self.current = SpeechHandle(process, built["engine"])
        result = {"spoken": True, "started": True, "handle": self.current,
                  "engine": built["engine"], "voice": built.get("voice"),
                  "text_only": False}
        if wait:
            result.update(self.current.wait(timeout=timeout))
            result["spoken"] = bool(result.get("finished"))
        return result

    def interrupt(self) -> bool:
        if self.current is not None:
            stopped = self.current.interrupt()
            if stopped:
                self.current = None
            return stopped
        return False


# --------------------------------------------------------------------------
# Continuous conversation: one brain, turn-taking, barge-in, bounds.
# --------------------------------------------------------------------------

class VoiceState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"


@dataclass
class ContinuousConversation:
    """Call-like loop over the central brain.

    ``runtime`` is duck-typed: anything with ``handle(text) -> reply``
    (str, or dict with reply/text). The same instance serves Windows
    and the Android thin client; there is no second brain.
    Transcripts arrive from OS dictation / a local STT engine / the
    Android client — this class never fabricates one from raw audio.
    """

    runtime: object
    synthesizer: VoiceSynthesizer | None = None
    profile: VoiceProfile = DEFAULT_PROFILE
    max_turns: int = 50
    max_seconds: float = 1800.0
    speak_replies: bool = True
    clock: object = time.monotonic

    state: VoiceState = field(default=VoiceState.IDLE, init=False)
    turns: list = field(default_factory=list, init=False)
    transitions: list = field(default_factory=list, init=False)
    _started_at: float | None = field(default=None, init=False)
    _interrupt_requested: bool = field(default=False, init=False)

    def _go(self, state: VoiceState, why: str = ""):
        self.transitions.append(
            {"from": self.state.value, "to": state.value, "why": why})
        self.state = state

    def _bound_hit(self) -> str | None:
        if len(self.turns) >= self.max_turns:
            return f"وصلنا لحد {self.max_turns} دور في المكالمة دي."
        if self._started_at is not None and \
                self.clock() - self._started_at > self.max_seconds:
            return "وصلنا لحد مدة المكالمة."
        return None

    def start(self, greeting: str | None = None) -> dict:
        if self.state is not VoiceState.IDLE:
            return {"ok": False, "state": self.state.value,
                    "error": "المكالمة شغالة أصلًا."}
        self._started_at = self.clock()
        self._interrupt_requested = False
        self._go(VoiceState.LISTENING, "start")
        greeting = greeting or "أهلًا يا حسين، أنا EVE وسامعاك. قول طلبك."
        spoken = self._speak(greeting)
        return {"ok": True, "state": self.state.value,
                "greeting": greeting, "spoken": spoken,
                "profile": self.profile.as_dict()}

    def _speak(self, text: str) -> dict:
        if not self.speak_replies or self.synthesizer is None:
            return {"spoken": False, "text_only": True,
                    "reason": "النطق مش مفعّل؛ الرد نص بس."}
        return self.synthesizer.speak(text, wait=False)

    def handle_transcript(self, text: str) -> dict:
        """One full turn: clean -> brain -> speak -> back to listening."""
        if self.state is VoiceState.IDLE:
            return {"ok": False, "state": self.state.value,
                    "error": "المكالمة ما بدأتش."}
        if self.state is VoiceState.SPEAKING:
            # Speaking over her = barge-in, then take the new turn.
            self.interrupt("barge_in")
        bound = self._bound_hit()
        if bound:
            self._go(VoiceState.IDLE, "bound")
            return {"ok": False, "state": self.state.value,
                    "error": bound, "ended": True}

        cleaned = clean_transcript(text)
        if cleaned["is_empty"]:
            return {"ok": False, "state": self.state.value,
                    "error": "ما سمعتش كلام واضح؛ قول تاني.",
                    "cleaned": cleaned}
        if cleaned["is_end_phrase"]:
            return self.stop(farewell=True)

        self._go(VoiceState.THINKING, "transcript")
        self._interrupt_requested = False
        try:
            reply = self.runtime.handle(cleaned["cleaned"])
        except Exception as error:
            self._go(VoiceState.LISTENING, "brain_error")
            return {"ok": False, "state": self.state.value,
                    "error": f"العقل المركزي وقع في خطأ: {error}",
                    "cleaned": cleaned}
        if isinstance(reply, dict):
            reply = reply.get("reply") or reply.get("text") or str(reply)
        reply = str(reply)
        self.turns.append({"heard": cleaned["original"],
                           "cleaned": cleaned["cleaned"],
                           "reply": reply})

        if self._interrupt_requested:
            self._go(VoiceState.INTERRUPTED, "interrupt_during_thinking")
            self._go(VoiceState.LISTENING, "ready_again")
            return {"ok": True, "state": self.state.value, "reply": reply,
                    "spoken": {"spoken": False, "interrupted": True},
                    "cleaned": cleaned, "turn": len(self.turns)}

        self._go(VoiceState.SPEAKING, "reply")
        spoken = self._speak(reply)
        handle = spoken.get("handle")
        if handle is None or handle.poll() is not None:
            # Text-only or already finished: straight back to listening,
            # no button press needed for the next turn.
            self._go(VoiceState.LISTENING, "reply_done")
        return {"ok": True, "state": self.state.value, "reply": reply,
                "spoken": spoken, "cleaned": cleaned,
                "turn": len(self.turns)}

    def submit_audio(self, wav_bytes: bytes,
                     transcript: str | None = None) -> dict:
        """Accept recorded WAV; transcribe only via a real transcript.

        Without a transcript from OS dictation / local STT / Android,
        EVE analyzes the audio and asks for transcription — she does
        not invent words she did not hear.
        """
        info = analyze_wav(wav_bytes)
        if not info["valid"]:
            return {"ok": False, "state": self.state.value,
                    "error": info["error"], "audio": info}
        if info["is_silent"]:
            return {"ok": False, "state": self.state.value,
                    "error": info["advice"], "audio": info}
        if not transcript:
            normalized = normalize_wav(wav_bytes)
            return {"ok": False, "state": self.state.value,
                    "needs_transcription": True, "audio": info,
                    "normalized_gain": normalized.get("gain"),
                    "error": "الصوت وصل وسليم، بس مفيش محرك تعرف صوتي "
                             "يحوّله لنص هنا؛ استخدم إملاء النظام "
                             "(Win+H) أو محرك محلي مثبت."}
        result = self.handle_transcript(transcript)
        result["audio"] = info
        return result

    def finish_speaking(self) -> dict:
        """Mark the spoken reply done; back to listening."""
        if self.state is VoiceState.SPEAKING:
            self._go(VoiceState.LISTENING, "speech_finished")
        return {"ok": True, "state": self.state.value}

    def interrupt(self, reason: str = "barge_in") -> dict:
        """Barge-in: stop speech now and return to listening."""
        if self.state is VoiceState.SPEAKING:
            stopped = bool(self.synthesizer
                           and self.synthesizer.interrupt())
            self._go(VoiceState.INTERRUPTED, reason)
            self._go(VoiceState.LISTENING, "ready_again")
            return {"ok": True, "state": self.state.value,
                    "stopped_speech": stopped, "reason": reason}
        if self.state is VoiceState.THINKING:
            # The brain call is synchronous; flag it so the reply is
            # not spoken over the owner when it returns.
            self._interrupt_requested = True
            return {"ok": True, "state": self.state.value,
                    "stopped_speech": False, "reason": reason,
                    "note": "هوقف النطق أول ما الرد يجهز."}
        return {"ok": True, "state": self.state.value,
                "stopped_speech": False, "reason": reason}

    def run_turns(self, transcripts) -> dict:
        """Continuous turn-taking over supplied transcripts (no buttons).

        The iterable is whatever the capture/STT layer yields; bounds
        and end phrases stop the loop cleanly.
        """
        if self.state is VoiceState.IDLE:
            self.start()
        results = []
        for text in transcripts:
            if self.state is VoiceState.IDLE:
                break
            result = self.handle_transcript(text)
            results.append(result)
            if result.get("ended") or self.state is VoiceState.IDLE:
                break
            if self.state is VoiceState.SPEAKING:
                self.finish_speaking()
        return {"turns": len(self.turns), "state": self.state.value,
                "results": results}

    def stop(self, farewell: bool = False) -> dict:
        if self.synthesizer is not None:
            self.synthesizer.interrupt()
        was = self.state
        if was is not VoiceState.IDLE:
            self._go(VoiceState.IDLE, "stop")
        message = (f"مع السلامة يا حسين. اتكلمنا {len(self.turns)} مرة."
                   if farewell else "قفلت المكالمة.")
        return {"ok": True, "state": self.state.value, "ended": True,
                "reply": message, "turns": len(self.turns)}


# --------------------------------------------------------------------------
# Android: thin client of the same central brain, never a second brain.
# --------------------------------------------------------------------------

def android_adapter_description() -> dict:
    return {
        "role": "thin_client",
        "brain": "central",
        "separate_brain_on_phone": False,
        "pairing": "اقتران آمن مع العقل المركزي (كود اقتران + توكن "
                   "جهاز) قبل أي محادثة؛ من غير اقتران مفيش وصول.",
        "capture": "مايك الموبايل عبر Android SpeechRecognizer "
                   "(ar-EG لو متاح) أو تسجيل WAV 16kHz mono.",
        "sends": ["نص مفرّغ محليًا", "أو WAV مع بياناته (مدة/مستوى)"],
        "receives": ["نص الرد من العقل المركزي",
                     "هوية الصوت (بروفايل EVE) للنطق المحلي"],
        "speak": "Android TTS محلي بصوت عربي أنثى لو متاح، بنفس "
                 "بروفايل EVE؛ لو مش متاح الرد نص بس بصراحة.",
        "barge_in": "زرار/لمس أو كشف كلام أثناء النطق يوقف TTS "
                    "ويرجع للاستماع، زي ويندوز بالظبط.",
        "offline": "من غير اتصال بالعقل المركزي مفيش رد مخترع؛ "
                   "الرسالة تتخزن وتتبعت لما الاتصال يرجع.",
        "memory": "الذاكرة والسياق عند العقل المركزي بس؛ الموبايل "
                  "مش بيحتفظ بعقل أو ذاكرة منفصلة.",
        "profile": DEFAULT_PROFILE.as_dict(),
    }

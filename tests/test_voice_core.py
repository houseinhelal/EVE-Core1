"""v0.30 EVE Voice Core: state machine, barge-in, WAV, dialect, honesty.

Every subprocess is mocked; no real audio device is touched.
"""

import io
import math
import struct
import subprocess
import unittest
import wave
from unittest import mock

from eve.voice_core import (
    ContinuousConversation, VoiceProfile, VoiceState, VoiceSynthesizer,
    analyze_wav, android_adapter_description, build_capture_command,
    build_speak_command, build_transcribe_command, clean_transcript,
    detect_engines, normalize_transcript, normalize_wav, parse_sapi_voices,
    pipeline_report, sapi_voice_enumeration_command, select_voice,
)


def make_wav(seconds=0.5, rate=16000, channels=1, amplitude=0.5,
             freq=440.0):
    frames = int(seconds * rate)
    raw = b""
    for i in range(frames):
        value = int(amplitude * 32767 * math.sin(2 * math.pi * freq * i / rate))
        raw += struct.pack("<h", value) * channels
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(raw)
    return out.getvalue()


class FakeProcess:
    def __init__(self, argv):
        self.argv = argv
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class FakeRuntime:
    def __init__(self, reply="تمام، عملتها."):
        self.reply = reply
        self.seen = []

    def handle(self, text):
        self.seen.append(text)
        return self.reply


def fake_synth(processes, platform="linux"):
    def popen(argv, **kwargs):
        proc = FakeProcess(argv)
        processes.append(proc)
        return proc
    return VoiceSynthesizer(
        platform=platform,
        which=lambda name: "/usr/bin/" + name if name == "espeak" else None,
        popen=popen)


class WavTests(unittest.TestCase):
    def test_analyze_tone(self):
        info = analyze_wav(make_wav(seconds=0.5, amplitude=0.5))
        self.assertTrue(info["valid"])
        self.assertAlmostEqual(info["duration_sec"], 0.5, places=2)
        self.assertEqual(info["sample_rate"], 16000)
        self.assertEqual(info["channels"], 1)
        self.assertGreater(info["rms"], 0.3)
        self.assertFalse(info["is_silent"])

    def test_analyze_silence_and_stereo(self):
        silent = analyze_wav(make_wav(amplitude=0.0))
        self.assertTrue(silent["is_silent"])
        self.assertEqual(silent["silence_ratio"], 1.0)
        stereo = analyze_wav(make_wav(channels=2, rate=8000))
        self.assertEqual(stereo["channels"], 2)
        self.assertEqual(stereo["sample_rate"], 8000)

    def test_invalid_wav_never_raises(self):
        for bad in (b"", b"not a wav at all", b"RIFFxxxx"):
            self.assertFalse(analyze_wav(bad)["valid"])

    def test_normalize_quiet_and_silence(self):
        quiet = make_wav(amplitude=0.1)
        result = normalize_wav(quiet)
        self.assertTrue(result["ok"])
        self.assertGreater(result["gain"], 2.0)
        self.assertGreater(analyze_wav(result["data"])["peak"], 0.8)
        silent = make_wav(amplitude=0.0)
        untouched = normalize_wav(silent)
        self.assertEqual(untouched["gain"], 1.0)
        self.assertEqual(untouched["data"], silent)


class TranscriptTests(unittest.TestCase):
    def test_egyptian_variants_and_filler(self):
        cleaned = clean_transcript("يعني أنا عاوز أعرف إزاي أفتح الملف دلوقت")
        self.assertEqual(
            cleaned["cleaned"], "انا عايز اعرف ازاي افتح الملف دلوقتي")
        self.assertIn("يعني", cleaned["removed_fillers"])

    def test_stutter_and_eve_name(self):
        self.assertEqual(normalize_transcript("يا ايف افتح افتح النور"),
                         "يا eve افتح النور")

    def test_meaningful_words_survive(self):
        # بص = "look" is a real command, not filler.
        self.assertEqual(normalize_transcript("بص على الصورة دي"),
                         "بص علي الصوره دي")

    def test_end_phrase_and_empty(self):
        self.assertTrue(clean_transcript("خلاص كده مع السلامة")
                        ["is_end_phrase"])
        self.assertTrue(clean_transcript("   ")["is_empty"])


class EngineHonestyTests(unittest.TestCase):
    def test_no_engines_no_claims(self):
        engines = detect_engines(platform="linux", which=lambda n: None)
        for group in ("capture", "stt", "tts"):
            self.assertFalse(any(e["available"] for e in engines[group]))
            self.assertFalse(any(e["implemented_by_eve"]
                                 for e in engines[group]))
        report = pipeline_report(runtime=FakeRuntime(), platform="linux",
                                 which=lambda n: None)
        stages = {s["stage"]: s["status"] for s in report["stages"]}
        self.assertEqual(stages["capture"], "unavailable")
        self.assertEqual(stages["transcribe"], "unavailable")
        self.assertEqual(stages["speak"], "unavailable")
        self.assertEqual(stages["normalize"], "available")
        self.assertEqual(stages["brain"], "available")

    def test_windows_dictation_is_os_not_eve(self):
        engines = detect_engines(platform="win32", which=lambda n: None)
        win_h = engines["stt"][0]
        self.assertTrue(win_h["available"])
        self.assertFalse(win_h["implemented_by_eve"])
        self.assertIn("Win+H", win_h["how"])

    def test_whisper_binary_without_model_is_degraded(self):
        which = lambda n: "/usr/bin/whisper" if n == "whisper" else None
        report = pipeline_report(runtime=FakeRuntime(), platform="linux",
                                 which=which)
        stages = {s["stage"]: s["status"] for s in report["stages"]}
        self.assertEqual(stages["transcribe"], "degraded")
        refused = build_transcribe_command("whisper", "a.wav")
        self.assertFalse(refused["available"])
        built = build_transcribe_command("whisper-cli", "a.wav",
                                         model_path="ggml-ar.bin")
        self.assertTrue(built["available"])
        self.assertIn("-l", built["argv"])

    def test_capture_command_refuses_to_guess_mic(self):
        self.assertFalse(build_capture_command("ffmpeg", "a.wav")
                         ["available"])
        built = build_capture_command("arecord", "a.wav", seconds=5)
        self.assertTrue(built["available"])
        self.assertIn("16000", built["argv"])


class VoiceIdentityTests(unittest.TestCase):
    def test_profile_clamps(self):
        profile = VoiceProfile(rate_wpm=9999, pitch=-5, sapi_rate=99)
        self.assertEqual(profile.rate_wpm, 320)
        self.assertEqual(profile.pitch, 0)
        self.assertEqual(profile.sapi_rate, 10)
        self.assertEqual(profile.language, "ar-EG")
        self.assertEqual(profile.gender, "female")

    def test_select_best_voice(self):
        voices = [
            {"name": "Microsoft Naayf", "culture": "ar-SA",
             "gender": "Male"},
            {"name": "Microsoft Zira", "culture": "en-US",
             "gender": "Female"},
            {"name": "Microsoft Hoda", "culture": "ar-EG",
             "gender": "Female"},
        ]
        picked = select_voice(voices)
        self.assertEqual(picked["selected"], "Microsoft Hoda")
        self.assertIsNone(select_voice([])["selected"])

    def test_sapi_enumeration_and_parse(self):
        argv = sapi_voice_enumeration_command()
        self.assertEqual(argv[0], "powershell")
        self.assertIn("GetInstalledVoices", argv[-1])
        parsed = parse_sapi_voices(
            "Microsoft Hoda|ar-EG|Female\nMicrosoft Naayf|ar-SA|Male\n")
        self.assertEqual(parsed[0]["culture"], "ar-EG")
        self.assertEqual(len(parsed), 2)

    def test_espeak_command_uses_profile(self):
        built = build_speak_command(
            "أهلا", platform="linux",
            which=lambda n: "/usr/bin/espeak" if n == "espeak" else None)
        self.assertTrue(built["available"])
        self.assertIn("ar+f3", built["argv"])
        self.assertTrue(built["pitch_applied"])

    def test_sapi_command_escapes_and_admits_pitch_limit(self):
        built = build_speak_command("it's EVE", platform="win32",
                                    which=lambda n: None,
                                    voice="Microsoft Hoda")
        self.assertIn("it''s EVE", built["argv"][-1])
        self.assertIn("SelectVoice", built["argv"][-1])
        self.assertFalse(built["pitch_applied"])

    def test_no_tts_engine_text_only(self):
        built = build_speak_command("أهلا", platform="linux",
                                    which=lambda n: None)
        self.assertFalse(built["available"])
        synth = VoiceSynthesizer(platform="linux", which=lambda n: None,
                                 popen=mock.Mock(side_effect=AssertionError))
        result = synth.speak("أهلا")
        self.assertFalse(result["spoken"])
        self.assertTrue(result["text_only"])


class SynthesizerTests(unittest.TestCase):
    def test_speak_and_interrupt_mocked(self):
        processes = []
        synth = fake_synth(processes)
        result = synth.speak("أهلا يا حسين")
        self.assertTrue(result["started"])
        self.assertEqual(result["engine"], "espeak")
        self.assertTrue(synth.interrupt())
        self.assertTrue(processes[-1].terminated)

    def test_wait_timeout_stops_process(self):
        processes = []
        synth = fake_synth(processes)
        result = synth.speak("كلام طويل")
        handle = result["handle"]
        calls = {"n": 0}

        def flaky_wait(timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise subprocess.TimeoutExpired("espeak", timeout)
            return -15
        handle.process.wait = flaky_wait
        outcome = handle.wait(timeout=1)
        self.assertFalse(outcome["finished"])
        self.assertTrue(handle.process.terminated)


class ConversationTests(unittest.TestCase):
    def test_turn_cycle_text_only(self):
        runtime = FakeRuntime()
        convo = ContinuousConversation(runtime)
        self.assertEqual(convo.state, VoiceState.IDLE)
        self.assertFalse(convo.handle_transcript("سلام")["ok"])
        convo.start()
        self.assertEqual(convo.state, VoiceState.LISTENING)
        result = convo.handle_transcript("يعني عاوز افتح الملف")
        self.assertTrue(result["ok"])
        self.assertEqual(runtime.seen, ["عايز افتح الملف"])
        self.assertEqual(convo.state, VoiceState.LISTENING)
        self.assertFalse(result["spoken"]["spoken"])  # honest text-only
        ended = convo.handle_transcript("خلاص كده")
        self.assertTrue(ended["ended"])
        self.assertEqual(convo.state, VoiceState.IDLE)

    def test_barge_in_stops_speech_returns_to_listening(self):
        processes = []
        convo = ContinuousConversation(
            FakeRuntime(), synthesizer=fake_synth(processes))
        convo.start()
        result = convo.handle_transcript("احكيلي حكاية")
        self.assertEqual(convo.state, VoiceState.SPEAKING)
        self.assertTrue(result["spoken"]["started"])
        barged = convo.interrupt()
        self.assertTrue(barged["stopped_speech"])
        self.assertEqual(convo.state, VoiceState.LISTENING)
        self.assertTrue(processes[-1].terminated)
        path = [(t["from"], t["to"]) for t in convo.transitions]
        self.assertIn(("speaking", "interrupted"), path)
        self.assertIn(("interrupted", "listening"), path)

    def test_speaking_over_her_is_barge_in_then_new_turn(self):
        processes = []
        runtime = FakeRuntime()
        convo = ContinuousConversation(
            runtime, synthesizer=fake_synth(processes))
        convo.start()
        convo.handle_transcript("أول طلب")
        self.assertEqual(convo.state, VoiceState.SPEAKING)
        convo.handle_transcript("استني، طلب تاني")
        self.assertEqual(len(runtime.seen), 2)
        self.assertTrue(any(p.terminated for p in processes))

    def test_bounds_turns_and_time(self):
        convo = ContinuousConversation(FakeRuntime(), max_turns=2)
        convo.start()
        convo.handle_transcript("واحد")
        convo.handle_transcript("اتنين")
        hit = convo.handle_transcript("تلاتة")
        self.assertTrue(hit["ended"])
        self.assertEqual(convo.state, VoiceState.IDLE)

        now = {"t": 0.0}
        timed = ContinuousConversation(FakeRuntime(), max_seconds=10,
                                       clock=lambda: now["t"])
        timed.start()
        now["t"] = 11.0
        self.assertTrue(timed.handle_transcript("سلام")["ended"])

    def test_empty_and_brain_error_stay_listening(self):
        class Broken:
            def handle(self, text):
                raise RuntimeError("boom")
        convo = ContinuousConversation(Broken())
        convo.start()
        self.assertFalse(convo.handle_transcript("   ")["ok"])
        result = convo.handle_transcript("سلام")
        self.assertFalse(result["ok"])
        self.assertEqual(convo.state, VoiceState.LISTENING)

    def test_submit_audio_honesty(self):
        runtime = FakeRuntime()
        convo = ContinuousConversation(runtime)
        convo.start()
        self.assertFalse(convo.submit_audio(b"junk")["ok"])
        silent = convo.submit_audio(make_wav(amplitude=0.0))
        self.assertFalse(silent["ok"])
        no_stt = convo.submit_audio(make_wav(amplitude=0.4))
        self.assertTrue(no_stt["needs_transcription"])
        self.assertEqual(runtime.seen, [])  # nothing invented
        done = convo.submit_audio(make_wav(amplitude=0.4),
                                  transcript="افتح الملف")
        self.assertTrue(done["ok"])
        self.assertEqual(runtime.seen, ["افتح الملف"])

    def test_run_turns_continuous_no_buttons(self):
        runtime = FakeRuntime()
        convo = ContinuousConversation(runtime)
        summary = convo.run_turns(["أول حاجة", "تاني حاجة", "خلاص كده",
                                   "مش هيتسمع"])
        self.assertEqual(summary["turns"], 2)
        self.assertEqual(convo.state, VoiceState.IDLE)

    def test_android_is_thin_client_of_central_brain(self):
        adapter = android_adapter_description()
        self.assertEqual(adapter["role"], "thin_client")
        self.assertFalse(adapter["separate_brain_on_phone"])
        self.assertEqual(adapter["brain"], "central")


if __name__ == "__main__":
    unittest.main()

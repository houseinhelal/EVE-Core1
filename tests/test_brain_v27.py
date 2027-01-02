"""v0.27 brain/memory/tools: every button real, context, planning,
self-check, optional local Ollama with offline fallback."""

import io
import json
import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

os.environ.setdefault("EVE_OLLAMA", "0")  # deterministic offline tests

from eve import __version__, orchestrator  # noqa: E402
from eve.commands import handle_command, normalize_arabic  # noqa: E402
from eve.runtime import ColonyRuntime  # noqa: E402
from eve.webui import launch_webui  # noqa: E402


def _offline_weather():
    return {"error": "no network in tests"}


class ToolButtonTests(unittest.TestCase):
    def setUp(self):
        self.rt = ColonyRuntime(":memory:")
        patcher = mock.patch("eve.live_data.weather", _offline_weather)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.rt.close)

    def test_every_tool_runs_real_and_distinct(self):
        outputs = {}
        for tool in orchestrator.TOOLS:
            result = orchestrator.run_tool(tool, runtime=self.rt)
            self.assertTrue(result["ok"], f"{tool}: {result['error']}")
            self.assertTrue(result["output"].strip(), tool)
            outputs[tool] = result["output"]
        # No two buttons are the same canned reply in disguise.
        self.assertEqual(len(set(outputs.values())), len(outputs))

    def test_self_check_exercises_all_and_names_broken(self):
        report = orchestrator.self_check(runtime=self.rt)
        self.assertEqual(report["tools"], len(orchestrator.TOOLS))
        self.assertEqual(report["broken"], [])
        self.assertEqual(report["version"], __version__)
        with mock.patch("eve.antivirus.scan_file",
                        side_effect=RuntimeError("boom")):
            broken = orchestrator.self_check(runtime=self.rt)
        self.assertEqual([b["tool"] for b in broken["broken"]],
                         ["antivirus"])
        self.assertIn("فحص ملفات مشبوهة", broken["verdict"])
        self.assertIn("boom", broken["verdict"])

    def test_backup_and_antivirus_on_real_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "eve.db")
            rt = ColonyRuntime(db)
            try:
                rt.handle("فكرني اشتري لبن")
                result = orchestrator.run_tool("backup", runtime=rt)
                self.assertTrue(result["ok"], result["error"])
                backups = list((Path(tmp) / "backups").glob("*.db"))
                self.assertEqual(len(backups), 1)
                sample = Path(tmp) / "suspect.txt"
                sample.write_text("powershell -enc AAAA\nInvoke-Expression x",
                                  encoding="utf-8")
                scan = orchestrator.run_tool(
                    "antivirus", runtime=rt, argument=str(sample))
                self.assertIn("عالي", scan["output"])
            finally:
                rt.close()

    def test_webui_buttons_version_and_selfcheck(self):
        server = launch_webui(db_path=":memory:", port=0,
                              open_browser=False)
        try:
            port = server.server_address[1]
            page = urllib.request.urlopen(
                f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn(f"نسخة {__version__}", page)  # visible stamp
            self.assertIn("افحصي كل الأدوات", page)
            self.assertIn("/api/tool", page)
            status = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/status").read())
            self.assertEqual(status["version"], __version__)
            self.assertEqual([t["id"] for t in status["tool_list"]],
                             list(orchestrator.TOOLS))
            replies = set()
            for entry in status["tool_list"]:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/tool",
                    data=json.dumps({"tool": entry["id"]}).encode(),
                    headers={"Content-Type": "application/json"})
                payload = json.loads(urllib.request.urlopen(req).read())
                self.assertTrue(payload["ok"], entry["id"])
                self.assertTrue(payload["reply"].strip(), entry["id"])
                replies.add(payload["reply"])
            self.assertEqual(len(replies), len(status["tool_list"]))
            check = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/selfcheck").read())
            self.assertEqual(check["broken"], [])
            self.assertEqual(check["healthy"], check["tools"])
        finally:
            server.shutdown()


class EgyptianContextTests(unittest.TestCase):
    def setUp(self):
        self.rt = ColonyRuntime(":memory:")
        self.addCleanup(self.rt.close)

    def test_normalize_variants(self):
        self.assertEqual(normalize_arabic("إِيه مَهامي؟"), "ايه مهامي")
        self.assertEqual(normalize_arabic("٥ في ٦"), "5 في 6")

    def test_feminine_task_and_done_followup(self):
        self.assertIn("سجلتها مهمة", self.rt.handle("سجلي عندك اشتري لبن"))
        self.assertIn("اشتري لبن", self.rt.handle("ورايا ايه؟"))
        self.assertIn("قفلت المهمة", self.rt.handle("خلصتها"))
        self.assertEqual(self.rt.missions.open_tasks(), [])

    def test_arithmetic_followup_uses_context(self):
        self.assertIn("30", self.rt.handle("احسب ٥ في ٦"))
        self.assertIn("40", self.rt.handle("زود عليها 10"))
        self.assertIn("20", self.rt.handle("اقسمها على 2"))

    def test_broader_egyptian(self):
        self.assertIn("أهلًا", self.rt.handle("ازيك"))
        self.assertIn(__version__, self.rt.handle("نسختك كام؟"))
        self.assertIn("بيكسب", self.rt.handle("انهي افضل الشغل ولا الدراسة"))
        self.assertIn("20", handle_command("احسب 10٪ من 200"))
        self.assertIn("market", handle_command("ترجم سوق"))
        self.assertIn("صفر", handle_command("احسب 5 على 0"))

    def test_product_numbers_simulated(self):
        reply = self.rt.handle(
            "منتج سعره 500 تكلفته 200 شحن 50 اعلان 60 وعايز ابيع")
        self.assertIn("102.5", reply)
        self.assertIn("مش وعد", reply)


class PlanningTests(unittest.TestCase):
    def test_multi_tool_decomposition_with_approval_gate(self):
        steps = orchestrator.plan_steps("ابني متجر وقناة تسويق لمنتج")
        tools = [s["tool"] for s in steps]
        for expected in ("commerce", "builder", "digital_income",
                         "marketing", "actions", "missions"):
            self.assertIn(expected, tools)
        self.assertTrue(any(s["needs_approval"] for s in steps))
        self.assertLess(tools.index("commerce"), tools.index("marketing"))

    def test_plan_then_continue_executes_safe_steps(self):
        rt = ColonyRuntime(":memory:")
        try:
            with mock.patch("eve.live_data.weather", _offline_weather):
                plan = rt.handle("اعملي خطة ابني متجر")
                self.assertIn("خطة محكومة", plan)
                done = rt.handle("كمل")
            self.assertIn("نفذت الخطوات الآمنة", done)
            self.assertIn("تجارة إلكترونية", done)
            self.assertIn("موافقتك", done)
            self.assertIn("مفيش فلوس اتصرفت", done)
        finally:
            rt.close()


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _fake_opener(tags, generate=None):
    def opener(request, timeout=None):
        url = request.full_url
        payload = generate if url.endswith("/api/generate") else tags
        return _FakeResponse(json.dumps(payload).encode())
    return opener


class OllamaTests(unittest.TestCase):
    def test_absent_falls_back_offline(self):
        def refuse(request, timeout=None):
            raise ConnectionRefusedError("no ollama")
        with mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"}):
            status = orchestrator.ollama_status(opener=refuse)
            self.assertFalse(status["available"])
            self.assertIsNone(orchestrator.ollama_chat("ازيك", opener=refuse))

    def test_picks_small_model_for_8gb(self):
        tags = {"models": [
            {"name": "llama3.1:70b", "size": 40_000_000_000},
            {"name": "llama3.2:3b", "size": 2_000_000_000}]}
        # Pin 8GB: host RAM detection would change the verdict on
        # a 16GB CI runner.
        with mock.patch.dict(os.environ, {"EVE_OLLAMA": "1",
                                          "EVE_RAM_GB": "8"}):
            status = orchestrator.ollama_status(opener=_fake_opener(tags))
        self.assertTrue(status["available"])
        self.assertEqual(status["model"], "llama3.2:3b")

    def test_only_huge_model_is_refused(self):
        tags = {"models": [{"name": "llama3.1:70b",
                            "size": 40_000_000_000}]}
        with mock.patch.dict(os.environ, {"EVE_OLLAMA": "1",
                                          "EVE_RAM_GB": "8"}):
            status = orchestrator.ollama_status(opener=_fake_opener(tags))
        self.assertFalse(status["available"])
        self.assertIn("8 جيجا", status["reason"])

    def test_chat_uses_local_model_and_history(self):
        tags = {"models": [{"name": "qwen2.5:3b", "size": 1_900_000_000}]}
        opener = _fake_opener(tags, {"response": "تمام يا حسين"})
        with mock.patch.dict(os.environ, {"EVE_OLLAMA": "1"}):
            reply = orchestrator.ollama_chat(
                "فاكر كلامنا؟", history=[("حسين", "اسمي حسين")],
                opener=opener)
        self.assertEqual(reply, "تمام يا حسين")

    def test_runtime_unknown_falls_back_when_no_model(self):
        rt = ColonyRuntime(":memory:")
        try:
            with mock.patch.dict(os.environ, {"EVE_OLLAMA": "0"}):
                self.assertIn("سمعتك", rt.handle("كلام مش مفهوم خالص"))
            # Central brain: ordinary chat goes through
            # ConversationEngine (model router inside it).
            with mock.patch(
                    "eve.conversation.ConversationEngine.handle",
                    return_value="رد العقل المركزي"):
                self.assertEqual(rt.handle("سؤال غامض جدًا"),
                                 "رد العقل المركزي")
        finally:
            rt.close()


if __name__ == "__main__":
    unittest.main()

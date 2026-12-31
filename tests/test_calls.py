"""v0.24: voice conversations and calls, honestly layered."""

import unittest

from eve.calls import VoiceConversation, prepare_phone_call, speak
from eve.runtime import ColonyRuntime


class CallTests(unittest.TestCase):
    def test_voice_conversation_lifecycle(self):
        rt = ColonyRuntime(":memory:")
        self.assertIn("سامعاك", rt.handle("ابدئي مكالمة"))
        self.assertIn("سجلتها", rt.handle("فكرني اشتري لبن"))
        self.assertIn("مع السلامة", rt.handle("اقفلي"))

    def test_phone_call_needs_owner_setup(self):
        plan = prepare_phone_call("شركة الشحن", "متابعة طلب")
        self.assertTrue(any("موافقتك" in need for need in plan["needs"]))

    def test_speak_honest_shape(self):
        self.assertIn("spoken", speak("اختبار"))


if __name__ == "__main__":
    unittest.main()

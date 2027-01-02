import unittest

from eve.commands import handle_command
from eve.runtime import ColonyRuntime


class CommandTests(unittest.TestCase):
    def test_arithmetic_arabic_digits(self):
        self.assertIn("30", handle_command("احسب ٥ في ٦"))

    def test_help_and_marketing(self):
        self.assertIn("أقدر", handle_command("ساعدني"))
        self.assertIn("حملة", handle_command("اعملي حملة تسويق"))

    def test_runtime_responds(self):
        r = ColonyRuntime(db_path=":memory:")
        self.assertIn("30", r.handle("احسب 5 في 6"))
        self.assertIn("أهلًا", r.handle("ترجم hello"))


if __name__ == "__main__":
    unittest.main()


class ConversationTests(unittest.TestCase):
    def test_short_replies_understood(self):
        r = ColonyRuntime(db_path=":memory:")
        self.assertIn("موافقتك وصلت", r.handle("موافق"))
        self.assertIn("سليمة", r.handle("اصلاح"))
        self.assertIn("مفيش فلوس سريعة", r.handle("عايز فلوس"))
        self.assertIn("خطوة واحدة", r.handle("اعمل ايه"))

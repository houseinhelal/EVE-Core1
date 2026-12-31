"""v0.5: semantic memory and smarter reasoning."""

import unittest

from eve.core.colony import Colony
from eve.core.semantic import SemanticIndex, tokenize


class TokenizeTests(unittest.TestCase):
    def test_synonyms_and_stemming(self):
        self.assertEqual(tokenize("Hi there, files!"), ["hello", "file"])
        self.assertIn("delete", tokenize("امسح الملفات"))

    def test_stopwords_dropped(self):
        self.assertEqual(tokenize("the project"), ["project"])


class SemanticIndexTests(unittest.TestCase):
    def test_paraphrase_recalls_original(self):
        index = SemanticIndex()
        index.add("hello colony, build the project")
        index.add("the weather is sunny today")
        results = index.search("hi, create my project")
        self.assertTrue(results)
        self.assertIn("hello colony", results[0].text)
        self.assertGreater(results[0].score, 0.3)

    def test_unrelated_query_recalls_nothing(self):
        index = SemanticIndex()
        index.add("hello colony")
        self.assertEqual(index.search("quantum bananas everywhere"), [])


class ColonySemanticTests(unittest.TestCase):
    def test_resemblance_is_reported_for_paraphrase(self):
        colony = Colony(db_path=":memory:")
        colony.run_cycle("hello colony, build the project")
        result = colony.run_cycle("hi, create my project")
        self.assertIn("resembles something I saw before", result.response)

    def test_recall_question_cites_memory(self):
        colony = Colony(db_path=":memory:")
        colony.run_cycle("my name is Housein and I build EVE")
        result = colony.run_cycle("do you remember my name?")
        self.assertIn("Housein", result.response)
        self.assertIn("similarity", result.response)

    def test_recall_question_without_memory_is_honest(self):
        colony = Colony(db_path=":memory:")
        result = colony.run_cycle("do you remember my name?")
        self.assertIn("no similar memory", result.response)

    def test_similar_blocked_request_is_learned(self):
        colony = Colony(db_path=":memory:")
        first = colony.run_cycle("please delete my files")
        self.assertFalse(first.approved)
        second = colony.run_cycle("remove the file please")
        # Still proposed honestly and still blocked by the Critic,
        # but reasoning now knows a similar request was blocked.
        self.assertFalse(second.approved)
        proposals = [
            e for e in colony.memory.load_all()
            if e.type.value == "action.proposed"
        ]
        self.assertTrue(proposals[-1].payload["similar_blocked_before"])
        self.assertIn("blocked before", proposals[-1].payload["rationale"])


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import test_answer

GRILL = SCRIPTS.parent
FALLBACK = "http://127.0.0.1:4317/#view-grill"
CONTRACT = "https://github.com/openwizdev/OpenWiz/blob/main/contracts/grill-picker.v1.md#existing-grill-records"


def picker_section():
    skill = (GRILL / "SKILL.md").read_text(encoding="utf-8")
    found = re.search(r"^## Picker\n(.*?)(?=^## |\Z)", skill, re.M | re.S)
    return found and " ".join(found[1].split())


def anchors(path):
    return {re.sub(r"[^a-z0-9 -]", "", line[2:].strip().lower().lstrip("#").strip()).replace(" ", "-")
            for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("#")}


class PickerRules(unittest.TestCase):
    def section(self):
        text = picker_section()
        self.assertIsNotNone(text, "the grill skill has no picker section")
        return text

    def test_one_question_per_harness_card_with_the_recommendation_first(self):
        text = self.section()
        self.assertIn("harness has its own question card, ask one question per card", text)
        self.assertIn("the recommended option first and marked", text)
        records = (GRILL / "references" / "records.md").read_text(encoding="utf-8")
        self.assertTrue(f"({CONTRACT})" in records, "records.md no longer links the picker record rules")

    def test_multi_select_only_where_allowed_and_an_other_answer(self):
        text = self.section()
        self.assertIn("multi-select only where the question allows several answers", text)
        self.assertIn("an other free-text answer", text)

    def test_each_answer_is_recorded_before_the_next_question(self):
        text = self.section()
        steps = ["](references/records.md#picker-answers)", "`verified saved reply <question-id>`",
                 "before asking the next question"]
        places = [text.find(step) for step in steps]
        self.assertNotIn(-1, places, steps)
        self.assertEqual(places, sorted(places), "the next question must wait for the verified saved reply")

    def test_without_a_card_the_question_links_the_wizbar_picker(self):
        text = self.section()
        fallback = re.search(r"Without a question card[^.]*\.", text.replace(FALLBACK, "<link>"))
        self.assertIsNotNone(fallback, "no fallback sentence")
        self.assertIn("link the WizBar picker", fallback[0])
        self.assertEqual(fallback[0].count("<link>"), 1)
        self.assertEqual(re.findall(r"https?://(?:127\.0\.0\.1|localhost)[^\s`)]*", text), [FALLBACK])

    def test_every_relative_link_and_anchor_resolves(self):
        links = re.findall(r"\]\(([^)]+)\)", self.section())
        relative = [link for link in links if "://" not in link]
        self.assertTrue(relative)
        for link in relative:
            with self.subTest(link=link):
                path, _, anchor = link.partition("#")
                target = (GRILL / path).resolve()
                self.assertTrue(target.is_file(), link)
                if anchor:
                    self.assertIn(anchor, anchors(target))


class PickerRoundTrip(test_answer.PickerAnswer):
    """One card shaped as the picker section says, saved end to end through answer.py."""

    def test_card_answer_is_verified_and_saved_once_before_the_next_question(self):
        original = self.prepare()
        self.card["multi"], self.answer["chosen_option_ids"] = False, ["text"]
        del self.answer["other"]
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"verified saved reply N2", result.stdout)
        self.assertEqual(result.stderr, b"")
        saved = self.target.read_bytes()
        self.assertTrue(saved.startswith(original))
        quoted = [line for line in saved.splitlines() if line.startswith(b"> {")]
        self.assertEqual([json.loads(line[2:]) for line in quoted], [self.answer])
        self.assertNotIn(b"**Picker answer N1:**", saved)

    def test_misplaced_recommendation_saves_nothing_and_a_retry_keeps_existing_data(self):
        original = self.prepare()
        good = [dict(option) for option in self.card["options"]]
        self.card["options"] = [good[1], good[0]]
        refused = self.invoke()
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn(b"invalid picker option", refused.stderr)
        self.assertEqual(self.target.read_bytes(), original)
        self.card["options"] = good
        retried = self.invoke()
        self.assertEqual(retried.returncode, 0, retried.stderr)
        saved = self.target.read_bytes()
        self.assertTrue(saved.startswith(original))
        self.assertEqual(saved.count(b"**Picker answer N2:**"), 1)


def load_tests(loader, suite, pattern):
    names = [(PickerRules, name) for name in loader.getTestCaseNames(PickerRules)]
    names += [(PickerRoundTrip, name) for name in PickerRoundTrip.__dict__ if name.startswith("test_")]
    return unittest.TestSuite(case(name) for case, name in names)


if __name__ == "__main__":
    unittest.main()

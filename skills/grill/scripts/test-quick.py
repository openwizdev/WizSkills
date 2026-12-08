import json
from pathlib import Path
import re
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import test_records as records

GRILL = SCRIPTS.parent
GUIDE = GRILL / "references" / "quick.md"


class QuickGrill(records.Records):
    def example(self, label):
        self.assertTrue(GUIDE.is_file(), "the grill has no quick-mode guide")
        skill = (GRILL / "SKILL.md").read_text()
        quick = re.search(r"^## Quick mode\n(.*?)(?=^## |\Z)", skill, re.M | re.S)
        self.assertIsNotNone(quick, "onboarding has no quick-mode entry point")
        self.assertIn("(references/quick.md)", quick[1])
        guide = GUIDE.read_text()
        example = re.search(rf"^### {label}\n\n```markdown\n(.*?)^```$", guide, re.M | re.S)
        self.assertIsNotNone(example, "missing synthetic saved record")
        source = example[1]
        self.assertIn("quick_grill_budget_seconds: 120\n", source)
        self.assertEqual(source.count("\n## Round "), 1)
        round_text, summary = source.split("\n## Summary", 1)
        return round_text, "\n## Summary" + summary

    def request(self, number):
        return json.loads(self.state()["comments"][number]["body"].split("\n")[-2])

    def test_batch_answer_requires_separate_summary_confirmation(self):
        round_text, summary = self.example("Notebook")
        proposal = round_text.split("\n**Reader:**", 1)[0]
        self.write_state(source=self.encoded(proposal))
        round_request = self.publish()
        questions = round_request["questions"]
        self.assertEqual([q["id"] for q in questions], ["N1", "N2", "N3"])
        self.assertTrue(all(q["recommendation"].strip() for q in questions))

        self.assertIn("\n> Yes\n", round_text)
        self.write_state(source=self.encoded(round_text))
        self.assertEqual(self.call("advance", "81", "N1", "N2", "N3").returncode, 0)
        self.assertEqual(self.request(0), round_request | {
            "status": "resolved", "answered": ["N1", "N2", "N3"],
        })

        open_summary, reply = summary.split("\n**Reader:**", 1)
        self.write_state(source=self.encoded(round_text + open_summary))
        self.assertEqual(self.call("publish", "summary-one").returncode, 0)
        summary_request = self.request(1)
        self.assertEqual(len(summary_request["summary"]), 3)
        self.assertTrue(all(item.startswith("S — ") for item in summary_request["summary"]))
        premature = self.call("advance", "82", "confirmed")
        self.assertIn(b"exact reply is not saved", premature.stderr)
        self.assertEqual(self.state()["writes"], 3)
        self.assertEqual(self.request(0)["answered"], ["N1", "N2", "N3"])

        confirmed = (round_text + summary).replace(
            "Status: **open**", "Status: **confirmed** by Reader, 2099-01-01.", 1
        )
        self.assertIn("\n> Yes, that's aligned.\n", reply)
        self.write_state(source=self.encoded(confirmed))
        self.assertEqual(self.call("advance", "82", "confirmed").returncode, 0)
        self.assertEqual(self.request(1), summary_request | {"status": "resolved"})

    def test_resume_refuses_uncertain_read_and_retries_without_extra_write(self):
        round_text, summary = self.example("Reading list")
        self.assertEqual(len(re.findall(r"^\d+\. S — ", summary, re.M)), 1)
        proposal = round_text.split("\n**Reader:**", 1)[0]
        self.write_state(source=self.encoded(proposal))
        request = self.publish()
        self.assertEqual([q["id"] for q in request["questions"]], ["R1"])
        comments = self.state()["comments"]
        comments[0]["body"] = "Earlier note.\n\n" + comments[0]["body"]
        duplicate = comments[0] | {"id": 82}
        for source, current, error in (
            (self.encoded(round_text), comments + [duplicate], b"ambiguous request identity"),
            ("!", comments, b"required data or effect could not be verified"),
        ):
            with self.subTest(error=error):
                self.write_state(source=source, comments=current)
                result = self.call("advance", "81", "R1")
                self.assertEqual(result.returncode, 2)
                self.assertIn(error, result.stderr)
                self.assertEqual(self.state()["writes"], 1)
                self.assertEqual(self.state()["comments"], current)

        self.write_state(source=self.encoded(round_text), comments=comments)
        for _ in range(2):
            self.assertEqual(self.call("advance", "81", "R1").returncode, 0)
        self.assertEqual(self.state()["writes"], 2)
        self.assertTrue(self.state()["comments"][0]["body"].startswith("Earlier note.\n\n"))
        self.assertEqual(self.request(0), request | {"status": "resolved", "answered": ["R1"]})


if __name__ == "__main__":
    tests = [name for name in vars(QuickGrill) if name.startswith("test_")]
    unittest.main(argv=[sys.argv[0], *(f"QuickGrill.{name}" for name in tests)], verbosity=2)

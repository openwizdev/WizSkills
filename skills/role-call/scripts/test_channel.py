#!/usr/bin/env python3
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHANNEL = HERE.parent / "channel.json"
SCRIPT = HERE / "channel.py"
CONFIG = {
    "channel_id": "C0000000001",
    "channel_name": "synthetic",
    "mentions": [
        {"id": "U0000000001", "name": "First"},
        {"id": "U0000000002", "name": "Second"},
    ],
}
ONE = "**G1 - Where should the draft live?** The draft contains exact replies.\n➡️ Keep it private.\n"


class Channel(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.config = self.root / ".openwiz" / "role-call.json"
        self.config.parent.mkdir()
        self.config.write_text(json.dumps(CONFIG), encoding="utf-8")

    def run_py(self, *args, config=None):
        cmd = [sys.executable, "-I", str(SCRIPT)]
        if config is not None:
            cmd += ["--config", str(config)]
        return subprocess.run(cmd + list(args), cwd=self.root, capture_output=True, text=True)

    def test_shipped_template_has_no_destination_or_people(self):
        self.assertTrue(json.loads(CHANNEL.read_text()) == {"channel_id": None, "mentions": []},
                        "the shipped template must have no channel or members")

    def test_missing_project_config_emits_no_slack_request(self):
        self.config.unlink()
        result = self.run_py("role-call")
        self.assertEqual((result.returncode, bool(result.stdout), result.stderr), (0, False, ""))

    def test_disabled_project_config_emits_no_slack_request(self):
        self.config.write_bytes(CHANNEL.read_bytes())
        result = self.run_py("role-call")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_duplicate_destination_refuses_the_whole_config(self):
        ambiguous = json.dumps(CONFIG).replace("{", '{"channel_id":"C0000000003",', 1)
        self.config.write_text(ambiguous, encoding="utf-8")
        result = self.run_py("role-call")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "channel: config has repeated keys\n"))
        self.assertEqual(self.config.read_text(encoding="utf-8"), ambiguous)

    def test_missing_explicit_settings_cannot_fall_back_to_project_settings(self):
        result = self.run_py("role-call", config=self.root / "missing.json")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "channel: config is unreadable\n"))

    def test_existing_settings_survive_an_incomplete_read_and_retry(self):
        before = self.config.read_bytes()
        first = self.run_py("role-call")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["channel"], "C0000000001")
        self.assertEqual(self.config.read_bytes(), before)

        self.config.write_bytes(before[:-1])
        refused = self.run_py("role-call")
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "", "channel: config is unreadable\n"))
        self.assertEqual(self.config.read_bytes(), before[:-1])

        self.config.write_bytes(before)
        retry = self.run_py("role-call")
        self.assertEqual((retry.returncode, retry.stdout, retry.stderr), (0, first.stdout, ""))
        self.assertEqual(self.config.read_bytes(), before)

    def test_role_call_is_one_message_naming_the_config(self):
        result = self.run_py("role-call")
        self.assertEqual(result.returncode, 0, result.stderr)
        post = json.loads(result.stdout)
        self.assertEqual(post["schema"], "openwiz.channel-post.v1")
        self.assertEqual(post["kind"], "role-call")
        self.assertEqual(post["channel"], "C0000000001")
        self.assertIn("<@U0000000001>", post["text"])
        self.assertIn("<@U0000000002>", post["text"])
        self.assertIn("present", post["text"])
        self.assertNotIn("➡️", post["text"])

    def test_one_question_is_one_message_and_a_second_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "q.md"
            body.write_text(ONE)
            result = self.run_py("question", "--id", "G1", "--body-file", str(body))
            self.assertEqual(result.returncode, 0, result.stderr)
            post = json.loads(result.stdout)
            self.assertEqual(post["kind"], "question")
            self.assertEqual(post["question_id"], "G1")
            self.assertEqual(post["answers_from"], "thread")
            self.assertEqual(post["text"].count("➡️"), 1)
            self.assertTrue(post["text"].startswith("<@U0000000001> <@U0000000002>\n"))
            body.write_text(ONE + "**G2 - Export?** Two formats.\n➡️ Use text.\n")
            refused = self.run_py("question", "--id", "G1", "--body-file", str(body))
            self.assertEqual(refused.returncode, 1)
            self.assertIn("one question", refused.stderr)

    def test_fleet_posts_the_question_and_does_not_take_the_thread_as_the_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "q.md"
            body.write_text(ONE)
            result = self.run_py("question", "--id", "G1", "--body-file", str(body),
                                 "--answers", "counterpart")
            self.assertEqual(result.returncode, 0, result.stderr)
            post = json.loads(result.stdout)
            self.assertEqual(post["answers_from"], "counterpart")
            self.assertIn("visibility", post["text"])
            self.assertNotIn("Reply in this thread.", post["text"])

    def test_roster_records_who_is_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            replies = Path(tmp) / "replies.json"
            replies.write_text(json.dumps([
                {"user": "U0000000001", "text": "Present."},
                {"user": "U0000000002", "text": "later"},
                {"user": "U0000000000", "text": "present"},
            ]))
            result = self.run_py("roster", "--replies", str(replies))
            self.assertEqual(result.returncode, 0, result.stderr)
            roster = json.loads(result.stdout)
            self.assertEqual(roster["present"], ["U0000000001"])
            self.assertEqual(roster["absent"], ["U0000000002"])

    def test_summary_is_one_message_and_a_question_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "s.md"
            body.write_text("1. Keep the draft private.\n")
            result = self.run_py("summary", "--body-file", str(body))
            self.assertEqual(result.returncode, 0, result.stderr)
            post = json.loads(result.stdout)
            self.assertEqual(post["kind"], "summary")
            self.assertEqual(post["answers_from"], "thread")
            self.assertEqual(post["text"].count("➡️"), 0)
            body.write_text(ONE)
            refused = self.run_py("summary", "--body-file", str(body))
            self.assertEqual(refused.returncode, 1)
            self.assertIn("no question", refused.stderr)

    def test_explicit_config_replaces_project_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "channel.json"
            cfg.write_text(json.dumps({
                "channel_id": "C0000000003",
                "channel_name": "other",
                "mentions": [{"id": "U0000000003", "name": "Other"}],
            }))
            result = self.run_py("role-call", config=str(cfg))
            self.assertEqual(result.returncode, 0, result.stderr)
            post = json.loads(result.stdout)
            self.assertEqual(post["channel"], "C0000000003")
            self.assertIn("<@U0000000003>", post["text"])
            self.assertNotIn("U0000000001", post["text"])


if __name__ == "__main__":
    unittest.main()

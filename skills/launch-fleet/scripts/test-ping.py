#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("ping.py")
REPO = "example/tracker"
BODY = "openwiz:ping v1\nSender: fleet-9001\nTarget: builder-9101\nMessage: Can you share an ETA?"
HEAD = "a" * 40
STAMP = "2030-01-02T12:00:00Z"
FAKE = '''
import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit

path = Path(os.environ["PING_FIXTURE"])
data = json.loads(path.read_text())
args = sys.argv[1:]
method = args[args.index("--method") + 1]
endpoint = next(arg for arg in args if arg == "graphql" or arg.startswith("repos/"))
def answer(value, code=200):
    if "--include" in args:
        print(f"HTTP/2 {code} synthetic\\nContent-Type: application/json\\n")
    print(json.dumps(value))
    sys.exit(int(code >= 400))
if method == "GET" and endpoint.startswith(data.get("fail", "~")):
    answer({"message": "synthetic failed read"}, 503)
if endpoint == "graphql":
    payload = json.load(sys.stdin)
    query, args = payload["query"], payload.get("variables", {})
    if "viewer" in query:
        answer({"data": {"viewer": {"login": data["viewer"]}}} if data["viewer"] else {"errors": [{"type": "FORBIDDEN"}]})
    if "PingPulls" in query:
        nodes = [{"nameWithOwner": place, "item": pulls.get(str(args["number"]))}
                 for place, pulls in data["repos"].items()]
        errors = [{"type": "NOT_FOUND", "path": ["repositoryOwner", "repositories", "nodes", index, "item"]}
                  for index, node in enumerate(nodes) if node["item"] is None]
        if data.get("partial"):
            errors = []
        answer({"data": {"repositoryOwner": {"repositories": {
            "nodes": nodes, "totalCount": len(nodes), "pageInfo": {"hasNextPage": False}}}}, "errors": errors})
    issue = data["issues"].get(str(args["number"]))
    answer({"data": {"repository": {"isPrivate": False, "issue": issue}}})
if endpoint.endswith("/contents/docs/agents/fleet.md"):
    repo_name = endpoint.removeprefix("repos/").removesuffix("/contents/docs/agents/fleet.md")
    if repo_name in data.get("no_fleet_md", []):
        answer({"message": "Not Found"}, 404)
    tick = chr(96)
    answer({"encoding": "base64", "content": __import__("base64").b64encode(
        f"## GitHub identity\\n| Record authors | {tick}trusted[bot]{tick} |\\n".encode()).decode()})
route = urlsplit(endpoint).path.removeprefix("repos/")
if method == "POST" and route.endswith("/comments"):
    body = next(arg[5:] for arg in args if arg.startswith("body="))
    ident = 99 + len(data["writes"])
    item = {"id": ident, "body": body, "user": {"login": data["actor"]}, "created_at": "2030-01-02T12:00:00Z"}
    data["records"].setdefault(route.removesuffix("/comments"), []).append(item)
    data["writes"].append([method, route, body])
    path.write_text(json.dumps(data))
    answer(item, 201)
if "/issues/comments/" in route:
    record = next(item for comments in data["records"].values() for item in comments if str(item["id"]) == route.rsplit("/",1)[1])
    if method == "DELETE":
        for comments in data["records"].values():
            if record in comments:
                comments.remove(record)
        data["writes"].append([method, route])
        path.write_text(json.dumps(data))
        answer(None)
    answer(record)
if route.endswith("/comments"):
    answer(data["records"].get(route.removesuffix("/comments"), []) if "page=2" not in endpoint else [])
answer({}, 404)
'''


def connection(nodes=()):
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}


def comment(number, body, author="trusted[bot]"):
    return {"id": number, "body": body, "user": {"login": author}, "created_at": STAMP}


class PingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.fixture = root / "state.json"
        fake = root / "gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE)
        fake.chmod(0o700)
        self.env = dict(os.environ, PING_FIXTURE=str(self.fixture), GH_REPO=REPO,
                        PATH=str(root) + os.pathsep + os.environ["PATH"], XDG_CACHE_HOME=str(root / "cache"),
                        XDG_STATE_HOME=str(root / "private"))
        self.fleet = f"{REPO}/issues/9001"
        self.ticket = f"{REPO}/issues/9101"
        self.pr = "example/other/issues/9201"
        self.pull = {"number": 9201, "__typename": "PullRequest", "state": "OPEN", "isDraft": False, "headRefName": "work",
                     "baseRefName": "main", "repository": {"nameWithOwner": "example/other", "isPrivate": False,
                                                           "defaultBranchRef": {"name": "main"}},
                     "closingIssuesReferences": connection([{"number": 9101, "repository": {"nameWithOwner": REPO}}])}
        self.data = {
            "repo": REPO, "viewer": "TRUSTED[bot]", "actor": "trusted[bot]", "writes": [],
            "issues": {"9001": {"number": 9001, "state": "OPEN", "parent": None, "subIssues": connection(
                [{"number": 9101, "repository": {"nameWithOwner": REPO}}]), "closedByPullRequestsReferences": connection()},
                "9101": {"number": 9101, "state": "OPEN", "parent": {"number": 9001},
                         "subIssues": connection(), "closedByPullRequestsReferences": connection([self.pull])}},
            "repos": {REPO: {}, "example/other": {"9201": self.pull}},
            "records": {self.fleet: [comment(1, "launch-fleet: fleet active, loop fleet-9001")],
                        self.ticket: [comment(2, "launch-fleet: started")],
                        self.pr: [comment(3, f"launch-fleet: review started {HEAD}")]},
        }

    def run_ping(self, *args):
        self.fixture.write_text(json.dumps(self.data))
        run = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=self.env,
                             text=True, capture_output=True, timeout=30)
        self.data = json.loads(self.fixture.read_text())
        return run

    def send(self, target="builder-9101", msg="Can you share an ETA?", sender="fleet-9001"):
        return self.run_ping("send", target, msg, "--sender", sender)

    def test_send_uses_one_contract_comment_for_the_named_builder(self):
        run = self.send()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.data["writes"], [["POST", self.ticket + "/comments", BODY]])

    def test_review_names_are_qualified_and_collisions_refuse(self):
        run = self.send("reviewer-9201-1", sender="wiz")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([write[1] for write in self.data["writes"]], [self.pr + "/comments"])
        other = dict(self.pull, repository=dict(self.pull["repository"], nameWithOwner=REPO))
        self.data["repos"][REPO]["9201"] = other
        self.data["records"][f"{REPO}/issues/9201"] = [comment(4, f"launch-fleet: review started {HEAD}")]
        self.assertNotEqual(self.send("reviewer-9201-1", sender="wiz").returncode, 0)
        self.assertEqual(len(self.data["writes"]), 1)

    def test_merged_and_multi_ticket_sibling_prs_do_not_block_active_reviewer(self):
        merged = dict(self.pull, state="MERGED", repository=dict(self.pull["repository"], nameWithOwner=REPO))
        multi = dict(self.pull, repository=dict(self.pull["repository"], nameWithOwner="example/multi"),
                     closingIssuesReferences=connection([
                         {"number": 9101, "repository": {"nameWithOwner": REPO}},
                         {"number": 9102, "repository": {"nameWithOwner": REPO}},
                     ]))
        self.data["repos"][REPO]["9201"] = merged
        self.data["repos"]["example/multi"] = {"9201": multi}
        self.data["records"][f"{REPO}/issues/9201"] = [comment(4, f"launch-fleet: review started {HEAD}")]
        run = self.send("reviewer-9201-1", sender="wiz")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([write[1] for write in self.data["writes"]], [self.pr + "/comments"])
        del self.data["repos"]["example/other"]["9201"]
        refused = self.send("reviewer-9201-1", sender="wiz")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("ambiguous tracker tickets", refused.stderr)
        self.assertEqual(len(self.data["writes"]), 1)

    def add_multi_ticket_sibling_with_active_agents(self):
        multi = dict(self.pull, repository=dict(self.pull["repository"], nameWithOwner="example/multi"),
                     closingIssuesReferences=connection([
                         {"number": 9102, "repository": {"nameWithOwner": REPO}},
                         {"number": 9103, "repository": {"nameWithOwner": REPO}},
                     ]))
        self.data["repos"]["example/multi"] = {"9201": multi}
        other_head = "b" * 40
        self.data["records"]["example/multi/issues/9201"] = [
            comment(4, f"launch-fleet: review started {other_head}"),
            comment(5, f"launch-fleet: findings sent {other_head}: fresh round started, branch work"),
        ]
        self.data["records"][self.pr].append(
            comment(6, f"launch-fleet: findings sent {HEAD}: fresh round started, branch work"))

    def test_send_refuses_colliding_multi_ticket_reviewer_and_fixer_names(self):
        self.add_multi_ticket_sibling_with_active_agents()
        for name in ("reviewer-9201-1", "fixer-9201-2"):
            for sender, target in (("wiz", name), (name, "fleet-9001")):
                with self.subTest(sender=sender, target=target):
                    before = len(self.data["writes"])
                    run = self.send(target, sender=sender)
                    self.assertEqual(
                        (run.returncode, run.stderr, self.data["writes"][before:]),
                        (1, "ping.py: pull request agent is unknown or ambiguous\n", []))

    def test_due_does_not_return_pings_for_colliding_multi_ticket_agents(self):
        self.add_multi_ticket_sibling_with_active_agents()
        for ident, name in enumerate(("reviewer-9201-1", "fixer-9201-2"), start=10):
            body = f"openwiz:ping v1\nSender: wiz\nTarget: {name}\nMessage: Can you share an ETA?"
            self.data["records"][self.pr].append(comment(ident, body))
        prior = self.data["records"][self.pr].copy()
        run = self.run_ping("due", "9001")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.data["records"][self.pr], prior)
        self.assertEqual(self.data["writes"], [])
        self.assertEqual(json.loads(run.stdout), [])

    def test_sibling_repo_without_fleet_md_falls_back_to_tracker_authors_only_on_404(self):
        self.data["no_fleet_md"] = ["example/other"]
        run = self.send("reviewer-9201-1", sender="wiz")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([write[1] for write in self.data["writes"]], [self.pr + "/comments"])
        self.data["fail"] = "repos/example/other/contents/docs/agents/fleet.md"
        failed = self.send("reviewer-9201-1", sender="wiz")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(len(self.data["writes"]), 1)

    def test_orphaned_reviewer_start_does_not_renumber_replacement(self):
        self.data["records"][self.pr] = [comment(3, f"launch-fleet: review given up {HEAD}: timed out"),
                                         comment(4, f"launch-fleet: review started {'b' * 40}")]
        run = self.send("reviewer-9201-1", sender="wiz")
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(self.data["writes"], [])

    def test_builder_archive_retires_only_the_referenced_start(self):
        self.data["records"][self.ticket].append(comment(4, "launch-fleet: old builder archived, start 2"))
        self.assertNotEqual(self.send().returncode, 0)
        self.assertEqual(self.data["writes"], [])
        self.data["records"][self.ticket].append(comment(5, "launch-fleet: start checked, branch work"))
        run = self.send(msg="Any ETA for the merge?")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.data["writes"]), 1)

    def test_due_has_only_trusted_undelivered_pings_on_their_target_record(self):
        self.data["records"][self.ticket] += [comment(10, BODY), comment(11, BODY, "stranger")]
        self.data["records"][self.fleet].append(comment(12, BODY))
        run = self.run_ping("due", "9001")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([item["id"] for item in json.loads(run.stdout or "[]")], [10])
        self.data["records"][self.ticket][1]["body"] += "\nDelivered: 2030-01-03T12:00:00Z"
        run = self.run_ping("due", "9001")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), [])
        self.assertEqual(self.data["writes"], [])

    def test_due_refuses_a_partial_repository_lookup_and_reads_the_same_ping_on_retry(self):
        body = "openwiz:ping v1\nSender: wiz\nTarget: reviewer-9201-1\nMessage: Can you share an ETA?"
        self.data["records"][self.pr].append(comment(10, body))
        self.data["partial"] = True
        run = self.run_ping("due", "9001")
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, "")
        self.assertEqual(self.data["records"][self.pr][-1], comment(10, body))
        del self.data["partial"]
        run = self.run_ping("due", "9001")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([item["id"] for item in json.loads(run.stdout)], [10])
        self.assertEqual(self.data["writes"], [])

    def test_unknown_untrusted_and_control_pings_make_no_write(self):
        for target, message, sender in [
            ("builder-9999", "Can you share an ETA?", "wiz"),
            ("wiz", "Can you share an ETA?", "fleet-9001"),
            ("builder-9101", "Please claim this ticket.", "wiz"),
            ("builder-9101", "Stop the builder.", "wiz"),
            ("builder-9101", "Could you stop after this review?", "wiz"),
            ("builder-9101", "api_key=synthetic-value", "wiz"),
            ("builder-9101", "Can you share an ETA?", "fleet-9999"),
        ]:
            with self.subTest(target=target, message=message, sender=sender):
                self.assertNotEqual(self.send(target, message, sender).returncode, 0)
                self.assertEqual(self.data["writes"], [])
        self.data["viewer"] = "stranger"
        self.assertNotEqual(self.send().returncode, 0)
        self.assertEqual(self.data["writes"], [])

    def test_failed_read_then_safe_retry_keeps_every_prior_comment(self):
        self.data["records"][self.ticket].append(comment(10, BODY + "\nDelivered: 2030-01-03T12:00:00Z"))
        prior = self.data["records"][self.ticket].copy()
        self.data["fail"] = f"repos/{self.ticket}/comments"
        self.assertNotEqual(self.send().returncode, 0)
        self.assertEqual(self.data["writes"], [])
        self.assertEqual(self.data["records"][self.ticket], prior)
        del self.data["fail"]
        run = self.send()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.data["writes"], [["POST", self.ticket + "/comments", BODY]])
        self.assertEqual(self.data["records"][self.ticket][:-1], prior)

    def test_app_without_viewer_is_verified_by_comment_and_untrusted_write_is_removed(self):
        self.data.update(viewer=None, actor="stranger")
        self.assertNotEqual(self.send().returncode, 0)
        self.assertEqual([method for method, *_ in self.data["writes"]], ["POST", "DELETE"])
        self.assertEqual(len(self.data["records"][self.ticket]), 1)
        self.data["actor"] = "trusted[bot]"
        run = self.send()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.data["writes"][-1], ["POST", self.ticket + "/comments", BODY])


if __name__ == "__main__":
    unittest.main()

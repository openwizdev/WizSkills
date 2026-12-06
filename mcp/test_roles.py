#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "contracts/fixtures/skills-mcp/roles.json").read_text(encoding="utf-8"))


def request(method, **params):
    return {"jsonrpc": "2.0", "id": method, "method": method, "params": params}


class SkillsMcpRolesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.checkout = self.project / "checkout"
        for name in FIXTURE["inventory"]:
            folder = self.checkout / "skills" / name
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Synthetic skill\n---\nSynthetic body.\n",
                encoding="utf-8",
            )
        self.roles = self.project / "roles.json"

    def run_server(self, args, *extra_requests, checkout=None):
        requests = [request("prompts/list"), request("resources/list"), *extra_requests]
        return subprocess.run(
            [sys.executable, "-I", str(ROOT / "mcp/server.py"), "--from",
             str(checkout or self.checkout), *args],
            cwd=self.project,
            input="".join(json.dumps(item) + "\n" for item in requests),
            capture_output=True, text=True, timeout=10,
        )

    def replies(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return {reply["id"]: reply for reply in map(json.loads, result.stdout.splitlines())}

    def assert_refusal(self, result, reason):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, f"wizskills-mcp: {reason}\n")

    def assert_scope(self, result, skills):
        replies = self.replies(result)
        self.assertEqual([row["name"] for row in replies["prompts/list"]["result"]["prompts"]], skills)
        self.assertEqual(
            [row["uri"] for row in replies["resources/list"]["result"]["resources"]],
            [f"wizskills://{name}/SKILL.md" for name in skills],
        )
        return replies

    def test_contract_cases_over_stdio(self):
        for case in FIXTURE["cases"]:
            with self.subTest(case=case):
                self.roles.write_text(json.dumps(FIXTURE["files"][case["file"]]), encoding="utf-8")
                args = ["--roles", str(self.roles)]
                if case["role"] is not None:
                    args += ["--role", case["role"]]
                hidden = case.get("hidden")
                if hidden:
                    name = hidden["skill"]
                    result = self.run_server(
                        args, request("prompts/get", name=name),
                        request("resources/read", uri=f"wizskills://{name}/SKILL.md"),
                    )
                else:
                    result = self.run_server(args)
                if "refusal" in case:
                    self.assert_refusal(result, case["refusal"])
                else:
                    replies = self.assert_scope(result, case["skills"])
                    if hidden:
                        self.assertEqual(replies["prompts/get"]["error"]["code"], hidden["promptCode"])
                        self.assertEqual(replies["resources/read"]["error"]["code"], hidden["resourceCode"])

    def test_orchestrator_and_reviewer_list_their_scoped_inventory(self):
        self.roles.write_text(json.dumps(FIXTURE["files"]["all-roles"]), encoding="utf-8")
        for role, skills in (("orchestrator", ["syn-alpha", "syn-beta"]), ("reviewer", ["syn-beta"])):
            with self.subTest(role=role):
                self.assert_scope(self.run_server(["--role", role, "--roles", str(self.roles)]), skills)

    def test_default_builder_lists_only_its_skills(self):
        replies = self.replies(self.run_server(["--role", "builder"], checkout=ROOT))
        self.assertEqual([row["name"] for row in replies["prompts/list"]["result"]["prompts"]],
                         ["build-ticket", "diagnose"])
        resources = replies["resources/list"]["result"]["resources"]
        self.assertEqual({row["uri"].split("/")[2] for row in resources}, {"build-ticket", "diagnose"})

    def test_project_file_explicit_override_and_safe_retry(self):
        project_file = self.project / ".openwiz" / "skills-roles.json"
        project_file.parent.mkdir()
        existing = json.dumps(FIXTURE["files"]["builder-only"]).encode()
        project_file.write_bytes(existing)

        self.assert_scope(self.run_server(["--role", "builder"]), ["syn-alpha"])
        self.roles.write_text(json.dumps(FIXTURE["files"]["all-roles"]), encoding="utf-8")
        self.assert_scope(self.run_server(["--role=reviewer", f"--roles={self.roles}"]), ["syn-beta"])

        for incomplete in (b"\xff", b'{"contract":"openwiz.skills-roles.v1","roles":'):
            project_file.write_bytes(incomplete)
            self.assert_refusal(self.run_server(["--role", "builder"]), "invalid-roles")
            self.assertEqual(project_file.read_bytes(), incomplete)
            self.assertEqual(sorted(path.name for path in project_file.parent.iterdir()), [project_file.name])
            project_file.write_bytes(existing)
            self.assert_scope(self.run_server(["--role", "builder"]), ["syn-alpha"])
            self.assertEqual(project_file.read_bytes(), existing)

    def test_duplicate_role_keys_refuse_and_all_roles_are_validated(self):
        self.roles.write_text(
            '{"contract":"openwiz.skills-roles.v1","roles":{"builder":["syn-alpha"],"builder":["syn-beta"]}}',
            encoding="utf-8",
        )
        args = ["--role", "builder", "--roles", str(self.roles)]
        self.assert_refusal(self.run_server(args), "invalid-roles")
        document = FIXTURE["files"]["builder-only"]
        self.roles.write_text(json.dumps({**document, "roles": {**document["roles"], "helper": ["syn-absent"]}}),
                              encoding="utf-8")
        self.assert_refusal(self.run_server(args), "unknown-skill")


if __name__ == "__main__":
    unittest.main()

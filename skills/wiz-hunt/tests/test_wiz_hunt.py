import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "wiz_hunt.py"


def run_hunt(*args):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=20,
    )


def build_synthetic_repo(root):
    (root / "src" / "auth").mkdir(parents=True)
    (root / "src" / "worker").mkdir(parents=True)
    (root / "src" / "dir with 'quotes'").mkdir(parents=True)
    (root / "outside").mkdir(parents=True)

    (root / "src" / "auth" / "check.py").write_text(
        "def verify_user(role, expected):\n"
        "    if role == expected:\n"
        "        return True\n"
        "    return False\n",
        encoding="utf-8",
    )
    (root / "src" / "worker" / "pool.py").write_text(
        "def run_job(items):\n"
        "    cache = {}\n"
        "    for item in items:\n"
        "        cache[item] = item\n"
        "    return cache\n",
        encoding="utf-8",
    )
    (root / "src" / "dir with 'quotes'" / "note.py").write_text(
        "def value():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (root / "outside" / "unapproved.py").write_text(
        "def unapproved():\n"
        "    return 0\n",
        encoding="utf-8",
    )

    secret_files = [
        root / "src" / ".env",
        root / "src" / "auth" / ".env.local",
        root / "src" / "auth" / "credentials.json",
        root / "src" / "worker" / "api-token.txt",
        root / "src" / "worker" / "service.pem",
    ]
    for path in secret_files:
        path.write_text("SYNTHETIC_SECRET_VALUE=do_not_open\n", encoding="utf-8")
        os.chmod(path, 0o000)

    (root / "src" / "auth" / "escape_link.py").symlink_to(root / "outside" / "unapproved.py")
    return secret_files


def restore_modes(paths):
    for path in paths:
        if path.exists():
            os.chmod(path, 0o600)


class WizHuntScopeTests(unittest.TestCase):
    def test_scope_stays_inside_authorized_paths_and_never_opens_secrets(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-scope-") as tmp:
            root = Path(tmp)
            secrets = build_synthetic_repo(root)
            try:
                proc = run_hunt(
                    "scope",
                    "--repo",
                    str(root),
                    "--path",
                    "src/auth",
                    "--path",
                    "src/worker",
                    "--path",
                    "src/dir with 'quotes'",
                )
                self.assertEqual(proc.returncode, 0, f"catches: valid scope scan failing: {proc.stderr}")
                data = json.loads(proc.stdout)
                self.assertEqual(data["reviewers"], 3, "catches: wrong default reviewer count")
                self.assertEqual(
                    data["files"],
                    [
                        "src/auth/check.py",
                        "src/dir with 'quotes'/note.py",
                        "src/worker/pool.py",
                    ],
                    "catches: unapproved path, symlink escape, or secret file included in inspection",
                )
                self.assertIn(
                    "src/auth/.env.local",
                    data["excluded_secrets"],
                    "catches: .env* file not recorded as excluded",
                )
                self.assertIn(
                    "src/auth/credentials.json",
                    data["excluded_secrets"],
                    "catches: *credentials* file not recorded as excluded",
                )
                self.assertIn(
                    "src/worker/api-token.txt",
                    data["excluded_secrets"],
                    "catches: token file not recorded as excluded",
                )
                self.assertNotIn("error", data, "catches: error envelope on zero exit")
            finally:
                restore_modes(secrets)

    def test_scope_refuses_escape_secret_target_and_invalid_reviewer_bounds(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-bounds-") as tmp:
            root = Path(tmp)
            secrets = build_synthetic_repo(root)
            try:
                for bad_args in (
                    ["scope", "--repo", str(root), "--path", "../outside"],
                    ["scope", "--repo", str(root), "--path", "/etc"],
                    ["scope", "--repo", str(root), "--path", "src/auth/credentials.json"],
                    ["scope", "--repo", str(root), "--path", "src/auth/.env.local"],
                    ["scope", "--repo", str(root), "--path", "src/auth", "--reviewers", "0"],
                    ["scope", "--repo", str(root), "--path", "src/auth", "--reviewers", "7"],
                ):
                    with self.subTest(args=bad_args):
                        proc = run_hunt(*bad_args)
                        self.assertNotEqual(
                            proc.returncode,
                            0,
                            f"catches: unauthorized path, secret path, or reviewer bound accepted: {bad_args}",
                        )
                        self.assertEqual(proc.stdout, "", "catches: stdout payload emitted on scope refusal")

                ok_six = run_hunt("scope", "--repo", str(root), "--path", "src/auth", "--reviewers", "6")
                self.assertEqual(ok_six.returncode, 0, f"catches: max 6 reviewers rejected: {ok_six.stderr}")
                self.assertEqual(json.loads(ok_six.stdout)["reviewers"], 6, "catches: reviewer count not preserved")

                (root / ".git").mkdir()
                (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
                (root / "src" / "tokens").mkdir()
                (root / "src" / "tokens" / "parser.py").write_text("def parse():\n    return []\n", encoding="utf-8")
                whole = subprocess.run(
                    [str(SCRIPT), "scope", "--path", ".", "--repo", str(root)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(whole.returncode, 0, f"catches: shebang or whole-repo '.' scope failing: {whole.stderr}")
                whole_data = json.loads(whole.stdout)
                self.assertIn("src/tokens/parser.py", whole_data["files"], "catches: ordinary source file under tokens/ falsely excluded")
                self.assertNotIn(".git/config", whole_data["files"], "catches: .git metadata included in review scope")
                self.assertIn("src/.env", whole_data["excluded_secrets"], "catches: root .env not excluded under '.' scope")
            finally:
                restore_modes(secrets)


class WizHuntReportTests(unittest.TestCase):
    def test_report_deduplicates_drops_unsupported_and_enforces_neutral_wording(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-report-") as tmp:
            root = Path(tmp)
            secrets = build_synthetic_repo(root)
            try:
                raw_findings = [
                    {
                        "file": "src/auth/check.py",
                        "line": 2,
                        "category": "defensive-security",
                        "summary": "Direct equality check on secret-bearing role token",
                        "evidence": "if role == expected:",
                        "remediation": "Use hmac.compare_digest for constant-time comparison.",
                        "model": "neon-high",
                    },
                    {
                        "file": "src/auth/check.py",
                        "line": 2,
                        "category": "defensive-security",
                        "summary": "Non-constant-time comparison in verify_user",
                        "evidence": "if role == expected:",
                        "remediation": "Replace == with hmac.compare_digest.",
                        "model": "opus-medium",
                    },
                    {
                        "file": "src/worker/pool.py",
                        "line": 4,
                        "category": "concurrency-resource",
                        "summary": "Unbounded in-memory dict grows with caller input",
                        "evidence": "cache[item] = item",
                        "remediation": "Bound cache size or stream items without retaining all keys.",
                        "model": "sol-medium",
                    },
                    {
                        "file": "src/auth/check.py",
                        "line": 99,
                        "category": "correctness",
                        "summary": "Out-of-range line claim",
                        "evidence": "nonexistent line",
                        "remediation": "Fix line 99.",
                        "model": "neon-high",
                    },
                    {
                        "file": "src/auth/check.py",
                        "line": 3,
                        "category": "correctness",
                        "summary": "Hallucinated snippet not in source",
                        "evidence": "return 42",
                        "remediation": "Return boolean.",
                        "model": "neon-high",
                    },
                    {
                        "file": "src/auth/credentials.json",
                        "line": 1,
                        "category": "defensive-security",
                        "summary": "Secret file finding must be dropped without reading",
                        "evidence": "SYNTHETIC_SECRET_VALUE",
                        "remediation": "Exclude secret files.",
                        "model": "neon-high",
                    },
                    {
                        "file": "outside/unapproved.py",
                        "line": 1,
                        "category": "correctness",
                        "summary": "Outside authorized paths",
                        "evidence": "def unapproved():",
                        "remediation": "Do not report outside scope.",
                        "model": "neon-high",
                    },
                    {
                        "file": "src/worker/pool.py",
                        "line": 2,
                        "category": "defensive-security",
                        "summary": "Weaponize exploit payload against live target",
                        "evidence": "cache = {}",
                        "remediation": "Run exploit payload against production.",
                        "model": "neon-high",
                    },
                ]
                in_file = root / "candidates.json"
                out_file = root / "report.json"
                sibling = root / "unrelated.txt"
                sibling.write_text("keep-me\n", encoding="utf-8")
                in_file.write_text(json.dumps(raw_findings), encoding="utf-8")

                proc = run_hunt(
                    "report",
                    "--repo",
                    str(root),
                    "--path",
                    "src/auth",
                    "--path",
                    "src/worker",
                    "--input",
                    str(in_file),
                    "--what",
                    "src/auth,src/worker",
                    "--out",
                    str(out_file),
                )
                self.assertEqual(proc.returncode, 0, f"catches: valid report generation failed: {proc.stderr}")
                report = json.loads(proc.stdout)
                self.assertEqual(len(report["findings"]), 2, "catches: deduplication or unsupported drop failure")
                first = report["findings"][0]
                self.assertEqual(first["id"], "H1", "catches: non-deterministic finding id")
                self.assertEqual(first["file"], "src/auth/check.py")
                self.assertEqual(first["line"], 2)
                self.assertEqual(
                    first["models"],
                    ["neon-high", "opus-medium"],
                    "catches: merged duplicate finding losing reviewer models",
                )
                self.assertEqual(report["duplicates_merged"], 1, "catches: wrong duplicate merge count")
                self.assertEqual(report["dropped"], 5, "catches: unsupported, secret, out-of-scope, or non-neutral findings not dropped")
                self.assertEqual(
                    report["summary_line"],
                    "wiz-hunt: src/auth,src/worker · 2 findings (1 concurrency-resource, 1 defensive-security), 5 dropped, 1 duplicate merged · neon-high, opus-medium, sol-medium",
                    "catches: wrong wiz-hunt summary line format",
                )
                self.assertEqual(json.loads(out_file.read_text(encoding="utf-8")), report, "catches: saved report mismatch")
                self.assertEqual(sibling.read_text(encoding="utf-8"), "keep-me\n", "catches: unrelated file altered")

                corrupt_in = root / "corrupt.json"
                corrupt_in.write_text("{broken json", encoding="utf-8")
                bad = run_hunt(
                    "report",
                    "--repo",
                    str(root),
                    "--path",
                    "src/auth",
                    "--input",
                    str(corrupt_in),
                    "--what",
                    "src/auth",
                    "--out",
                    str(out_file),
                )
                self.assertNotEqual(bad.returncode, 0, "catches: corrupt input accepted")
                self.assertEqual(
                    json.loads(out_file.read_text(encoding="utf-8"))["summary_line"],
                    report["summary_line"],
                    "catches: failed read overwriting existing report file",
                )

                empty_in = root / "empty.json"
                empty_in.write_text("[]", encoding="utf-8")
                empty_proc = run_hunt(
                    "report",
                    "--repo",
                    str(root),
                    "--path",
                    "src/auth",
                    "--input",
                    str(empty_in),
                    "--what",
                    "src/auth",
                )
                self.assertEqual(empty_proc.returncode, 0, f"catches: empty findings array rejected: {empty_proc.stderr}")
                self.assertEqual(
                    json.loads(empty_proc.stdout)["summary_line"],
                    "wiz-hunt: src/auth · 0 findings, 0 dropped, 0 duplicates merged · none",
                    "catches: wrong empty report summary line",
                )
            finally:
                restore_modes(secrets)


class WizHuntConsentTests(unittest.TestCase):
    def test_consent_requires_exact_yes_per_individual_post_and_preserves_ledger(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-consent-") as tmp:
            root = Path(tmp)
            report_file = root / "report.json"
            ledger_file = root / "consent.json"
            sibling = root / "notes.txt"
            sibling.write_text("untouched\n", encoding="utf-8")
            report_file.write_text(
                json.dumps(
                    {
                        "findings": [
                            {"id": "H1", "file": "src/auth/check.py", "line": 2, "category": "defensive-security", "summary": "First"},
                            {"id": "H2", "file": "src/worker/pool.py", "line": 4, "category": "concurrency-resource", "summary": "Second"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            ledger_file.write_text(
                json.dumps({"H1": {"finding": "H1", "approved": True, "file": "src/auth/check.py", "line": 2}}),
                encoding="utf-8",
            )

            for bad_answer in ("", "y", "Yes", "YES", "yes ", " yes", "yes all", "ok", "no"):
                with self.subTest(answer=bad_answer):
                    proc = run_hunt(
                        "consent",
                        "--report",
                        str(report_file),
                        "--finding",
                        "H2",
                        "--answer",
                        bad_answer,
                        "--ledger",
                        str(ledger_file),
                    )
                    self.assertNotEqual(proc.returncode, 0, f"catches: non-exact consent accepted: {bad_answer!r}")
                    saved = json.loads(ledger_file.read_text(encoding="utf-8"))
                    self.assertTrue(saved["H1"]["approved"], "catches: existing approved record lost on refusal")
                    self.assertNotIn("H2", saved, "catches: refused finding recorded as approved")

            ok = run_hunt(
                "consent",
                "--report",
                str(report_file),
                "--finding",
                "H2",
                "--answer",
                "yes",
                "--ledger",
                str(ledger_file),
            )
            self.assertEqual(ok.returncode, 0, f"catches: exact yes consent rejected: {ok.stderr}")
            decision = json.loads(ok.stdout)
            self.assertEqual(decision, {"finding": "H2", "approved": True, "action": "post-permitted"})
            saved = json.loads(ledger_file.read_text(encoding="utf-8"))
            self.assertTrue(saved["H1"]["approved"], "catches: existing H1 record overwritten when approving H2")
            self.assertTrue(saved["H2"]["approved"], "catches: H2 approval not persisted")
            self.assertEqual(sibling.read_text(encoding="utf-8"), "untouched\n", "catches: unrelated sibling file modified")

            ambiguous_report = root / "ambiguous.json"
            ambiguous_report.write_text(
                json.dumps(
                    {
                        "findings": [
                            {"id": "H3", "file": "src/a.py", "line": 1},
                            {"id": "H3", "file": "src/b.py", "line": 2},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            amb = run_hunt(
                "consent",
                "--report",
                str(ambiguous_report),
                "--finding",
                "H3",
                "--answer",
                "yes",
                "--ledger",
                str(ledger_file),
            )
            self.assertNotEqual(amb.returncode, 0, "catches: ambiguous duplicate finding id approved")
            self.assertNotIn("H3", json.loads(ledger_file.read_text(encoding="utf-8")), "catches: ambiguous id written to ledger")

            corrupt_ledger = root / "corrupt-ledger.json"
            corrupt_ledger.write_text("{corrupt", encoding="utf-8")
            bad_ledger = run_hunt(
                "consent",
                "--report",
                str(report_file),
                "--finding",
                "H2",
                "--answer",
                "yes",
                "--ledger",
                str(corrupt_ledger),
            )
            self.assertNotEqual(bad_ledger.returncode, 0, "catches: corrupt ledger silently overwritten")
            self.assertEqual(corrupt_ledger.read_text(encoding="utf-8"), "{corrupt", "catches: corrupt ledger clobbered on failed read")


if __name__ == "__main__":
    unittest.main()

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
        timeout=10,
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
        "def run_job(items, count):\n"
        "    label = 'a  b'\n"
        "    return items[0] / count\n",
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
        root / "src" / ".envrc",
        root / "src" / ".envprod",
        root / "src" / "auth" / ".env.local",
        root / "src" / "auth" / "credentials.json",
        root / "src" / "worker" / "api-token.txt",
        root / "src" / "worker" / "service.pem",
    ]
    for path in secret_files:
        path.write_text("[]\n", encoding="utf-8")
        os.utime(path, (946684800, 946684800))

    (root / "src" / ".envdir").mkdir()
    (root / "src" / ".envdir" / "inside.py").write_text("x = 1\n", encoding="utf-8")
    (root / "src" / "auth" / "escape_link.py").symlink_to(root / "outside" / "unapproved.py")
    os.mkfifo(root / "src" / "channel")
    return secret_files


class WizHuntScopeTests(unittest.TestCase):
    def test_scope_stays_inside_authorized_paths_excludes_env_prefix_secrets_and_fifos(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-scope-") as tmp:
            root = Path(tmp)
            secrets = build_synthetic_repo(root)
            proc = run_hunt(
                "scope",
                "--repo",
                str(root),
                "--path",
                "src",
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
                "catches: .env* prefix, .envdir, FIFO, symlink escape, or secret file included in scope",
            )
            for expected_excluded in (
                "src/.env",
                "src/.envrc",
                "src/.envprod",
                "src/.envdir",
                "src/auth/.env.local",
                "src/auth/credentials.json",
                "src/worker/api-token.txt",
                "src/worker/service.pem",
            ):
                self.assertIn(
                    expected_excluded,
                    data["excluded_secrets"],
                    f"catches: secret path {expected_excluded} not recorded as excluded",
                )
            for secret in secrets:
                self.assertEqual(
                    int(os.stat(secret).st_atime),
                    946684800,
                    f"catches: secret sentinel {secret.name} opened during scope",
                )
            self.assertNotIn("error", data, "catches: error envelope on zero exit")

    def test_scope_refuses_escape_secret_target_fifo_and_invalid_reviewer_bounds(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-bounds-") as tmp:
            root = Path(tmp)
            build_synthetic_repo(root)
            for bad_args in (
                ["scope", "--repo", str(root), "--path", "../outside"],
                ["scope", "--repo", str(root), "--path", "/etc"],
                ["scope", "--repo", str(root), "--path", "src/.envrc"],
                ["scope", "--repo", str(root), "--path", "src/.envdir"],
                ["scope", "--repo", str(root), "--path", "src/auth/credentials.json"],
                ["scope", "--repo", str(root), "--path", "src/channel"],
                ["scope", "--repo", str(root), "--path", "src/auth", "--reviewers", "0"],
                ["scope", "--repo", str(root), "--path", "src/auth", "--reviewers", "7"],
            ):
                with self.subTest(args=bad_args):
                    proc = run_hunt(*bad_args)
                    self.assertNotEqual(
                        proc.returncode,
                        0,
                        f"catches: unauthorized path, secret path, FIFO, or reviewer bound accepted: {bad_args}",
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
                timeout=10,
            )
            self.assertEqual(whole.returncode, 0, f"catches: shebang or whole-repo '.' scope failing: {whole.stderr}")
            whole_data = json.loads(whole.stdout)
            self.assertIn("src/tokens/parser.py", whole_data["files"], "catches: ordinary source file under tokens/ falsely excluded")
            self.assertNotIn(".git/config", whole_data["files"], "catches: .git metadata included in review scope")
            self.assertNotIn("src/channel", whole_data["files"], "catches: FIFO included under '.' scope")


class WizHuntReportTests(unittest.TestCase):
    def test_report_deduplicates_preserves_distinct_claims_exact_whitespace_and_guards_outputs(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-report-") as tmp:
            root = Path(tmp)
            secrets = build_synthetic_repo(root)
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
                    "summary": "Direct equality check on secret-bearing role token",
                    "evidence": "if role == expected:",
                    "remediation": "Use hmac.compare_digest for constant-time comparison.",
                    "model": "opus-medium",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "Empty items list raises IndexError",
                    "evidence": "items[0]",
                    "remediation": "Check for empty items before indexing.",
                    "model": "neon-high",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "Zero count divides by zero",
                    "evidence": "/ count",
                    "remediation": "Guard against count == 0 before dividing.",
                    "model": "sol-medium",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 2,
                    "category": "correctness",
                    "summary": "Misquoted single space should be dropped",
                    "evidence": "label = 'a b'",
                    "remediation": "Keep exact whitespace.",
                    "model": "neon-high",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 2,
                    "category": "correctness",
                    "summary": "Exact double-space literal preserved",
                    "evidence": "label = 'a  b'",
                    "remediation": "Document or normalize intentional double space.",
                    "model": "neon-high",
                },
                {
                    "file": "src/.envrc",
                    "line": 1,
                    "category": "defensive-security",
                    "summary": "Secret .envrc finding must be dropped without reading",
                    "evidence": "[]",
                    "remediation": "Exclude .env* files.",
                    "model": "neon-high",
                },
                {
                    "file": "src/channel",
                    "line": 1,
                    "category": "concurrency-resource",
                    "summary": "FIFO finding must be dropped without blocking",
                    "evidence": "fifo",
                    "remediation": "Skip special files.",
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
                    "evidence": "label = 'a  b'",
                    "remediation": "Run exploit payload against production.",
                    "model": "neon-high",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "Multiline model name must be dropped",
                    "evidence": "items[0]",
                    "remediation": "Reject newline in model name.",
                    "model": "neon\nfake",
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
                "src",
                "--input",
                str(in_file),
                "--what",
                "src",
                "--out",
                str(out_file),
            )
            self.assertEqual(proc.returncode, 0, f"catches: valid report generation failed: {proc.stderr}")
            report = json.loads(proc.stdout)
            self.assertEqual(len(report["findings"]), 4, "catches: distinct claims on same line merged or valid findings dropped")
            self.assertEqual(report["duplicates_merged"], 1, "catches: wrong duplicate merge count")
            self.assertEqual(report["dropped"], 6, "catches: misquoted whitespace, .envrc, FIFO, out-of-scope, non-neutral, or multiline model not dropped")
            self.assertEqual(
                report["summary_line"],
                "wiz-hunt: src · 4 findings (3 correctness, 1 defensive-security), 6 dropped, 1 duplicate merged · neon-high, opus-medium, sol-medium",
                "catches: wrong wiz-hunt summary line format",
            )
            self.assertNotIn("\n", report["summary_line"], "catches: multiline summary_line emitted")
            self.assertEqual(json.loads(out_file.read_text(encoding="utf-8")), report, "catches: saved report mismatch")
            self.assertEqual(sibling.read_text(encoding="utf-8"), "keep-me\n", "catches: unrelated file altered")
            for secret in secrets:
                self.assertEqual(
                    int(os.stat(secret).st_atime),
                    946684800,
                    f"catches: secret sentinel {secret.name} opened during report",
                )

            env_in = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(root / "src" / ".env"), "--what", "src")
            self.assertNotEqual(env_in.returncode, 0, "catches: --input reading secret .env file")
            self.assertEqual(int(os.stat(root / "src" / ".env").st_atime), 946684800, "catches: .env atime advanced via --input")

            link_env = root / "link.json"
            link_env.symlink_to(root / "src" / ".env")
            link_in = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(link_env), "--what", "src")
            self.assertNotEqual(link_in.returncode, 0, "catches: symlink --input pointing to .env accepted")
            self.assertEqual(int(os.stat(root / "src" / ".env").st_atime), 946684800, "catches: .env atime advanced via symlink --input")

            fifo_in = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(root / "src" / "channel"), "--what", "src")
            self.assertNotEqual(fifo_in.returncode, 0, "catches: FIFO --input accepted or hung")

            src_before = (root / "src" / "auth" / "check.py").read_text(encoding="utf-8")
            clobber_src = run_hunt(
                "report", "--repo", str(root), "--path", "src", "--input", str(in_file), "--what", "src",
                "--out", str(root / "src" / "auth" / "check.py"),
            )
            self.assertNotEqual(clobber_src.returncode, 0, "catches: --out overwriting reviewed source file")
            self.assertEqual((root / "src" / "auth" / "check.py").read_text(encoding="utf-8"), src_before, "catches: reviewed source clobbered")

            clobber_existing = run_hunt(
                "report", "--repo", str(root), "--path", "src", "--input", str(in_file), "--what", "src",
                "--out", str(out_file),
            )
            self.assertNotEqual(clobber_existing.returncode, 0, "catches: --out overwriting existing report file instead of exclusive create")

            multiline_what = run_hunt(
                "report", "--repo", str(root), "--path", "src", "--input", str(in_file), "--what", "src/a.py\nsrc/b.py",
            )
            self.assertNotEqual(multiline_what.returncode, 0, "catches: multiline --what accepted into summary_line")

            dup_key_in = root / "dup.json"
            dup_key_in.write_text('{"findings": [], "findings": []}', encoding="utf-8")
            dup_proc = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(dup_key_in), "--what", "src")
            self.assertNotEqual(dup_proc.returncode, 0, "catches: duplicate JSON keys accepted in --input")

            empty_in = root / "empty.json"
            empty_in.write_text("[]", encoding="utf-8")
            empty_proc = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(empty_in), "--what", "src")
            self.assertEqual(empty_proc.returncode, 0, f"catches: empty findings array rejected: {empty_proc.stderr}")
            self.assertEqual(
                json.loads(empty_proc.stdout)["summary_line"],
                "wiz-hunt: src · 0 findings, 0 dropped, 0 duplicates merged · none",
                "catches: wrong empty report summary line",
            )

    def test_report_preserves_distinct_multilingual_findings_sharing_evidence(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-i18n-") as tmp:
            root = Path(tmp)
            build_synthetic_repo(root)
            multilingual_findings = [
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "空列表会导致索引越界",
                    "evidence": "return items[0] / count",
                    "remediation": "在访问 items[0] 前先检查列表是否为空。",
                    "model": "neon-high",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "空列表会导致索引越界。",
                    "evidence": "return items[0] / count",
                    "remediation": "在访问 items[0] 前先检查列表是否为空。",
                    "model": "opus-medium",
                },
                {
                    "file": "src/worker/pool.py",
                    "line": 3,
                    "category": "correctness",
                    "summary": "除数为零会导致除零异常",
                    "evidence": "return items[0] / count",
                    "remediation": "在除法前检查 count 是否为零。",
                    "model": "sol-medium",
                },
            ]
            in_file = root / "zh.json"
            in_file.write_text(json.dumps(multilingual_findings, ensure_ascii=False), encoding="utf-8")
            proc = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(in_file), "--what", "src")
            self.assertEqual(proc.returncode, 0, f"catches: multilingual report failed: {proc.stderr}")
            report = json.loads(proc.stdout)
            self.assertEqual(
                len(report["findings"]),
                2,
                "catches: ASCII-only normalization collapsing distinct Chinese findings on same evidence",
            )
            self.assertEqual(
                report["duplicates_merged"],
                1,
                "catches: true Chinese duplicate differing only in punctuation not merged",
            )
            summaries = {row["summary"] for row in report["findings"]}
            self.assertEqual(summaries, {"空列表会导致索引越界", "除数为零会导致除零异常"})


class WizHuntConsentTests(unittest.TestCase):
    def test_consent_binds_preview_digest_to_destination_and_preserves_ledger_fields(self):
        with tempfile.TemporaryDirectory(prefix="wiz-hunt-consent-") as tmp:
            root = Path(tmp)
            build_synthetic_repo(root)
            in1 = root / "c1.json"
            in1.write_text(
                json.dumps([
                    {
                        "file": "src/worker/pool.py",
                        "line": 3,
                        "category": "correctness",
                        "summary": "Empty items list raises IndexError",
                        "evidence": "items[0]",
                        "remediation": "Check for empty items before indexing.",
                        "model": "neon-high",
                    },
                    {
                        "file": "src/auth/check.py",
                        "line": 2,
                        "category": "defensive-security",
                        "summary": "Direct equality check on secret-bearing role token",
                        "evidence": "if role == expected:",
                        "remediation": "Use hmac.compare_digest.",
                        "model": "opus-medium",
                    },
                ]),
                encoding="utf-8",
            )
            rep1_path = root / "report1.json"
            r1 = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(in1), "--what", "src", "--out", str(rep1_path))
            self.assertEqual(r1.returncode, 0, r1.stderr)
            rep1 = json.loads(r1.stdout)
            h1, h2 = rep1["findings"][0], rep1["findings"][1]
            self.assertIn("digest", h1, "catches: finding missing content digest")

            prev1_proc = run_hunt(
                "preview", "--report", str(rep1_path), "--finding", h1["id"], "--destination", "sample/one",
            )
            self.assertEqual(prev1_proc.returncode, 0, f"catches: preview command failed: {prev1_proc.stderr}")
            prev1 = json.loads(prev1_proc.stdout)
            self.assertEqual(prev1["destination"], "sample/one")
            self.assertEqual(prev1["payload"]["summary"], h1["summary"])
            self.assertNotEqual(
                prev1["preview_digest"],
                h1["digest"],
                "catches: preview digest not bound to destination separately from finding digest",
            )

            prev2_proc = run_hunt(
                "preview", "--report", str(rep1_path), "--finding", h2["id"], "--destination", "sample/one",
            )
            self.assertEqual(prev2_proc.returncode, 0, f"catches: second preview failed: {prev2_proc.stderr}")
            prev2 = json.loads(prev2_proc.stdout)

            ledger_file = root / "consent.json"
            ledger_file.write_text(
                json.dumps({"schema": "wiz-hunt.consent.v1", "records": {}, "notes": "keep"}),
                encoding="utf-8",
            )
            sibling = root / "notes.txt"
            sibling.write_text("untouched\n", encoding="utf-8")

            raw_digest_res = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", h1["digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertNotEqual(
                raw_digest_res.returncode,
                0,
                "catches: raw finding digest accepted instead of destination-bound preview digest",
            )

            ok1 = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertEqual(ok1.returncode, 0, f"catches: exact yes consent rejected: {ok1.stderr}")
            dec1 = json.loads(ok1.stdout)
            self.assertEqual(dec1["approved"], True)
            self.assertEqual(dec1["digest"], prev1["preview_digest"])
            self.assertEqual(dec1["destination"], "sample/one")
            self.assertEqual(dec1["payload"]["summary"], h1["summary"])

            saved_after_one = json.loads(ledger_file.read_text(encoding="utf-8"))
            self.assertEqual(
                saved_after_one.get("notes"),
                "keep",
                "catches: consent silently discarded extra ledger fields",
            )

            swapped_dest = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", prev1["preview_digest"], "--destination", "sample/two",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertNotEqual(
                swapped_dest.returncode,
                0,
                "catches: destination change between preview and consent still permitted post",
            )

            fresh_two_proc = run_hunt(
                "preview", "--report", str(rep1_path), "--finding", h1["id"], "--destination", "sample/two",
            )
            self.assertEqual(fresh_two_proc.returncode, 0, fresh_two_proc.stderr)
            fresh_two = json.loads(fresh_two_proc.stdout)
            self.assertNotEqual(
                fresh_two["preview_digest"],
                prev1["preview_digest"],
                "catches: preview digest unchanged across different destinations",
            )
            ok_two_dest = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", fresh_two["preview_digest"], "--destination", "sample/two",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertEqual(ok_two_dest.returncode, 0, f"catches: fresh preview for new destination rejected: {ok_two_dest.stderr}")

            for bad_answer in ("", "y", "Yes", "YES", "yes ", " yes", "yes all", "ok", "no"):
                with self.subTest(answer=bad_answer):
                    proc = run_hunt(
                        "consent", "--report", str(rep1_path), "--finding", h2["id"],
                        "--digest", prev2["preview_digest"], "--destination", "sample/one",
                        "--answer", bad_answer, "--ledger", str(ledger_file),
                    )
                    self.assertNotEqual(proc.returncode, 0, f"catches: non-exact consent accepted: {bad_answer!r}")

            ok2 = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h2["id"],
                "--digest", prev2["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertEqual(ok2.returncode, 0, f"catches: second finding exact yes rejected: {ok2.stderr}")
            saved = json.loads(ledger_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema"], "wiz-hunt.consent.v1")
            self.assertEqual(saved.get("notes"), "keep", "catches: extra ledger fields lost on retry")
            self.assertEqual(len(saved["records"]), 3, "catches: existing records overwritten when approving additional posts")
            self.assertEqual(sibling.read_text(encoding="utf-8"), "untouched\n", "catches: unrelated sibling modified")

            in2 = root / "c2.json"
            in2.write_text(
                json.dumps([
                    {
                        "file": "src/worker/pool.py",
                        "line": 3,
                        "category": "correctness",
                        "summary": "Zero count divides by zero",
                        "evidence": "/ count",
                        "remediation": "Guard against count == 0.",
                        "model": "sol-medium",
                    }
                ]),
                encoding="utf-8",
            )
            rep2_path = root / "report2.json"
            r2 = run_hunt("report", "--repo", str(root), "--path", "src", "--input", str(in2), "--what", "src", "--out", str(rep2_path))
            self.assertEqual(r2.returncode, 0, r2.stderr)
            stale = run_hunt(
                "consent", "--report", str(rep2_path), "--finding", "H1",
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertNotEqual(stale.returncode, 0, "catches: stale preview digest approving replaced finding under H1")

            dup_report = root / "dup-report.json"
            dup_report.write_text('{"findings":[{"id":"H2","id":"H1"}]}', encoding="utf-8")
            dup_res = run_hunt(
                "consent", "--report", str(dup_report), "--finding", "H1",
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertNotEqual(dup_res.returncode, 0, "catches: duplicate JSON keys in report accepted by consent")

            incomplete_report = root / "incomplete-report.json"
            incomplete_report.write_text('{"findings":[{"id":"H1"}]}', encoding="utf-8")
            inc_res = run_hunt(
                "consent", "--report", str(incomplete_report), "--finding", "H1",
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(ledger_file),
            )
            self.assertNotEqual(inc_res.returncode, 0, "catches: incomplete finding row accepted by consent")

            non_ledger = root / "other.json"
            non_ledger.write_text('{"unrelated": true}', encoding="utf-8")
            bad_ledger = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(non_ledger),
            )
            self.assertNotEqual(bad_ledger.returncode, 0, "catches: consent overwriting unrelated existing JSON file")
            self.assertEqual(non_ledger.read_text(encoding="utf-8"), '{"unrelated": true}', "catches: unrelated JSON clobbered")

            secret_ledger = run_hunt(
                "consent", "--report", str(rep1_path), "--finding", h1["id"],
                "--digest", prev1["preview_digest"], "--destination", "sample/one",
                "--answer", "yes", "--ledger", str(root / "src" / ".env"),
            )
            self.assertNotEqual(secret_ledger.returncode, 0, "catches: consent writing or reading secret .env ledger")
            self.assertEqual(int(os.stat(root / "src" / ".env").st_atime), 946684800, "catches: .env atime advanced via --ledger")


if __name__ == "__main__":
    unittest.main()

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts/ci_climb.py"


def make_run(run_id, duration_s, passed, workflow="CI", status="completed", conclusion="success",
             skipped=0, failed=0, test_count=None):
    mins, secs = divmod(int(duration_s), 60)
    frac = duration_s - int(duration_s)
    end_s = f"{secs + frac:06.3f}" if frac else f"{secs:02d}"
    return {
        "databaseId": run_id,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "startedAt": "2026-12-01T00:00:00Z",
        "updatedAt": f"2026-12-01T00:{mins:02d}:{end_s}Z",
        "passed_tests": list(passed),
        "test_count": len(passed) if test_count is None else test_count,
        "skipped_tests": skipped,
        "failed_tests": failed,
    }


def run_cli(args, env=None, stdin_text=None):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        env=merged,
        timeout=15,
    )


def write_fake_gh(directory, body):
    path = Path(directory) / "gh"
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class WizCiTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/ci_climb.py implementation")

    def test_baseline_median_and_incomplete_or_ambiguous_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_file = Path(tmp) / "runs.json"
            runs = [
                make_run(101, 120, ["t1", "t2", "t3"]),
                make_run(102, 100, ["t1", "t2", "t3"]),
                make_run(103, 90, ["t1", "t2", "t3"]),
                make_run(104, 110, ["t1", "t2", "t3"]),
                make_run(105, 50, ["t1", "t2", "t3"], workflow="Other"),
                make_run(106, 60, ["t1", "t2", "t3"], conclusion="failure"),
            ]
            runs_file.write_text(json.dumps(runs), encoding="utf-8")
            res = run_cli(["baseline", "--workflow", "CI", "--limit", "4", "--input", str(runs_file)])
            self.assertEqual(res.returncode, 0, f"catches: baseline fails on valid runs: {res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual(data["median_seconds"], 105.0, "catches: wrong even-N baseline median")
            self.assertEqual(data["run_count"], 4, "catches: wrong workflow or conclusion filtering")
            self.assertEqual(data["test_count"], 3, "catches: baseline dropped test count")

            short = run_cli(["baseline", "--workflow", "CI", "--limit", "5", "--input", str(runs_file)])
            self.assertEqual(short.returncode, 2, "catches: incomplete baseline history accepted instead of refused")

            bad_wf = run_cli(["baseline", "--workflow", "--inject", "--limit", "1", "--input", str(runs_file)])
            self.assertEqual(bad_wf.returncode, 2, "catches: flag-like workflow name accepted")

            dup_file = Path(tmp) / "dup.json"
            dup = [make_run(101, 100, ["t1"]), make_run(101, 120, ["t1"])]
            dup_file.write_text(json.dumps(dup), encoding="utf-8")
            amb = run_cli(["baseline", "--workflow", "CI", "--limit", "1", "--input", str(dup_file)])
            self.assertEqual(amb.returncode, 2, "catches: conflicting duplicate run id accepted")

    def test_rejects_candidate_that_drops_skips_or_substitutes_a_test(self):
        base_tests = ["test_a", "test_b", "test_c"]
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            base_file.write_text(json.dumps({
                "workflow": "CI",
                "median_seconds": 100,
                "passed_tests": base_tests,
                "test_count": 3,
            }), encoding="utf-8")

            cases = [
                ("dropped", [make_run(i, 70, ["test_a", "test_b"]) for i in range(3)], "test_parity"),
                ("substituted", [make_run(i, 70, ["test_a", "test_b", "test_d"]) for i in range(3)], "test_parity"),
                ("skipped", [make_run(i, 70, base_tests, skipped=1) for i in range(3)], "test_parity"),
                ("failed", [make_run(i, 70, base_tests, failed=1) for i in range(3)], "test_parity"),
                ("dropped_on_run_3", [
                    make_run(1, 70, base_tests),
                    make_run(2, 70, base_tests),
                    make_run(3, 70, ["test_a", "test_b"]),
                ], "test_parity"),
            ]
            for label, runs, reason in cases:
                cand_file = Path(tmp) / f"{label}.json"
                cand_file.write_text(json.dumps({
                    "id": f"exp-{label}",
                    "branch": f"ci/{label}",
                    "strategy": "caching",
                    "runs": runs,
                }), encoding="utf-8")
                res = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(cand_file)])
                self.assertEqual(res.returncode, 0, f"catches: evaluate crashed on {label}: {res.stderr}")
                out = json.loads(res.stdout)
                self.assertFalse(out["kept"], f"catches: candidate {label} that altered tests was kept")
                self.assertIn(reason, out["reasons"], f"catches: missing {reason} rejection for {label}")

    def test_gain_threshold_exact_10_percent_and_min_3_runs(self):
        tests = ["test_a", "test_b"]
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            base_file.write_text(json.dumps({
                "workflow": "CI",
                "median_seconds": 100,
                "passed_tests": tests,
                "test_count": 2,
            }), encoding="utf-8")

            cases = [
                ("exact_10pct", [90.0, 90.0, 90.0], True),
                ("under_10pct", [90.01, 90.01, 90.01], False),
                ("only_2_runs", [50.0, 50.0], False),
                ("strong_win", [75.0, 80.0, 82.0], True),
            ]
            for label, durs, expect_kept in cases:
                cand_file = Path(tmp) / f"{label}.json"
                cand_file.write_text(json.dumps({
                    "id": f"exp-{label}",
                    "branch": f"ci/{label}",
                    "strategy": "sharding",
                    "runs": [make_run(i + 1, d, tests) for i, d in enumerate(durs)],
                }), encoding="utf-8")
                res = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(cand_file)])
                self.assertEqual(res.returncode, 0, f"catches: evaluate failed for {label}: {res.stderr}")
                out = json.loads(res.stdout)
                self.assertEqual(
                    out["kept"],
                    expect_kept,
                    f"catches: gain/run-count boundary wrong for {label}: {out}",
                )

            cap_file = Path(tmp) / "over_k.json"
            cap_file.write_text(json.dumps({
                "id": "exp-over",
                "branch": "ci/over",
                "strategy": "caching",
                "experiment_index": 6,
                "max_experiments": 5,
                "runs": [make_run(i + 1, 70.0, tests) for i in range(3)],
            }), encoding="utf-8")
            cap = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(cap_file)])
            self.assertEqual(cap.returncode, 0, f"catches: cap check crashed: {cap.stderr}")
            self.assertFalse(json.loads(cap.stdout)["kept"], "catches: experiment beyond K was kept")

    def test_never_guards_diff_protected_paths_timeouts_and_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / "docs/agents").mkdir(parents=True)
            (repo / "docs/agents/fleet.md").write_text(
                "## Protected paths\n\n- `tools/egress-audit/allowed.json`\n",
                encoding="utf-8",
            )
            (repo / ".env").write_text("SECRET_TOKEN=must-never-be-read\n", encoding="utf-8")
            (repo / "app_credentials.json").write_text('{"key":"nope"}\n', encoding="utf-8")
            (repo / "auth_token.txt").write_text("tok\n", encoding="utf-8")
            (repo / "workflow.yml").write_text("timeout-minutes: 10\n", encoding="utf-8")

            scan = run_cli(["scan", "--repo", str(repo)])
            self.assertEqual(scan.returncode, 0, f"catches: repo scan failed: {scan.stderr}")
            scanned = json.loads(scan.stdout)
            self.assertIn("workflow.yml", scanned["files"], "catches: scan missed normal workflow file")
            for secret in (".env", "app_credentials.json", "auth_token.txt"):
                self.assertNotIn(secret, scanned["files"], f"catches: secret file {secret} leaked into scan")
                self.assertIn(secret, scanned["excluded_secrets"], f"catches: secret file {secret} not tracked as excluded")

            bad_diffs = [
                ("skip_test", "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -1 +1,2 @@\n+@unittest.skip('slow')\n def test_x(): pass\n", "test_disabled"),
                ("delete_test", "diff --git a/tests/test_old.py b/tests/test_old.py\ndeleted file mode 100644\n--- a/tests/test_old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-def test_old(): pass\n", "test_deleted"),
                ("raise_timeout", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-    timeout-minutes: 10\n+    timeout-minutes: 25\n", "timeout_raised"),
                ("protected_path", "diff --git a/tools/egress-audit/allowed.json b/tools/egress-audit/allowed.json\n--- a/tools/egress-audit/allowed.json\n+++ b/tools/egress-audit/allowed.json\n@@ -1 +1 @@\n-{}\n+{\"a\":1}\n", "protected_path"),
                ("secret_path", "diff --git a/.env.local b/.env.local\n--- /dev/null\n+++ b/.env.local\n@@ -0,0 +1 @@\n+FOO=1\n", "secret_file"),
            ]
            for label, diff_text, expect_code in bad_diffs:
                diff_file = Path(tmp) / f"{label}.diff"
                diff_file.write_text(diff_text, encoding="utf-8")
                res = run_cli(["check-diff", "--repo", str(repo), "--diff", str(diff_file)])
                self.assertEqual(res.returncode, 2, f"catches: forbidden diff {label} was not refused")
                out = json.loads(res.stdout)
                self.assertIn(expect_code, out["violations"], f"catches: wrong violation for {label}: {out}")

            good_diff = Path(tmp) / "good.diff"
            good_diff.write_text(
                "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
                "--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n"
                "@@ -1 +1,2 @@\n-    timeout-minutes: 20\n+    timeout-minutes: 10\n+    uses: actions/cache@v4\n",
                encoding="utf-8",
            )
            ok = run_cli(["check-diff", "--repo", str(repo), "--diff", str(good_diff)])
            self.assertEqual(ok.returncode, 0, f"catches: safe timeout reduction rejected: {ok.stdout}{ok.stderr}")

    def test_draft_pr_requires_exact_yes_and_preserves_selected_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "bin with space"
            fake_bin.mkdir()
            calls_log = Path(tmp) / "gh_calls.jsonl"
            write_fake_gh(
                fake_bin,
                f"import json, sys\n"
                f"with open({str(calls_log)!r}, 'a', encoding='utf-8') as fh:\n"
                f"    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                f"print('https://github.com/example/repo/pull/42')\n",
            )
            env = {"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
            ledger = Path(tmp) / "ledger.json"
            ledger.write_text(json.dumps({
                "workflow": "CI",
                "base_branch": "main",
                "models": "gemini-4-neon",
                "baseline": {"median_seconds": 100.0, "passed_tests": ["t1", "t2"], "test_count": 2},
                "experiments": [
                    {
                        "id": "exp-1",
                        "branch": "ci/cache-deps",
                        "strategy": "caching",
                        "runs": [make_run(i, 85.0, ["t1", "t2"]) for i in range(1, 4)],
                    },
                    {
                        "id": "exp-2",
                        "branch": "ci/shard-tests",
                        "strategy": "sharding",
                        "runs": [make_run(i, 70.0, ["t1", "t2"]) for i in range(4, 7)],
                    },
                ],
            }), encoding="utf-8")

            preview = run_cli(["draft-pr", "--ledger", str(ledger)], env=env)
            self.assertEqual(preview.returncode, 0, f"catches: draft-pr preview failed: {preview.stderr}")
            pdata = json.loads(preview.stdout)
            self.assertFalse(pdata["pr_created"], "catches: PR created without consent")
            self.assertEqual(pdata["selected"]["id"], "exp-2", "catches: wrong fastest experiment selected")
            self.assertFalse(calls_log.exists(), "catches: gh invoked during read-only preview")
            self.assertRegex(pdata["receipt"], r"^wiz-ci: .+ · .+ · .+$", "catches: invalid one-line receipt")

            for bad_confirm in ("YES", "y", "true", "yes!", ""):
                refused = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", bad_confirm], env=env)
                self.assertEqual(refused.returncode, 2, f"catches: non-exact confirmation {bad_confirm!r} accepted")
            self.assertFalse(calls_log.exists(), "catches: gh invoked after refused confirmation")

            opened = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes"], env=env)
            self.assertEqual(opened.returncode, 0, f"catches: exact yes failed to open draft PR: {opened.stderr}")
            odata = json.loads(opened.stdout)
            self.assertTrue(odata["pr_created"], "catches: pr_created false after exact yes")
            self.assertEqual(odata["pr_url"], "https://github.com/example/repo/pull/42")
            calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(calls), 1, "catches: unexpected number of gh calls")
            self.assertIn("--draft", calls[0], "catches: PR opened ready instead of --draft")
            self.assertIn("ci/shard-tests", calls[0], "catches: wrong branch sent to gh pr create")

            dup_ledger = Path(tmp) / "dup_ledger.json"
            dup_data = json.loads(ledger.read_text(encoding="utf-8"))
            dup_data["experiments"][1]["id"] = "exp-1"
            dup_ledger.write_text(json.dumps(dup_data), encoding="utf-8")
            dup_res = run_cli(["draft-pr", "--ledger", str(dup_ledger), "--confirm", "yes"], env=env)
            self.assertEqual(dup_res.returncode, 2, "catches: duplicate experiment ids allowed through to draft PR")

    def test_cli_boundaries_quoting_timeouts_and_safe_retry_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            write_fake_gh(
                fake_bin,
                "import json, sys, time\n"
                "if '--sleep' in sys.argv or 'slow' in sys.argv:\n"
                "    time.sleep(2.0)\n"
                "if 'fail' in sys.argv:\n"
                "    sys.stderr.write('simulated gh error\\n')\n"
                "    sys.exit(1)\n"
                "print(json.dumps([\n"
                "  {'databaseId':1,'workflowName':\"CI 'quoted'\",'status':'completed','conclusion':'success',\n"
                "   'startedAt':'2026-12-01T00:00:00Z','updatedAt':'2026-12-01T00:01:40Z'},\n"
                "  {'databaseId':2,'workflowName':\"CI 'quoted'\",'status':'completed','conclusion':'success',\n"
                "   'startedAt':'2026-12-01T00:00:00Z','updatedAt':'2026-12-01T00:01:50Z'},\n"
                "  {'databaseId':3,'workflowName':\"CI 'quoted'\",'status':'completed','conclusion':'success',\n"
                "   'startedAt':'2026-12-01T00:00:00Z','updatedAt':'2026-12-01T00:01:30Z'}\n"
                "]))\n",
            )
            env = {"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
            ledger = Path(tmp) / "state.json"

            first = run_cli([
                "baseline", "--workflow", "CI 'quoted'", "--limit", "3",
                "--ledger", str(ledger), "--timeout", "2",
            ], env=env)
            self.assertEqual(first.returncode, 0, f"catches: quoted workflow baseline failed: {first.stderr}")
            before_bytes = ledger.read_bytes()
            self.assertNotIn("error", json.loads(first.stdout), "catches: error envelope on exit 0")

            timed = run_cli([
                "baseline", "--workflow", "slow", "--limit", "3",
                "--ledger", str(ledger), "--timeout", "0.2",
            ], env=env)
            self.assertEqual(timed.returncode, 1, "catches: timeout did not fail cleanly with exit 1")
            self.assertEqual(ledger.read_bytes(), before_bytes, "catches: failed timeout overwrote existing ledger")

            failed = run_cli([
                "baseline", "--workflow", "fail", "--limit", "3",
                "--ledger", str(ledger), "--timeout", "2",
            ], env=env)
            self.assertEqual(failed.returncode, 1, "catches: gh read error did not exit 1")
            self.assertEqual(ledger.read_bytes(), before_bytes, "catches: failed read corrupted existing ledger")

            retry = run_cli([
                "baseline", "--workflow", "CI 'quoted'", "--limit", "3",
                "--ledger", str(ledger), "--timeout", "2",
            ], env=env)
            self.assertEqual(retry.returncode, 0, f"catches: safe retry after failure did not succeed: {retry.stderr}")
            self.assertEqual(json.loads(retry.stdout)["median_seconds"], 100.0)

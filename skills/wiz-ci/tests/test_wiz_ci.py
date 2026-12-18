import json
import os
from pathlib import Path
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


def run_cli(args, stdin_text=None):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=15,
    )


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
                ("remove_timeout", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +0,0 @@\n-    timeout-minutes: 10\n", "timeout_raised"),
                ("protected_path", "diff --git a/tools/egress-audit/allowed.json b/tools/egress-audit/allowed.json\n--- a/tools/egress-audit/allowed.json\n+++ b/tools/egress-audit/allowed.json\n@@ -1 +1 @@\n-{}\n+{\"a\":1}\n", "protected_path"),
                ("secret_path", "diff --git \"a/my dir/.env.local\" \"b/my dir/.env.local\"\n--- /dev/null\n+++ \"b/my dir/.env.local\"\n@@ -0,0 +1 @@\n+FOO=1\n", "secret_file"),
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
            ledger = Path(tmp) / "ledger.json"
            body_out = Path(tmp) / "pr body.md"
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

            preview = run_cli(["draft-pr", "--ledger", str(ledger), "--body-out", str(body_out)])
            self.assertEqual(preview.returncode, 0, f"catches: draft-pr preview failed: {preview.stderr}")
            pdata = json.loads(preview.stdout)
            self.assertFalse(pdata["approved"], "catches: PR approved without consent")
            self.assertIsNone(pdata["gh_argv"], "catches: gh_argv emitted during read-only preview")
            self.assertFalse(body_out.exists(), "catches: body file written without consent")
            self.assertEqual(pdata["selected"]["id"], "exp-2", "catches: wrong fastest experiment selected")
            self.assertRegex(pdata["receipt"], r"^wiz-ci: .+ · .+ · .+$", "catches: invalid one-line receipt")

            for bad_confirm in ("YES", "y", "true", "yes!", ""):
                refused = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", bad_confirm, "--body-out", str(body_out)])
                self.assertEqual(refused.returncode, 2, f"catches: non-exact confirmation {bad_confirm!r} accepted")
            self.assertFalse(body_out.exists(), "catches: body file written on refused confirmation")

            opened = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--body-out", str(body_out), "--repo", "example/repo"])
            self.assertEqual(opened.returncode, 0, f"catches: exact yes failed to approve draft PR: {opened.stderr}")
            odata = json.loads(opened.stdout)
            self.assertTrue(odata["approved"], "catches: approved false after exact yes")
            self.assertIn("--draft", odata["gh_argv"], "catches: PR argv missing --draft")
            self.assertIn("ci/shard-tests", odata["gh_argv"], "catches: wrong winning branch in gh_argv")
            self.assertTrue(body_out.is_file(), "catches: body file not written on exact yes")
            self.assertIn("Test parity: 2 identical tests passed", body_out.read_text(encoding="utf-8"))

            dup_ledger = Path(tmp) / "dup_ledger.json"
            dup_data = json.loads(ledger.read_text(encoding="utf-8"))
            dup_data["experiments"][1]["id"] = "exp-1"
            dup_ledger.write_text(json.dumps(dup_data), encoding="utf-8")
            dup_res = run_cli(["draft-pr", "--ledger", str(dup_ledger), "--confirm", "yes"])
            self.assertEqual(dup_res.returncode, 2, "catches: duplicate experiment ids allowed through to draft PR")

    def test_cli_boundaries_quoting_existing_ledger_and_safe_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "dir with space" / "state.json"
            runs_json = json.dumps([
                make_run(1, 100, ["t1", "t2"], workflow="CI 'quoted'"),
                make_run(2, 110, ["t1", "t2"], workflow="CI 'quoted'"),
                make_run(3, 90, ["t1", "t2"], workflow="CI 'quoted'"),
            ])
            first = run_cli(["baseline", "--workflow", "CI 'quoted'", "--limit", "3", "--input", "-", "--ledger", str(ledger)], stdin_text=runs_json)
            self.assertEqual(first.returncode, 0, f"catches: quoted workflow stdin baseline failed: {first.stderr}")
            self.assertNotIn("error", json.loads(first.stdout), "catches: error envelope on exit 0")
            before_bytes = ledger.read_bytes()

            bad_read = run_cli(["baseline", "--workflow", "CI 'quoted'", "--limit", "3", "--input", "-", "--ledger", str(ledger)], stdin_text="{corrupt")
            self.assertEqual(bad_read.returncode, 1, "catches: corrupt stdin did not fail with exit 1")
            self.assertEqual(ledger.read_bytes(), before_bytes, "catches: failed read corrupted existing ledger")

            dup_key = run_cli(["baseline", "--workflow", "CI", "--limit", "1", "--input", "-"], stdin_text='[{"databaseId":1,"databaseId":2}]')
            self.assertEqual(dup_key.returncode, 1, "catches: duplicate JSON key silently accepted")

            cand = Path(tmp) / "cand.json"
            base = Path(tmp) / "base.json"
            base.write_text(first.stdout, encoding="utf-8")
            cand.write_text(json.dumps({
                "id": "exp-1", "branch": "ci/cache-v1", "strategy": "caching",
                "runs": [make_run(i, 80, ["t1", "t2"], workflow="CI 'quoted'") for i in range(10, 13)],
            }), encoding="utf-8")
            rec = run_cli(["evaluate", "--baseline", str(base), "--candidate", str(cand), "--ledger", str(ledger)])
            self.assertEqual(rec.returncode, 0, f"catches: updating existing ledger failed: {rec.stderr}")
            saved = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual(saved["workflow"], "CI 'quoted'", "catches: existing workflow lost on ledger update")
            self.assertEqual(len(saved["experiments"]), 1, "catches: experiment not persisted to ledger")

            dup_rec = run_cli(["evaluate", "--baseline", str(base), "--candidate", str(cand), "--ledger", str(ledger)])
            self.assertEqual(dup_rec.returncode, 2, "catches: duplicate experiment overwrite allowed")
            self.assertEqual(len(json.loads(ledger.read_text(encoding="utf-8"))["experiments"]), 1, "catches: ledger mutated on duplicate refusal")

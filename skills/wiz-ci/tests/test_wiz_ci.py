import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_workflow_gate import CACHE, CI, Project, before_test, edit, shard


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts/ci_climb.py"


def make_gh_run(run_id, duration_s, workflow="CI", branch="main", sha="a" * 40,
                status="completed", conclusion="success"):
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
        "headBranch": branch,
        "headSha": sha,
    }


def make_run(run_id, duration_s, passed, workflow="CI", branch="main", sha="a" * 40,
             status="completed", conclusion="success", skipped=0, failed=0, test_count=None):
    row = make_gh_run(run_id, duration_s, workflow=workflow, branch=branch, sha=sha,
                      status=status, conclusion=conclusion)
    row.update({
        "passed_tests": list(passed),
        "test_count": len(passed) if test_count is None else test_count,
        "skipped_tests": skipped,
        "failed_tests": failed,
    })
    return row


def run_cli(args, stdin_text=None):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin_text, capture_output=True, text=True, timeout=15,
    )


class WizCiTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/ci_climb.py implementation")

    def test_baseline_joins_test_results_and_refuses_incomplete_or_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            gh_runs = [
                make_gh_run(101, 120), make_gh_run(102, 100),
                make_gh_run(103, 90), make_gh_run(104, 110),
                make_gh_run(105, 50, workflow="Other"),
                make_gh_run(106, 60, conclusion="failure"),
            ]
            runs_file = Path(tmp) / "runs.json"
            runs_file.write_text(json.dumps(gh_runs), encoding="utf-8")
            ledger = Path(tmp) / "ledger.json"

            no_tests = run_cli(["baseline", "--workflow", "CI", "--limit", "3", "--input", str(runs_file), "--ledger", str(ledger)])
            self.assertEqual(no_tests.returncode, 2, "catches: R1 baseline accepted gh runs without test identities")
            self.assertFalse(ledger.exists(), "catches: R1 incomplete baseline wrote ledger")

            partial_tests = Path(tmp) / "partial_tests.json"
            partial_tests.write_text(json.dumps({
                "101": {"passed_tests": ["t1", "t2", "t3"]},
                "102": {"passed_tests": ["t1", "t2", "t3"]},
            }), encoding="utf-8")
            miss = run_cli(["baseline", "--workflow", "CI", "--limit", "4", "--input", str(runs_file), "--test-results", str(partial_tests)])
            self.assertEqual(miss.returncode, 2, "catches: R1 missing test result for selected run accepted")

            full_tests = Path(tmp) / "full_tests.json"
            full_tests.write_text(json.dumps({
                str(i): {"passed_tests": ["t1", "t2", "t3"], "test_count": 3, "skipped_tests": 0, "failed_tests": 0}
                for i in (101, 102, 103, 104)
            }), encoding="utf-8")
            res = run_cli(["baseline", "--workflow", "CI", "--limit", "4", "--input", str(runs_file),
                           "--test-results", str(full_tests), "--ledger", str(ledger)])
            self.assertEqual(res.returncode, 0, f"catches: baseline failed with joined test results: {res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual((data["median_seconds"], data["run_count"], data["test_count"]), (105.0, 4, 3))

            null_ledger = Path(tmp) / "null_ledger.json"
            null_ledger.write_text(json.dumps({"workflow": "CI", "baseline": {"median_seconds": 100, "passed_tests": None}, "experiments": []}), encoding="utf-8")
            null_prev = run_cli(["draft-pr", "--ledger", str(null_ledger)])
            self.assertEqual(null_prev.returncode, 2, "catches: R1 draft-pr crashed with TypeError on null passed_tests")

            short = run_cli(["baseline", "--workflow", "CI", "--limit", "5", "--input", str(runs_file), "--test-results", str(full_tests)])
            self.assertEqual(short.returncode, 2, "catches: incomplete baseline history accepted")
            bad_wf = run_cli(["baseline", "--workflow", "--inject", "--limit", "1", "--input", str(runs_file), "--test-results", str(full_tests)])
            self.assertEqual(bad_wf.returncode, 2, "catches: flag-like workflow name accepted")
            dup_file = Path(tmp) / "dup.json"
            dup_file.write_text(json.dumps([make_run(101, 100, ["t1"]), make_run(101, 120, ["t1"])]), encoding="utf-8")
            amb = run_cli(["baseline", "--workflow", "CI", "--limit", "1", "--input", str(dup_file)])
            self.assertEqual(amb.returncode, 2, "catches: conflicting duplicate run id accepted")

    def test_rejects_dropped_tests_and_mismatched_provenance(self):
        base_tests = ["test_a", "test_b", "test_c"]
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            base_file.write_text(json.dumps({
                "workflow": "CI", "median_seconds": 100,
                "passed_tests": base_tests, "test_count": 3, "run_ids": [1, 2, 3],
            }), encoding="utf-8")
            cases = [
                ("dropped", [make_run(i, 70, ["test_a", "test_b"], branch="ci/dropped") for i in (10, 11, 12)], "test_parity"),
                ("substituted", [make_run(i, 70, ["test_a", "test_b", "test_d"], branch="ci/substituted") for i in (10, 11, 12)], "test_parity"),
                ("skipped", [make_run(i, 70, base_tests, branch="ci/skipped", skipped=1) for i in (10, 11, 12)], "test_parity"),
                ("failed", [make_run(i, 70, base_tests, branch="ci/failed", failed=1) for i in (10, 11, 12)], "test_parity"),
                ("drop_run_3", [
                    make_run(10, 70, base_tests, branch="ci/drop_run_3"),
                    make_run(11, 70, base_tests, branch="ci/drop_run_3"),
                    make_run(12, 70, ["test_a", "test_b"], branch="ci/drop_run_3"),
                ], "test_parity"),
                ("other_workflow", [make_run(i, 70, base_tests, workflow="Other", branch="ci/other_workflow") for i in (10, 11, 12)], "provenance"),
                ("wrong_branch", [make_run(i, 70, base_tests, branch="ci/unrelated") for i in (10, 11, 12)], "provenance"),
                ("mixed_sha", [
                    make_run(10, 70, base_tests, branch="ci/mixed_sha", sha="1" * 40),
                    make_run(11, 70, base_tests, branch="ci/mixed_sha", sha="2" * 40),
                    make_run(12, 70, base_tests, branch="ci/mixed_sha", sha="1" * 40),
                ], "provenance"),
                ("reused_base_id", [make_run(i, 70, base_tests, branch="ci/reused_base_id") for i in (1, 11, 12)], "provenance"),
            ]
            for label, runs, reason in cases:
                cand_file = Path(tmp) / f"{label}.json"
                cand_file.write_text(json.dumps({
                    "id": f"exp-{label}", "branch": f"ci/{label}", "strategy": "caching", "runs": runs,
                }), encoding="utf-8")
                res = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(cand_file)])
                self.assertEqual(res.returncode, 0, f"catches: evaluate crashed on {label}: {res.stderr}")
                out = json.loads(res.stdout)
                self.assertFalse(out["kept"], f"catches: R3/AC1 invalid candidate {label} was kept")
                self.assertIn(reason, out["reasons"], f"catches: missing {reason} for {label}: {out}")

            no_id = Path(tmp) / "no_id.json"
            bad_run = make_run(10, 70, base_tests, branch="ci/noid")
            del bad_run["databaseId"]
            no_id.write_text(json.dumps({"id": "exp-noid", "branch": "ci/noid", "strategy": "caching", "runs": [bad_run] * 3}), encoding="utf-8")
            res_noid = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(no_id)])
            self.assertEqual(res_noid.returncode, 2, "catches: R3 candidate run missing databaseId accepted")

    def test_gain_threshold_min_3_runs_and_ledger_k_enforcement(self):
        tests = ["test_a", "test_b"]
        with tempfile.TemporaryDirectory() as tmp:
            base_file = Path(tmp) / "base.json"
            base_file.write_text(json.dumps({
                "workflow": "CI", "median_seconds": 100, "passed_tests": tests, "test_count": 2,
            }), encoding="utf-8")
            for label, durs, expect_kept in (
                ("exact_10pct", [90.0, 90.0, 90.0], True),
                ("under_10pct", [90.01, 90.01, 90.01], False),
                ("only_2_runs", [50.0, 50.0], False),
                ("strong_win", [75.0, 80.0, 82.0], True),
            ):
                cand_file = Path(tmp) / f"{label}.json"
                cand_file.write_text(json.dumps({
                    "id": f"exp-{label}", "branch": f"ci/{label}", "strategy": "sharding",
                    "runs": [make_run(i + 10, d, tests, branch=f"ci/{label}") for i, d in enumerate(durs)],
                }), encoding="utf-8")
                res = run_cli(["evaluate", "--baseline", str(base_file), "--candidate", str(cand_file)])
                self.assertEqual(res.returncode, 0, f"catches: evaluate failed on {label}: {res.stderr}")
                self.assertEqual(json.loads(res.stdout)["kept"], expect_kept, f"catches: gain/run-count boundary wrong for {label}")

            ledger = Path(tmp) / "k_ledger.json"
            ledger.write_text(json.dumps({
                "workflow": "CI", "base_branch": "main", "max_experiments": 1, "models": "neon",
                "baseline": {"workflow": "CI", "median_seconds": 100, "passed_tests": tests, "test_count": 2},
                "diff_checks": {"a" * 40: {"ok": True, "violations": [], "changes": ["caching", "sharding"], "base_sha": "b" * 40}},
                "experiments": [
                    {"id": "exp-1", "branch": "ci/first", "strategy": "caching",
                     "runs": [make_run(i, 85.0, tests, branch="ci/first") for i in (10, 11, 12)]},
                    {"id": "exp-2", "branch": "ci/second", "strategy": "sharding",
                     "experiment_index": 2, "max_experiments": 2,
                     "runs": [make_run(i, 60.0, tests, branch="ci/second") for i in (20, 21, 22)]},
                ],
            }), encoding="utf-8")
            prev = run_cli(["draft-pr", "--ledger", str(ledger)])
            self.assertEqual(prev.returncode, 0, f"catches: draft-pr crashed on K cap: {prev.stderr}")
            pdata = json.loads(prev.stdout)
            self.assertEqual(pdata["selected"]["branch"], "ci/first", "catches: R11 candidate overrode ledger max_experiments=1")
            self.assertIn("1/2 kept", pdata["receipt"], "catches: R11 receipt counted over-budget experiment as kept")

    def test_never_guards_secrets_renames_skips_and_expression_timeouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / "docs/agents").mkdir(parents=True)
            (repo / "docs/agents/fleet.md").write_text("## Protected paths\n\n- `tools/egress-audit/allowed.json`\n", encoding="utf-8")
            for name in (".env", ".envrc", ".env-prod", "app_credentials.json", "auth_token.txt", "workflow.yml"):
                (repo / name).write_text("x=1\n", encoding="utf-8")
            scan = run_cli(["scan", "--repo", str(repo)])
            self.assertEqual(scan.returncode, 0, f"catches: scan failed: {scan.stderr}")
            scanned = json.loads(scan.stdout)
            self.assertIn("workflow.yml", scanned["files"], "catches: scan missed workflow.yml")
            for secret in (".env", ".envrc", ".env-prod", "app_credentials.json", "auth_token.txt"):
                self.assertNotIn(secret, scanned["files"], f"catches: R4 secret {secret} leaked into scan")
                self.assertIn(secret, scanned["excluded_secrets"], f"catches: R4 secret {secret} missing from excluded")

            bad_diffs = [
                ("envrc", "diff --git a/.envrc b/.envrc\n--- a/.envrc\n+++ b/.envrc\n@@ -1 +1 @@\n-A=1\n+A=2\n", "secret_file", []),
                ("pure_rename", "diff --git a/private dir/a b/public/a\nsimilarity index 100%\nrename from private dir/a\nrename to public/a\n", "protected_path", ["--protected-path", "private dir/"]),
                ("bad_escape", 'diff --git "a/bad\\377/x" "b/public/x"\nrename from "bad\\377/x"\nrename to public/x\n', "unparsed_diff_path", []),
                ("unparsed_hdr", "diff --git broken_header_only\n@@ -1 +1 @@\n+x\n", "unparsed_diff_path", []),
                ("skip_if", "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -1 +1,2 @@\n+@unittest.skipIf(True, \"slow\")\n def test_x(): pass\n", "test_disabled", []),
                ("direct_skip_if", "diff --git a/tests/test_slow.py b/tests/test_slow.py\n--- a/tests/test_slow.py\n+++ b/tests/test_slow.py\n@@ -1 +1,2 @@\n+@skipIf(True, \"slow\")\n def test_x(): pass\n", "test_disabled", []),
                ("direct_skip", "diff --git a/tests/test_slow.py b/tests/test_slow.py\n--- a/tests/test_slow.py\n+++ b/tests/test_slow.py\n@@ -1 +1,2 @@\n+@skip(\"slow\")\n def test_x(): pass\n", "test_disabled", []),
                ("direct_skip_unless", "diff --git a/tests/test_slow.py b/tests/test_slow.py\n--- a/tests/test_slow.py\n+++ b/tests/test_slow.py\n@@ -1 +1,2 @@\n+@skipUnless(False, \"slow\")\n def test_x(): pass\n", "test_disabled", []),
                ("skip_unless", "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -1 +1,2 @@\n+@pytest.mark.skipif(True, reason='x')\n def test_x(): pass\n", "test_disabled", []),
                ("delete_test", "diff --git a/tests/test_old.py b/tests/test_old.py\ndeleted file mode 100644\n--- a/tests/test_old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-def test_old(): pass\n", "test_deleted", []),
                ("raise_to", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-    timeout-minutes: 10\n+    timeout-minutes: 25\n", "timeout_raised", []),
                ("expr_to", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-    timeout-minutes: ${{ 5 }}\n+    timeout-minutes: ${{ 25 }}\n", "timeout_raised", []),
                ("swapped_expr_to", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1,6 +1,6 @@\n   job_a:\n-    timeout-minutes: ${{ 5 }}\n+    timeout-minutes: ${{ 25 }}\n   job_b:\n-    timeout-minutes: ${{ 25 }}\n+    timeout-minutes: ${{ 5 }}\n", "timeout_raised", []),
                ("masked_remove_to", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1,6 +1,5 @@\n   job_a:\n-    timeout-minutes: 30\n+    timeout-minutes: 5\n   job_b:\n-    timeout-minutes: 10\n     runs-on: ubuntu-latest\n", "timeout_raised", []),
                ("remove_to", "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +0,0 @@\n-    timeout-minutes: 10\n", "timeout_raised", []),
                ("protected", "diff --git a/tools/egress-audit/allowed.json b/tools/egress-audit/allowed.json\n--- a/tools/egress-audit/allowed.json\n+++ b/tools/egress-audit/allowed.json\n@@ -1 +1 @@\n-{}\n+{\"a\":1}\n", "protected_path", []),
            ]
            for label, diff_text, expect_code, extra in bad_diffs:
                res = run_cli(["check-diff", "--repo", str(repo), "--diff", "-", *extra], stdin_text=diff_text)
                self.assertEqual(res.returncode, 2, f"catches: R4-R7 forbidden diff {label} was not refused: {res.stdout}")
                self.assertIn(expect_code, json.loads(res.stdout)["violations"], f"catches: wrong violation for {label}")

            git_repo = Path(tmp) / "git_nonascii"
            git_repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=git_repo, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=git_repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=git_repo, check=True)
            (git_repo / "café").mkdir()
            (git_repo / "café" / "x").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=git_repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=git_repo, check=True)
            (git_repo / "public").mkdir()
            subprocess.run(["git", "mv", "café/x", "public/x"], cwd=git_repo, check=True)
            real_diff = subprocess.run(["git", "-c", "core.quotePath=true", "diff", "--cached"], cwd=git_repo, capture_output=True, text=True, check=True).stdout
            r5_res = run_cli(["check-diff", "--repo", str(git_repo), "--diff", "-", "--protected-path", "café/"], stdin_text=real_diff)
            self.assertEqual(r5_res.returncode, 2, f"catches: R5 real non-ASCII git rename bypassed protected_path: {r5_res.stdout}")
            self.assertIn("protected_path", json.loads(r5_res.stdout)["violations"], "catches: R5 missing protected_path on octal-escaped rename")

            good = "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1,2 @@\n-    timeout-minutes: 20\n+    timeout-minutes: 10\n+    uses: actions/cache@v4\n"
            screened = run_cli(["check-diff", "--repo", str(repo), "--diff", "-"], stdin_text=good)
            self.assertEqual(json.loads(screened.stdout)["violations"], ["unproven"], "catches: safe timeout reduction reported as a broken rule")

    def test_draft_pr_preview_id_binding_exclusive_body_and_full_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "dir with space" / "ledger.json"
            tests_file = Path(tmp) / "base_tests.json"
            tests_file.write_text(json.dumps({
                str(i): {"passed_tests": ["t1", "t2"], "skipped_tests": 0, "failed_tests": 0} for i in (1, 2, 3)
            }), encoding="utf-8")
            gh_json = json.dumps([make_gh_run(1, 100, workflow="CI 'q'"), make_gh_run(2, 110, workflow="CI 'q'"), make_gh_run(3, 90, workflow="CI 'q'")])
            b_res = run_cli(["baseline", "--workflow", "CI 'q'", "--limit", "3", "--input", "-", "--test-results", str(tests_file), "--ledger", str(ledger)], stdin_text=gh_json)
            self.assertEqual(b_res.returncode, 0, f"catches: R1/R2 baseline step failed: {b_res.stderr}")
            before_bytes = ledger.read_bytes()

            self.assertEqual(run_cli(["baseline", "--workflow", "CI 'q'", "--limit", "3", "--input", "-", "--test-results", str(tests_file), "--ledger", str(ledger)], stdin_text="{bad").returncode, 1)
            self.assertEqual(ledger.read_bytes(), before_bytes, "catches: corrupt read overwrote ledger")
            self.assertEqual(run_cli(["baseline", "--workflow", "CI", "--limit", "1", "--input", "-"], stdin_text='[{"databaseId":1,"databaseId":2}]').returncode, 1, "catches: duplicate JSON key accepted")

            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            project = Project(project_dir)
            head = project.branch("ci/a", before_test(CACHE))
            checked = project.check("--ledger", str(ledger))
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            cand = Path(tmp) / "cand.json"
            cand.write_text(json.dumps({
                "id": "exp-1", "branch": "ci/a", "strategy": "caching",
                "runs": [make_run(i, 70, ["t1", "t2"], workflow="CI 'q'", branch="ci/a", sha=head) for i in (10, 11, 12)],
            }), encoding="utf-8")
            e_res = run_cli(["evaluate", "--ledger", str(ledger), "--candidate", str(cand)])
            self.assertEqual(e_res.returncode, 0, f"catches: R2 evaluate --ledger failed: {e_res.stderr}")
            self.assertTrue(json.loads(e_res.stdout)["kept"], "catches: R2 winning candidate not kept")

            recorded = ledger.read_bytes()
            for retry_id, retry_branch in (("exp-1", "ci/z"), ("exp-9", "ci/a")):
                retry = json.loads(cand.read_text(encoding="utf-8"))
                retry.update(id=retry_id, branch=retry_branch)
                for index, run in enumerate(retry["runs"]):
                    run.update(databaseId=50 + index, headBranch=retry_branch)
                again = Path(tmp) / "again.json"
                again.write_text(json.dumps(retry), encoding="utf-8")
                self.assertEqual(run_cli(["evaluate", "--ledger", str(ledger), "--candidate", str(again)]).returncode, 2, "catches: R12 the same experiment recorded twice")
                self.assertEqual(ledger.read_bytes(), recorded, "catches: R12 a refused retry changing the ledger")

            preview = run_cli(["draft-pr", "--ledger", str(ledger), "--repo", "example/repo"])
            self.assertEqual(preview.returncode, 0, f"catches: R2 preview failed: {preview.stderr}")
            pdata = json.loads(preview.stdout)
            self.assertFalse(pdata["approved"], "catches: PR approved without consent")
            self.assertEqual(pdata["selected"]["branch"], "ci/a", "catches: R2 preview lost evaluated experiment")
            self.assertRegex(pdata["receipt"], r"^wiz-ci: .+ · .+ · .+$", "catches: invalid receipt")
            pid = pdata.get("preview_id")
            self.assertTrue(pid, "catches: R8 preview missing preview_id")

            no_pid = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--repo", "example/repo"])
            self.assertEqual(no_pid.returncode, 2, "catches: R8 confirm yes accepted without preview_id")

            for bad_c in ("YES", "y", "true", ""):
                self.assertEqual(run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", bad_c, "--preview-id", pid]).returncode, 2, f"catches: non-exact confirm {bad_c!r} accepted")

            sentinel = Path(tmp) / "existing_body.md"
            sentinel.write_text("KEEP ME\n", encoding="utf-8")
            collide = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--preview-id", pid, "--body-out", str(sentinel), "--repo", "example/repo"])
            self.assertEqual(collide.returncode, 2, "catches: R9 existing body-out file was overwritten")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "KEEP ME\n", "catches: R9 sentinel content destroyed")

            bad_repo = Path(tmp) / "fresh_bad_repo.md"
            self.assertEqual(run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--preview-id", pid, "--body-out", str(bad_repo), "--repo", "--bad"]).returncode, 2, "catches: R9 invalid --repo accepted")
            self.assertFalse(bad_repo.exists(), "catches: R9 body-out written before repo validation")

            body_out = Path(tmp) / "fresh body.md"
            approve = ["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--preview-id", pid, "--body-out", str(body_out),
                       "--repo", "example/repo", "--checkout", str(project_dir)]
            unpushed = run_cli(approve)
            self.assertEqual(unpushed.returncode, 2, "catches: a draft PR for a branch that was never pushed")
            project.publish("ci/a")
            project.write(CI, "on: push\njobs: {}\n")
            project.commit()
            project.publish("ci/a")
            moved = run_cli(approve)
            self.assertEqual(moved.returncode, 2, "catches: yes to one commit opening a branch that moved to another")
            project.git("reset", "-q", "--hard", head)
            project.publish("ci/a")
            project.git("remote", "set-url", "origin", "https://github.com/someone/repo.git")
            self.assertEqual(run_cli(approve).returncode, 2, "catches: opening the draft on a repository that was never checked")
            project.git("remote", "set-url", "origin", "https://github.com/example/repo.git")
            self.assertFalse(body_out.exists(), "catches: a refused draft writing its body")
            opened = run_cli(approve)
            self.assertEqual(opened.returncode, 0, f"catches: exact yes + matching preview_id failed: {opened.stderr}")
            odata = json.loads(opened.stdout)
            self.assertTrue(odata["approved"] and "--draft" in odata["gh_argv"], "catches: approved draft argv missing")
            self.assertTrue(body_out.is_file(), "catches: fresh body_out not created")

            mutated = json.loads(ledger.read_text(encoding="utf-8"))
            mutated["experiments"][0]["branch"] = "ci/b"
            for r in mutated["experiments"][0]["runs"]:
                r["headBranch"] = "ci/b"
            ledger.write_text(json.dumps(mutated), encoding="utf-8")
            stale = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--preview-id", pid, "--repo", "example/repo"])
            self.assertEqual(stale.returncode, 2, "catches: R8 stale preview_id accepted after ledger branch changed to ci/b")

    def climb(self, tmp, k=3, durations=(100, 110, 90), **results):
        root = Path(tmp)
        (root / "project").mkdir()
        project, ledger = Project(root / "project"), root / "ledger.json"
        tests = {"passed_tests": ["t1", "t2"], "skipped_tests": 0, "failed_tests": 0, **results}
        (root / "base.json").write_text(json.dumps({str(i): tests for i in range(1, len(durations) + 1)}), encoding="utf-8")
        res = run_cli(["baseline", "--workflow", "CI", "--limit", str(len(durations)), "--max-experiments", str(k), "--models", "m",
                       "--test-results", str(root / "base.json"), "--ledger", str(ledger)],
                      stdin_text=json.dumps([make_gh_run(i, d) for i, d in enumerate(durations, 1)]))
        self.assertEqual(res.returncode, 0, res.stderr)
        return project, ledger

    def candidate(self, ledger, name, first_id, sha, strategy="caching", seconds=(70, 70, 70), results=None, attempts=False, change=None):
        runs = [make_gh_run(first_id if attempts else first_id + i, s, branch=name, sha=sha) for i, s in enumerate(seconds)]
        if attempts:
            for number, run in enumerate(runs, 1):
                run["attempt"] = number
        for run in runs:
            run.update(change or {})
        tests = {"passed_tests": ["t1", "t2"], "skipped_tests": 0, "failed_tests": 0} if results is None else results
        cand, joined = ledger.parent / "cand.json", ledger.parent / "cand-tests.json"
        cand.write_text(json.dumps({"id": name, "branch": name, "strategy": strategy, "runs": runs}), encoding="utf-8")
        joined.write_text(json.dumps([{**tests, "databaseId": r["databaseId"], "attempt": r.get("attempt", 1)} for r in runs]), encoding="utf-8")
        return run_cli(["evaluate", "--ledger", str(ledger), "--candidate", str(cand), "--test-results", str(joined)])

    def test_a_speedup_is_kept_only_with_a_passing_workflow_check_of_the_measured_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp, k=9)
            unchecked = project.branch("ci/unchecked", before_test(CACHE))
            weaker = project.branch("ci/weaker", edit("npm test\n", "npm test || true\n"))
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 2)
            mislabelled = project.branch("ci/mislabelled", shard())
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 0)
            for number, (name, sha) in enumerate((("ci/unchecked", unchecked), ("ci/weaker", weaker), ("ci/mislabelled", mislabelled)), 1):
                with self.subTest(candidate=name):
                    out = json.loads(self.candidate(ledger, name, number * 10, sha).stdout)
                    self.assertEqual((out["kept"], out["reasons"]), (False, ["diff_gate"]), f"catches: {name} kept without its own passing check")
            none = json.loads(run_cli(["draft-pr", "--ledger", str(ledger)]).stdout)
            self.assertEqual(none["mode"], "none", "catches: a draft PR for a change the gate never passed")
            project.git("branch", "other", "main")
            project.publish("other")
            wrong_base = run_cli(["check-diff", "--repo", str(project.root), "--base", "origin/other", "--head", "ci/weaker", "--ledger", str(ledger)])
            self.assertEqual(wrong_base.returncode, 2, "catches: a check against a branch the pull request does not target")
            self.assertIn("base branch", wrong_base.stderr)

    def test_joined_results_reruns_limits_and_consent_survive_in_the_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp, k=2)
            first = project.branch("ci/first", before_test(CACHE))
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 0)
            no_sha = json.loads(self.candidate(ledger, "ci/no-sha", 10, first, change={"headSha": None}).stdout)
            self.assertIn("provenance", no_sha["reasons"], "catches: R3 runs with no commit kept")
            kept = self.candidate(ledger, "ci/first", 20, first, seconds=(70, 60, 80), attempts=True)
            self.assertEqual(json.loads(kept.stdout)["reasons"], [], f"catches: three reruns of one commit refused: {kept.stderr}")
            over = json.loads(self.candidate(ledger, "ci/third", 30, first).stdout)
            self.assertIn("exceeds_max_experiments", over["reasons"], "catches: F3 K not enforced from the baseline command")

            preview = json.loads(run_cli(["draft-pr", "--ledger", str(ledger)]).stdout)
            self.assertEqual(preview["mode"], "preview", "catches: R2 joined test results lost before the preview")
            self.assertTrue(preview["receipt"].endswith("1/3 kept, 2 tests · m"), "catches: models missing from the receipt")
            self.assertIn("(60.0s to 80.0s)", preview["body"], "catches: F6 the spread of the runs hidden")
            changed = json.loads(ledger.read_text(encoding="utf-8"))
            changed["experiments"][1]["strategy"] = "sharding"
            changed["diff_checks"][first]["changes"] = ["sharding"]
            ledger.write_text(json.dumps(changed), encoding="utf-8")
            stale = run_cli(["draft-pr", "--ledger", str(ledger), "--confirm", "yes", "--preview-id", preview["preview_id"]])
            self.assertEqual(stale.returncode, 2, "catches: R8 yes to one strategy approving another title")

            picked = json.loads(self.candidate(ledger, "ci/picked", 40, first, attempts=True, change={"attempt": 4}, seconds=(70,)).stdout)
            self.assertIn("missing_attempts", picked["reasons"], "catches: slow attempts left out of the measurement")

            again = run_cli(["baseline", "--workflow", "CI", "--limit", "3", "--max-experiments", "9", "--ledger", str(ledger)],
                            stdin_text=json.dumps([make_run(i, 200, ["t1", "t2"]) for i in (91, 92, 93)]))
            self.assertEqual(again.returncode, 2, "catches: a baseline or limit changed after experiments")

    def test_skipped_tests_and_timing_evidence_are_measured_not_assumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp, k=9, skipped_tests=["t9"])
            sha = project.branch("ci/x", before_test(CACHE))
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 0)
            for number, (skipped, kept) in enumerate(((["t9"], True), (["t8"], False), ([], False), (0, False)), 1):
                with self.subTest(skipped=skipped):
                    results = {"passed_tests": ["t1", "t2"], "skipped_tests": skipped, "failed_tests": 0}
                    out = json.loads(self.candidate(ledger, f"ci/s{number}", number * 10, sha, results=results).stdout)
                    self.assertEqual(out["kept"], kept, "catches: F5 skipped tests not compared with the baseline")
            unstated = self.candidate(ledger, "ci/unstated", 90, sha, results={"passed_tests": ["t1", "t2"]})
            self.assertEqual(unstated.returncode, 2, "catches: F5 unmeasured skips reported as zero")
            typed = self.candidate(ledger, "ci/typed", 100, sha, change={"duration_seconds": 1})
            self.assertEqual(typed.returncode, 2, "catches: F6 a typed duration beating the run's own timestamps")
            zones = self.candidate(ledger, "ci/zones", 110, sha, change={"updatedAt": "2026-12-01T00:01:00"})
            self.assertEqual(zones.returncode, 2)
            self.assertNotIn("Traceback", zones.stderr, "catches: mixed time zones ending in a traceback")
            one = run_cli(["baseline", "--workflow", "CI", "--limit", "1"], stdin_text=json.dumps([make_run(1, 100, ["t1"])]))
            self.assertEqual(one.returncode, 2, "catches: F6 a baseline of one run")
            branches = run_cli(["baseline", "--workflow", "CI", "--limit", "3"],
                               stdin_text=json.dumps([make_run(i, 100, ["t1"], branch="feature") for i in (1, 2, 3)]))
            self.assertEqual(branches.returncode, 2, "catches: F6 a baseline from unrelated branches")

    def test_default_branch_and_linked_protected_paths_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp)
            data = json.loads(ledger.read_text(encoding="utf-8"))
            data["base_branch"] = "develop"
            ledger.write_text(json.dumps(data), encoding="utf-8")
            on_base = self.candidate(ledger, "develop", 10, "a" * 40)
            self.assertEqual(on_base.returncode, 2, "catches: F8 an experiment on the default branch")
            project.git("checkout", "-q", "main")
            fleet = project.root / "docs/agents/fleet.md"
            fleet.rename(project.root / "elsewhere.md")
            fleet.symlink_to(project.root / "elsewhere.md")
            project.commit()
            project.publish()
            project.branch("exp", {})
            linked = project.check()
            self.assertEqual(linked.returncode, 2, "catches: F7 linked protected paths ignored in silence")
            self.assertIn("link", linked.stderr)

    def test_a_new_baseline_drops_old_approvals_and_malformed_records_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp)
            head = project.branch("ci/x", before_test(CACHE))
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 0)
            again = run_cli(["baseline", "--workflow", "CI", "--limit", "3", "--base-branch", "release", "--ledger", str(ledger)],
                            stdin_text=json.dumps([make_run(i, 100, ["t1", "t2"], branch="release") for i in (1, 2, 3)]))
            self.assertEqual(again.returncode, 0, again.stderr)
            out = json.loads(self.candidate(ledger, "ci/x", 10, head).stdout)
            self.assertEqual(out["reasons"], ["diff_gate"], "catches: a check against the old base approving a change to the new one")

            good = json.loads(ledger.read_text(encoding="utf-8"))
            for label, broken in (
                ("experiment without runs", {"experiments": [{"id": "a", "branch": "b"}]}),
                ("experiment without id", {"experiments": [{"branch": "b", "runs": []}]}),
                ("changes null", {"diff_checks": {head: {"ok": True, "changes": None, "base_sha": "b" * 40}}}),
                ("run_ids", {"baseline": {**good["baseline"], "run_ids": 7}}),
                ("median too small", {"baseline": {**good["baseline"], "median_seconds": 1e-30}}),
                ("broken text", {"models": "\ud800"}),
                ("durations", {"baseline": {**good["baseline"], "durations_seconds": 7}}),
            ):
                ledger.write_text(json.dumps({**good, "experiments": [], **broken}), encoding="utf-8")
                for res in (run_cli(["draft-pr", "--ledger", str(ledger)]), self.candidate(ledger, "ci/y", 20, head)):
                    with self.subTest(ledger=label):
                        self.assertNotEqual(res.returncode, 0, f"catches: malformed ledger accepted: {label}")
                        self.assertNotIn("Traceback", res.stderr, f"catches: malformed ledger ending in a traceback: {label}")
            ledger.write_text(json.dumps(good | {"experiments": []}), encoding="utf-8")
            for label, res in (
                ("strategy", self.candidate(ledger, "ci/z", 30, head, strategy=["caching"])),
                ("headSha", self.candidate(ledger, "ci/w", 40, head, change={"headSha": ["x"]})),
                ("depth", run_cli(["baseline", "--workflow", "CI"], stdin_text="[" * 200000)),
            ):
                with self.subTest(candidate=label):
                    self.assertNotIn("Traceback", res.stderr, f"catches: a malformed {label} ending in a traceback")

    def test_yes_covers_only_a_change_checked_against_the_repository_it_opens_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp)
            project.git("remote", "add", "fork", "https://github.com/someone/repo.git")
            project.branch("weak", edit("run: npm test\n", "run: npm test || true\n"))
            project.git("update-ref", "refs/remotes/fork/main", "HEAD")
            project.git("checkout", "-q", "-b", "ci/x")
            text = (project.root / CI).read_text(encoding="utf-8")
            project.write(CI, text.replace("      - run: npm ci\n", CACHE + "      - run: npm ci\n", 2).replace(CACHE, "", 1))
            head = project.commit()
            forked = run_cli(["check-diff", "--repo", str(project.root), "--base", "fork/main", "--head", "ci/x", "--ledger", str(ledger)])
            self.assertEqual(forked.returncode, 0, forked.stdout + forked.stderr)
            self.assertTrue(json.loads(self.candidate(ledger, "ci/x", 10, head).stdout)["kept"])
            project.publish("ci/x")
            draft = ["draft-pr", "--ledger", str(ledger), "--repo", "example/repo", "--checkout", str(project.root)]
            pid = json.loads(run_cli(draft).stdout)["preview_id"]
            opened = run_cli([*draft, "--confirm", "yes", "--preview-id", pid])
            self.assertEqual(opened.returncode, 2, "catches: a weaker check hidden by checking against a fork")

    def test_a_path_the_user_protects_stays_protected_for_the_whole_climb(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp)
            head = project.branch("ci/x", before_test(CACHE))
            self.assertEqual(project.check("--ledger", str(ledger), "--protected-path", CI).returncode, 2)
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 2, "catches: a second check without the flag forgetting the path")
            out = json.loads(self.candidate(ledger, "ci/x", 10, head).stdout)
            self.assertEqual(out["reasons"], ["diff_gate"])

    def test_the_approved_draft_names_the_commit_to_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, ledger = self.climb(tmp)
            head = project.branch("ci/x", before_test(CACHE))
            self.assertEqual(project.check("--ledger", str(ledger)).returncode, 0)
            self.assertTrue(json.loads(self.candidate(ledger, "ci/x", 10, head).stdout)["kept"])
            project.publish("ci/x")
            draft = ["draft-pr", "--ledger", str(ledger), "--repo", "example/repo", "--checkout", str(project.root)]
            pid = json.loads(run_cli(draft).stdout)["preview_id"]
            out = json.loads(run_cli([*draft, "--confirm", "yes", "--preview-id", pid]).stdout)
            self.assertEqual(out.get("expected_head"), head, "catches: no way to see that the branch moved after the last fetch")

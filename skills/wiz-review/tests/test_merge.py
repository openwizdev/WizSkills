import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_findings.py"


def run_cli(args, stdin_text=None):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin_text,
        text=True,
        capture_output=True,
    )


def models_list_payload(harnesses, state_kind="offered"):
    state = {"kind": "offered"} if state_kind == "offered" else {
        "kind": "no_options",
        "reason": "not_ready",
        "text": "no local harness ready",
    }
    return {
        "schema": "openwiz.models-list.v1",
        "offered": {
            "schema": "openwiz.models-offered.v1",
            "read_at": 1700000000,
            "label": "Installed local harnesses with OpenWiz's current choices",
            "state": state,
            "harnesses": harnesses,
            "unavailable": [],
            "recommended": {
                "orchestrator": {"choice": None, "source": "default", "offered": False},
                "builder": {"choice": None, "source": "default", "offered": False},
                "reviewer": {"choice": None, "source": "default", "offered": False},
            },
        },
        "saved": None,
    }


def make_fake_cli(bin_dir, name):
    path = Path(bin_dir) / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(stat.S_IRWXU)
    return path


class WizReviewMergeTest(unittest.TestCase):
    def test_dedupes_duplicate_findings_and_preserves_distinct(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        with tempfile.TemporaryDirectory() as tmp:
            r1 = Path(tmp) / "r1.json"
            r2 = Path(tmp) / "r2.json"
            r1.write_text(json.dumps({
                "reviewer": "gpt-6.3-astra",
                "family": "gpt",
                "findings": [
                    {
                        "severity": "medium",
                        "file": "./src/auth.py",
                        "line": 42,
                        "claim": "Missing signature check on webhook payload",
                        "why": "Unverified requests can trigger state changes.",
                        "repro": "pytest tests/test_webhook.py -k unsigned",
                    },
                    {
                        "severity": "low",
                        "file": "src/auth.py",
                        "line": 42,
                        "claim": "Error message leaks internal stack trace",
                        "why": "Returning raw exceptions exposes file paths.",
                    },
                    {
                        "severity": "high",
                        "file": "src/db.py",
                        "start_line": 10,
                        "end_line": 12,
                        "claim": "Missing timeout on database connection",
                        "why": "Connections can hang indefinitely under packet loss.",
                    },
                ],
            }), encoding="utf-8")
            r2.write_text(json.dumps({
                "reviewer": "gemini-4-neon",
                "family": "gemini",
                "findings": [
                    {
                        "severity": "blocking",
                        "file": "src//auth.py",
                        "start_line": 40,
                        "end_line": 45,
                        "claim": "Webhook payload missing signature check",
                        "why": "Attackers can forge events without HMAC verification.",
                    },
                    {
                        "severity": "high",
                        "file": "src/db.py",
                        "line": 120,
                        "claim": "Missing timeout on database connection",
                        "why": "Secondary pool also omits connect_timeout.",
                    },
                ],
            }), encoding="utf-8")

            res_a = run_cli(["merge", "--target", "PR #42", "--input", str(r1), "--input", str(r2)])
            self.assertEqual(res_a.returncode, 0, f"catches: merge failed on valid inputs: {res_a.stderr}")
            data_a = json.loads(res_a.stdout)

            res_b = run_cli(["merge", "--target", "PR #42", "--input", str(r2), "--input", str(r1)])
            self.assertEqual(res_b.returncode, 0, f"catches: reversed merge failed: {res_b.stderr}")
            data_b = json.loads(res_b.stdout)

            self.assertEqual(
                data_a,
                data_b,
                "catches: merge output depends on reviewer completion order",
            )
            self.assertEqual(
                len(data_a["findings"]),
                4,
                "catches: duplicate findings failed to merge or distinct findings over-merged",
            )
            self.assertEqual(
                data_a["summary"]["duplicates_merged"],
                1,
                "catches: duplicate merge count wrong",
            )
            merged = data_a["findings"][0]
            self.assertEqual(merged["severity"], "blocking", "catches: duplicate merge failed to promote highest severity")
            self.assertEqual(merged["location"], "src/auth.py:40-45", "catches: merged line range or path normalization wrong")
            self.assertEqual(
                merged["reviewers"],
                ["gemini-4-neon", "gpt-6.3-astra"],
                "catches: merged finding dropped reviewer attribution",
            )
            self.assertEqual(
                merged["repro"],
                "pytest tests/test_webhook.py -k unsigned",
                "catches: merged finding dropped repro command from one reviewer",
            )
            self.assertIn("HMAC verification", merged["why"], "catches: merged finding dropped second reviewer reasoning")
            self.assertIn("Unverified requests", merged["why"], "catches: merged finding dropped first reviewer reasoning")

            low_finding = [f for f in data_a["findings"] if f["severity"] == "low"]
            self.assertEqual(len(low_finding), 1, "catches: distinct claim at same file:line was wrongly merged")
            self.assertIsNone(low_finding[0]["repro"], "catches: absent repro command was not null")

            db_findings = [f for f in data_a["findings"] if f["file"] == "src/db.py"]
            self.assertEqual(len(db_findings), 2, "catches: same claim at far-apart lines was wrongly merged")

            md = data_a["markdown"]
            self.assertNotIn("same-family review", md.lower(), "catches: cross-family merge falsely labelled same-family")
            self.assertIn("**[blocking]** `src/auth.py:40-45`", md, "catches: markdown report missing severity and file:line")
            self.assertIn("  - Repro:\n    ```sh\n    pytest tests/test_webhook.py -k unsigned\n    ```", md, "catches: R4 markdown missing whitespace-preserving fenced repro block")
            self.assertTrue(
                data_a["receipt"].startswith("wiz-review: PR #42 · "),
                f"catches: receipt missing required wiz-review prefix: {data_a['receipt']}",
            )
            self.assertEqual(
                md.splitlines()[-1],
                data_a["receipt"],
                "catches: markdown report does not end with one-line receipt",
            )

    def test_preserves_opposite_comparisons_and_verbatim_repro_whitespace(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        with tempfile.TemporaryDirectory() as tmp:
            r1 = Path(tmp) / "r1.json"
            r2 = Path(tmp) / "r2.json"
            r1.write_text(json.dumps({
                "reviewer": "claude-opus-5-5",
                "family": "claude",
                "findings": [
                    {
                        "severity": "high",
                        "file": "a.py",
                        "line": 5,
                        "claim": "Parser accepts values < 0",
                        "why": "Negative inputs should fail validation.",
                        "repro": "verify 'a  b'",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 20,
                        "claim": "Handler accepts values <= 10",
                        "why": "Lower boundary is off by one.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 30,
                        "claim": "Status check uses == 200",
                        "why": "Only checks equality against 200.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 40,
                        "claim": "Parser accepts values below 0",
                        "why": "Negative numbers bypass guard.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 50,
                        "claim": "Handler allows empty token",
                        "why": "Empty bearer header passes auth.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 60,
                        "claim": "Returns status 401 on expired key",
                        "why": "Client expects 403.",
                    },
                    {
                        "severity": "low",
                        "file": "a.py",
                        "line": 70,
                        "claim": "Missing signature check on hook",
                        "why": "Hook accepts unsigned bodies.",
                        "repro": "printf 'x   y\tz'\necho ```done```",
                    },
                ],
            }), encoding="utf-8")
            r2.write_text(json.dumps({
                "reviewer": "gemini-4-neon",
                "family": "gemini",
                "findings": [
                    {
                        "severity": "high",
                        "file": "a.py",
                        "line": 5,
                        "claim": "Parser accepts values > 0",
                        "why": "Positive inputs above limit should fail validation.",
                    },
                    {
                        "severity": "high",
                        "file": "a.py",
                        "line": 5,
                        "claim": "Values < 0 accepted by parser",
                        "why": "Duplicate of negative-input acceptance.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 20,
                        "claim": "Handler accepts values >= 10",
                        "why": "Upper boundary is off by one.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 30,
                        "claim": "Status check uses != 200",
                        "why": "Inverts success condition.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 40,
                        "claim": "Parser accepts values above 0",
                        "why": "Positive numbers bypass guard.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 50,
                        "claim": "Handler rejects empty token",
                        "why": "Health check sends no token.",
                    },
                    {
                        "severity": "medium",
                        "file": "a.py",
                        "line": 60,
                        "claim": "Returns status 500 on expired key",
                        "why": "Unhandled exception turns into 500.",
                    },
                ],
            }), encoding="utf-8")

            res = run_cli(["merge", "--target", "PR #1", "--author-family", "gpt", "--input", str(r1), "--input", str(r2)])
            self.assertEqual(res.returncode, 0, f"catches: R3/R4 merge failed: {res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual(
                data["summary"]["duplicates_merged"],
                1,
                "catches: R3 opposite comparison/operator/polarity/numeric claims wrongly merged or genuine < 0 duplicate failed to merge",
            )
            self.assertEqual(len(data["findings"]), 13, "catches: R3 dropped opposite claims at same line")
            line5 = [f for f in data["findings"] if f["start_line"] == 5]
            self.assertEqual(len(line5), 2, "catches: R3 merged '< 0' and '> 0' claims at a.py:5")
            lt_finding = [f for f in line5 if "< 0" in f["claim"]][0]
            self.assertEqual(lt_finding["duplicate_count"], 1, "catches: R3 genuine '< 0' duplicate did not merge")
            self.assertEqual(lt_finding["repro"], "verify 'a  b'", "catches: R4 collapsed repeated spaces in quoted repro")
            self.assertIn("    verify 'a  b'\n", data["markdown"], "catches: R4 markdown collapsed repeated spaces in repro")
            line70 = [f for f in data["findings"] if f["start_line"] == 70][0]
            self.assertEqual(line70["repro"], "printf 'x   y\tz'\necho ```done```", "catches: R4 mangled tabs/newlines/backticks in repro")
            self.assertIn("    ````sh\n    printf 'x   y\tz'\n    echo ```done```\n    ````", data["markdown"], "catches: R4 unsafe fence for backticks/multiline repro")

    def test_unicode_comparisons_stay_distinct_and_match_ascii_equivalents(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        with tempfile.TemporaryDirectory() as tmp:
            r1 = Path(tmp) / "r1.json"
            r2 = Path(tmp) / "r2.json"
            r1.write_text(json.dumps({
                "reviewer": "claude-opus-5-5",
                "family": "claude",
                "findings": [
                    {"severity": "high", "file": "a.py", "line": 5, "claim": "Parser accepts values ≤ 0", "why": "Non-positive values bypass guard."},
                    {"severity": "high", "file": "a.py", "line": 15, "claim": "Parser accepts values ≤ 0", "why": "Unicode <= duplicate check."},
                    {"severity": "medium", "file": "a.py", "line": 25, "claim": "Status check uses ≡ 200", "why": "Strict equality check."},
                    {"severity": "medium", "file": "a.py", "line": 35, "claim": "Parser accepts values ＜ 0", "why": "Fullwidth less-than check."},
                    {"severity": "medium", "file": "a.py", "line": 45, "claim": "Parser accepts values ≮ 0", "why": "Not-less-than check."},
                    {"severity": "medium", "file": "a.py", "line": 55, "claim": "Guard skips when ¬valid", "why": "Unicode negation guard."},
                    {"severity": "medium", "file": "a.py", "line": 65, "claim": "Parser accepts −1", "why": "Unicode minus sentinel accepted."},
                ],
            }), encoding="utf-8")
            r2.write_text(json.dumps({
                "reviewer": "gemini-4-neon",
                "family": "gemini",
                "findings": [
                    {"severity": "high", "file": "a.py", "line": 5, "claim": "Parser accepts values ≥ 0", "why": "Non-negative values bypass guard."},
                    {"severity": "high", "file": "a.py", "line": 15, "claim": "Parser accepts values <= 0", "why": "ASCII <= duplicate check."},
                    {"severity": "medium", "file": "a.py", "line": 25, "claim": "Status check uses ≠ 200", "why": "Not-equal check."},
                    {"severity": "medium", "file": "a.py", "line": 35, "claim": "Parser accepts values ＞ 0", "why": "Fullwidth greater-than check."},
                    {"severity": "medium", "file": "a.py", "line": 45, "claim": "Parser accepts values ≯ 0", "why": "Not-greater-than check."},
                    {"severity": "medium", "file": "a.py", "line": 55, "claim": "Guard skips when valid", "why": "Positive condition guard."},
                    {"severity": "medium", "file": "a.py", "line": 65, "claim": "Parser accepts 1", "why": "Positive sentinel accepted."},
                ],
            }), encoding="utf-8")

            res = run_cli(["merge", "--target", "PR #1", "--author-family", "gpt", "--input", str(r1), "--input", str(r2)])
            self.assertEqual(res.returncode, 0, f"catches: R3 Unicode merge failed: {res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual(
                data["summary"]["duplicates_merged"],
                1,
                "catches: R3 opposite Unicode comparisons merged or genuine Unicode/ASCII <= duplicate failed to merge",
            )
            self.assertEqual(len(data["findings"]), 13, "catches: R3 dropped distinct Unicode comparison findings")
            line5 = [f for f in data["findings"] if f["start_line"] == 5]
            self.assertEqual(len(line5), 2, "catches: R3 merged '≤ 0' and '≥ 0' claims at a.py:5")
            line15 = [f for f in data["findings"] if f["start_line"] == 15]
            self.assertEqual(len(line15), 1, "catches: R3 failed to merge equivalent '≤ 0' and '<= 0' claims")
            self.assertEqual(line15[0]["duplicate_count"], 1, "catches: R3 duplicate_count wrong on Unicode/ASCII <= merge")

    def test_select_reviewers_cross_family_and_same_family_fallback(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        three_families = models_list_payload([
            {"harness": "Claude Code", "provider": "claude-code", "models": [{"model": "claude-opus-5-5", "efforts": ["high"]}]},
            {"harness": "Codex", "provider": "codex", "models": [{"model": "gpt-6.3-astra", "efforts": ["medium", "high"]}]},
            {"harness": "Antigravity", "provider": "antigravity", "models": [{"model": "gemini-4-neon", "efforts": ["high"]}]},
        ])
        res3 = run_cli(
            ["select-reviewers", "--author-family", "claude", "--models", "-", "--path", ""],
            stdin_text=json.dumps(three_families),
        )
        self.assertEqual(res3.returncode, 0, f"catches: 3-family selection failed: {res3.stderr}")
        out3 = json.loads(res3.stdout)
        self.assertFalse(out3["same_family"], "catches: 3-family selection wrongly marked same_family")
        self.assertIsNone(out3["label"], "catches: 3-family selection set same-family label")
        self.assertEqual(
            [r["family"] for r in out3["reviewers"]],
            ["gpt", "gemini"],
            "catches: did not pick two other model families distinct from author family",
        )

        two_families = models_list_payload([
            {"harness": "Claude Code", "provider": "claude-code", "models": [{"model": "claude-opus-5-5", "efforts": ["high"]}]},
            {"harness": "Codex", "provider": "codex", "models": [
                {"model": "gpt-6.3-astra", "efforts": ["high"]},
                {"model": "gpt-6.2-sol", "efforts": ["medium"]},
            ]},
        ])
        res2 = run_cli(
            ["select-reviewers", "--author-family", "claude", "--models", "-", "--path", ""],
            stdin_text=json.dumps(two_families),
        )
        self.assertEqual(res2.returncode, 0, f"catches: 2-family selection failed: {res2.stderr}")
        out2 = json.loads(res2.stdout)
        self.assertFalse(out2["same_family"], "catches: cross-family reviewer from other installed family marked same_family")
        self.assertEqual(len(out2["reviewers"]), 2, "catches: did not select two reviewer passes")
        self.assertTrue(
            all(r["family"] == "gpt" for r in out2["reviewers"]),
            "catches: leaked author family into reviewers when other family existed",
        )

        with tempfile.TemporaryDirectory() as bin_dir:
            make_fake_cli(bin_dir, "codex")
            make_fake_cli(bin_dir, "gemini")
            no_opts = models_list_payload([], state_kind="no_options")
            res_cli = run_cli(
                ["select-reviewers", "--author-family", "claude", "--models", "-", "--path", bin_dir],
                stdin_text=json.dumps(no_opts),
            )
            self.assertEqual(res_cli.returncode, 0, f"catches: PATH CLI discovery failed: {res_cli.stderr}")
            out_cli = json.loads(res_cli.stdout)
            self.assertFalse(out_cli["same_family"], "catches: PATH other-family CLIs marked same_family")
            self.assertEqual(
                {r["family"] for r in out_cli["reviewers"]},
                {"gpt", "gemini"},
                "catches: PATH CLIs did not supply other model families",
            )

        one_family = models_list_payload([
            {"harness": "Claude Code", "provider": "claude-code", "models": [{"model": "claude-opus-5-5", "efforts": ["high"]}]},
        ])
        res1 = run_cli(
            ["select-reviewers", "--author-family", "claude", "--models", "-", "--path", ""],
            stdin_text=json.dumps(one_family),
        )
        self.assertEqual(res1.returncode, 0, f"catches: single-family fallback failed: {res1.stderr}")
        out1 = json.loads(res1.stdout)
        self.assertTrue(out1["same_family"], "catches: single-family fallback missing same_family=true")
        self.assertEqual(
            out1["label"],
            "same-family review",
            "catches: single-family fallback missing plain 'same-family review' label",
        )

        same_merge = run_cli(
            ["merge", "--target", "branch feat/x", "--author-family", "claude", "--input", "-"],
            stdin_text=json.dumps({
                "reviewers": [
                    {
                        "reviewer": "claude-opus-5-5",
                        "family": "claude",
                        "findings": [
                            {
                                "severity": "high",
                                "file": "src/main.py",
                                "line": 7,
                                "claim": "Unhandled empty payload",
                                "why": "Crashes when body is empty.",
                            }
                        ],
                    }
                ]
            }),
        )
        self.assertEqual(same_merge.returncode, 0, f"catches: same-family merge failed: {same_merge.stderr}")
        sm = json.loads(same_merge.stdout)
        self.assertTrue(sm["same_family"], "catches: merge missed same-family detection against author family")
        self.assertEqual(sm["label"], "same-family review", "catches: merge missing same-family label")
        self.assertIn("same-family review", sm["markdown"], "catches: markdown report missing same-family review banner")
        self.assertIn("same-family review", sm["receipt"], "catches: receipt missing same-family review label")

        empty = models_list_payload([], state_kind="no_options")
        res0 = run_cli(
            ["select-reviewers", "--author-family", "claude", "--models", "-", "--path", ""],
            stdin_text=json.dumps(empty),
        )
        self.assertEqual(res0.returncode, 2, "catches: zero available reviewers did not fail closed")

    def test_post_gate_requires_exact_yes_and_matching_digest(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "merged.json"
            merged_res = run_cli(
                ["merge", "--target", "PR #42", "--input", "-", "--output", str(report_path)],
                stdin_text=json.dumps({
                    "reviewers": [
                        {
                            "reviewer": "gpt-6.3-astra",
                            "family": "gpt",
                            "findings": [
                                {
                                    "severity": "medium",
                                    "file": "app.py",
                                    "line": 12,
                                    "claim": "Unclosed file descriptor",
                                    "why": "Use a context manager so the descriptor closes on error.",
                                }
                            ],
                        }
                    ]
                }),
            )
            self.assertEqual(merged_res.returncode, 0, f"catches: merge setup failed: {merged_res.stderr}")
            body_only_digest = json.loads(merged_res.stdout)["report_digest"]

            preview = run_cli([
                "post-gate", "--report", str(report_path), "--repo", "openwizdev/OpenWiz", "--pr", "42",
            ])
            self.assertEqual(preview.returncode, 0, f"catches: post-gate preview failed: {preview.stderr}")
            pdata = json.loads(preview.stdout)
            self.assertFalse(pdata["allowed"], "catches: preview allowed posting without yes")
            self.assertIsNone(pdata["command"], "catches: preview emitted a gh command without yes")
            self.assertIn("preview_digest", pdata, "catches: R2 preview missing destination-bound preview_digest")
            digest = pdata["preview_digest"]
            self.assertNotEqual(digest, body_only_digest, "catches: R2 preview digest equals body-only digest without destination binding")

            body_out = Path(tmp) / "comment.md"
            for bad in ("", "y", "Y", "YES", "Yes", "yes ", " yes", "yes please", "no"):
                refused = run_cli([
                    "post-gate",
                    "--report", str(report_path),
                    "--repo", "openwizdev/OpenWiz",
                    "--pr", "42",
                    "--confirm", bad,
                    "--digest", digest,
                    "--body-out", str(body_out),
                ])
                self.assertEqual(
                    refused.returncode,
                    3,
                    f"catches: non-exact confirmation {bad!r} was not refused",
                )
                rdata = json.loads(refused.stdout)
                self.assertFalse(rdata["allowed"], f"catches: non-exact confirmation {bad!r} set allowed=true")
                self.assertIsNone(rdata["command"], f"catches: non-exact confirmation {bad!r} emitted command")
                self.assertFalse(body_out.exists(), f"catches: refused confirmation {bad!r} wrote body-out")

            for label, extra in (
                ("missing_digest", []),
                ("stale_digest", ["--digest", "0" * 64]),
                ("body_only_digest", ["--digest", body_only_digest]),
            ):
                reconf = run_cli([
                    "post-gate",
                    "--report", str(report_path),
                    "--repo", "openwizdev/OpenWiz",
                    "--pr", "42",
                    "--confirm", "yes",
                    "--body-out", str(body_out),
                    *extra,
                ])
                self.assertEqual(reconf.returncode, 3, f"catches: R2 {label} was not refused for reconfirmation")
                self.assertEqual(json.loads(reconf.stdout)["outcome"], "reconfirm", f"catches: wrong outcome for {label}")
                self.assertFalse(body_out.exists(), f"catches: {label} wrote body-out")

            wrong_pr = run_cli([
                "post-gate",
                "--report", str(report_path),
                "--repo", "openwizdev/OpenWiz",
                "--pr", "43",
                "--confirm", "yes",
                "--digest", digest,
                "--body-out", str(body_out),
            ])
            self.assertNotEqual(wrong_pr.returncode, 0, "catches: R2 PR #42 preview digest accepted for PR #43")
            self.assertFalse(body_out.exists(), "catches: R2 wrong --pr wrote body-out")

            wrong_repo = run_cli([
                "post-gate",
                "--report", str(report_path),
                "--repo", "openwizdev/WizSkills",
                "--pr", "42",
                "--confirm", "yes",
                "--digest", digest,
                "--body-out", str(body_out),
            ])
            self.assertEqual(wrong_repo.returncode, 3, "catches: R2 preview digest accepted for different --repo")
            self.assertFalse(body_out.exists(), "catches: R2 wrong --repo wrote body-out")

            branch_report = Path(tmp) / "branch_merged.json"
            br_merge = run_cli(
                ["merge", "--target", "branch feat/x", "--input", "-", "--output", str(branch_report)],
                stdin_text=json.dumps({"reviewers": [{"reviewer": "gpt-6.3-astra", "family": "gpt", "findings": []}]}),
            )
            self.assertEqual(br_merge.returncode, 0, f"catches: branch merge setup failed: {br_merge.stderr}")
            br_prev = run_cli(["post-gate", "--report", str(branch_report), "--repo", "openwizdev/WizSkills", "--pr", "1"])
            self.assertEqual(br_prev.returncode, 0, f"catches: branch post-gate preview failed: {br_prev.stderr}")
            br_digest = json.loads(br_prev.stdout)["preview_digest"]
            br_replay = run_cli([
                "post-gate", "--report", str(branch_report), "--repo", "openwizdev/WizSkills", "--pr", "2",
                "--confirm", "yes", "--digest", br_digest, "--body-out", str(body_out),
            ])
            self.assertEqual(br_replay.returncode, 3, "catches: R2 branch report preview digest replayed to another --pr")
            self.assertFalse(body_out.exists(), "catches: R2 branch replay wrote body-out")

            repo_target_report = Path(tmp) / "repo_target.json"
            rt_merge = run_cli(
                ["merge", "--target", "openwizdev/OpenWiz#42", "--input", "-", "--output", str(repo_target_report)],
                stdin_text=json.dumps({"reviewers": [{"reviewer": "gpt-6.3-astra", "family": "gpt", "findings": []}]}),
            )
            self.assertEqual(rt_merge.returncode, 0, f"catches: repo-target merge setup failed: {rt_merge.stderr}")
            rt_mismatch = run_cli(["post-gate", "--report", str(repo_target_report), "--repo", "openwizdev/WizSkills", "--pr", "42"])
            self.assertEqual(rt_mismatch.returncode, 2, "catches: R2 report targeting openwizdev/OpenWiz#42 allowed preview for openwizdev/WizSkills")

            sentinel = Path(tmp) / "existing.md"
            sentinel.write_text("do not overwrite", encoding="utf-8")
            clash = run_cli([
                "post-gate",
                "--report", str(report_path),
                "--repo", "openwizdev/OpenWiz",
                "--pr", "42",
                "--confirm", "yes",
                "--digest", digest,
                "--body-out", str(sentinel),
            ])
            self.assertEqual(clash.returncode, 2, "catches: --body-out overwrote existing file")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not overwrite", "catches: existing file mutated")

            bad_repo = run_cli([
                "post-gate", "--report", str(report_path), "--repo", "--evil", "--pr", "42",
                "--confirm", "yes", "--digest", digest, "--body-out", str(body_out),
            ])
            self.assertEqual(bad_repo.returncode, 2, "catches: flag-like --repo accepted")

            bad_pr = run_cli([
                "post-gate", "--report", str(report_path), "--repo", "openwizdev/OpenWiz", "--pr", "042",
                "--confirm", "yes", "--digest", digest, "--body-out", str(body_out),
            ])
            self.assertEqual(bad_pr.returncode, 2, "catches: leading-zero --pr accepted")

            tampered_path = Path(tmp) / "tampered.json"
            tampered = json.loads(report_path.read_text(encoding="utf-8"))
            tampered["markdown"] = tampered["markdown"].replace("PR #42", "PR #99")
            tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
            tampered_res = run_cli([
                "post-gate", "--report", str(tampered_path), "--repo", "openwizdev/OpenWiz", "--pr", "42",
            ])
            self.assertEqual(tampered_res.returncode, 2, "catches: tampered report markdown bypassed digest check")

            secret_out = Path(tmp) / ".env"
            secret_post = run_cli([
                "post-gate", "--report", str(report_path), "--repo", "openwizdev/OpenWiz", "--pr", "42",
                "--confirm", "yes", "--digest", digest, "--body-out", str(secret_out),
            ])
            self.assertEqual(secret_post.returncode, 2, "catches: secret --body-out path was not refused")
            self.assertFalse(secret_out.exists(), "catches: refused secret --body-out created file")

            approved = run_cli([
                "post-gate",
                "--report", str(report_path),
                "--repo", "openwizdev/OpenWiz",
                "--pr", "42",
                "--confirm", "yes",
                "--digest", digest,
                "--body-out", str(body_out),
            ])
            self.assertEqual(approved.returncode, 0, f"catches: exact yes failed: {approved.stderr}")
            adata = json.loads(approved.stdout)
            self.assertTrue(adata["allowed"], "catches: exact yes did not allow posting")
            self.assertEqual(
                adata["command"],
                ["gh", "pr", "comment", "42", "--repo", "openwizdev/OpenWiz", "--body-file", str(body_out)],
                "catches: emitted command drifted from single gh pr comment argv",
            )
            self.assertEqual(
                body_out.read_text(encoding="utf-8"),
                pdata["comment_body"],
                "catches: written comment body differs from previewed comment body",
            )

    def test_secret_exclusions_and_secret_path_refusal(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        paths = [
            "src/app.py",
            "tests/test_app.py",
            ".env",
            ".env.local",
            ".envrc",
            ".envprod",
            "config/.env-prod",
            "config/.env_backup",
            ".envdir/notes.txt",
            "auth/credentials.json",
            "ci/api_token.txt",
            "secrets/tls.key",
            "certs/ca.pem",
            ".npmrc",
            ".netrc",
            "config/hosts.yml",
        ]
        res = run_cli(["filter-files", "--input", "-"], stdin_text="\n".join(paths) + "\n")
        self.assertEqual(res.returncode, 0, f"catches: filter-files failed: {res.stderr}")
        out = json.loads(res.stdout)
        self.assertEqual(out["files"], ["src/app.py", "tests/test_app.py"], "catches: R1 secret files (.env*) leaked into review list")
        self.assertEqual(len(out["excluded_secrets"]), 14, "catches: R1 secret files missing from excluded_secrets")

        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / ".env.local"
            secret.write_text('{"reviewers":[]}', encoding="utf-8")
            envprod = Path(tmp) / ".envprod"
            envprod.write_text('{"reviewers":[]}', encoding="utf-8")
            nested_dir = Path(tmp) / "config"
            nested_dir.mkdir()
            env_backup = nested_dir / ".env_backup"
            env_backup.write_text('{"reviewers":[]}', encoding="utf-8")
            link = Path(tmp) / "innocent.json"
            os.symlink(env_backup, link)
            for p in (secret, envprod, env_backup, link):
                r_in = run_cli(["merge", "--target", "PR #1", "--input", str(p)])
                self.assertEqual(r_in.returncode, 2, f"catches: R1 secret input path {p} was not refused")
                self.assertEqual(r_in.stdout.strip(), "", "catches: refused secret read emitted stdout payload")
                r_mod = run_cli(["select-reviewers", "--author-family", "claude", "--models", str(p), "--path", ""])
                self.assertEqual(r_mod.returncode, 2, f"catches: R1 secret --models path {p} was not refused")
                r_rep = run_cli(["post-gate", "--report", str(p), "--repo", "openwizdev/WizSkills", "--pr", "1"])
                self.assertEqual(r_rep.returncode, 2, f"catches: R1 secret --report path {p} was not refused")

            r_out = run_cli(
                ["merge", "--target", "PR #1", "--input", "-", "--output", str(envprod)],
                stdin_text='{"reviewers":[{"reviewer":"gpt-6.3-astra","family":"gpt","findings":[]}]}',
            )
            self.assertEqual(r_out.returncode, 2, "catches: R1 secret --output .envprod path was not refused")
            self.assertEqual(envprod.read_text(encoding="utf-8"), '{"reviewers":[]}', "catches: R1 secret file was overwritten")

    def test_error_paths_atomic_output_and_zero_findings(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        zero = run_cli(
            ["merge", "--target", "PR #99", "--input", "-"],
            stdin_text=json.dumps({"reviewers": [{"reviewer": "gpt-6.3-astra", "family": "gpt", "findings": []}]}),
        )
        self.assertEqual(zero.returncode, 0, f"catches: valid zero-findings review failed: {zero.stderr}")
        zdata = json.loads(zero.stdout)
        self.assertEqual(zdata["findings"], [], "catches: zero findings returned non-empty list")
        self.assertIn("No findings.", zdata["markdown"], "catches: zero findings missing No findings marker")
        self.assertIn("0 findings", zdata["receipt"], "catches: zero findings receipt count wrong")

        bad_cases = [
            ("malformed_json", "{not json"),
            ("duplicate_keys", '{"reviewers": [], "reviewers": []}'),
            ("unknown_severity", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "urgent", "file": "a.py", "line": 1, "claim": "c", "why": "w"}
            ]}]})),
            ("bool_line", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "high", "file": "a.py", "line": True, "claim": "c", "why": "w"}
            ]}]})),
            ("inverted_range", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "high", "file": "a.py", "start_line": 10, "end_line": 5, "claim": "c", "why": "w"}
            ]}]})),
            ("path_traversal", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "high", "file": "../secret.py", "line": 1, "claim": "c", "why": "w"}
            ]}]})),
            ("empty_claim", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "high", "file": "a.py", "line": 1, "claim": "   ", "why": "w"}
            ]}]})),
            ("zero_reviewers", json.dumps({"reviewers": []})),
            ("control_chars", json.dumps({"reviewers": [{"reviewer": "a", "family": "gpt", "findings": [
                {"severity": "high", "file": "a.py", "line": 1, "claim": "bad\x1b[31mclaim", "why": "w"}
            ]}]})),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "merged.json"
            out_file.write_text('{"preserved": true}', encoding="utf-8")
            for label, payload in bad_cases:
                res = run_cli(["merge", "--target", "PR #99", "--input", "-", "--output", str(out_file)], stdin_text=payload)
                self.assertNotEqual(res.returncode, 0, f"catches: invalid input {label} exited 0")
                self.assertEqual(
                    out_file.read_text(encoding="utf-8"),
                    '{"preserved": true}',
                    f"catches: failed run {label} corrupted existing --output",
                )

            retry = run_cli(
                ["merge", "--target", "PR #99", "--input", "-", "--output", str(out_file)],
                stdin_text=json.dumps({"reviewers": [{"reviewer": "gpt-6.3-astra", "family": "gpt", "findings": []}]}),
            )
            self.assertEqual(retry.returncode, 0, f"catches: valid retry after failure did not succeed: {retry.stderr}")
            self.assertEqual(json.loads(out_file.read_text(encoding="utf-8"))["target"], "PR #99", "catches: retry did not update output")

            src_r1 = Path(tmp) / "r1.json"
            original_r1 = json.dumps({"reviewer": "gpt-6.3-astra", "family": "gpt", "findings": []})
            src_r1.write_text(original_r1, encoding="utf-8")
            hardlink_r1 = Path(tmp) / "r1_alias.json"
            os.link(src_r1, hardlink_r1)
            rel_r1 = os.path.join(tmp, ".", "r1.json")
            for label, target_out in (("same_path", str(src_r1)), ("dot_alias", rel_r1), ("hardlink", str(hardlink_r1))):
                coll = run_cli(["merge", "--target", "PR #99", "--input", str(src_r1), "--output", target_out])
                self.assertEqual(coll.returncode, 2, f"catches: R5 input/output collision ({label}) was not refused")
                self.assertEqual(src_r1.read_text(encoding="utf-8"), original_r1, f"catches: R5 collision ({label}) destroyed reviewer input")

    def test_redirected_stdin_regular_file_collision_refused_and_pipe_allowed(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/merge_findings.py implementation")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sub = t / "sub"
            sub.mkdir()
            r1 = sub / "r1.json"
            r2 = sub / "r2.json"
            original_r1 = json.dumps({"reviewer": "claude-opus-5-5", "family": "claude", "findings": []})
            r1.write_text(original_r1, encoding="utf-8")
            r2.write_text(json.dumps({"reviewer": "gemini-4-neon", "family": "gemini", "findings": []}), encoding="utf-8")
            hardlink_r1 = t / "r1_hardlink.json"
            os.link(r1, hardlink_r1)
            dir_link = t / "sub_link"
            os.symlink(sub, dir_link)

            for label, target_out in (
                ("redirected_same_path", str(r1)),
                ("redirected_dot_alias", os.path.join(str(sub), ".", "r1.json")),
                ("redirected_hardlink", str(hardlink_r1)),
                ("redirected_symlink_parent", str(dir_link / "r1.json")),
            ):
                with r1.open("r", encoding="utf-8") as stdin_file:
                    res = subprocess.run(
                        [
                            sys.executable, "-I", str(SCRIPT),
                            "merge", "--target", "PR #1", "--author-family", "gpt",
                            "--input", "-", "--input", str(r2), "--output", target_out,
                        ],
                        stdin=stdin_file,
                        text=True,
                        capture_output=True,
                    )
                self.assertEqual(res.returncode, 2, f"catches: R5 {label} stdin collision was not refused")
                self.assertEqual(r1.read_text(encoding="utf-8"), original_r1, f"catches: R5 {label} overwrote redirected stdin file")

            separate = t / "merged.json"
            with r1.open("r", encoding="utf-8") as stdin_file:
                ok_redir = subprocess.run(
                    [
                        sys.executable, "-I", str(SCRIPT),
                        "merge", "--target", "PR #1", "--author-family", "gpt",
                        "--input", "-", "--input", str(r2), "--output", str(separate),
                    ],
                    stdin=stdin_file,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(ok_redir.returncode, 0, f"catches: R5 redirected stdin to separate --output failed: {ok_redir.stderr}")
            self.assertEqual(r1.read_text(encoding="utf-8"), original_r1, "catches: R5 redirected stdin mutated source file")
            self.assertEqual(json.loads(separate.read_text(encoding="utf-8"))["schema"], "openwiz.wiz-review.v1", "catches: R5 separate output missing report")

            pipe_res = run_cli(
                ["merge", "--target", "PR #1", "--author-family", "gpt", "--input", "-", "--input", str(r2), "--output", str(separate)],
                stdin_text=original_r1,
            )
            self.assertEqual(pipe_res.returncode, 0, f"catches: R5 normal pipe to existing --output failed: {pipe_res.stderr}")
            self.assertEqual(json.loads(separate.read_text(encoding="utf-8"))["target"], "PR #1", "catches: R5 pipe did not write merged report")

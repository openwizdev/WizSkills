#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

SKILL_DIR = Path(__file__).resolve().parents[1]
INSTALL = SKILL_DIR / "scripts" / "install.py"
CASES_FILE = SKILL_DIR / "tests" / "fixtures" / "install" / "install-cases.json"
STEPS_MD = SKILL_DIR / "steps.md"

KIT_LINES = {
    "version": "pass version: driver schema matches",
    "start": "pass start: run-syn1 started",
    "wake": "pass wake: run-syn1 resumed",
    "stop": "pass stop: run-syn1 stopped",
    "token": "pass token: no credential reached the driver",
}


def write_executable(path, content):
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def make_fake_steps(steps_dir, log_file, spec, sleep_step=None, cleanup_fail=False):
    steps_cfg = spec["steps"]
    kit_cfg = spec.get("kit", {})
    started_cfg = spec.get("started", {"runs": [], "machines": []})

    if steps_cfg.get("fetch") != "missing":
        mode = steps_cfg["fetch"]
        write_executable(
            steps_dir / "fetch.py",
            f"""#!/usr/bin/env python3
import json, sys, time
driver, work = sys.argv[1], sys.argv[2]
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"event": "step", "name": "fetch", "driver": driver, "work": work}}) + "\\n")
if {sleep_step == "fetch"!r}:
    time.sleep(5)
if {mode!r} == "fetch_refused":
    print("Install stopped because the driver package could not be verified.", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
""",
        )

    if steps_cfg.get("key") != "missing":
        mode = steps_cfg["key"]
        write_executable(
            steps_dir / "key.py",
            f"""#!/usr/bin/env python3
import json, sys, time
driver, work = sys.argv[1], sys.argv[2]
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"event": "step", "name": "key", "driver": driver, "work": work}}) + "\\n")
if {sleep_step == "key"!r}:
    time.sleep(5)
if {mode!r} == "key_denied":
    print("Install stopped because the key request was declined.", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
""",
        )

    if steps_cfg.get("live_check") != "missing":
        mode = steps_cfg["live_check"]
        kit_text = []
        for check_name, status in kit_cfg.items():
            if status == "pass":
                kit_text.append(KIT_LINES[check_name])
            else:
                kit_text.append(f"fail {check_name}: synthetic {check_name} check failed")
        write_executable(
            steps_dir / "live_check.py",
            f"""#!/usr/bin/env python3
import json, pathlib, sys, time
args = sys.argv[1:]
log_path = {str(log_file)!r}
if args and args[0] == "--cleanup":
    driver, work = args[1], args[2]
    started_path = pathlib.Path(work) / "started.json"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({{"event": "cleanup_call", "driver": driver, "work": work}}) + "\\n")
    if {cleanup_fail!r}:
        print("Cleanup failed: synthetic stop error.", file=sys.stderr)
        sys.exit(2)
    if not started_path.exists():
        sys.exit(0)
    data = json.loads(started_path.read_text(encoding="utf-8"))
    for rid in data.get("runs", []):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({{"event": "cleanup_stop", "id": rid}}) + "\\n")
    for mid in data.get("machines", []):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({{"event": "cleanup_stop", "id": mid}}) + "\\n")
    sys.exit(0)

driver, work = args[0], args[1]
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"event": "step", "name": "live_check", "driver": driver, "work": work}}) + "\\n")
if {sleep_step == "live_check"!r}:
    time.sleep(5)
started_cfg = {json.dumps(started_cfg)}
if started_cfg.get("runs") or started_cfg.get("machines"):
    (pathlib.Path(work) / "started.json").write_text(json.dumps(started_cfg), encoding="utf-8")
kit_lines = {json.dumps(kit_text)}
if kit_lines:
    (pathlib.Path(work) / "kit.txt").write_text("\\n".join(kit_lines) + "\\n", encoding="utf-8")
if {mode!r} == "kit_failed":
    first_fail = next((l for l in kit_lines if l.startswith("fail ")), "kit check failed")
    print(first_fail, file=sys.stderr)
    sys.exit(1)
sys.exit(0)
""",
        )


def make_fake_openwiz(path, log_file, mode):
    write_executable(
        path,
        f"""#!/usr/bin/env python3
import json, sys
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"event": "openwiz", "argv": sys.argv[1:]}}) + "\\n")
if {mode!r} == "write_failed":
    print("settings: write failed", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
""",
    )


def parse_events(log_file):
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]


class InstallRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="drivers-install-test-")
        self.root = Path(self.tmp.name)
        self.steps_dir = self.root / "steps"
        self.steps_dir.mkdir()
        self.work_dir = self.root / "work"
        self.work_dir.mkdir()
        self.log_file = self.root / "events.jsonl"
        self.openwiz = self.root / "openwiz"

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, driver="synthetic-host", extra=None):
        cmd = [
            sys.executable,
            "-I",
            str(INSTALL),
            driver,
            "--steps-dir",
            str(self.steps_dir),
            "--work-dir",
            str(self.work_dir),
            "--openwiz",
            str(self.openwiz),
        ]
        if extra:
            cmd.extend(extra)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)

    def test_canonical_install_cases(self):
        cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 7)
        for case in cases:
            with self.subTest(case=case["id"]):
                sub = self.root / case["id"]
                steps_dir = sub / "steps"
                work_dir = sub / "work"
                steps_dir.mkdir(parents=True)
                work_dir.mkdir(parents=True)
                log_file = sub / "events.jsonl"
                openwiz = sub / "openwiz"
                unrelated = work_dir / "keep.txt"
                unrelated.write_text("unrelated-ok\n", encoding="utf-8")

                make_fake_steps(steps_dir, log_file, case["inputs"])
                make_fake_openwiz(openwiz, log_file, case["inputs"].get("settings"))

                res = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        str(INSTALL),
                        case["driver"],
                        "--steps-dir",
                        str(steps_dir),
                        "--work-dir",
                        str(work_dir),
                        "--openwiz",
                        str(openwiz),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                events = parse_events(log_file)
                step_order = [e["name"] for e in events if e["event"] == "step"]
                openwiz_calls = [e["argv"] for e in events if e["event"] == "openwiz"]
                cleanup_order = [e["id"] for e in events if e["event"] == "cleanup_stop"]
                expected = case["expected"]

                self.assertEqual(step_order, expected["step_order"])
                self.assertEqual(bool(openwiz_calls), expected["turn_on_attempted"])
                if expected["turn_on_attempted"]:
                    self.assertEqual(
                        openwiz_calls,
                        [["settings", "set", f"drivers.{case['driver']}", "true", "--by", "Wiz chat"]],
                    )
                self.assertEqual(cleanup_order, expected["runner_cleanup_order"])
                self.assertEqual(unrelated.read_text(encoding="utf-8"), "unrelated-ok\n")

                if expected["result"] == "installed":
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(res.stderr, "")
                    lines = res.stdout.splitlines()
                    self.assertEqual(lines[0], expected["owner_reply"])
                    for check_name in ("version", "start", "wake", "stop", "token"):
                        self.assertIn(KIT_LINES[check_name], lines)
                    self.assertIn(f"openwiz settings set drivers.{case['driver']} false --by 'Wiz chat'", res.stdout)
                else:
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn(expected["owner_reply"], res.stderr)

    def test_cleanup_runs_for_machine_id_without_run_id(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "kit_failed"},
            "kit": {"version": "pass", "start": "fail"},
            "started": {"runs": [], "machines": ["machine-syn1"]},
            "settings": None,
        }
        make_fake_steps(self.steps_dir, self.log_file, spec)
        make_fake_openwiz(self.openwiz, self.log_file, None)

        res = self.run_install()
        self.assertNotEqual(res.returncode, 0)
        events = parse_events(self.log_file)
        self.assertEqual([e["id"] for e in events if e["event"] == "cleanup_stop"], ["machine-syn1"])
        self.assertEqual([e for e in events if e["event"] == "openwiz"], [])

    def test_failed_cleanup_preserves_started_json_for_retry(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "kit_failed"},
            "kit": {"version": "pass", "start": "fail"},
            "started": {"runs": ["run-syn1"], "machines": ["machine-syn1"]},
            "settings": None,
        }
        make_fake_steps(self.steps_dir, self.log_file, spec, cleanup_fail=True)
        make_fake_openwiz(self.openwiz, self.log_file, None)

        res = self.run_install()
        self.assertEqual(res.returncode, 2)
        started_path = self.work_dir / "started.json"
        self.assertTrue(started_path.is_file())
        self.assertEqual(
            json.loads(started_path.read_text(encoding="utf-8")),
            {"runs": ["run-syn1"], "machines": ["machine-syn1"]},
        )

    def test_invalid_started_json_is_preserved_and_fails_closed(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "pass"},
            "kit": {"version": "pass", "start": "pass", "wake": "pass", "stop": "pass"},
            "started": {"runs": [], "machines": []},
            "settings": None,
        }
        make_fake_steps(self.steps_dir, self.log_file, spec)
        make_fake_openwiz(self.openwiz, self.log_file, None)
        started_path = self.work_dir / "started.json"
        started_path.write_text("{corrupt", encoding="utf-8")

        res = self.run_install()
        self.assertEqual(res.returncode, 2)
        self.assertEqual(started_path.read_text(encoding="utf-8"), "{corrupt")

    def test_reordered_kit_lines_fail_even_when_live_check_exits_zero(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "pass"},
            "kit": {"version": "pass", "start": "pass", "wake": "pass", "token": "pass", "stop": "pass"},
            "started": {"runs": ["run-syn1"], "machines": ["machine-syn1"]},
            "settings": "pass",
        }
        make_fake_steps(self.steps_dir, self.log_file, spec)
        make_fake_openwiz(self.openwiz, self.log_file, "pass")

        res = self.run_install()
        self.assertNotEqual(res.returncode, 0)
        events = parse_events(self.log_file)
        self.assertEqual([e for e in events if e["event"] == "openwiz"], [])
        self.assertEqual([e["id"] for e in events if e["event"] == "cleanup_stop"], ["run-syn1", "machine-syn1"])

    def test_invalid_driver_name_refused_before_running_steps(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "pass"},
            "kit": {k: "pass" for k in ("version", "start", "wake", "stop", "token")},
            "started": {"runs": [], "machines": []},
            "settings": "pass",
        }
        make_fake_steps(self.steps_dir, self.log_file, spec)
        make_fake_openwiz(self.openwiz, self.log_file, "pass")

        for bad in ("../escape", "-flag", "bad name", ""):
            with self.subTest(driver=bad):
                res = self.run_install(driver=bad)
                self.assertEqual(res.returncode, 2)
        self.assertEqual(parse_events(self.log_file), [])

    def test_step_timeout_stops_and_triggers_cleanup(self):
        spec = {
            "steps": {"fetch": "pass", "key": "pass", "live_check": "pass"},
            "kit": {k: "pass" for k in ("version", "start", "wake", "stop", "token")},
            "started": {"runs": [], "machines": []},
            "settings": "pass",
        }
        make_fake_steps(self.steps_dir, self.log_file, spec, sleep_step="key")
        make_fake_openwiz(self.openwiz, self.log_file, "pass")
        (self.work_dir / "started.json").write_text(
            json.dumps({"runs": [], "machines": ["machine-syn1"]}), encoding="utf-8"
        )

        res = self.run_install(extra=["--step-timeout", "1", "--total-timeout", "2"])
        self.assertEqual(res.returncode, 2)
        events = parse_events(self.log_file)
        self.assertEqual([e["name"] for e in events if e["event"] == "step"], ["fetch", "key"])
        self.assertEqual([e["id"] for e in events if e["event"] == "cleanup_stop"], ["machine-syn1"])

    def test_steps_interface_carries_cleanup_contract(self):
        text = STEPS_MD.read_text(encoding="utf-8")
        self.assertIn("live_check.py --cleanup <driver> <work-folder>", text)
        self.assertIn("openwiz settings set drivers.<driver> true --by 'Wiz chat'", text)


if __name__ == "__main__":
    unittest.main()

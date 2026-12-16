#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True

DRIVER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
STEPS = (
    ("fetch", "fetch.py"),
    ("key", "key.py"),
    ("live_check", "live_check.py"),
)
KIT_CHECKS = ("version", "start", "wake", "stop", "token")
COUNT_WORDS = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer")
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def first_nonempty_line(text):
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def read_regular_text(path):
    if path.is_symlink():
        raise OSError(f"refused symlink: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not os.path.isfile(path) or st.st_size > 1_048_576:
            raise OSError(f"invalid file: {path.name}")
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8")
    finally:
        os.close(fd)


def parse_started(work_dir):
    started_path = work_dir / "started.json"
    if not started_path.exists() and not started_path.is_symlink():
        return "absent", None
    try:
        raw = read_regular_text(started_path)
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError):
        return "invalid", "Cleanup failed because started.json is unreadable or invalid."
    if not isinstance(data, dict):
        return "invalid", "Cleanup failed because started.json is not a JSON object."
    runs = data.get("runs")
    machines = data.get("machines")
    if (
        not isinstance(runs, list)
        or not isinstance(machines, list)
        or not all(isinstance(x, str) and x.strip() for x in runs)
        or not all(isinstance(x, str) and x.strip() for x in machines)
    ):
        return "invalid", "Cleanup failed because started.json has invalid runs or machines."
    if not runs and not machines:
        return "empty", None
    return "recorded", {"runs": runs, "machines": machines}


def parse_kit(work_dir):
    kit_path = work_dir / "kit.txt"
    if not kit_path.exists() and not kit_path.is_symlink():
        return None, "Install stopped because the kit output was missing."
    try:
        raw = read_regular_text(kit_path)
    except (OSError, UnicodeDecodeError):
        return None, "Install stopped because the kit output could not be read."
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return None, "Install stopped because the kit output was empty."

    for line in lines:
        m_fail = re.match(r"^fail\s+([a-z0-9_-]+):", line)
        if m_fail:
            return None, f"Install stopped because the {m_fail.group(1)} check failed."

    passing = []
    for idx, line in enumerate(lines):
        if idx >= len(KIT_CHECKS):
            return None, "Install stopped because the kit output had unexpected extra lines."
        expected_check = KIT_CHECKS[idx]
        if not line.startswith(f"pass {expected_check}:"):
            m_other = re.match(r"^pass\s+([a-z0-9_-]+):", line)
            if m_other:
                return None, (
                    f"Install stopped because the kit checks were out of order "
                    f"(expected {expected_check}, got {m_other.group(1)})."
                )
            return None, f"Install stopped because the {expected_check} check did not pass."
        passing.append(line)

    if len(passing) < len(KIT_CHECKS):
        word = COUNT_WORDS.get(len(passing), str(len(passing)))
        return None, f"Install stopped because the kit returned only {word} passing checks."
    return passing, None


def run_bounded(argv, step_timeout, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, "timed out (total budget exceeded)"
    budget = min(step_timeout, remaining)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=budget)
        return proc, None
    except subprocess.TimeoutExpired:
        return None, "timed out"
    except OSError as exc:
        return None, f"could not execute: {exc}"


def run_cleanup(steps_dir, driver, work_dir, step_timeout, deadline):
    state, info = parse_started(work_dir)
    if state in ("absent", "empty"):
        return True, None
    if state == "invalid":
        return False, info
    live_check = steps_dir / "live_check.py"
    if not live_check.is_file() or live_check.is_symlink():
        return False, "Cleanup failed because live_check.py is missing."
    cleanup_deadline = max(deadline, time.monotonic() + min(step_timeout, 30))
    proc, err = run_bounded(
        [sys.executable, "-I", str(live_check), "--cleanup", driver, str(work_dir)],
        step_timeout,
        cleanup_deadline,
    )
    if err is not None:
        return False, f"Cleanup failed: live_check.py --cleanup {err}."
    if proc.returncode != 0:
        detail = first_nonempty_line(proc.stderr) or first_nonempty_line(proc.stdout) or f"exit {proc.returncode}"
        return False, f"Cleanup failed: {detail}"
    return True, None


def fail_with_cleanup(message, code, steps_dir, driver, work_dir, step_timeout, deadline):
    cleanup_ok, cleanup_err = run_cleanup(steps_dir, driver, work_dir, step_timeout, deadline)
    print(message, file=sys.stderr)
    if not cleanup_ok and cleanup_err:
        print(cleanup_err, file=sys.stderr)
        return 2
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the one-tap driver install steps in order and turn the driver on after 5 of 5."
    )
    parser.add_argument("driver", help="Listed driver name")
    parser.add_argument(
        "--steps-dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Folder containing fetch.py, key.py, and live_check.py",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="Existing work folder for handoff files (default: new temporary folder)",
    )
    parser.add_argument(
        "--openwiz",
        default="openwiz",
        help="openwiz executable used to turn the driver on after 5 of 5",
    )
    parser.add_argument("--step-timeout", type=positive_int, default=300)
    parser.add_argument("--total-timeout", type=positive_int, default=900)
    args = parser.parse_args(argv)

    if not DRIVER_RE.fullmatch(args.driver):
        print("Install stopped because the driver name is invalid.", file=sys.stderr)
        return 2

    steps_dir = args.steps_dir.resolve()
    if not steps_dir.is_dir() or args.steps_dir.is_symlink():
        print("Install stopped because the steps folder is missing.", file=sys.stderr)
        return 2

    if args.work_dir is not None:
        if args.work_dir.is_symlink() or not args.work_dir.is_dir():
            print("Install stopped because the work folder is invalid.", file=sys.stderr)
            return 2
        work_dir = args.work_dir.resolve()
    else:
        work_dir = Path(tempfile.mkdtemp(prefix="openwiz-driver-install-"))
        os.chmod(work_dir, 0o700)

    deadline = time.monotonic() + args.total_timeout

    for step_name, script_name in STEPS:
        script_path = steps_dir / script_name
        if not script_path.is_file() or script_path.is_symlink():
            return fail_with_cleanup(
                f"Install stopped because the {step_name} step was missing.",
                2,
                steps_dir,
                args.driver,
                work_dir,
                args.step_timeout,
                deadline,
            )
        proc, err = run_bounded(
            [sys.executable, "-I", str(script_path), args.driver, str(work_dir)],
            args.step_timeout,
            deadline,
        )
        if err is not None:
            return fail_with_cleanup(
                f"Install stopped because the {step_name} step {err}.",
                2,
                steps_dir,
                args.driver,
                work_dir,
                args.step_timeout,
                deadline,
            )
        if proc.returncode != 0:
            code = 2 if proc.returncode == 2 else 1
            if step_name == "live_check":
                _, kit_err = parse_kit(work_dir)
                if kit_err and "check failed." in kit_err:
                    return fail_with_cleanup(
                        kit_err, code, steps_dir, args.driver, work_dir, args.step_timeout, deadline
                    )
            detail = first_nonempty_line(proc.stderr) or first_nonempty_line(proc.stdout)
            msg = detail if detail else f"Install stopped because the {step_name} step exited {proc.returncode}."
            return fail_with_cleanup(
                msg, code, steps_dir, args.driver, work_dir, args.step_timeout, deadline
            )

    kit_lines, kit_err = parse_kit(work_dir)
    if kit_err is not None:
        return fail_with_cleanup(
            kit_err, 1, steps_dir, args.driver, work_dir, args.step_timeout, deadline
        )

    proc, err = run_bounded(
        [args.openwiz, "settings", "set", f"drivers.{args.driver}", "true", "--by", "Wiz chat"],
        args.step_timeout,
        deadline,
    )
    if err is not None or proc.returncode != 0:
        return fail_with_cleanup(
            f"Install stopped because settings could not turn on {args.driver}.",
            1 if err is None else 2,
            steps_dir,
            args.driver,
            work_dir,
            args.step_timeout,
            deadline,
        )

    print(f"Installed {args.driver} after five passing checks. Turn it off in Wiz chat.")
    for line in kit_lines:
        print(line)
    print(f"Turn it off: openwiz settings set drivers.{args.driver} false --by 'Wiz chat'")
    return 0


if __name__ == "__main__":
    sys.exit(main())

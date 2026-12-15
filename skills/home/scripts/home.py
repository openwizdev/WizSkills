#!/usr/bin/env python3
import argparse
from datetime import UTC, datetime, time, timedelta
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA = "openwiz.home.v1"
T3_FIX = "Start T3 with t3 up, then boot again."
CONNECT_FIX = "Sign in to T3 Connect and link this machine, then boot again."
GIT_FIX = "Set a GitHub remote for this checkout, then boot again."
SETTINGS_FIX = "Set the orchestrator row in OpenWiz Settings, then boot again."
HANDOFF_FIX = "Make the handoff page readable, then boot again."
STATE_FIX = "Make the OpenWiz home state readable, then boot again."
WRITE_FIX = "Make the OpenWiz home state writable, then boot again."
TASKS_FIX = "Read the current project's T3 scheduled tasks, then boot again."
ID_SEGMENT = r"[A-Za-z0-9_.-]+"
ROLE_IDS = {"harness": ID_SEGMENT, "model": rf"{ID_SEGMENT}(?:/{ID_SEGMENT})*", "effort": ID_SEGMENT}
LOOP_ID = r"[a-z0-9][a-z0-9-]{0,63}"
PATH_COMPONENT = r"[^/\\\x00-\x1f\x7f-\x9f\u2028\u2029]+"
LOOP_PATH = rf"loops/(?:(?!\.{{1,2}}/){PATH_COMPONENT}/)*{PATH_COMPONENT}\.md"
IANA_ZONE = r"UTC|[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+"
UTC_SECOND = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
ACK = re.compile(rf"({UTC_SECOND}Z) ({LOOP_ID}) (ok|quiet) [^\s\x00-\x1f\x7f-\x9f][^\x00-\x1f\x7f-\x9f\u2028\u2029]*\n")
GITHUB = re.compile(r"(?:https?://(?:[^\s/@]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
                    r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/?", re.I | re.ASCII)


class BootError(Exception):
    pass


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def decode(text):
    obj = json.loads(text, object_pairs_hook=unique_fields)
    if not isinstance(obj, dict):
        raise ValueError("expected an object")
    return obj


def command(argv, fix):
    try:
        result = subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=20)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise BootError(fix) from None
    if result.returncode != 0:
        raise BootError(fix)
    return result.stdout


def object_command(argv, fix):
    try:
        return decode(command(argv, fix))
    except ValueError:
        raise BootError(fix) from None


def machine():
    status = object_command(["t3", "status", "--json"], T3_FIX)
    service = status.get("service")
    if (not isinstance(service, dict) or service.get("installed") is not True
            or "otherBaseDir" not in service or service["otherBaseDir"] is not None):
        raise BootError(T3_FIX)
    connect = status.get("connect")
    if not isinstance(connect, dict) or connect.get("enabled") is not True or connect.get("revoked") is not False:
        raise BootError(CONNECT_FIX)
    live = object_command(["t3", "connect", "status", "--json"], CONNECT_FIX)
    if live.get("linked") is not True or live.get("revoked") is not False:
        raise BootError(CONNECT_FIX)
    reachability = live.get("reachability")
    if not isinstance(reachability, dict) or reachability.get("status") not in ("reachable", "unreachable"):
        raise BootError(T3_FIX)
    remotes = command(["git", "remote", "-v"], GIT_FIX)
    if not any(len(parts) == 3 and parts[2] == "(fetch)" and GITHUB.fullmatch(parts[1])
               for parts in map(str.split, remotes.splitlines())):
        raise BootError(GIT_FIX)
    answer = object_command(["openwiz", "settings", "show", "--json"], SETTINGS_FIX)
    try:
        if answer["schema"] != "openwiz.settings-cli.v1" or answer["kind"] != "show":
            raise ValueError("unexpected settings answer")
        row = answer["settings"]["roles"]["orchestrator"]
        choice = {key: row[key] for key in ROLE_IDS}
        if not all(isinstance(value, str) and re.fullmatch(ROLE_IDS[key], value)
                   for key, value in choice.items()):
            raise ValueError("invalid role choice")
        return choice
    except (KeyError, TypeError, ValueError):
        raise BootError(SETTINGS_FIX) from None


def mode(path):
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return None


def read_handoff(path):
    try:
        if not path.is_file() or not path.read_text(encoding="utf-8").strip():
            raise ValueError("missing handoff")
    except (OSError, ValueError):
        raise BootError(HANDOFF_FIX) from None


def acknowledgment(root, loop_id, now):
    folder = root / loop_id
    folder_mode = mode(folder)
    if folder_mode is None:
        return None
    if not stat.S_ISDIR(folder_mode):
        raise ValueError("loop folder is not a directory")
    path = folder / "ok.log"
    log_mode = mode(path)
    if log_mode is None:
        return None
    if not stat.S_ISREG(log_mode):
        raise ValueError("log is not a regular file")
    latest = None
    with path.open(encoding="utf-8", newline="") as lines:
        for line in lines:
            match = ACK.fullmatch(line)
            if match is None or match[2] != loop_id:
                continue
            try:
                at = datetime.fromisoformat(match[1])
            except ValueError:
                continue
            if at <= now and (latest is None or at > latest):
                latest = at
    return latest


def is_late(schedule, now, last):
    kind = schedule["type"]
    if kind == "interval" and schedule.keys() == {"type", "everyMs"}:
        every = schedule["everyMs"]
        if type(every) is int and every >= 60000:
            return last is None or (now - last).total_seconds() * 1000 > 2 * every
    if kind == "webhook" and schedule.keys() == {"type"}:
        return False
    if kind == "once" and schedule.keys() == {"type", "runAt"}:
        run_at = schedule["runAt"]
        if re.fullmatch(rf"{UTC_SECOND}(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", run_at):
            due = datetime.fromisoformat(run_at)
            return now - due > timedelta(minutes=30) and (last is None or last < due)
    if kind == "fixed_time" and schedule.keys() - {"weekdays"} == {"type", "timeOfDay", "timeZone"}:
        weekdays = schedule.get("weekdays", list(range(7)))
        clock, zone_name = schedule["timeOfDay"], schedule["timeZone"]
        if (not isinstance(weekdays, list) or not weekdays
                or any(type(day) is not int or day not in range(7) for day in weekdays)
                or len(set(weekdays)) != len(weekdays)
                or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)
                or not re.fullmatch(IANA_ZONE, zone_name)):
            raise ValueError("invalid fixed-time schedule")
        zone = ZoneInfo(zone_name)
        today = now.astimezone(zone).date()
        for days_ago in range(8):
            date = today - timedelta(days=days_ago)
            due = datetime.combine(date, time.fromisoformat(clock), zone).astimezone(UTC)
            if (date.weekday() + 1) % 7 in weekdays and due <= now:
                return now - due > timedelta(minutes=30) and (last is None or last < due)
    raise ValueError("invalid schedule")


def inspect_state(home, now):
    try:
        parent_mode = mode(home.parent)
        home_mode = mode(home) if parent_mode is not None and stat.S_ISDIR(parent_mode) else None
        if parent_mode is not None and not stat.S_ISDIR(parent_mode):
            raise ValueError("state parent is not a directory")
        if home_mode is None:
            return None
        manifest = home / "loops.json"
        if not stat.S_ISDIR(home_mode) or not stat.S_ISREG(manifest.lstat().st_mode):
            raise ValueError("state or manifest has the wrong file type")
        data = decode(manifest.read_text(encoding="utf-8"))
        if (data.keys() != {"schema", "loops"} or data["schema"] != SCHEMA
                or not isinstance(data["loops"], dict)):
            raise ValueError("invalid manifest")
        loops = {}
        for loop_id, row in data["loops"].items():
            if (not re.fullmatch(LOOP_ID, loop_id) or not isinstance(row, dict)
                    or row.keys() != {"task_id", "schedule", "path", "sha256"}
                    or not re.fullmatch(r"[^\s\x00-\x1f\x7f-\x9f]+", row["task_id"])
                    or not re.fullmatch(r"[0-9A-Fa-f]{64}", row["sha256"])
                    or not re.fullmatch(LOOP_PATH, row["path"])):
                raise ValueError("invalid loop record")
            last = acknowledgment(home, loop_id, now)
            loops[loop_id] = (row["task_id"], is_late(row["schedule"], now, last))
        return loops
    except (OSError, KeyError, TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
        raise BootError(STATE_FIX) from None


def failed_tasks(use_stdin):
    try:
        if not use_stdin:
            raise ValueError("task list missing")
        answer = decode(sys.stdin.read())
        tasks = answer["tasks"]
        if answer.keys() != {"tasks"} or not isinstance(tasks, list):
            raise ValueError("invalid task list")
        seen, failed = set(), set()
        for task in tasks:
            task_id, status = task["scheduledTaskId"], task["lastRunStatus"]
            if (not isinstance(task_id, str) or not task_id or task_id in seen
                    or status not in ("never", "running", "succeeded", "failed")):
                raise ValueError("invalid task status")
            seen.add(task_id)
            if status == "failed":
                failed.add(task_id)
        return failed
    except (OSError, KeyError, TypeError, ValueError):
        raise BootError(TASKS_FIX) from None


def initialize(home):
    made = []
    try:
        if mode(home.parent) is None:
            try:
                home.parent.mkdir(mode=0o700)
                made.append(home.parent)
            except FileExistsError:
                pass
        if not stat.S_ISDIR(home.parent.lstat().st_mode):
            raise ValueError("state parent is not a directory")
        home.mkdir(mode=0o700)
        made.append(home)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=home) as temp:
            temp.write(json.dumps({"schema": SCHEMA, "loops": {}}) + "\n")
            temp.flush()
            os.link(temp.name, home / "loops.json")
    except (OSError, ValueError):
        for directory in reversed(made):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise BootError(WRITE_FIX) from None


def session_notice(current, role):
    mismatches = [key for key, value in current.items() if value and value != role[key]]
    if mismatches:
        fields = " and ".join(mismatches) if len(mismatches) < 3 else "harness, model and effort"
        verb = "differs" if len(mismatches) == 1 else "differ"
        return f" Current {fields} {verb}; next session uses OpenWiz Settings."
    if not all(current.values()):
        return " Current session selection unverified."
    return ""


def main():
    parser = argparse.ArgumentParser(description="Preflight and read the Wiz home from its T3 project checkout.")
    parser.add_argument("action", choices=("check", "boot"))
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--now", type=datetime.fromisoformat)
    parser.add_argument("--tasks-stdin", action="store_true")
    for key in ROLE_IDS:
        parser.add_argument(f"--current-{key}")
    args = parser.parse_args()
    now = args.now if args.now is not None else datetime.now(UTC)
    if now.utcoffset() is None:
        parser.error("--now needs a time zone")
    home = Path(".openwiz/home")
    try:
        role = machine()
        read_handoff(args.handoff)
        loops = inspect_state(home, now)
        if args.action == "check":
            tools = ["t3_thread_organize", "t3_thread_update"]
            if loops:
                tools.append("list_scheduled_tasks")
            print(json.dumps({"orchestrator": role, "tools": tools}))
            return 0
        if loops is None and args.tasks_stdin:
            raise BootError(STATE_FIX)
        failed = failed_tasks(args.tasks_stdin) if loops or args.tasks_stdin else set()
        if loops is None:
            initialize(home)
            loops = {}
        late = sorted(loop for loop, (task, overdue) in loops.items() if overdue or task in failed)
        label = "loop" if len(loops) == 1 else "loops"
        ending = f"; late: {', '.join(late)}." if late else "."
        current = {key: getattr(args, f"current_{key}") for key in ROLE_IDS}
        print(f"Handoff read; {len(loops)} {label}{ending}{session_notice(current, role)}")
        return 0
    except BootError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

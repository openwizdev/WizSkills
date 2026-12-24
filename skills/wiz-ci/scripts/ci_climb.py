#!/usr/bin/env python3
import argparse
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflow_proof

MIN_RUNS = 3
MIN_GAIN_RATIO = Decimal("0.90")
DEFAULT_EXPERIMENTS = 3
STRATEGIES = frozenset({"caching", "sharding", "path-filters", "test-splitting"})
DEFAULT_BRANCHES = frozenset({"main", "master"})
SECRET_PATTERNS = (
    ".env*", "*credentials*", "*secret*", "*token*",
    "*.pem", "*.key", "id_rsa*", "id_ed25519*", ".npmrc", ".netrc", "hosts.yml",
)
SKIP_MARKERS = tuple(re.compile(p, f) for p, f in (
    (r"^\s*@(?:[\w.]+\.)?(?:skip|skipIf|skipUnless|skipif|xfail)\b", 0),
    (r"\b(?:self\.skipTest|unittest\.SkipTest)\b", 0),
    (r"\bpytest\.skip\s*\(", 0),
    (r"#\[\s*(?:ignore|cfg_attr\([^]]*\bignore\b)", 0),
    (r"\bt\.Skip\s*\(", 0),
    (r"\b(?:it|test|describe)\.(?:skip|fixme|todo)\s*\(", 0),
    (r"\bx(?:it|describe)\s*\(", 0),
    (r"continue-on-error\s*:\s*true\b", re.I),
    (r"^\s*if\s*:\s*false\s*(?:#.*)?$", re.I),
    (r"(?:^|\s)(?:--skip|--exclude)\b", 0),
))
TIMEOUT_KEY_RE = re.compile(r"\b(?:timeout-minutes|timeout_minutes|timeout|TIMEOUT_SECONDS)\s*[:=]\s*(.+)$")
PLAIN_NUM_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
TEST_FILE_RE = re.compile(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)test_[^/]+$|_test\.[^/]+$|\.(?:test|spec)\.[^/]+$")
SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
SHA_RE = re.compile(r"[0-9a-f]{40}")
BULLET_RE = re.compile(r"\s*(?:[-*+]|[0-9]+\.)\s+")
SKIP_CI_RE = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|^\s*skip-checks\s*:", re.I | re.M)
REMOTE_URL_RE = re.compile(r"(?:https://(?:[^@/]+@)?|ssh://git@|git@)github\.com[:/](.+?)(?:\.git)?/?", re.I)
SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GIT_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}


class Refusal(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def norm_rel(rel_path):
    norm = posixpath.normpath(rel_path.replace("\\", "/"))
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def to_decimal(value, label):
    if isinstance(value, bool) or value is None:
        raise Refusal(f"invalid {label}")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as err:
        raise Refusal(f"invalid {label}") from err
    if not dec.is_finite() or dec <= 0:
        raise Refusal(f"{label} must be positive")
    if not Decimal("0.001") <= dec <= Decimal("1000000000"):
        raise Refusal(f"{label} is out of range")
    return dec


def run_duration(run):
    if not isinstance(run, dict):
        raise Refusal("run record must be an object")
    raw_start, raw_end = run.get("startedAt"), run.get("updatedAt")
    if not isinstance(raw_start, str) or not isinstance(raw_end, str) or not raw_start or not raw_end:
        raise Refusal("missing ISO timestamp")
    try:
        start = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
    except ValueError as err:
        raise Refusal("invalid ISO timestamp") from err
    if (start.tzinfo is None) != (end.tzinfo is None):
        raise Refusal("run timestamps mix time zones")
    delta = Decimal(str((end - start).total_seconds()))
    if delta <= 0:
        raise Refusal("run duration must be positive")
    if run.get("duration_seconds") is not None and to_decimal(run["duration_seconds"], "duration_seconds") != delta:
        raise Refusal("duration_seconds disagrees with the run's own timestamps")
    return delta


def decimal_median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 == 1 else (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def validate_workflow(name):
    if not isinstance(name, str) or not name.strip() or name.startswith("-") or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Refusal("invalid workflow name")
    return name


def validate_branch(name):
    if not isinstance(name, str) or not SAFE_BRANCH_RE.fullmatch(name) or ".." in name or name in DEFAULT_BRANCHES or name.endswith("/"):
        raise Refusal(f"invalid experiment branch: {name!r}")
    return name


def validate_run_id(rid):
    if isinstance(rid, bool) or not isinstance(rid, int) or rid < 1:
        raise Refusal("run databaseId must be a positive integer")
    return rid


def run_label(run):
    rid, attempt = validate_run_id(run.get("databaseId")), run.get("attempt", 1)
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise Refusal("run attempt must be a positive integer")
    return str(rid) if attempt == 1 else f"{rid}/{attempt}"


def is_secret_path(rel_path):
    return any(
        fnmatch.fnmatchcase(part.lower(), pat)
        for part in norm_rel(rel_path).split("/")
        for pat in SECRET_PATTERNS
    )


def is_path(token):
    return (bool(token) and token.strip() == token and " " not in token and not token.startswith("/")
            and ".." not in token.split("/") and "<" not in token)


def protected_in(text):
    sections, inside = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            inside = [] if line[3:].strip().lower() == "protected paths" else None
            sections += [inside] if inside is not None else []
        elif inside is not None and line.strip():
            inside.append(line)
    if len(sections) != 1:
        raise Refusal("docs/agents/fleet.md needs exactly one `## Protected paths` section")
    lines, = sections
    if len(lines) == 1 and re.fullmatch(r"(?:- +)?`?none`?\.?", lines[0], re.I):
        return []
    found = []
    for line in lines:
        names = re.findall(r"`([^`]*)`", line)
        if BULLET_RE.match(line) and not (line.startswith("- ") and names and all(map(is_path, names))):
            raise Refusal(f"malformed protected path entry in docs/agents/fleet.md: {line.strip()}")
        found += names
    if not any(line.startswith("- ") for line in lines):
        raise Refusal("docs/agents/fleet.md lists no protected path")
    return list(filter(is_path, found))


def scan_protected_paths(root):
    fleet = root / "docs/agents/fleet.md"
    if fleet.resolve() != fleet:
        raise Refusal("docs/agents/fleet.md is a link; its protected paths cannot be trusted")
    return protected_in(fleet.read_text(encoding="utf-8", errors="replace")) if fleet.is_file() else []


def covers(rule, path):
    pattern = "".join({"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)) for part in re.split(r"(\*\*/?|\*|\?)", rule))
    return re.fullmatch(pattern + "(?:/.*)?", path) is not None


def matches_protected(rel_path, patterns):
    norm = norm_rel(rel_path)
    return any(
        covers(clean, norm) or fnmatch.fnmatchcase(norm, clean)
        for clean in map(norm_rel, patterns)
    )


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def load_json_source(path):
    try:
        text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        value = json.loads(text, object_pairs_hook=unique_object)
        json.dumps(value, ensure_ascii=False).encode("utf-8")
        return value
    except (OSError, ValueError, RecursionError) as err:
        raise Refusal("unreadable or invalid JSON input", code=1) from err


def atomic_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ci-climb-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def exclusive_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(target), flags, 0o600)
    except FileExistsError as err:
        raise Refusal("body_out already exists; refusing to overwrite", code=2) from err
    except OSError as err:
        raise Refusal(f"cannot create body_out: {err}", code=2) from err
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())


def load_test_results_map(path):
    raw = load_json_source(path)
    if isinstance(raw, dict):
        entries = [(re.sub(r"/1$", "", key), value) for key, value in raw.items()]
    elif isinstance(raw, list) and all(isinstance(item, dict) for item in raw):
        entries = [(run_label(item), item) for item in raw]
    else:
        raise Refusal("test-results must be a JSON object or an array of objects")
    out = {}
    for label, value in entries:
        if not re.fullmatch(r"[1-9][0-9]*(?:/[1-9][0-9]*)?", label) or not isinstance(value, dict):
            raise Refusal("invalid test-results entry")
        if label in out:
            raise Refusal(f"duplicate run {label} in test-results")
        out[label] = value
    return out


def unique_names(value):
    return isinstance(value, list) and all(isinstance(x, str) and x for x in value) and len(set(value)) == len(value)


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def extract_tests(src):
    passed = src.get("passed_tests")
    if passed is None:
        return None
    if not unique_names(passed) or not passed:
        raise Refusal("passed_tests must be a non-empty list of unique non-empty strings")
    if "skipped_tests" not in src or "failed_tests" not in src:
        raise Refusal("test results must state skipped_tests and failed_tests; never assume zero")
    count, skipped, failed = src.get("test_count", len(passed)), src["skipped_tests"], src["failed_tests"]
    if not is_count(count) or count != len(passed) or not is_count(failed) or not (is_count(skipped) or unique_names(skipped)):
        raise Refusal("invalid test counts in run record")
    return {
        "passed_tests": sorted(passed), "test_count": count, "failed_tests": failed,
        "skipped_tests": sorted(skipped) if isinstance(skipped, list) else skipped,
    }


def is_texts(value):
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def is_experiment(exp):
    return (isinstance(exp, dict) and isinstance(exp.get("id"), str) and isinstance(exp.get("branch"), str)
            and isinstance(exp.get("runs"), list) and all(isinstance(run, dict) for run in exp["runs"]))


def is_check(check):
    return isinstance(check, dict) and is_texts(check.get("changes")) and isinstance(check.get("base_sha"), str)


def check_baseline(baseline):
    if not isinstance(baseline, dict):
        raise Refusal("baseline must be a JSON object")
    skipped, times = baseline.get("skipped_tests", 0), baseline.get("durations_seconds", [])
    to_decimal(baseline.get("median_seconds"), "baseline median_seconds")
    run_ids = baseline.get("run_ids", [])
    if (not isinstance(run_ids, list) or not all(isinstance(x, (str, int)) for x in run_ids) or not (is_count(skipped) or unique_names(skipped)) or not isinstance(times, list)
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in times)):
        raise Refusal("invalid baseline record")


def load_ledger(path):
    ledger = load_json_source(path)
    if not isinstance(ledger, dict) or not isinstance(ledger.get("baseline"), dict) or not isinstance(ledger.get("experiments"), list):
        raise Refusal("ledger requires baseline and experiments; run baseline --ledger first")
    check_baseline(ledger["baseline"])
    if not all(is_experiment(exp) for exp in ledger["experiments"]):
        raise Refusal("invalid experiment in ledger")
    if not is_count(ledger.get("max_experiments")) or ledger["max_experiments"] < 1:
        raise Refusal("ledger has no max_experiments; run baseline --ledger --max-experiments <K> first")
    if not isinstance(ledger.get("base_branch"), str) or not SAFE_BRANCH_RE.fullmatch(ledger["base_branch"]):
        raise Refusal("invalid base_branch in ledger")
    checks = ledger.get("diff_checks", {})
    if not isinstance(checks, dict) or not all(is_check(check) for check in checks.values()):
        raise Refusal("invalid diff_checks in ledger")
    if not is_texts(ledger.get("protected_paths", [])):
        raise Refusal("invalid protected_paths in ledger")
    return ledger


def format_receipt(workflow, what, counts, models):
    clean = lambda s: re.sub(r"\s+", " ", str(s)).strip()
    return f"wiz-ci: {clean(workflow)} {clean(what)} · {clean(counts)} · {clean(models or 'unrecorded')}"


def cmd_baseline(args):
    wf = validate_workflow(args.workflow)
    if not SAFE_BRANCH_RE.fullmatch(args.base_branch):
        raise Refusal("invalid --base-branch")
    if args.max_experiments < 1:
        raise Refusal("--max-experiments must be at least 1")
    raw_runs = load_json_source(args.input)
    if args.limit < MIN_RUNS:
        raise Refusal(f"--limit must be at least {MIN_RUNS}")
    if not isinstance(raw_runs, list):
        raise Refusal("runs input must be a JSON array")
    tr_map = load_test_results_map(args.test_results) if args.test_results else {}
    seen, matched = {}, []
    for run in raw_runs:
        if not isinstance(run, dict):
            raise Refusal("run entry must be an object")
        if (run.get("workflowName") not in (None, wf) or run.get("headBranch") != args.base_branch
                or run.get("status") != "completed" or run.get("conclusion") != "success"):
            continue
        dur, label = run_duration(run), run_label(run)
        if label in seen:
            if seen[label] != dur:
                raise Refusal(f"ambiguous duplicate run {label}")
            continue
        seen[label] = dur
        matched.append((run, dur, label))
    matched.sort(key=lambda item: (str(item[0].get("startedAt", "")), item[2]), reverse=True)
    if len(matched) < args.limit:
        raise Refusal(f"need {args.limit} successful runs for {wf} on {args.base_branch}, found {len(matched)}")
    selected = matched[:args.limit]
    durations = [dur for _, dur, _ in selected]
    test_sets = []
    for run, _, label in selected:
        tests = extract_tests(tr_map.get(label, run))
        if tests is None:
            raise Refusal(f"missing test identities for baseline run {label}; pass --test-results")
        test_sets.append(tests)
    if any(tests != test_sets[0] or tests["failed_tests"] for tests in test_sets):
        raise Refusal("inconsistent or failing baseline test sets across runs")
    result = {
        "workflow": wf, "run_count": len(selected), "run_ids": sorted(label for _, _, label in selected),
        "median_seconds": float(decimal_median(durations)), "durations_seconds": [float(d) for d in durations],
        **{key: test_sets[0][key] for key in ("passed_tests", "test_count", "skipped_tests")},
    }
    if args.ledger:
        ledger_path = Path(args.ledger)
        existing = load_json_source(ledger_path) if ledger_path.exists() else {}
        if not isinstance(existing, dict):
            raise Refusal("existing ledger must be a JSON object", code=1)
        if existing.get("experiments"):
            raise Refusal("this ledger already has experiments; start a new ledger for a new baseline")
        existing.update({
            "workflow": wf, "baseline": result, "experiments": [], "diff_checks": {}, "base_branch": args.base_branch,
            "max_experiments": args.max_experiments, "models": args.models,
        })
        atomic_write_text(ledger_path, json.dumps(existing, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, sort_keys=True))
    return 0


def evaluate_candidate(baseline, candidate, *, ledger=None, ordinal=None, tr_map=None, used_run_ids=()):
    check_baseline(baseline)
    if not isinstance(candidate, dict):
        raise Refusal("candidate must be a JSON object")
    base_med = to_decimal(baseline.get("median_seconds"), "baseline median_seconds")
    base_passed = baseline.get("passed_tests")
    if not unique_names(base_passed) or not base_passed:
        raise Refusal("baseline passed_tests must be a non-empty list of unique names")
    base_count = baseline.get("test_count", len(base_passed))
    if not is_count(base_count) or base_count != len(base_passed):
        raise Refusal("baseline test_count mismatch")
    base_wf = baseline.get("workflow")
    base_tests = {
        "passed_tests": sorted(base_passed), "test_count": base_count, "failed_tests": 0,
        "skipped_tests": baseline.get("skipped_tests", 0),
    }
    used = {str(label).split("/")[0] for label in (*(baseline.get("run_ids") or ()), *used_run_ids)}
    exp_id = candidate.get("id")
    if not isinstance(exp_id, str) or not exp_id.strip():
        raise Refusal("candidate id is required")
    branch = validate_branch(candidate.get("branch", ""))
    if ledger is not None and branch == ledger["base_branch"]:
        raise Refusal("an experiment never runs on the base branch")
    strategy = candidate.get("strategy")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise Refusal(f"unsupported strategy: {strategy!r}")
    reasons = []
    if ledger is not None and ordinal > ledger["max_experiments"]:
        reasons.append("exceeds_max_experiments")
    runs = candidate.get("runs")
    if not isinstance(runs, list):
        raise Refusal("candidate runs must be a list")
    valid_durs, recorded, parity_ok, prov_ok, seen, shas = [], [], True, True, set(), set()
    for run in runs:
        if not isinstance(run, dict):
            raise Refusal("candidate run must be an object")
        label = run_label(run)
        if label in seen:
            raise Refusal(f"duplicate candidate run {label}")
        seen.add(label)
        if not isinstance(run.get("headSha"), (str, type(None))):
            raise Refusal("run headSha must be a string")
        shas.add(run.get("headSha"))
        if label.split("/")[0] in used or run.get("headBranch") != branch or (base_wf and run.get("workflowName") != base_wf):
            prov_ok = False
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            parity_ok = False
            recorded.append(run)
            continue
        valid_durs.append(run_duration(run))
        tests = extract_tests((tr_map or {}).get(label, run))
        parity_ok = parity_ok and tests == base_tests
        recorded.append({**run, **(tests or {})})
    tries = {}
    for label in seen:
        rid, _, attempt = label.partition("/")
        tries.setdefault(rid, set()).add(int(attempt or 1))
    if any(max(numbers) != len(numbers) for numbers in tries.values()):
        reasons.append("missing_attempts")
    head_sha = next(iter(shas)) if len(shas) == 1 else None
    if head_sha is None or not SHA_RE.fullmatch(head_sha) or candidate.get("head_sha") not in (None, head_sha):
        head_sha, prov_ok = None, False
    if not prov_ok:
        reasons.append("provenance")
    check = {}
    if ledger is not None:
        check = ledger.get("diff_checks", {}).get(head_sha)
        if check is None or check.get("ok") is not True or strategy not in check["changes"]:
            reasons.append("diff_gate")
            check = {}
    if not parity_ok:
        reasons.append("test_parity")
    if len(valid_durs) < MIN_RUNS:
        reasons.append("min_runs")
    cand_med = decimal_median(valid_durs) if valid_durs else None
    gain_pct = Decimal("0")
    if cand_med is not None:
        gain_pct = ((base_med - cand_med) / base_med * Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if cand_med > base_med * MIN_GAIN_RATIO:
            reasons.append("min_gain")
    result = {
        "id": exp_id, "branch": branch, "strategy": strategy, "run_count": len(valid_durs),
        "run_ids": sorted(seen), "head_sha": head_sha, "base_sha": check.get("base_sha"),
        "proven_changes": check.get("changes"), "baseline_median_seconds": float(base_med),
        "candidate_median_seconds": float(cand_med) if cand_med is not None else None,
        "durations_seconds": [float(d) for d in valid_durs],
        "gain_percent": float(gain_pct), "test_count": base_count, "kept": not reasons, "reasons": reasons,
    }
    return result, {**candidate, "runs": recorded}


def cmd_evaluate(args):
    if bool(args.ledger) == bool(args.baseline):
        raise Refusal("pass --ledger, or --baseline for a one-off comparison")
    candidate = load_json_source(args.candidate)
    tr_map = load_test_results_map(args.test_results) if args.test_results else None
    if args.baseline:
        result, _ = evaluate_candidate(load_json_source(args.baseline), candidate, tr_map=tr_map)
        print(json.dumps({**result, "diff_gate": "not checked"}, sort_keys=True))
        return 0
    ledger = load_ledger(args.ledger)
    exps = ledger["experiments"]
    used = [run_label(run) for exp in exps for run in exp["runs"]]
    result, record = evaluate_candidate(
        ledger["baseline"], candidate, ledger=ledger, ordinal=len(exps) + 1, tr_map=tr_map, used_run_ids=used,
    )
    if any(exp["id"] == result["id"] or exp["branch"] == result["branch"] for exp in exps):
        raise Refusal(f"experiment id or branch already recorded: {result['id']}")
    exps.append(record)
    atomic_write_text(args.ledger, json.dumps(ledger, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, sort_keys=True))
    return 0


def cmd_scan(args):
    root = Path(args.repo).resolve()
    if not root.is_dir():
        raise Refusal("repo path is not a directory")
    files, excluded = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git" and not (Path(dirpath) / d).is_symlink())
        for name in sorted(filenames):
            full = Path(dirpath) / name
            if full.is_symlink():
                continue
            rel = full.relative_to(root).as_posix()
            (excluded if is_secret_path(rel) else files).append(rel)
    print(json.dumps({"files": files, "excluded_secrets": excluded, "protected_paths": [*args.protected_path, *scan_protected_paths(root)]}, sort_keys=True))
    return 0


def decode_git_path(raw, *, strip_ab=True):
    text = raw.strip()
    if text in ("/dev/null", ""):
        return ""
    if text.startswith('"'):
        if len(text) < 2 or not text.endswith('"'):
            return None
        inner = text[1:-1]
        buf = bytearray()
        idx = 0
        while idx < len(inner):
            ch = inner[idx]
            if ch != "\\":
                buf.extend(ch.encode("utf-8"))
                idx += 1
                continue
            if idx + 1 >= len(inner):
                return None
            nxt = inner[idx + 1]
            if nxt in GIT_ESCAPES:
                buf.append(GIT_ESCAPES[nxt])
                idx += 2
            elif idx + 3 < len(inner) and all(c in "01234567" for c in inner[idx + 1:idx + 4]):
                val = int(inner[idx + 1:idx + 4], 8)
                if val > 255:
                    return None
                buf.append(val)
                idx += 4
            else:
                return None
        try:
            text = bytes(buf).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if strip_ab and text.startswith(("a/", "b/")):
        text = text[2:]
    return text


def parse_diff_git_header(line):
    rest = line[len("diff --git "):]
    if rest.startswith('"'):
        idx = 1
        while idx < len(rest):
            if rest[idx] == "\\":
                idx += 2
            elif rest[idx] == '"':
                break
            else:
                idx += 1
        if idx >= len(rest) or idx + 2 >= len(rest) or rest[idx + 1] != " ":
            return None
        return decode_git_path(rest[:idx + 1], strip_ab=True), decode_git_path(rest[idx + 2:], strip_ab=True)
    m_mixed = re.match(r'^a/(.+) ("(?:\\.|[^"\\])+")$', rest)
    if m_mixed:
        return m_mixed.group(1), decode_git_path(m_mixed.group(2), strip_ab=True)
    m_plain = re.match(r"^a/(.+) b/(.+)$", rest)
    if m_plain:
        return m_plain.group(1), m_plain.group(2)
    return None


def git(repo, *args, stdin=b""):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull, "GIT_OPTIONAL_LOCKS": "0"})
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise Refusal("git could not read the repository") from err
    if proc.returncode:
        raise Refusal(f"git {args[0]} failed: check --repo, --base and --head")
    return proc.stdout


def commit_of(repo, ref):
    if ref.startswith("-"):
        raise Refusal("invalid --base or --head")
    return git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}").decode().strip()


def published(repo, name):
    remotes = [remote for remote in git(repo, "remote").decode("utf-8", errors="replace").split("\n") if remote and name.startswith(remote + "/")]
    if len(remotes) != 1:
        raise Refusal(f"{name!r} is not <remote>/<branch>; name the published branch")
    return commit_of(repo, f"refs/remotes/{name}"), name[len(remotes[0]) + 1:]


def tree(repo, sha, *paths):
    for entry in git(repo, "ls-tree", "-r", "-t", "-z", "--full-tree", sha, "--", *paths).split(b"\0")[:-1]:
        meta, name = entry.split(b"\t", 1)
        mode, _, blob = meta.decode("ascii").split(" ")
        yield name.decode("utf-8", errors="replace"), mode, blob


def committed_protected_paths(repo, sha):
    found = []
    for name, mode, blob in tree(repo, sha, "docs"):
        if name in ("docs", "docs/agents", "docs/agents/fleet.md") and mode == "120000":
            raise Refusal(f"{name} is a link; its protected paths cannot be trusted")
        if name == "docs/agents/fleet.md":
            found = protected_in(git(repo, "cat-file", "blob", blob).decode("utf-8", errors="replace"))
    return found


def blobs_of(repo, blobs):
    out, found, at = git(repo, "cat-file", "--batch", stdin="".join(blob + "\n" for blob in blobs).encode("ascii")), {}, 0
    for blob in blobs:
        end = out.index(b"\n", at)
        header = out[at:end].split(b" ")
        if len(header) != 3:
            raise Refusal("a file is missing from this clone; the check needs a full clone")
        size = int(header[2])
        found[blob] = out[end + 1:end + 1 + size].decode("utf-8", errors="replace")
        at = end + size + 2
    return found


def project_at(repo, base_sha, head_sha):
    entries = {entry for entry in tree(repo, head_sha) if not entry[0].startswith(".github/")} | set(tree(repo, base_sha))
    entries = sorted(entry for entry in entries if entry[1] != "040000")
    read = {blob for name, mode, blob in entries if workflow_proof.wanted(name) and mode in ("100644", "100755") and not is_secret_path(name)}
    found = blobs_of(repo, sorted(read))
    return workflow_proof.Project((name, found.get(blob) if workflow_proof.wanted(name) and mode != "120000" else None) for name, mode, blob in entries)


def changed_files(repo, base_sha, head_sha):
    fields = git(repo, "diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--ignore-submodules=none", "--no-relative", base_sha, head_sha).split(b"\0")[:-1]
    for meta, name in zip(fields[::2], fields[1::2], strict=True):
        old_mode, new_mode, old_blob, new_blob, _ = meta.decode("ascii").lstrip(":").split(" ")
        yield name.decode("utf-8", errors="replace"), (old_mode, new_mode), (old_blob, new_blob)


def prove_change(repo, base_sha, head_ref, extra_protected):
    head_sha = commit_of(repo, head_ref)
    protected = [*extra_protected, *committed_protected_paths(repo, base_sha)]
    bases = git(repo, "merge-base", "--all", base_sha, head_sha).decode().split()
    if len(bases) != 1:
        raise Refusal("--base and --head need exactly one common starting commit")
    problems, changes, count = [], set(), 0
    project = project_at(repo, base_sha, head_sha)
    moved = {name for name, _, _ in changed_files(repo, bases[0], base_sha)}
    if SKIP_CI_RE.search(git(repo, "log", "--no-show-signature", "--encoding=UTF-8", "--format=%B", f"{bases[0]}..{head_sha}").decode("utf-8", errors="replace")):
        problems.append(("checks_skipped", "a commit message asks GitHub to skip the checks"))
    for name, modes, blobs in changed_files(repo, bases[0], head_sha):
        count += 1
        if is_secret_path(name):
            problems.append(("secret_file", f"secret file touched: {name}"))
        elif matches_protected(name, protected):
            problems.append(("protected_path", f"protected path touched: {name}"))
        elif not workflow_proof.WORKFLOW_PATH.fullmatch(name):
            problems.append(("unproven_path", f"{name}: only edits to an existing workflow file can be proven safe"))
        elif name in moved:
            problems.append(("base_moved", f"{name}: the base branch changed this workflow too; start again from its newest commit"))
        elif modes != ("100644", "100644"):
            problems.append(("workflow_removed", f"{name}: a workflow was added, removed, moved or changed type"))
        else:
            try:
                old_text, new_text = (git(repo, "cat-file", "blob", blob).decode("utf-8") for blob in blobs)
                found, made = workflow_proof.compare(old_text, new_text, project)
            except (UnicodeDecodeError, workflow_proof.Unproven) as err:
                found, made = [("unproven_change", f"the gate cannot read this workflow: {err}")], []
            problems += [(label, f"{name}: {why}") for label, why in found]
            changes.update(made)
    if not count:
        problems.append(("no_change", "the experiment changes nothing"))
    return {
        "ok": not problems, "violations": sorted({label for label, _ in problems}), "details": [why for _, why in problems],
        "changes": sorted(changes), "base_sha": bases[0], "head_sha": head_sha,
    }


def parse_timeout_value(line_body):
    m = TIMEOUT_KEY_RE.search(line_body)
    if not m:
        return None
    indent = len(line_body) - len(line_body.lstrip(" \t"))
    rhs = re.sub(r"\s+#.*$", "", m.group(1)).strip().strip("'\"")
    if PLAIN_NUM_RE.fullmatch(rhs):
        return (indent, "num", Decimal(rhs))
    return (indent, "expr", rhs)


def cmd_check_diff(args):
    if args.diff is not None:
        if args.base or args.head or args.ledger:
            raise Refusal("pass --diff, or --base and --head")
        try:
            diff_text = sys.stdin.read() if args.diff == "-" else Path(args.diff).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as err:
            raise Refusal("unreadable diff", code=1) from err
        return screen_diff(diff_text, [*args.protected_path, *scan_protected_paths(Path(args.repo).resolve())])
    if not args.base or not args.head:
        raise Refusal("pass --base <remote>/<base branch> and --head <experiment branch>")
    ledger = load_ledger(args.ledger) if args.ledger else None
    base_sha, base_branch = published(args.repo, args.base)
    if ledger is not None and base_branch != ledger["base_branch"]:
        raise Refusal(f"--base must be the ledger's base branch: {ledger['base_branch']}")
    protected = {*args.protected_path, *(ledger or {}).get("protected_paths", ())}
    verdict = prove_change(args.repo, base_sha, args.head, sorted(protected))
    if ledger is not None:
        ledger["protected_paths"] = sorted(protected)
        checks = ledger.setdefault("diff_checks", {})
        checks[verdict["head_sha"]] = {key: verdict[key] for key in ("ok", "violations", "changes", "base_sha")}
        atomic_write_text(args.ledger, json.dumps(ledger, indent=2, sort_keys=True) + "\n")
    print(json.dumps(verdict, sort_keys=True))
    return 0 if verdict["ok"] else 2


def screen_diff(diff_text, protected):
    violations, details = [], []
    in_block, in_hunk, block_paths, deleted_file, in_secret, bad_path = False, False, set(), False, False, False
    blk_rem, blk_add = [], []

    def check_path(p):
        nonlocal in_secret, bad_path
        if p is None:
            bad_path = True
            return
        if not p:
            return
        block_paths.add(p)
        if is_secret_path(p):
            in_secret = True
            violations.append("secret_file")
            details.append(f"secret file touched: {p}")
        if matches_protected(p, protected):
            violations.append("protected_path")
            details.append(f"protected path touched: {p}")

    def flush_timeout_block():
        if not blk_rem and not blk_add:
            return
        has_expr = any(k == "expr" for _, k, _ in blk_rem) or any(k == "expr" for _, k, _ in blk_add)
        if has_expr:
            if blk_rem != blk_add:
                violations.append("timeout_raised")
                details.append("non-numeric or expression timeout change cannot prove non-increase")
        elif blk_rem:
            if len(blk_rem) != len(blk_add) or any(ri != ai or av > rv for (ri, _, rv), (ai, _, av) in zip(blk_rem, blk_add)):
                violations.append("timeout_raised")
                details.append("timeout raised, removed, or unpaired in change block")
        blk_rem.clear()
        blk_add.clear()

    def flush_file():
        nonlocal in_block, deleted_file, in_secret, bad_path
        flush_timeout_block()
        if in_block and (bad_path or not block_paths):
            violations.append("unparsed_diff_path")
            details.append("unparsed or undecodable diff header path")
        if deleted_file and any(TEST_FILE_RE.search(p) for p in block_paths):
            violations.append("test_deleted")
            details.append(f"test file deleted: {sorted(block_paths)}")
        in_block, deleted_file, in_secret, bad_path = False, False, False, False
        block_paths.clear()

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush_file()
            in_block, in_hunk = True, False
            parsed = parse_diff_git_header(line)
            if parsed is None:
                bad_path = True
            else:
                check_path(parsed[0])
                check_path(parsed[1])
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            check_path(decode_git_path(line.split(" ", 2)[2], strip_ab=False))
        elif not in_hunk and line.startswith(("--- ", "+++ ")):
            check_path(decode_git_path(line[4:], strip_ab=True))
        elif line.startswith("deleted file mode "):
            deleted_file = True
        elif in_secret:
            continue
        elif line.startswith("@@"):
            in_hunk = True
            flush_timeout_block()
        elif line.startswith(" ") or line == "":
            flush_timeout_block()
        elif line.startswith("-"):
            if blk_add:
                flush_timeout_block()
            tv = parse_timeout_value(line[1:])
            if tv:
                blk_rem.append(tv)
        elif line.startswith("+"):
            tv = parse_timeout_value(line[1:])
            if tv:
                blk_add.append(tv)
            if any(pat.search(line[1:]) for pat in SKIP_MARKERS):
                violations.append("test_disabled")
                details.append("disabled/skipped test marker")
    flush_file()
    violations.append("unproven")
    details.append("diff text cannot prove a change safe; run check-diff --base <remote>/<base branch> --head <experiment branch>")
    print(json.dumps({"ok": False, "violations": sorted(set(violations)), "details": details}, sort_keys=True))
    return 2


def seconds_range(values):
    return f"{min(values)}s to {max(values)}s"


def cmd_draft_pr(args):
    if args.repo and not SAFE_REPO_RE.fullmatch(args.repo):
        raise Refusal("invalid --repo value")
    ledger = load_ledger(args.ledger)
    baseline, base_branch = ledger["baseline"], ledger["base_branch"]
    base_passed = baseline.get("passed_tests")
    if not unique_names(base_passed) or not base_passed:
        raise Refusal("baseline passed_tests must be a non-empty list of unique names")
    workflow = validate_workflow(ledger.get("workflow") or baseline.get("workflow", ""))
    models = ledger.get("models", "unrecorded")
    seen_ids, seen_branches, used_run_ids, evaluated = set(), set(), set(), []
    for idx, exp in enumerate(ledger["experiments"], 1):
        ev, _ = evaluate_candidate(baseline, exp, ledger=ledger, ordinal=idx, used_run_ids=used_run_ids)
        if ev["id"] in seen_ids or ev["branch"] in seen_branches:
            raise Refusal(f"duplicate experiment id or branch: {ev['id']} / {ev['branch']}")
        seen_ids.add(ev["id"])
        seen_branches.add(ev["branch"])
        used_run_ids.update(ev["run_ids"])
        evaluated.append(ev)
    kept = sorted((e for e in evaluated if e["kept"]), key=lambda e: (Decimal(str(e["candidate_median_seconds"])), -e["run_count"], e["id"]))
    best = kept[0] if kept else None
    if best is None:
        receipt = format_receipt(workflow, "no speedup kept", f"0/{len(evaluated)} kept, {len(base_passed)} tests", models)
        print(json.dumps({"mode": "none", "approved": False, "preview_id": None, "gh_argv": None, "selected": None, "receipt": receipt}, sort_keys=True))
        return 0
    title = f"ci({workflow}): {best['strategy']} (-{best['gain_percent']}%)"
    receipt = format_receipt(
        workflow, f"-{best['gain_percent']}% ({best['baseline_median_seconds']}s -> {best['candidate_median_seconds']}s)",
        f"{len(kept)}/{len(evaluated)} kept, {best['test_count']} tests", models,
    )
    skipped = baseline.get("skipped_tests", 0)
    skipped = len(skipped) if isinstance(skipped, list) else skipped
    base_range = f" ({seconds_range(baseline['durations_seconds'])})" if baseline.get("durations_seconds") else ""
    body = (
        f"Workflow: `{workflow}`\nStrategy: `{best['strategy']}` on `{best['branch']}` at {best['head_sha']}\n"
        f"Baseline median: {best['baseline_median_seconds']}s{base_range} -> "
        f"Candidate median: {best['candidate_median_seconds']}s ({seconds_range(best['durations_seconds'])}) "
        f"(-{best['gain_percent']}% over {best['run_count']} runs)\n"
        f"Test parity: {best['test_count']} identical tests passed, {skipped} skipped as in the baseline, 0 failed.\n"
        f"Workflow check: the only changes are {', '.join(best['proven_changes'])}; every other job, step, command, trigger and condition is unchanged.\n"
    )
    bound = {"title": title, "body": body, "base": base_branch, "repo": args.repo or "", "remote": args.remote, "selected": best, "passed_tests": sorted(base_passed)}
    pid = hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    if args.confirm is None:
        print(json.dumps({"mode": "preview", "approved": False, "preview_id": pid, "gh_argv": None, "selected": best, "title": title, "body": body, "base": base_branch, "head": best["branch"], "repo": args.repo, "remote": args.remote, "receipt": receipt}, sort_keys=True))
        return 0
    if args.confirm != "yes":
        raise Refusal("exact 'yes' confirmation is required to open a draft PR", code=2)
    if not args.preview_id or args.preview_id != pid:
        raise Refusal("preview_id missing or stale; run preview again before confirming", code=2)
    if not args.repo:
        raise Refusal("--repo <owner/name> is required to open a draft PR", code=2)
    pushed, _ = published(args.checkout, f"{args.remote}/{best['branch']}")
    url = REMOTE_URL_RE.fullmatch(git(args.checkout, "remote", "get-url", args.remote).decode("utf-8", errors="replace").strip())
    if url is None or url.group(1).lower() != args.repo.lower():
        raise Refusal(f"remote {args.remote} is not github.com/{args.repo}", code=2)
    if pushed != best["head_sha"]:
        raise Refusal("the pushed branch is not at the measured commit; fetch, then check and measure it again", code=2)
    again = prove_change(args.checkout, published(args.checkout, f"{args.remote}/{base_branch}")[0], pushed, ledger.get("protected_paths", []))
    if not again["ok"] or again["changes"] != best["proven_changes"]:
        raise Refusal("the change no longer passes against the base branch it opens on: " + "; ".join(again["details"]), code=2)
    if args.body_out and Path(args.body_out).resolve() == Path(args.ledger).resolve():
        raise Refusal("body_out cannot target the ledger file", code=2)
    gh_argv = ["gh", "pr", "create", "--draft", "--base", base_branch, "--head", best["branch"], "--title", title, "--repo", args.repo]
    if args.body_out:
        exclusive_write_text(args.body_out, body)
        gh_argv.extend(["--body-file", str(args.body_out)])
    else:
        gh_argv.extend(["--body", body])
    print(json.dumps({"mode": "approved", "approved": True, "preview_id": pid, "gh_argv": gh_argv, "expected_head": best["head_sha"], "selected": best, "receipt": receipt}, sort_keys=True))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ci_climb.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("baseline")
    p.add_argument("--workflow", required=True)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--input", default="-")
    p.add_argument("--test-results")
    p.add_argument("--ledger")
    p.add_argument("--max-experiments", type=int, default=DEFAULT_EXPERIMENTS)
    p.add_argument("--base-branch", default="main")
    p.add_argument("--models", default="unrecorded")
    p.set_defaults(func=cmd_baseline)
    p = sub.add_parser("evaluate")
    p.add_argument("--baseline")
    p.add_argument("--candidate", required=True)
    p.add_argument("--test-results")
    p.add_argument("--ledger")
    p.set_defaults(func=cmd_evaluate)
    p = sub.add_parser("scan")
    p.add_argument("--repo", default=".")
    p.add_argument("--protected-path", action="append", default=[])
    p.set_defaults(func=cmd_scan)
    p = sub.add_parser("check-diff")
    p.add_argument("--repo", default=".")
    p.add_argument("--base")
    p.add_argument("--head")
    p.add_argument("--ledger")
    p.add_argument("--diff")
    p.add_argument("--protected-path", action="append", default=[])
    p.set_defaults(func=cmd_check_diff)
    p = sub.add_parser("draft-pr")
    p.add_argument("--ledger", required=True)
    p.add_argument("--repo")
    p.add_argument("--checkout", default=".")
    p.add_argument("--remote", default="origin")
    p.add_argument("--body-out")
    p.add_argument("--confirm")
    p.add_argument("--preview-id")
    p.set_defaults(func=cmd_draft_pr)
    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except Refusal as err:
        print(json.dumps({"error": str(err)}, sort_keys=True), file=sys.stderr)
        return err.code


if __name__ == "__main__":
    sys.exit(main())

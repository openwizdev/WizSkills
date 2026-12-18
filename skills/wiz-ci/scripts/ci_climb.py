#!/usr/bin/env python3
import argparse
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import tempfile

sys.dont_write_bytecode = True

MIN_RUNS = 3
MIN_GAIN_RATIO = Decimal("0.90")
STRATEGIES = frozenset({"caching", "sharding", "path-filters", "test-splitting"})
DEFAULT_BRANCHES = frozenset({"main", "master"})
SECRET_PATTERNS = (
    ".env", ".env.*", "*credentials*", "*secret*", "*token*",
    "*.pem", "*.key", "id_rsa*", "id_ed25519*", ".npmrc", ".netrc", "hosts.yml",
)
SKIP_MARKERS = tuple(re.compile(p, f) for p, f in (
    (r"@unittest\.skip\b", 0), (r"@pytest\.mark\.skip\b", 0), (r"\bpytest\.skip\s*\(", 0),
    (r"#\[\s*ignore\b", 0), (r"\bt\.Skip\s*\(", 0), (r"\b(?:it|test|describe)\.skip\s*\(", 0),
    (r"\bx(?:it|describe)\s*\(", 0), (r"continue-on-error\s*:\s*true\b", re.I),
    (r"(?:^|\s)(?:--skip|--exclude)\b", 0),
))
TIMEOUT_LINE = re.compile(r"(?:timeout-minutes|timeout_minutes|timeout|TIMEOUT_SECONDS)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)")
TEST_FILE_RE = re.compile(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)test_[^/]+$|_test\.[^/]+$|\.(?:test|spec)\.[^/]+$")
SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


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
    return dec


def run_duration(run):
    if not isinstance(run, dict):
        raise Refusal("run record must be an object")
    if run.get("duration_seconds") is not None:
        return to_decimal(run["duration_seconds"], "duration_seconds")
    raw_start, raw_end = run.get("startedAt"), run.get("updatedAt")
    if not isinstance(raw_start, str) or not isinstance(raw_end, str) or not raw_start or not raw_end:
        raise Refusal("missing ISO timestamp")
    try:
        start = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
    except ValueError as err:
        raise Refusal("invalid ISO timestamp") from err
    delta = Decimal(str((end - start).total_seconds()))
    if delta <= 0:
        raise Refusal("run duration must be positive")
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


def is_secret_path(rel_path):
    return any(
        fnmatch.fnmatchcase(part.lower(), pat)
        for part in norm_rel(rel_path).split("/")
        for pat in SECRET_PATTERNS
    )


def load_protected_paths(repo_root, extra):
    patterns = list(extra or ())
    if repo_root:
        fleet = Path(repo_root) / "docs" / "agents" / "fleet.md"
        if fleet.is_file() and not fleet.is_symlink():
            in_section = False
            for line in fleet.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("## "):
                    in_section = stripped.lower() == "## protected paths"
                elif in_section and stripped.startswith("- "):
                    m = re.search(r"`([^`]+)`", stripped)
                    if m:
                        patterns.append(m.group(1).strip())
    return patterns


def matches_protected(rel_path, patterns):
    norm = norm_rel(rel_path)
    for pat in patterns:
        clean = norm_rel(pat)
        if (pat.rstrip().endswith("/") and norm.startswith(clean + "/")) or fnmatch.fnmatchcase(norm, clean) or norm == clean:
            return True
    return False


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
        return json.loads(text, object_pairs_hook=unique_object)
    except (OSError, ValueError) as err:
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


def extract_tests(run):
    passed = run.get("passed_tests")
    if passed is None:
        return None
    if not isinstance(passed, list) or not all(isinstance(x, str) and x for x in passed) or len(set(passed)) != len(passed):
        raise Refusal("passed_tests must be a list of unique non-empty strings")
    count = run.get("test_count", len(passed))
    skipped, failed = run.get("skipped_tests", 0), run.get("failed_tests", 0)
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in (count, skipped, failed)) or count != len(passed):
        raise Refusal("invalid test counts in run record")
    return sorted(passed), count, skipped, failed


def format_receipt(workflow, what, counts, models):
    clean = lambda s: re.sub(r"\s+", " ", str(s)).strip()
    return f"wiz-ci: {clean(workflow)} {clean(what)} · {clean(counts)} · {clean(models or 'unrecorded')}"


def cmd_baseline(args):
    wf = validate_workflow(args.workflow)
    if args.limit < 1:
        raise Refusal("--limit must be at least 1")
    raw_runs = load_json_source(args.input)
    if not isinstance(raw_runs, list):
        raise Refusal("runs input must be a JSON array")
    seen, matched = {}, []
    for run in raw_runs:
        if not isinstance(run, dict):
            raise Refusal("run entry must be an object")
        if (run.get("workflowName") not in (None, wf)
                or run.get("status") != "completed" or run.get("conclusion") != "success"):
            continue
        dur, rid = run_duration(run), run.get("databaseId")
        if rid is not None:
            if rid in seen:
                if seen[rid] != dur:
                    raise Refusal(f"ambiguous duplicate databaseId {rid}")
                continue
            seen[rid] = dur
        matched.append((run, dur))
    matched.sort(key=lambda item: (str(item[0].get("startedAt", "")), int(item[0].get("databaseId", 0))), reverse=True)
    if len(matched) < args.limit:
        raise Refusal(f"need {args.limit} successful runs for {wf}, found {len(matched)}")
    selected = matched[:args.limit]
    med = decimal_median([dur for _, dur in selected])
    test_sets = [extract_tests(run) for run, _ in selected if run.get("passed_tests") is not None]
    passed_tests, test_count = None, None
    if test_sets:
        first_tests, first_count, _, _ = test_sets[0]
        if any(sk != 0 or fl != 0 or ts != first_tests or tc != first_count for ts, tc, sk, fl in test_sets):
            raise Refusal("inconsistent baseline test sets across runs")
        passed_tests, test_count = first_tests, first_count
    result = {
        "workflow": wf, "run_count": len(selected), "median_seconds": float(med),
        "durations_seconds": [float(d) for _, d in selected],
        "passed_tests": passed_tests, "test_count": test_count,
    }
    if args.ledger:
        ledger_path = Path(args.ledger)
        existing = load_json_source(ledger_path) if ledger_path.exists() else {}
        if not isinstance(existing, dict):
            raise Refusal("existing ledger must be a JSON object", code=1)
        existing.update({"workflow": wf, "baseline": result})
        existing.setdefault("experiments", [])
        atomic_write_text(ledger_path, json.dumps(existing, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, sort_keys=True))
    return 0


def evaluate_candidate(baseline, candidate):
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        raise Refusal("baseline and candidate must be JSON objects")
    base_med = to_decimal(baseline.get("median_seconds"), "baseline median_seconds")
    base_passed = baseline.get("passed_tests")
    if not isinstance(base_passed, list) or not base_passed or len(set(base_passed)) != len(base_passed):
        raise Refusal("baseline passed_tests must be a non-empty list of unique names")
    base_count = baseline.get("test_count", len(base_passed))
    if isinstance(base_count, bool) or not isinstance(base_count, int) or base_count != len(base_passed):
        raise Refusal("baseline test_count mismatch")
    exp_id = candidate.get("id")
    if not isinstance(exp_id, str) or not exp_id.strip():
        raise Refusal("candidate id is required")
    branch = validate_branch(candidate.get("branch", ""))
    strategy = candidate.get("strategy")
    if strategy not in STRATEGIES:
        raise Refusal(f"unsupported strategy: {strategy!r}")
    reasons = []
    exp_idx, max_exp = candidate.get("experiment_index"), candidate.get("max_experiments")
    if exp_idx is not None and max_exp is not None:
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in (exp_idx, max_exp)):
            raise Refusal("invalid experiment_index or max_experiments")
        if exp_idx > max_exp:
            reasons.append("exceeds_max_experiments")
    runs = candidate.get("runs")
    if not isinstance(runs, list):
        raise Refusal("candidate runs must be a list")
    base_set, valid_durs, parity_ok, seen_ids = set(base_passed), [], True, set()
    for run in runs:
        if not isinstance(run, dict):
            raise Refusal("candidate run must be an object")
        rid = run.get("databaseId")
        if rid is not None:
            if rid in seen_ids:
                raise Refusal(f"duplicate candidate run databaseId {rid}")
            seen_ids.add(rid)
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            parity_ok = False
            continue
        dur, tests = run_duration(run), extract_tests(run)
        if tests is None or tests[2] != 0 or tests[3] != 0 or tests[1] != base_count or set(tests[0]) != base_set:
            parity_ok = False
        valid_durs.append(dur)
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
    return {
        "id": exp_id, "branch": branch, "strategy": strategy, "run_count": len(valid_durs),
        "baseline_median_seconds": float(base_med),
        "candidate_median_seconds": float(cand_med) if cand_med is not None else None,
        "gain_percent": float(gain_pct), "test_count": base_count, "kept": not reasons, "reasons": reasons,
    }


def cmd_evaluate(args):
    baseline = load_json_source(args.baseline)
    candidate = load_json_source(args.candidate)
    result = evaluate_candidate(baseline, candidate)
    if args.ledger:
        ledger_path = Path(args.ledger)
        existing = load_json_source(ledger_path) if ledger_path.exists() else {}
        if not isinstance(existing, dict) or not isinstance(existing.get("experiments", []), list):
            raise Refusal("existing ledger is invalid", code=1)
        exps = list(existing.get("experiments", []))
        if any(isinstance(e, dict) and (e.get("id") == candidate["id"] or e.get("branch") == candidate["branch"]) for e in exps):
            raise Refusal(f"experiment id or branch already recorded: {candidate['id']}")
        exps.append(candidate)
        existing["experiments"] = exps
        existing.setdefault("baseline", baseline)
        atomic_write_text(ledger_path, json.dumps(existing, indent=2, sort_keys=True) + "\n")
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
    print(json.dumps({"files": files, "excluded_secrets": excluded, "protected_paths": load_protected_paths(root, args.protected_path)}, sort_keys=True))
    return 0


def diff_header_path(raw):
    text = raw.strip()
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        text = text[1:-1]
    if text in ("/dev/null", ""):
        return ""
    return text[2:] if text.startswith(("a/", "b/")) else text


def cmd_check_diff(args):
    diff_text = sys.stdin.read() if args.diff == "-" else Path(args.diff).read_text(encoding="utf-8")
    protected = load_protected_paths(args.repo, args.protected_path)
    violations, details, current_file, deleted_file, removed_to, added_to = [], [], None, False, [], []

    def check_path(p):
        if p and is_secret_path(p):
            violations.append("secret_file")
            details.append(f"secret file touched: {p}")
        if p and matches_protected(p, protected):
            violations.append("protected_path")
            details.append(f"protected path touched: {p}")

    def flush():
        nonlocal deleted_file
        if deleted_file and current_file and TEST_FILE_RE.search(current_file):
            violations.append("test_deleted")
            details.append(f"test file deleted: {current_file}")
        if removed_to and (not added_to or max(added_to) > min(removed_to)):
            violations.append("timeout_raised")
            details.append(f"{current_file}: timeout raised or removed")
        deleted_file = False
        removed_to.clear()
        added_to.clear()

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush()
            parts = line.split()
            a_p = diff_header_path(parts[2]) if len(parts) == 4 else ""
            b_p = diff_header_path(parts[3]) if len(parts) == 4 else ""
            current_file = b_p or a_p
            for p in {a_p, b_p}:
                check_path(p)
        elif line.startswith(("--- ", "+++ ")):
            p = diff_header_path(line[4:])
            if p:
                current_file = p
                check_path(p)
        elif line.startswith("deleted file mode "):
            deleted_file = True
        elif line.startswith("-"):
            m = TIMEOUT_LINE.search(line[1:])
            if m:
                removed_to.append(Decimal(m.group(1)))
        elif line.startswith("+"):
            m = TIMEOUT_LINE.search(line[1:])
            if m:
                added_to.append(Decimal(m.group(1)))
            if any(pat.search(line[1:]) for pat in SKIP_MARKERS):
                violations.append("test_disabled")
                details.append(f"{current_file}: disabled/skipped test marker")
    flush()
    uniq = sorted(set(violations))
    print(json.dumps({"ok": not uniq, "violations": uniq, "details": details}, sort_keys=True))
    return 0 if not uniq else 2


def cmd_draft_pr(args):
    ledger = load_json_source(args.ledger)
    if not isinstance(ledger, dict) or not isinstance(ledger.get("baseline"), dict) or not isinstance(ledger.get("experiments"), list):
        raise Refusal("ledger requires baseline and experiments")
    workflow = validate_workflow(ledger.get("workflow", ""))
    base_branch = ledger.get("base_branch", "main")
    if not isinstance(base_branch, str) or not SAFE_BRANCH_RE.fullmatch(base_branch):
        raise Refusal("invalid base_branch in ledger")
    models = ledger.get("models", "unrecorded")
    max_exp = ledger.get("max_experiments")
    seen_ids, seen_branches, evaluated = set(), set(), []
    for idx, exp in enumerate(ledger["experiments"], 1):
        cand = dict(exp) if isinstance(exp, dict) else exp
        if isinstance(cand, dict) and max_exp is not None and "max_experiments" not in cand:
            cand.setdefault("experiment_index", idx)
            cand["max_experiments"] = max_exp
        ev = evaluate_candidate(ledger["baseline"], cand)
        if ev["id"] in seen_ids or ev["branch"] in seen_branches:
            raise Refusal(f"duplicate experiment id or branch: {ev['id']} / {ev['branch']}")
        seen_ids.add(ev["id"])
        seen_branches.add(ev["branch"])
        evaluated.append(ev)
    kept = sorted((e for e in evaluated if e["kept"]), key=lambda e: (Decimal(str(e["candidate_median_seconds"])), -e["run_count"], e["id"]))
    best = kept[0] if kept else None
    test_count = ledger["baseline"].get("test_count", len(ledger["baseline"].get("passed_tests", [])))
    if best is None:
        receipt = format_receipt(workflow, "no speedup kept", f"0/{len(evaluated)} kept, {test_count} tests", models)
        print(json.dumps({"mode": "none", "approved": False, "gh_argv": None, "selected": None, "receipt": receipt}, sort_keys=True))
        return 0
    title = f"ci({workflow}): {best['strategy']} (-{best['gain_percent']}%)"
    receipt = format_receipt(
        workflow, f"-{best['gain_percent']}% ({best['baseline_median_seconds']}s -> {best['candidate_median_seconds']}s)",
        f"{len(kept)}/{len(evaluated)} kept, {best['test_count']} tests", models,
    )
    if args.confirm is None:
        print(json.dumps({"mode": "preview", "approved": False, "gh_argv": None, "selected": best, "title": title, "base": base_branch, "head": best["branch"], "receipt": receipt}, sort_keys=True))
        return 0
    if args.confirm != "yes":
        raise Refusal("exact 'yes' confirmation is required to open a draft PR", code=2)
    body = (
        f"Workflow: `{workflow}`\nStrategy: `{best['strategy']}` on `{best['branch']}`\n"
        f"Baseline median: {best['baseline_median_seconds']}s -> Candidate median: {best['candidate_median_seconds']}s "
        f"(-{best['gain_percent']}% over {best['run_count']} runs)\n"
        f"Test parity: {best['test_count']} identical tests passed, 0 skipped, 0 failed.\n"
    )
    gh_argv = ["gh", "pr", "create", "--draft", "--base", base_branch, "--head", best["branch"], "--title", title]
    if args.body_out:
        atomic_write_text(args.body_out, body)
        gh_argv.extend(["--body-file", str(args.body_out)])
    else:
        gh_argv.extend(["--body", body])
    if args.repo:
        if not SAFE_REPO_RE.fullmatch(args.repo):
            raise Refusal("invalid --repo value")
        gh_argv.extend(["--repo", args.repo])
    print(json.dumps({"mode": "approved", "approved": True, "gh_argv": gh_argv, "selected": best, "receipt": receipt}, sort_keys=True))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ci_climb.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("baseline")
    p.add_argument("--workflow", required=True)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--input", default="-")
    p.add_argument("--ledger")
    p.set_defaults(func=cmd_baseline)
    p = sub.add_parser("evaluate")
    p.add_argument("--baseline", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--ledger")
    p.set_defaults(func=cmd_evaluate)
    p = sub.add_parser("scan")
    p.add_argument("--repo", default=".")
    p.add_argument("--protected-path", action="append", default=[])
    p.set_defaults(func=cmd_scan)
    p = sub.add_parser("check-diff")
    p.add_argument("--repo", default=".")
    p.add_argument("--diff", required=True)
    p.add_argument("--protected-path", action="append", default=[])
    p.set_defaults(func=cmd_check_diff)
    p = sub.add_parser("draft-pr")
    p.add_argument("--ledger", required=True)
    p.add_argument("--repo")
    p.add_argument("--body-out")
    p.add_argument("--confirm")
    p.set_defaults(func=cmd_draft_pr)
    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except Refusal as err:
        print(json.dumps({"error": str(err)}, sort_keys=True), file=sys.stderr)
        return err.code


if __name__ == "__main__":
    sys.exit(main())

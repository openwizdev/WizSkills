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
import sys
import tempfile

sys.dont_write_bytecode = True

MIN_RUNS = 3
MIN_GAIN_RATIO = Decimal("0.90")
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


def validate_run_id(rid):
    if isinstance(rid, bool) or not isinstance(rid, int) or rid < 1:
        raise Refusal("run databaseId must be a positive integer")
    return rid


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
        if (pat.rstrip().endswith("/") and (norm == clean or norm.startswith(clean + "/"))) or fnmatch.fnmatchcase(norm, clean) or norm == clean:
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
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not re.fullmatch(r"[1-9][0-9]*", str(k)) or not isinstance(v, dict):
                raise Refusal("invalid test-results entry")
            out[int(k)] = v
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                raise Refusal("invalid test-results entry")
            rid = validate_run_id(item.get("databaseId"))
            if rid in out:
                raise Refusal(f"duplicate databaseId {rid} in test-results")
            out[rid] = item
    else:
        raise Refusal("test-results must be a JSON object or array")
    return out


def extract_tests(run, joined=None):
    src = joined if joined is not None else run
    passed = src.get("passed_tests")
    if passed is None:
        return None
    if not isinstance(passed, list) or not passed or not all(isinstance(x, str) and x for x in passed) or len(set(passed)) != len(passed):
        raise Refusal("passed_tests must be a non-empty list of unique non-empty strings")
    count = src.get("test_count", len(passed))
    skipped, failed = src.get("skipped_tests", 0), src.get("failed_tests", 0)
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
    tr_map = load_test_results_map(args.test_results) if args.test_results else {}
    seen, matched = {}, []
    for run in raw_runs:
        if not isinstance(run, dict):
            raise Refusal("run entry must be an object")
        if (run.get("workflowName") not in (None, wf)
                or run.get("status") != "completed" or run.get("conclusion") != "success"):
            continue
        dur = run_duration(run)
        rid = validate_run_id(run.get("databaseId"))
        if rid in seen:
            if seen[rid] != dur:
                raise Refusal(f"ambiguous duplicate databaseId {rid}")
            continue
        seen[rid] = dur
        matched.append((run, dur, rid))
    matched.sort(key=lambda item: (str(item[0].get("startedAt", "")), item[2]), reverse=True)
    if len(matched) < args.limit:
        raise Refusal(f"need {args.limit} successful runs for {wf}, found {len(matched)}")
    selected = matched[:args.limit]
    med = decimal_median([dur for _, dur, _ in selected])
    test_sets = []
    for run, _, rid in selected:
        joined = tr_map.get(rid)
        tests = extract_tests(run, joined=joined)
        if tests is None:
            raise Refusal(f"missing test identities for baseline run {rid}; pass --test-results")
        test_sets.append(tests)
    first_tests, first_count, _, _ = test_sets[0]
    if any(sk != 0 or fl != 0 or ts != first_tests or tc != first_count for ts, tc, sk, fl in test_sets):
        raise Refusal("inconsistent or failing baseline test sets across runs")
    result = {
        "workflow": wf, "run_count": len(selected), "run_ids": sorted(rid for _, _, rid in selected),
        "median_seconds": float(med), "durations_seconds": [float(d) for _, d, _ in selected],
        "passed_tests": first_tests, "test_count": first_count,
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


def evaluate_candidate(baseline, candidate, *, ordinal=None, ledger_max=None, tr_map=None, used_run_ids=None):
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        raise Refusal("baseline and candidate must be JSON objects")
    base_med = to_decimal(baseline.get("median_seconds"), "baseline median_seconds")
    base_passed = baseline.get("passed_tests")
    if not isinstance(base_passed, list) or not base_passed or not all(isinstance(x, str) and x for x in base_passed) or len(set(base_passed)) != len(base_passed):
        raise Refusal("baseline passed_tests must be a non-empty list of unique names")
    base_count = baseline.get("test_count", len(base_passed))
    if isinstance(base_count, bool) or not isinstance(base_count, int) or base_count != len(base_passed):
        raise Refusal("baseline test_count mismatch")
    base_wf = baseline.get("workflow")
    base_run_ids = set(baseline.get("run_ids") or ()) | set(used_run_ids or ())
    exp_id = candidate.get("id")
    if not isinstance(exp_id, str) or not exp_id.strip():
        raise Refusal("candidate id is required")
    branch = validate_branch(candidate.get("branch", ""))
    strategy = candidate.get("strategy")
    if strategy not in STRATEGIES:
        raise Refusal(f"unsupported strategy: {strategy!r}")
    reasons = []
    if ledger_max is not None:
        if isinstance(ledger_max, bool) or not isinstance(ledger_max, int) or ledger_max < 1:
            raise Refusal("invalid ledger max_experiments")
        if ordinal is not None and ordinal > ledger_max:
            reasons.append("exceeds_max_experiments")
    else:
        exp_idx, max_exp = candidate.get("experiment_index"), candidate.get("max_experiments")
        if exp_idx is not None and max_exp is not None:
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in (exp_idx, max_exp)):
                raise Refusal("invalid experiment_index or max_experiments")
            if exp_idx > max_exp:
                reasons.append("exceeds_max_experiments")
    runs = candidate.get("runs")
    if not isinstance(runs, list):
        raise Refusal("candidate runs must be a list")
    base_set, valid_durs, parity_ok, prov_ok, seen_ids, shas = set(base_passed), [], True, True, set(), set()
    expected_sha = candidate.get("head_sha")
    for run in runs:
        if not isinstance(run, dict):
            raise Refusal("candidate run must be an object")
        rid = validate_run_id(run.get("databaseId"))
        if rid in seen_ids:
            raise Refusal(f"duplicate candidate run databaseId {rid}")
        seen_ids.add(rid)
        if rid in base_run_ids:
            prov_ok = False
        if base_wf and run.get("workflowName") != base_wf:
            prov_ok = False
        if run.get("headBranch") != branch:
            prov_ok = False
        rsha = run.get("headSha")
        if isinstance(rsha, str) and rsha:
            shas.add(rsha)
            if expected_sha and rsha != expected_sha:
                prov_ok = False
        elif expected_sha:
            prov_ok = False
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            parity_ok = False
            continue
        dur = run_duration(run)
        tests = extract_tests(run, joined=(tr_map or {}).get(rid))
        if tests is None or tests[2] != 0 or tests[3] != 0 or tests[1] != base_count or set(tests[0]) != base_set:
            parity_ok = False
        valid_durs.append(dur)
    if len(shas) > 1:
        prov_ok = False
    if not prov_ok:
        reasons.append("provenance")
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
        "run_ids": sorted(seen_ids), "head_sha": next(iter(shas)) if len(shas) == 1 else None,
        "baseline_median_seconds": float(base_med),
        "candidate_median_seconds": float(cand_med) if cand_med is not None else None,
        "gain_percent": float(gain_pct), "test_count": base_count, "kept": not reasons, "reasons": reasons,
    }


def cmd_evaluate(args):
    ledger_path = Path(args.ledger) if args.ledger else None
    existing = None
    if ledger_path is not None and ledger_path.exists():
        existing = load_json_source(ledger_path)
        if not isinstance(existing, dict) or not isinstance(existing.get("experiments", []), list):
            raise Refusal("existing ledger is invalid", code=1)
    if args.baseline:
        baseline = load_json_source(args.baseline)
    elif existing is not None and isinstance(existing.get("baseline"), dict):
        baseline = existing["baseline"]
    else:
        raise Refusal("provide --baseline or an existing --ledger containing baseline")
    candidate = load_json_source(args.candidate)
    tr_map = load_test_results_map(args.test_results) if args.test_results else None
    exps = list(existing.get("experiments", [])) if existing is not None else []
    used_ids = {r.get("databaseId") for e in exps if isinstance(e, dict) for r in (e.get("runs") or ()) if isinstance(r, dict) and isinstance(r.get("databaseId"), int)}
    ledger_max = existing.get("max_experiments") if existing is not None else None
    result = evaluate_candidate(
        baseline, candidate,
        ordinal=(len(exps) + 1) if ledger_path is not None else None,
        ledger_max=ledger_max, tr_map=tr_map, used_run_ids=used_ids,
    )
    if ledger_path is not None:
        if existing is None:
            existing = {"workflow": baseline.get("workflow"), "baseline": baseline, "experiments": []}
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
    diff_text = sys.stdin.read() if args.diff == "-" else Path(args.diff).read_text(encoding="utf-8")
    protected = load_protected_paths(args.repo, args.protected_path)
    violations, details = [], []
    in_block, block_paths, deleted_file, in_secret, bad_path = False, set(), False, False, False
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
            in_block = True
            parsed = parse_diff_git_header(line)
            if parsed is None:
                bad_path = True
            else:
                check_path(parsed[0])
                check_path(parsed[1])
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            check_path(decode_git_path(line.split(" ", 2)[2], strip_ab=False))
        elif line.startswith(("--- ", "+++ ")):
            check_path(decode_git_path(line[4:], strip_ab=True))
        elif line.startswith("deleted file mode "):
            deleted_file = True
        elif in_secret:
            continue
        elif line.startswith("@@") or line.startswith(" ") or line == "":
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
    uniq = sorted(set(violations))
    print(json.dumps({"ok": not uniq, "violations": uniq, "details": details}, sort_keys=True))
    return 0 if not uniq else 2


def compute_preview_id(workflow, base_branch, repo, best, passed_tests):
    payload = {
        "workflow": workflow, "base_branch": base_branch, "repo": repo or "",
        "id": best["id"], "branch": best["branch"], "head_sha": best["head_sha"],
        "run_ids": best["run_ids"], "baseline_median_seconds": best["baseline_median_seconds"],
        "candidate_median_seconds": best["candidate_median_seconds"],
        "gain_percent": best["gain_percent"], "test_count": best["test_count"],
        "passed_tests": sorted(passed_tests),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def cmd_draft_pr(args):
    if args.repo and not SAFE_REPO_RE.fullmatch(args.repo):
        raise Refusal("invalid --repo value")
    ledger = load_json_source(args.ledger)
    if not isinstance(ledger, dict) or not isinstance(ledger.get("baseline"), dict) or not isinstance(ledger.get("experiments"), list):
        raise Refusal("ledger requires baseline and experiments")
    baseline = ledger["baseline"]
    base_passed = baseline.get("passed_tests")
    if not isinstance(base_passed, list) or not base_passed or not all(isinstance(x, str) and x for x in base_passed):
        raise Refusal("baseline passed_tests must be a non-empty list of unique names")
    workflow = validate_workflow(ledger.get("workflow") or baseline.get("workflow", ""))
    base_branch = ledger.get("base_branch", "main")
    if not isinstance(base_branch, str) or not SAFE_BRANCH_RE.fullmatch(base_branch):
        raise Refusal("invalid base_branch in ledger")
    models = ledger.get("models", "unrecorded")
    ledger_max = ledger.get("max_experiments")
    if ledger_max is not None and (isinstance(ledger_max, bool) or not isinstance(ledger_max, int) or ledger_max < 1):
        raise Refusal("invalid ledger max_experiments")
    seen_ids, seen_branches, used_run_ids, evaluated = set(), set(), set(), []
    for idx, exp in enumerate(ledger["experiments"], 1):
        ev = evaluate_candidate(baseline, exp, ordinal=idx, ledger_max=ledger_max, used_run_ids=used_run_ids)
        if ev["id"] in seen_ids or ev["branch"] in seen_branches:
            raise Refusal(f"duplicate experiment id or branch: {ev['id']} / {ev['branch']}")
        seen_ids.add(ev["id"])
        seen_branches.add(ev["branch"])
        used_run_ids.update(ev["run_ids"])
        evaluated.append(ev)
    kept = sorted((e for e in evaluated if e["kept"]), key=lambda e: (Decimal(str(e["candidate_median_seconds"])), -e["run_count"], e["id"]))
    best = kept[0] if kept else None
    test_count = baseline.get("test_count", len(base_passed))
    if best is None:
        receipt = format_receipt(workflow, "no speedup kept", f"0/{len(evaluated)} kept, {test_count} tests", models)
        print(json.dumps({"mode": "none", "approved": False, "preview_id": None, "gh_argv": None, "selected": None, "receipt": receipt}, sort_keys=True))
        return 0
    pid = compute_preview_id(workflow, base_branch, args.repo, best, base_passed)
    title = f"ci({workflow}): {best['strategy']} (-{best['gain_percent']}%)"
    receipt = format_receipt(
        workflow, f"-{best['gain_percent']}% ({best['baseline_median_seconds']}s -> {best['candidate_median_seconds']}s)",
        f"{len(kept)}/{len(evaluated)} kept, {best['test_count']} tests", models,
    )
    if args.confirm is None:
        print(json.dumps({"mode": "preview", "approved": False, "preview_id": pid, "gh_argv": None, "selected": best, "title": title, "base": base_branch, "head": best["branch"], "receipt": receipt}, sort_keys=True))
        return 0
    if args.confirm != "yes":
        raise Refusal("exact 'yes' confirmation is required to open a draft PR", code=2)
    if not args.preview_id or args.preview_id != pid:
        raise Refusal("preview_id missing or stale; run preview again before confirming", code=2)
    if args.body_out and Path(args.body_out).resolve() == Path(args.ledger).resolve():
        raise Refusal("body_out cannot target the ledger file", code=2)
    body = (
        f"Workflow: `{workflow}`\nStrategy: `{best['strategy']}` on `{best['branch']}`\n"
        f"Baseline median: {best['baseline_median_seconds']}s -> Candidate median: {best['candidate_median_seconds']}s "
        f"(-{best['gain_percent']}% over {best['run_count']} runs)\n"
        f"Test parity: {best['test_count']} identical tests passed, 0 skipped, 0 failed.\n"
    )
    gh_argv = ["gh", "pr", "create", "--draft", "--base", base_branch, "--head", best["branch"], "--title", title]
    if args.body_out:
        exclusive_write_text(args.body_out, body)
        gh_argv.extend(["--body-file", str(args.body_out)])
    else:
        gh_argv.extend(["--body", body])
    if args.repo:
        gh_argv.extend(["--repo", args.repo])
    print(json.dumps({"mode": "approved", "approved": True, "preview_id": pid, "gh_argv": gh_argv, "selected": best, "receipt": receipt}, sort_keys=True))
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
    p.add_argument("--diff", required=True)
    p.add_argument("--protected-path", action="append", default=[])
    p.set_defaults(func=cmd_check_diff)
    p = sub.add_parser("draft-pr")
    p.add_argument("--ledger", required=True)
    p.add_argument("--repo")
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

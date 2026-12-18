#!/usr/bin/env python3
import argparse
from collections import Counter
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

sys.dont_write_bytecode = True

DEFAULT_REVIEWERS = 3
MIN_REVIEWERS = 1
MAX_REVIEWERS = 6
CATEGORIES = ("correctness", "defensive-security", "concurrency-resource")
SECRET_DOTFILES = frozenset({
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".htpasswd",
    ".apptoken",
    ".token",
    ".secrets",
})
SECRET_EXTENSIONS = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
    ".secret",
    ".token",
)
SSH_KEY_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
CODE_EXTENSIONS = frozenset({
    ".py",
    ".rs",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".go",
    ".java",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".rb",
    ".sh",
    ".md",
})
TOKEN_OR_SECRET_STEM = re.compile(r"(?:^|[_.-])(?:tokens?|secrets?)(?:$|[_.-])")
NON_NEUTRAL_RE = re.compile(
    r"\b(?:exploit(?:s|ed|ing)?|weaponiz\w*|exfiltrat\w*|pwn\w*|reverse\s+shell|"
    r"metasploit|sqlmap|attack\s+target|live\s+target|exploit\s+payload)\b",
    re.I,
)


def reviewer_count(raw):
    try:
        value = int(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError("reviewers must be an integer between 1 and 6") from err
    if value < MIN_REVIEWERS or value > MAX_REVIEWERS:
        raise argparse.ArgumentTypeError("reviewers must be between 1 and 6")
    return value


def is_secret_dir(segment):
    low = segment.lower()
    if low == ".env" or low.startswith(".env.") or low.endswith(".env"):
        return True
    if "credential" in low:
        return True
    if low in (".secrets", "secrets", "secret"):
        return True
    if low.startswith(".") and "token" in low:
        return True
    return False


def is_secret_segment(segment):
    low = segment.lower()
    if low == ".env" or low.startswith(".env.") or low.endswith(".env"):
        return True
    if "credential" in low:
        return True
    if low in SECRET_DOTFILES or low.endswith(SECRET_EXTENSIONS) or low.startswith(SSH_KEY_PREFIXES):
        return True
    if low.startswith(".") and "token" in low:
        return True
    stem, ext = os.path.splitext(low)
    if ext not in CODE_EXTENSIONS and TOKEN_OR_SECRET_STEM.search(stem):
        return True
    return False


def is_secret_relpath(rel):
    parts = PurePosixPath(rel).parts
    if not parts:
        return False
    return any(is_secret_dir(part) for part in parts[:-1]) or is_secret_segment(parts[-1])


def normalize_relpath(raw):
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw:
        return None
    if raw.startswith("/"):
        return None
    if raw in (".", "./"):
        return "."
    parts = [part for part in raw.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def resolve_authorized_target(repo_root, raw_path):
    rel = normalize_relpath(raw_path)
    if rel is None:
        raise ValueError(f"invalid authorized path: {raw_path!r}")
    root_resolved = repo_root.resolve()
    if rel == ".":
        return ".", repo_root
    parts = rel.split("/")
    current = repo_root
    for index, part in enumerate(parts):
        if part == ".git":
            raise ValueError(f"git metadata path refused: {rel}")
        is_last = index == len(parts) - 1
        if (not is_last and is_secret_dir(part)) or (is_last and is_secret_segment(part) and (current / part).is_file()):
            raise ValueError(f"secret path excluded from inspection: {rel}")
        if is_last and is_secret_dir(part):
            raise ValueError(f"secret path excluded from inspection: {rel}")
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink path refused: {rel}")
    if not current.exists():
        raise ValueError(f"authorized path does not exist: {rel}")
    target_resolved = current.resolve()
    try:
        target_resolved.relative_to(root_resolved)
    except ValueError as err:
        raise ValueError(f"authorized path escapes repository root: {rel}") from err
    return rel, current


def collect_authorized_files(repo_root, raw_paths):
    if not raw_paths:
        raise ValueError("at least one --path is required")
    root_resolved = repo_root.resolve()
    authorized_rels = []
    files = set()
    excluded_secrets = set()
    for raw in raw_paths:
        rel, target = resolve_authorized_target(repo_root, raw)
        if rel not in authorized_rels:
            authorized_rels.append(rel)
        if target.is_file():
            files.add(rel)
            continue
        for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
            dir_path = Path(dirpath)
            rel_dir = dir_path.relative_to(repo_root).as_posix()
            kept_dirs = []
            for name in sorted(dirnames):
                child = dir_path / name
                child_rel = f"{rel_dir}/{name}" if rel_dir != "." else name
                if name == ".git" or child.is_symlink():
                    continue
                if is_secret_dir(name):
                    excluded_secrets.add(child_rel)
                    continue
                kept_dirs.append(name)
            dirnames[:] = kept_dirs
            for name in sorted(filenames):
                child = dir_path / name
                child_rel = f"{rel_dir}/{name}" if rel_dir != "." else name
                if child.is_symlink():
                    continue
                if is_secret_segment(name):
                    excluded_secrets.add(child_rel)
                    continue
                try:
                    child.resolve().relative_to(root_resolved)
                except ValueError:
                    continue
                files.add(child_rel)
    return authorized_rels, sorted(files), sorted(excluded_secrets)


def partition_shards(files, reviewers):
    if not files:
        return []
    count = min(reviewers, len(files))
    shards = [[] for _ in range(count)]
    for index, rel in enumerate(files):
        shards[index % count].append(rel)
    return shards


def atomic_write_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiz-hunt-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def normalize_ws(text):
    return " ".join(text.split())


def source_matches_evidence(lines, line_number, evidence):
    needle = normalize_ws(evidence)
    if not needle:
        return False
    start = max(0, line_number - 3)
    end = min(len(lines), line_number + 2)
    window = lines[start:end]
    if any(needle in normalize_ws(row) for row in window):
        return True
    return needle in normalize_ws(" ".join(window))


def is_neutral_finding(summary, evidence, remediation):
    combined = f"{summary}\n{evidence}\n{remediation}"
    return NON_NEUTRAL_RE.search(combined) is None


def format_summary_line(what, findings, dropped, duplicates_merged, models):
    count = len(findings)
    finding_word = "finding" if count == 1 else "findings"
    dup_word = "duplicate" if duplicates_merged == 1 else "duplicates"
    if count:
        by_cat = Counter(item["category"] for item in findings)
        breakdown = ", ".join(f"{by_cat[cat]} {cat}" for cat in sorted(by_cat))
        counts_text = f"{count} {finding_word} ({breakdown}), {dropped} dropped, {duplicates_merged} {dup_word} merged"
    else:
        counts_text = f"0 findings, {dropped} dropped, {duplicates_merged} {dup_word} merged"
    models_text = ", ".join(models) if models else "none"
    return f"wiz-hunt: {what} · {counts_text} · {models_text}"


def cmd_scope(args):
    repo_root = Path(args.repo)
    if not repo_root.is_dir():
        print(f"wiz-hunt: repository directory not found: {args.repo}", file=sys.stderr)
        return 2
    try:
        authorized, files, excluded = collect_authorized_files(repo_root, args.path)
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 2
    out = {
        "authorized_paths": authorized,
        "reviewers": args.reviewers,
        "files": files,
        "excluded_secrets": excluded,
        "shards": partition_shards(files, args.reviewers),
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


def load_json_file(path, label):
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError as err:
        raise ValueError(f"could not read {label}: {err.strerror or err}") from err
    try:
        return json.loads(raw)
    except ValueError as err:
        raise ValueError(f"invalid JSON in {label}") from err


def cmd_report(args):
    repo_root = Path(args.repo)
    if not repo_root.is_dir():
        print(f"wiz-hunt: repository directory not found: {args.repo}", file=sys.stderr)
        return 2
    what = args.what.strip()
    if not what:
        print("wiz-hunt: --what must not be empty", file=sys.stderr)
        return 2
    try:
        authorized, files, excluded = collect_authorized_files(repo_root, args.path)
        payload = load_json_file(args.input, "findings input")
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 1

    if isinstance(payload, list):
        candidates = payload
    elif isinstance(payload, dict) and isinstance(payload.get("findings"), list):
        candidates = payload["findings"]
    else:
        print("wiz-hunt: findings input must be a JSON array or object with a findings list", file=sys.stderr)
        return 1

    allowed_files = set(files)
    file_cache = {}
    merged = {}
    dropped = 0
    duplicates_merged = 0
    all_models = set()

    for item in candidates:
        if not isinstance(item, dict):
            dropped += 1
            continue
        rel = normalize_relpath(item.get("file"))
        line = item.get("line")
        category = item.get("category")
        summary = item.get("summary")
        evidence = item.get("evidence")
        remediation = item.get("remediation")
        if (
            rel is None
            or is_secret_relpath(rel)
            or rel not in allowed_files
            or isinstance(line, bool)
            or not isinstance(line, int)
            or line < 1
            or category not in CATEGORIES
            or not isinstance(summary, str)
            or not summary.strip()
            or not isinstance(evidence, str)
            or not evidence.strip()
            or not isinstance(remediation, str)
            or not remediation.strip()
        ):
            dropped += 1
            continue
        if not is_neutral_finding(summary, evidence, remediation):
            dropped += 1
            continue
        if rel not in file_cache:
            try:
                file_cache[rel] = (repo_root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                dropped += 1
                continue
        lines = file_cache[rel]
        if line > len(lines) or not source_matches_evidence(lines, line, evidence):
            dropped += 1
            continue

        item_models = []
        if isinstance(item.get("model"), str) and item["model"].strip():
            item_models.append(item["model"].strip())
        if isinstance(item.get("models"), list):
            for entry in item["models"]:
                if isinstance(entry, str) and entry.strip():
                    item_models.append(entry.strip())

        key = (rel, line, category)
        if key in merged:
            duplicates_merged += 1
            existing = merged[key]
            existing["models"] = sorted(set(existing["models"]) | set(item_models))
        else:
            merged[key] = {
                "file": rel,
                "line": line,
                "category": category,
                "summary": summary.strip(),
                "evidence": evidence.strip(),
                "remediation": remediation.strip(),
                "models": sorted(set(item_models)),
            }
        all_models.update(item_models)

    ordered = []
    for index, key in enumerate(sorted(merged), 1):
        row = dict(merged[key])
        row["id"] = f"H{index}"
        ordered.append(row)

    if args.models:
        models = sorted({m.strip() for m in args.models.split(",") if m.strip()})
    else:
        models = sorted(all_models)

    report = {
        "what": what,
        "authorized_paths": authorized,
        "excluded_secrets": excluded,
        "findings": ordered,
        "dropped": dropped,
        "duplicates_merged": duplicates_merged,
        "models": models,
        "summary_line": format_summary_line(what, ordered, dropped, duplicates_merged, models),
    }

    if args.out:
        try:
            atomic_write_json(args.out, report)
        except OSError as err:
            print(f"wiz-hunt: could not write report: {err.strerror or err}", file=sys.stderr)
            return 1

    print(json.dumps(report, ensure_ascii=False))
    return 0


def cmd_consent(args):
    try:
        report = load_json_file(args.report, "report")
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 1
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        print("wiz-hunt: report file has no findings list", file=sys.stderr)
        return 1
    matches = [row for row in report["findings"] if isinstance(row, dict) and row.get("id") == args.finding]
    if not matches:
        print(f"wiz-hunt: finding {args.finding} not found in report", file=sys.stderr)
        return 1
    if len(matches) > 1:
        print(f"wiz-hunt: ambiguous duplicate finding id {args.finding}", file=sys.stderr)
        return 1
    if args.answer != "yes":
        print(f"wiz-hunt: exact 'yes' required for individual post {args.finding}", file=sys.stderr)
        return 1

    selected = matches[0]
    if args.ledger:
        ledger_path = Path(args.ledger)
        if ledger_path.exists():
            try:
                ledger = load_json_file(ledger_path, "consent ledger")
            except ValueError as err:
                print(f"wiz-hunt: {err}", file=sys.stderr)
                return 1
            if not isinstance(ledger, dict):
                print("wiz-hunt: consent ledger must be a JSON object", file=sys.stderr)
                return 1
        else:
            ledger = {}
        updated = dict(ledger)
        updated[args.finding] = {
            "finding": args.finding,
            "approved": True,
            "file": selected.get("file"),
            "line": selected.get("line"),
        }
        try:
            atomic_write_json(ledger_path, updated)
        except OSError as err:
            print(f"wiz-hunt: could not write consent ledger: {err.strerror or err}", file=sys.stderr)
            return 1

    print(json.dumps({"finding": args.finding, "approved": True, "action": "post-permitted"}, ensure_ascii=False))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="wiz_hunt.py")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scope = sub.add_parser("scope")
    p_scope.add_argument("--repo", required=True)
    p_scope.add_argument("--path", action="append", required=True)
    p_scope.add_argument("--reviewers", type=reviewer_count, default=DEFAULT_REVIEWERS)
    p_scope.set_defaults(func=cmd_scope)

    p_report = sub.add_parser("report")
    p_report.add_argument("--repo", required=True)
    p_report.add_argument("--path", action="append", required=True)
    p_report.add_argument("--input", required=True)
    p_report.add_argument("--what", required=True)
    p_report.add_argument("--models", default="")
    p_report.add_argument("--out", default=None)
    p_report.set_defaults(func=cmd_report)

    p_consent = sub.add_parser("consent")
    p_consent.add_argument("--report", required=True)
    p_consent.add_argument("--finding", required=True)
    p_consent.add_argument("--answer", required=True)
    p_consent.add_argument("--ledger", default=None)
    p_consent.set_defaults(func=cmd_consent)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import unicodedata

sys.dont_write_bytecode = True

DEFAULT_REVIEWERS = 3
MIN_REVIEWERS = 1
MAX_REVIEWERS = 6
CONSENT_SCHEMA = "wiz-hunt.consent.v1"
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


def has_line_break(text):
    return "\n" in text or "\r" in text or "\x00" in text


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
    if low.startswith(".env") or low.endswith(".env"):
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
    if low.startswith(".env") or low.endswith(".env"):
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


def path_has_secret_components(path_obj):
    parts = [part for part in path_obj.parts if part not in ("", "/", "\\", ".")]
    if not parts:
        return False
    return any(is_secret_dir(part) for part in parts[:-1]) or is_secret_segment(parts[-1])


def validate_aux_path(raw_path, label, *, must_exist=True):
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise ValueError(f"invalid {label} path")
    target = Path(raw_path)
    if path_has_secret_components(target):
        raise ValueError(f"secret path refused for {label}")
    if target.is_symlink():
        raise ValueError(f"symlink refused for {label}")
    try:
        resolved = target.resolve()
    except OSError as err:
        raise ValueError(f"could not resolve {label} path: {err.strerror or err}") from err
    if path_has_secret_components(resolved):
        raise ValueError(f"secret destination refused for {label}")
    if must_exist:
        try:
            st = os.lstat(target)
        except OSError as err:
            raise ValueError(f"could not read {label}: {err.strerror or err}") from err
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file")
    return target, resolved


def read_regular_text(path_obj, label, *, errors="strict"):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path_obj), flags)
    except OSError as err:
        raise ValueError(f"could not open {label}: {err.strerror or err}") from err
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} is not a regular file")
        with os.fdopen(fd, "r", encoding="utf-8", errors=errors) as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_json_file(raw_path, label):
    target, resolved = validate_aux_path(raw_path, label, must_exist=True)
    raw = read_regular_text(target, label)
    try:
        data = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except ValueError as err:
        raise ValueError(f"invalid JSON in {label}: {err}") from err
    return data, resolved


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
        current = current / part
        try:
            st = os.lstat(current)
        except OSError as err:
            raise ValueError(f"authorized path does not exist: {rel}") from err
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"symlink path refused: {rel}")
        if stat.S_ISDIR(st.st_mode):
            if is_secret_dir(part):
                raise ValueError(f"secret path excluded from inspection: {rel}")
        elif stat.S_ISREG(st.st_mode):
            if not is_last:
                raise ValueError(f"invalid authorized path: {rel}")
            if is_secret_segment(part):
                raise ValueError(f"secret path excluded from inspection: {rel}")
        else:
            raise ValueError(f"special file refused: {rel}")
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
    authorized_targets = []
    files = set()
    excluded_secrets = set()
    for raw in raw_paths:
        rel, target = resolve_authorized_target(repo_root, raw)
        if rel not in authorized_rels:
            authorized_rels.append(rel)
            authorized_targets.append(target.resolve())
        st = os.lstat(target)
        if stat.S_ISREG(st.st_mode):
            files.add(rel)
            continue
        for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
            dir_path = Path(dirpath)
            rel_dir = dir_path.relative_to(repo_root).as_posix()
            kept_dirs = []
            for name in sorted(dirnames):
                child = dir_path / name
                child_rel = f"{rel_dir}/{name}" if rel_dir != "." else name
                try:
                    cst = os.lstat(child)
                except OSError:
                    continue
                if name == ".git" or stat.S_ISLNK(cst.st_mode) or not stat.S_ISDIR(cst.st_mode):
                    continue
                if is_secret_dir(name):
                    excluded_secrets.add(child_rel)
                    continue
                kept_dirs.append(name)
            dirnames[:] = kept_dirs
            for name in sorted(filenames):
                child = dir_path / name
                child_rel = f"{rel_dir}/{name}" if rel_dir != "." else name
                try:
                    cst = os.lstat(child)
                except OSError:
                    continue
                if stat.S_ISLNK(cst.st_mode) or not stat.S_ISREG(cst.st_mode):
                    continue
                if is_secret_segment(name):
                    excluded_secrets.add(child_rel)
                    continue
                try:
                    child.resolve().relative_to(root_resolved)
                except ValueError:
                    continue
                files.add(child_rel)
    return authorized_rels, authorized_targets, sorted(files), sorted(excluded_secrets)


def partition_shards(files, reviewers):
    if not files:
        return []
    count = min(reviewers, len(files))
    shards = [[] for _ in range(count)]
    for index, rel in enumerate(files):
        shards[index % count].append(rel)
    return shards


def is_within(child, parent):
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def write_exclusive_json(path_obj, payload):
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path_obj), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        if fd >= 0:
            os.close(fd)
        try:
            path_obj.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(path_obj, payload):
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiz-hunt-", suffix=".tmp", dir=str(path_obj.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path_obj)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def normalize_claim(text):
    folded = unicodedata.normalize("NFKC", text).casefold()
    parts = []
    token = []
    for ch in folded:
        if unicodedata.category(ch)[0] in ("L", "N"):
            token.append(ch)
        elif token:
            parts.append("".join(token))
            token = []
    if token:
        parts.append("".join(token))
    if parts:
        return " ".join(parts)
    return " ".join(folded.split())


def finding_digest(row):
    canonical = {
        "file": row["file"],
        "line": row["line"],
        "category": row["category"],
        "summary": row["summary"],
        "evidence": row["evidence"],
        "remediation": row["remediation"],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_post_payload(row, destination):
    return {
        "finding": row["id"],
        "destination": destination,
        "file": row["file"],
        "line": row["line"],
        "category": row["category"],
        "summary": row["summary"],
        "evidence": row["evidence"],
        "remediation": row["remediation"],
    }


def preview_digest(row, destination):
    payload = build_post_payload(row, destination)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def source_matches_evidence(lines, line_number, evidence):
    excerpt = evidence.strip("\r\n")
    if not excerpt.strip():
        return False
    if "\n" not in excerpt:
        return excerpt.strip() in lines[line_number - 1]
    parts = [part.strip() for part in excerpt.splitlines()]
    if not parts or any(not part for part in parts):
        return False
    start = line_number - 1
    if start + len(parts) > len(lines):
        return False
    return all(part in lines[start + offset] for offset, part in enumerate(parts))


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
        authorized, _targets, files, excluded = collect_authorized_files(repo_root, args.path)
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


def cmd_report(args):
    repo_root = Path(args.repo)
    if not repo_root.is_dir():
        print(f"wiz-hunt: repository directory not found: {args.repo}", file=sys.stderr)
        return 2
    if has_line_break(args.what) or not args.what.strip():
        print("wiz-hunt: --what must be a single non-empty line", file=sys.stderr)
        return 2
    what = args.what.strip()
    if has_line_break(args.models):
        print("wiz-hunt: --models must be a single line", file=sys.stderr)
        return 2
    try:
        authorized, authorized_targets, files, excluded = collect_authorized_files(repo_root, args.path)
        payload, input_resolved = load_json_file(args.input, "findings input")
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 1

    out_target = None
    if args.out is not None:
        try:
            out_target, out_resolved = validate_aux_path(args.out, "report output", must_exist=False)
        except ValueError as err:
            print(f"wiz-hunt: {err}", file=sys.stderr)
            return 1
        if out_resolved == input_resolved:
            print("wiz-hunt: report output must not collide with findings input", file=sys.stderr)
            return 1
        git_dir = (repo_root / ".git").resolve()
        if is_within(out_resolved, git_dir):
            print("wiz-hunt: report output must not be inside .git", file=sys.stderr)
            return 1
        for auth_target in authorized_targets:
            if out_resolved == auth_target or is_within(out_resolved, auth_target):
                print("wiz-hunt: report output must not overwrite authorized source paths", file=sys.stderr)
                return 1
        if out_target.exists():
            print("wiz-hunt: report output already exists; refusing overwrite", file=sys.stderr)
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

        item_models = []
        bad_model = False
        if "model" in item and item["model"] is not None:
            if not isinstance(item["model"], str) or has_line_break(item["model"]):
                bad_model = True
            elif item["model"].strip():
                item_models.append(item["model"].strip())
        if "models" in item and item["models"] is not None:
            if not isinstance(item["models"], list):
                bad_model = True
            else:
                for entry in item["models"]:
                    if not isinstance(entry, str) or has_line_break(entry):
                        bad_model = True
                        break
                    if entry.strip():
                        item_models.append(entry.strip())
        if bad_model:
            dropped += 1
            continue

        if rel not in file_cache:
            try:
                file_cache[rel] = read_regular_text(repo_root / rel, rel, errors="replace").splitlines()
            except ValueError:
                dropped += 1
                continue
        lines = file_cache[rel]
        if line > len(lines) or not source_matches_evidence(lines, line, evidence):
            dropped += 1
            continue

        claim_source = item.get("claim") if isinstance(item.get("claim"), str) and item["claim"].strip() else summary
        key = (rel, line, category, evidence.strip(), normalize_claim(claim_source))
        if key in merged:
            duplicates_merged += 1
            existing = merged[key]
            existing["models"] = sorted(set(existing["models"]) | set(item_models))
        else:
            row = {
                "file": rel,
                "line": line,
                "category": category,
                "summary": summary.strip(),
                "evidence": evidence.strip(),
                "remediation": remediation.strip(),
                "models": sorted(set(item_models)),
            }
            row["digest"] = finding_digest(row)
            merged[key] = row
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

    if out_target is not None:
        try:
            write_exclusive_json(out_target, report)
        except OSError as err:
            print(f"wiz-hunt: could not write report: {err.strerror or err}", file=sys.stderr)
            return 1

    print(json.dumps(report, ensure_ascii=False))
    return 0


def validate_report_finding(row):
    if not isinstance(row, dict):
        return None
    rel = normalize_relpath(row.get("file"))
    line = row.get("line")
    category = row.get("category")
    summary = row.get("summary")
    evidence = row.get("evidence")
    remediation = row.get("remediation")
    digest = row.get("digest")
    if (
        rel is None
        or is_secret_relpath(rel)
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
        or not isinstance(digest, str)
        or not digest
        or not is_neutral_finding(summary, evidence, remediation)
    ):
        return None
    normalized = {
        "id": row["id"],
        "file": rel,
        "line": line,
        "category": category,
        "summary": summary.strip(),
        "evidence": evidence.strip(),
        "remediation": remediation.strip(),
    }
    expected = finding_digest(normalized)
    if digest != expected:
        return None
    normalized["digest"] = expected
    return normalized


def validate_ledger(data):
    if not isinstance(data, dict) or data.get("schema") != CONSENT_SCHEMA:
        return False
    records = data.get("records")
    if not isinstance(records, dict):
        return False
    for key, entry in records.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            return False
        if not all(k in entry for k in ("finding", "digest", "destination", "approved", "file", "line")):
            return False
    return True


def load_validated_finding(report_arg, finding_id):
    report, report_resolved = load_json_file(report_arg, "report")
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        raise ValueError("report file has no findings list")
    matches = [row for row in report["findings"] if isinstance(row, dict) and row.get("id") == finding_id]
    if not matches:
        raise ValueError(f"finding {finding_id} not found in report")
    if len(matches) > 1:
        raise ValueError(f"ambiguous duplicate finding id {finding_id}")
    selected = validate_report_finding(matches[0])
    if selected is None:
        raise ValueError(f"finding {finding_id} is incomplete or failed digest validation")
    return selected, report_resolved


def cmd_preview(args):
    if has_line_break(args.finding) or not args.finding.strip():
        print("wiz-hunt: --finding must be a single non-empty line", file=sys.stderr)
        return 2
    if has_line_break(args.destination) or not args.destination.strip():
        print("wiz-hunt: --destination must be a single non-empty line", file=sys.stderr)
        return 2
    destination = args.destination.strip()
    try:
        selected, _ = load_validated_finding(args.report, args.finding)
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 1
    post_payload = build_post_payload(selected, destination)
    out = {
        "finding": args.finding,
        "destination": destination,
        "preview_digest": preview_digest(selected, destination),
        "finding_digest": selected["digest"],
        "payload": post_payload,
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_consent(args):
    if has_line_break(args.finding) or not args.finding.strip():
        print("wiz-hunt: --finding must be a single non-empty line", file=sys.stderr)
        return 2
    if has_line_break(args.destination) or not args.destination.strip():
        print("wiz-hunt: --destination must be a single non-empty line", file=sys.stderr)
        return 2
    if has_line_break(args.digest) or not args.digest.strip():
        print("wiz-hunt: --digest must be a single non-empty line", file=sys.stderr)
        return 2
    destination = args.destination.strip()
    supplied_digest = args.digest.strip()

    try:
        selected, report_resolved = load_validated_finding(args.report, args.finding)
    except ValueError as err:
        print(f"wiz-hunt: {err}", file=sys.stderr)
        return 1
    post_payload = build_post_payload(selected, destination)
    expected_preview = preview_digest(selected, destination)
    if expected_preview != supplied_digest:
        print(
            f"wiz-hunt: preview digest mismatch for {args.finding} and {destination}; run preview and re-confirm with exact 'yes'",
            file=sys.stderr,
        )
        return 1
    if args.answer != "yes":
        print(f"wiz-hunt: exact 'yes' required for individual post {args.finding}", file=sys.stderr)
        return 1

    if args.ledger is not None:
        try:
            ledger_path, ledger_resolved = validate_aux_path(args.ledger, "consent ledger", must_exist=False)
        except ValueError as err:
            print(f"wiz-hunt: {err}", file=sys.stderr)
            return 1
        if ledger_resolved == report_resolved:
            print("wiz-hunt: consent ledger must not collide with report file", file=sys.stderr)
            return 1
        if ledger_path.exists():
            try:
                ledger, _ = load_json_file(str(ledger_path), "consent ledger")
            except ValueError as err:
                print(f"wiz-hunt: {err}", file=sys.stderr)
                return 1
            if not validate_ledger(ledger):
                print("wiz-hunt: existing file is not a valid wiz-hunt consent ledger", file=sys.stderr)
                return 1
            updated = dict(ledger)
            records = dict(ledger["records"])
        else:
            records = {}
            updated = {"schema": CONSENT_SCHEMA, "records": records}
        record_key = f"{args.finding}:{expected_preview}:{destination}"
        entry = dict(records.get(record_key, {}))
        entry.update({
            "finding": args.finding,
            "digest": expected_preview,
            "destination": destination,
            "approved": True,
            "file": selected["file"],
            "line": selected["line"],
        })
        records[record_key] = entry
        updated["schema"] = CONSENT_SCHEMA
        updated["records"] = records
        try:
            atomic_write_json(ledger_path, updated)
        except OSError as err:
            print(f"wiz-hunt: could not write consent ledger: {err.strerror or err}", file=sys.stderr)
            return 1

    out = {
        "finding": args.finding,
        "digest": expected_preview,
        "finding_digest": selected["digest"],
        "destination": destination,
        "approved": True,
        "action": "post-permitted",
        "payload": post_payload,
    }
    print(json.dumps(out, ensure_ascii=False))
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

    p_preview = sub.add_parser("preview")
    p_preview.add_argument("--report", required=True)
    p_preview.add_argument("--finding", required=True)
    p_preview.add_argument("--destination", required=True)
    p_preview.set_defaults(func=cmd_preview)

    p_consent = sub.add_parser("consent")
    p_consent.add_argument("--report", required=True)
    p_consent.add_argument("--finding", required=True)
    p_consent.add_argument("--digest", required=True)
    p_consent.add_argument("--destination", required=True)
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

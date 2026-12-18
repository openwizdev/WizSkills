#!/usr/bin/env python3
import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import sys
import tempfile


SEVERITY_ORDER = ("blocking", "high", "medium", "low", "polish")
SEVERITY_RANK = {name: idx for idx, name in enumerate(SEVERITY_ORDER)}

FAMILY_ORDER = ("claude", "gpt", "gemini")
PROVIDER_TO_FAMILY = {
    "claude-code": "claude",
    "claude": "claude",
    "anthropic": "claude",
    "codex": "gpt",
    "openai": "gpt",
    "gpt": "gpt",
    "antigravity": "gemini",
    "gemini": "gemini",
    "gemini-cli": "gemini",
    "agy": "gemini",
    "google": "gemini",
}
CLI_SPECS = {
    "claude": ("claude-code", "Claude Code", "claude"),
    "codex": ("codex", "Codex", "gpt"),
    "gemini": ("gemini-cli", "Gemini CLI", "gemini"),
    "agy": ("antigravity", "Antigravity", "gemini"),
    "antigravity": ("antigravity", "Antigravity", "gemini"),
}

SECRET_PATTERNS = (
    ".env*",
    "*credentials*",
    "*secret*",
    "*token*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    ".npmrc",
    ".netrc",
    "hosts.yml",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
)

STOP_WORDS = frozenset((
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "for", "by", "with", "from", "this",
    "that", "these", "those", "it", "its", "as", "or", "and", "can", "may",
))
NEGATION_WORDS = frozenset((
    "no", "not", "never", "none", "without", "missing", "lacks", "lack", "absent", "unverified", "unhandled", "unclosed",
))
OPPOSING_PAIRS = (
    (
        frozenset(("less", "below", "under", "smaller", "lower", "min", "minimum", "before", "decrease", "decreases", "decreased", "reduce", "reduces", "reduced")),
        frozenset(("greater", "above", "over", "larger", "higher", "max", "maximum", "after", "increase", "increases", "increased", "raise", "raises", "raised")),
    ),
    (
        frozenset(("allow", "allows", "allowed", "accept", "accepts", "accepted", "enable", "enables", "enabled", "permit", "permits", "permitted", "true")),
        frozenset(("deny", "denies", "denied", "reject", "rejects", "rejected", "disable", "disables", "disabled", "forbid", "forbids", "forbidden", "refuse", "refuses", "refused", "false")),
    ),
    (
        frozenset(("missing", "absent", "empty")),
        frozenset(("present", "exists", "existing", "nonempty", "non_empty")),
    ),
    (
        frozenset(("read", "reads", "reading", "input", "get", "load")),
        frozenset(("write", "writes", "writing", "output", "set", "save", "delete", "deletes")),
    ),
)

SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SAFE_FAMILY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
UNICODE_OP_TABLE = str.maketrans({
    "\u2264": "<=",
    "\u2266": "<=",
    "\u2a7d": "<=",
    "\u2265": ">=",
    "\u2267": ">=",
    "\u2a7e": ">=",
    "\u2260": "!=",
    "\u2261": "===",
    "\u2262": "!==",
    "\uff1c": "<",
    "\uff1e": ">",
    "\u226e": ">=",
    "\u226f": "<=",
    "\u2270": ">",
    "\u2271": "<",
    "\uff1d": "=",
    "\u00ac": "!",
    "\u2227": "&&",
    "\u2228": "||",
    "\u2212": "-",
})
CLAIM_PART_RE = re.compile(r"===|!==|<=|>=|==|!=|&&|\|\||!(?=[a-z_(])|[<>]|(?<![a-z0-9_])-[0-9]+(?:\.[0-9]+)?|[a-z0-9_]+")
WORD_RE = re.compile(r"[a-z0-9_]+")
SYM_OP_RE = re.compile(r"===|!==|<=|>=|==|!=|&&|\|\||!(?=[a-z_(])|[<>]")
CMP_TRIPLE_RE = re.compile(r"([a-z0-9_]+)\s*(<=|>=|<|>)\s*(-?[a-z0-9_]+)")
NUM_RE = re.compile(r"(?<![a-z0-9_])-?[0-9]+(?:\.[0-9]+)?\b")
WORD_OPS = (
    (re.compile(r"\bless\s+than\s+or\s+equal(?:\s+to)?\b|\bat\s+most\b|\bno\s+more\s+than\b"), "<="),
    (re.compile(r"\bgreater\s+than\s+or\s+equal(?:\s+to)?\b|\bat\s+least\b|\bno\s+less\s+than\b"), ">="),
    (re.compile(r"\bnot\s+equal(?:\s+to)?\b"), "!="),
    (re.compile(r"\bless\s+than\b|\bbelow\b|\bunder\b"), "<"),
    (re.compile(r"\bgreater\s+than\b|\babove\b|\bover\b"), ">"),
    (re.compile(r"\bequal(?:\s+to)?\b"), "=="),
)
TARGET_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)\b", re.I)
TARGET_REPO_PR_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)\b")
TARGET_PR_WORD_RE = re.compile(r"\bpr\s*#?([1-9][0-9]*)\b", re.I)
TARGET_HASH_RE = re.compile(r"^#([1-9][0-9]*)\b")
SAME_FAMILY_LABEL = "same-family review"


class Refusal(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def has_control_chars(text):
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def has_unsafe_control_chars(text):
    return any((ord(ch) < 32 and ch not in "\t\n\r") or ord(ch) == 127 for ch in text)


def render_repro_lines(repro):
    runs = re.findall(r"`+", repro)
    fence = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
    out = ["  - Repro:", f"    {fence}sh"]
    for line in repro.splitlines():
        out.append(f"    {line}" if line else "")
    out.append(f"    {fence}")
    return out


def refuse_io_collision(input_sources, dest_path, input_label, dest_label):
    if not dest_path:
        return
    dest_real = os.path.realpath(dest_path)
    try:
        dest_stat = os.stat(dest_path)
    except OSError:
        dest_stat = None
    for src in input_sources:
        if not src:
            continue
        if src == "-":
            if dest_stat is not None:
                try:
                    stdin_stat = os.fstat(sys.stdin.fileno())
                except (OSError, ValueError, AttributeError):
                    stdin_stat = None
                if stdin_stat is not None and stat.S_ISREG(stdin_stat.st_mode) and os.path.samestat(stdin_stat, dest_stat):
                    raise Refusal(f"{dest_label} path collides with redirected stdin {input_label} file: {dest_path}")
            continue
        src_real = os.path.realpath(src)
        if src_real == dest_real:
            raise Refusal(f"{dest_label} path collides with {input_label} path: {dest_path}")
        if dest_stat is not None:
            try:
                src_stat = os.stat(src)
            except OSError:
                src_stat = None
            if src_stat is not None and os.path.samestat(src_stat, dest_stat):
                raise Refusal(f"{dest_label} path collides with {input_label} file: {dest_path}")


def normalize_rel_path(raw_path, allow_empty=False):
    if not isinstance(raw_path, str):
        raise Refusal("file path must be a string")
    cleaned = raw_path.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise Refusal("file path must not be empty")
    if has_control_chars(cleaned):
        raise Refusal("file path contains control characters")
    posix = cleaned.replace("\\", "/")
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise Refusal(f"file path traversal refused: {raw_path!r}")
    if not parts:
        raise Refusal(f"invalid file path: {raw_path!r}")
    return "/".join(parts)


def path_segments_are_secret(raw_path):
    posix = str(raw_path).replace("\\", "/")
    for part in posix.split("/"):
        low = part.lower()
        if not low or low in (".", ".."):
            continue
        if any(fnmatch.fnmatchcase(low, pat) for pat in SECRET_PATTERNS):
            return True
    return False


def refuse_secret_fs_path(raw_path, label):
    if not isinstance(raw_path, str) or not raw_path.strip() or has_control_chars(raw_path):
        raise Refusal(f"invalid {label} path")
    if path_segments_are_secret(raw_path):
        raise Refusal(f"secret {label} path refused")
    candidate = Path(raw_path)
    if candidate.is_symlink():
        target = os.path.realpath(candidate)
        if path_segments_are_secret(target):
            raise Refusal(f"secret {label} symlink target refused")
    real_parent = os.path.realpath(candidate.parent)
    if path_segments_are_secret(posixpath.join(real_parent, candidate.name)):
        raise Refusal(f"secret {label} resolved path refused")
    if candidate.exists():
        real_full = os.path.realpath(candidate)
        if path_segments_are_secret(real_full):
            raise Refusal(f"secret {label} resolved path refused")


def read_text_source(source, label, stdin_cache):
    if source == "-":
        if stdin_cache["used"]:
            raise Refusal("stdin '-' may only be passed once")
        stdin_cache["used"] = True
        return sys.stdin.read()
    refuse_secret_fs_path(source, label)
    path = Path(source)
    if not path.is_file():
        raise Refusal(f"{label} file not found: {source}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise Refusal(f"unreadable {label}: {err}", code=1) from err


def parse_json_strict(text, label):
    try:
        return json.loads(text, object_pairs_hook=unique_object)
    except ValueError as err:
        raise Refusal(f"invalid JSON in {label}: {err}", code=1) from err


def atomic_write_text(dest_path, content, label):
    refuse_secret_fs_path(dest_path, label)
    dest = Path(dest_path)
    if dest.is_symlink():
        raise Refusal(f"{label} symlink destination refused")
    if dest.exists() and dest.is_dir():
        raise Refusal(f"{label} destination is a directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiz-review-", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, dest)
    except OSError as err:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise Refusal(f"failed writing {label}: {err}", code=1) from err


def exclusive_write_text(dest_path, content, label):
    refuse_secret_fs_path(dest_path, label)
    dest = Path(dest_path)
    if dest.is_symlink() or dest.exists():
        raise Refusal(f"{label} destination already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(dest), flags, 0o600)
    except OSError as err:
        raise Refusal(f"cannot create {label}: {err}", code=2) from err
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as err:
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise Refusal(f"failed writing {label}: {err}", code=1) from err


def normalize_family(raw_value, allow_unknown=False):
    if raw_value is None:
        if allow_unknown:
            return "unknown"
        raise Refusal("family must not be empty")
    if not isinstance(raw_value, str):
        raise Refusal("family must be a string")
    low = raw_value.strip().lower()
    if not low:
        if allow_unknown:
            return "unknown"
        raise Refusal("family must not be empty")
    if low.startswith("-") or has_control_chars(low):
        raise Refusal(f"invalid family value: {raw_value!r}")
    if low in PROVIDER_TO_FAMILY:
        return PROVIDER_TO_FAMILY[low]
    if low.startswith("claude"):
        return "claude"
    if low.startswith(("gpt", "codex", "o1", "o3", "o4")):
        return "gpt"
    if low.startswith(("gemini", "antigravity", "agy")):
        return "gemini"
    if not SAFE_FAMILY_RE.fullmatch(low):
        raise Refusal(f"invalid family value: {raw_value!r}")
    return low


def family_sort_key(family):
    if family in FAMILY_ORDER:
        return (0, FAMILY_ORDER.index(family), family)
    return (1, 0, family)


def scan_path_clis(path_value, explicit_clis):
    found = {}
    if path_value:
        for raw_dir in path_value.split(os.pathsep):
            if not raw_dir:
                continue
            dpath = Path(raw_dir)
            if not dpath.is_dir():
                continue
            for cli_name in CLI_SPECS:
                if cli_name in found:
                    continue
                candidate = dpath / cli_name
                try:
                    st = candidate.stat()
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o111):
                    found[cli_name] = str(candidate)
    for raw_cli in explicit_clis or ():
        if not isinstance(raw_cli, str) or not raw_cli.strip() or raw_cli.strip().startswith("-"):
            raise Refusal(f"invalid --cli value: {raw_cli!r}")
        cli_name = raw_cli.strip().lower()
        if cli_name not in CLI_SPECS:
            raise Refusal(f"unsupported reviewer CLI: {raw_cli!r}")
        found.setdefault(cli_name, cli_name)
    return found


def parse_models_snapshot(data):
    if not isinstance(data, dict):
        raise Refusal("models payload must be a JSON object")
    schema = data.get("schema")
    if schema == "openwiz.models-list.v1":
        offered = data.get("offered")
    elif schema == "openwiz.models-offered.v1":
        offered = data
    else:
        raise Refusal(f"unsupported models schema: {schema!r}")
    if not isinstance(offered, dict) or offered.get("schema") != "openwiz.models-offered.v1":
        raise Refusal("malformed openwiz.models-offered.v1 payload")
    state = offered.get("state")
    if not isinstance(state, dict) or state.get("kind") not in ("offered", "no_options"):
        raise Refusal("malformed models offered.state")
    if state["kind"] == "no_options":
        return []
    harnesses = offered.get("harnesses")
    if not isinstance(harnesses, list):
        raise Refusal("models offered.harnesses must be a list")

    recommended_models = {}
    rec = offered.get("recommended")
    if isinstance(rec, dict):
        for role in ("reviewer", "builder", "orchestrator"):
            entry = rec.get(role)
            if isinstance(entry, dict) and entry.get("offered") is True and isinstance(entry.get("choice"), dict):
                ch = entry["choice"]
                prov, mod = ch.get("provider"), ch.get("model")
                if isinstance(prov, str) and isinstance(mod, str) and prov not in recommended_models:
                    recommended_models[prov] = (mod, ch.get("effort"))

    candidates = []
    for item in harnesses:
        if not isinstance(item, dict):
            raise Refusal("harness entry must be an object")
        provider = item.get("provider")
        harness = item.get("harness")
        models = item.get("models")
        if not isinstance(provider, str) or not provider.strip():
            raise Refusal("harness missing provider")
        if not isinstance(harness, str) or not harness.strip():
            raise Refusal("harness missing harness name")
        if not isinstance(models, list):
            raise Refusal("harness models must be a list")
        family = normalize_family(provider)
        valid_models = []
        for m in models:
            if not isinstance(m, dict):
                raise Refusal("model option must be an object")
            mid = m.get("model")
            efforts = m.get("efforts")
            if not isinstance(mid, str) or not mid.strip():
                raise Refusal("model option missing model id")
            if not isinstance(efforts, list) or not efforts or not all(isinstance(e, str) and e.strip() for e in efforts):
                raise Refusal("model option missing efforts")
            effort = "high" if "high" in efforts else efforts[0]
            valid_models.append((mid, effort, efforts))
        if not valid_models:
            continue
        rec_pair = recommended_models.get(provider)
        if rec_pair:
            rec_mod, rec_eff = rec_pair
            valid_models.sort(key=lambda tup: (0 if tup[0] == rec_mod else 1))
            if valid_models[0][0] == rec_mod and rec_eff in valid_models[0][2]:
                valid_models[0] = (rec_mod, rec_eff, valid_models[0][2])
        for mid, effort, _efforts in valid_models:
            candidates.append({
                "family": family,
                "provider": provider,
                "harness": harness,
                "model": mid,
                "effort": effort,
                "cli": None,
                "source": "models-list",
            })
    return candidates


def select_reviewers(author_family_raw, models_data, path_value, explicit_clis):
    author_family = normalize_family(author_family_raw)
    cli_map = scan_path_clis(path_value, explicit_clis)
    by_family = {}
    seen_models = set()
    if models_data is not None:
        for cand in parse_models_snapshot(models_data):
            key = (cand["family"], cand["provider"], cand["model"])
            if key in seen_models:
                continue
            seen_models.add(key)
            by_family.setdefault(cand["family"], []).append(cand)

    family_to_cli = {}
    for cli_name, (_prov, _harness, fam) in CLI_SPECS.items():
        if cli_name in cli_map and fam not in family_to_cli:
            family_to_cli[fam] = cli_name

    for fam, cands in by_family.items():
        if fam in family_to_cli:
            for c in cands:
                c["cli"] = family_to_cli[fam]

    for cli_name, (prov, harness, fam) in CLI_SPECS.items():
        if cli_name in cli_map and fam not in by_family:
            by_family[fam] = [{
                "family": fam,
                "provider": prov,
                "harness": harness,
                "model": cli_name,
                "effort": None,
                "cli": cli_name,
                "source": "path-cli",
            }]

    installed_families = sorted(by_family.keys(), key=family_sort_key)
    if not installed_families:
        raise Refusal("no reviewer models or CLIs available", code=2)

    other_families = [fam for fam in installed_families if fam != author_family]
    same_family = False
    label = None
    reviewers = []

    if len(other_families) >= 2:
        reviewers = [dict(by_family[other_families[0]][0]), dict(by_family[other_families[1]][0])]
    elif len(other_families) == 1 and len(installed_families) >= 2:
        pool = by_family[other_families[0]]
        if len(pool) >= 2:
            reviewers = [dict(pool[0]), dict(pool[1])]
        else:
            first, second = dict(pool[0]), dict(pool[0])
            first["pass"] = 1
            second["pass"] = 2
            reviewers = [first, second]
    else:
        same_family = True
        label = SAME_FAMILY_LABEL
        pool = by_family[installed_families[0]]
        if len(pool) >= 2:
            reviewers = [dict(pool[0]), dict(pool[1])]
        else:
            first, second = dict(pool[0]), dict(pool[0])
            first["pass"] = 1
            second["pass"] = 2
            reviewers = [first, second]

    return {
        "schema": "openwiz.wiz-review-selection.v1",
        "author_family": author_family,
        "installed_families": installed_families,
        "same_family": same_family,
        "label": label,
        "reviewers": reviewers,
    }


def validate_positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refusal(f"{label} must be a positive integer")
    return value


def clean_single_line(value, label):
    if not isinstance(value, str):
        raise Refusal(f"{label} must be a string")
    if has_unsafe_control_chars(value):
        raise Refusal(f"{label} contains control characters")
    collapsed = " ".join(value.split())
    if not collapsed:
        raise Refusal(f"{label} must not be empty")
    return collapsed


def normalize_claim_text(claim):
    return claim.translate(UNICODE_OP_TABLE).lower()


def canonical_claim(claim):
    return " ".join(CLAIM_PART_RE.findall(normalize_claim_text(claim)))


def claim_tokens(claim):
    parts = CLAIM_PART_RE.findall(normalize_claim_text(claim))
    tokens = [t for t in parts if t not in STOP_WORDS]
    return set(tokens) if tokens else set(parts)


def claim_operators(claim):
    low = normalize_claim_text(claim)
    ops = set(SYM_OP_RE.findall(low))
    for pattern, symbol in WORD_OPS:
        if pattern.search(low):
            ops.add(symbol)
            low = pattern.sub(" ", low)
    return frozenset(ops)


def claim_comparisons(claim):
    return frozenset(CMP_TRIPLE_RE.findall(normalize_claim_text(claim)))


def claim_numbers(claim):
    return frozenset(NUM_RE.findall(normalize_claim_text(claim)))


def has_opposing_terms(words_a, words_b):
    for side_a, side_b in OPPOSING_PAIRS:
        if (words_a & side_a) and (words_b & side_b) and not (words_a & side_b) and not (words_b & side_a):
            return True
        if (words_a & side_b) and (words_b & side_a) and not (words_a & side_a) and not (words_b & side_b):
            return True
    return False


def claims_match(cand_a, cand_b):
    if cand_a["operators"] != cand_b["operators"]:
        return False
    if cand_a["comparisons"] != cand_b["comparisons"]:
        return False
    if cand_a["numbers"] != cand_b["numbers"]:
        return False
    if has_opposing_terms(cand_a["words"], cand_b["words"]):
        return False
    if (len(cand_a["words"] & NEGATION_WORDS) % 2) != (len(cand_b["words"] & NEGATION_WORDS) % 2):
        return False
    if cand_a["canonical_claim"] == cand_b["canonical_claim"]:
        return True
    ta, tb = cand_a["tokens"], cand_b["tokens"]
    if not ta or not tb:
        return False
    inter = len(ta & tb)
    if inter == 0:
        return False
    union = len(ta | tb)
    if inter / union >= 0.6:
        return True
    smaller = min(len(ta), len(tb))
    return smaller >= 3 and (inter / smaller) >= 0.8


def parse_finding(raw, reviewer_name):
    if not isinstance(raw, dict):
        raise Refusal("finding must be a JSON object")
    raw_sev = raw.get("severity")
    if not isinstance(raw_sev, str) or raw_sev.strip().lower() not in SEVERITY_RANK:
        raise Refusal(f"unknown severity: {raw_sev!r}")
    severity = raw_sev.strip().lower()
    rel_file = normalize_rel_path(raw.get("file"))

    has_start = "start_line" in raw and raw["start_line"] is not None
    has_end = "end_line" in raw and raw["end_line"] is not None
    has_line = "line" in raw and raw["line"] is not None
    if has_start or has_end:
        start_line = validate_positive_int(raw.get("start_line") if has_start else raw.get("line"), "start_line")
        end_line = validate_positive_int(raw.get("end_line") if has_end else start_line, "end_line")
        if has_line and validate_positive_int(raw.get("line"), "line") != start_line:
            raise Refusal("finding line disagrees with start_line")
    elif has_line:
        start_line = validate_positive_int(raw.get("line"), "line")
        end_line = start_line
    else:
        raise Refusal("finding missing line or start_line")
    if end_line < start_line:
        raise Refusal("finding end_line must be >= start_line")

    claim = clean_single_line(raw.get("claim"), "claim")
    why = clean_single_line(raw.get("why"), "why")
    raw_repro = raw.get("repro")
    if raw_repro is None:
        repro = None
    elif isinstance(raw_repro, str):
        if has_unsafe_control_chars(raw_repro):
            raise Refusal("repro contains control characters")
        normalized_nl = raw_repro.replace("\r\n", "\n").replace("\r", "\n")
        repro = normalized_nl.strip("\n") if normalized_nl.strip() else None
    else:
        raise Refusal("repro must be a string or null")

    return {
        "severity": severity,
        "severity_rank": SEVERITY_RANK[severity],
        "file": rel_file,
        "start_line": start_line,
        "end_line": end_line,
        "claim": claim,
        "canonical_claim": canonical_claim(claim),
        "tokens": claim_tokens(claim),
        "words": frozenset(WORD_RE.findall(normalize_claim_text(claim))),
        "operators": claim_operators(claim),
        "comparisons": claim_comparisons(claim),
        "numbers": claim_numbers(claim),
        "why": why,
        "repro": repro,
        "reviewer": reviewer_name,
    }


def extract_reviewer_entries(payload):
    meta_same_family = False
    meta_author_family = None
    meta_target = None
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, dict):
        if "reviewers" in payload:
            entries = payload["reviewers"]
            if not isinstance(entries, list):
                raise Refusal("reviewers must be a list")
            if payload.get("same_family") is True:
                meta_same_family = True
            elif payload.get("same_family") not in (None, False):
                raise Refusal("same_family must be a boolean")
            if payload.get("author_family") is not None:
                meta_author_family = normalize_family(payload["author_family"])
            if payload.get("target") is not None:
                meta_target = clean_single_line(payload["target"], "target")
        elif "findings" in payload:
            entries = [payload]
        else:
            raise Refusal("input object must contain 'reviewers' or 'findings'")
    else:
        raise Refusal("input payload must be a JSON object or list")
    return entries, meta_same_family, meta_author_family, meta_target


def merge_findings(payloads, target_arg, author_family_arg, force_same_family, line_tolerance):
    if isinstance(line_tolerance, bool) or not isinstance(line_tolerance, int) or line_tolerance < 0:
        raise Refusal("--line-tolerance must be a non-negative integer")
    raw_findings = []
    reviewer_models = []
    reviewer_families = []
    same_family = bool(force_same_family)
    author_family = normalize_family(author_family_arg) if author_family_arg else None
    target = clean_single_line(target_arg, "target") if target_arg else None

    for payload in payloads:
        entries, meta_sf, meta_af, meta_tgt = extract_reviewer_entries(payload)
        same_family = same_family or meta_sf
        if author_family is None and meta_af is not None:
            author_family = meta_af
        if target is None and meta_tgt is not None:
            target = meta_tgt
        for entry in entries:
            if not isinstance(entry, dict):
                raise Refusal("reviewer entry must be a JSON object")
            rname = clean_single_line(entry.get("reviewer"), "reviewer")
            rfam = normalize_family(entry.get("family"), allow_unknown=True) if "family" in entry else normalize_family(rname, allow_unknown=True)
            findings = entry.get("findings")
            if not isinstance(findings, list):
                raise Refusal(f"reviewer {rname!r} findings must be a list")
            reviewer_models.append(rname)
            reviewer_families.append(rfam)
            for raw_f in findings:
                raw_findings.append(parse_finding(raw_f, rname))

    if not target:
        raise Refusal("missing --target")
    if not reviewer_models:
        raise Refusal("at least one reviewer payload is required")

    if author_family == "unknown" or (author_family and any(fam == author_family for fam in reviewer_families)):
        same_family = True
    models = sorted(set(reviewer_models))
    label = SAME_FAMILY_LABEL if same_family else None

    raw_findings.sort(
        key=lambda f: (
            f["file"],
            f["start_line"],
            f["end_line"],
            f["severity_rank"],
            f["canonical_claim"],
            f["reviewer"],
            f["why"],
            f["repro"] or "",
        )
    )

    clusters = []
    for item in raw_findings:
        matched_cluster = None
        for cluster in clusters:
            if cluster["file"] != item["file"]:
                continue
            if not (item["start_line"] <= cluster["end_line"] + line_tolerance and cluster["start_line"] <= item["end_line"] + line_tolerance):
                continue
            if any(claims_match(member, item) for member in cluster["members"]):
                matched_cluster = cluster
                break
        if matched_cluster is None:
            clusters.append({
                "file": item["file"],
                "start_line": item["start_line"],
                "end_line": item["end_line"],
                "members": [item],
            })
        else:
            matched_cluster["start_line"] = min(matched_cluster["start_line"], item["start_line"])
            matched_cluster["end_line"] = max(matched_cluster["end_line"], item["end_line"])
            matched_cluster["members"].append(item)

    merged = []
    duplicates_merged = 0
    for cluster in clusters:
        members = sorted(
            cluster["members"],
            key=lambda m: (m["severity_rank"], -len(m["claim"]), m["claim"], m["reviewer"], m["why"]),
        )
        top = members[0]
        seen_why = set()
        why_parts = []
        for m in members:
            norm_w = m["why"].lower()
            if norm_w not in seen_why:
                seen_why.add(norm_w)
                why_parts.append(m["why"])
        repros = [m["repro"] for m in members if m["repro"]]
        start_line, end_line = cluster["start_line"], cluster["end_line"]
        location = f"{cluster['file']}:{start_line}" if start_line == end_line else f"{cluster['file']}:{start_line}-{end_line}"
        dups = len(members) - 1
        duplicates_merged += dups
        merged.append({
            "severity": top["severity"],
            "file": cluster["file"],
            "start_line": start_line,
            "end_line": end_line,
            "location": location,
            "claim": top["claim"],
            "why": " ".join(why_parts),
            "repro": repros[0] if repros else None,
            "reviewers": sorted({m["reviewer"] for m in members}),
            "duplicate_count": dups,
            "_sort": (SEVERITY_RANK[top["severity"]], cluster["file"], start_line, end_line, canonical_claim(top["claim"])),
        })

    merged.sort(key=lambda item: item["_sort"])
    for item in merged:
        del item["_sort"]

    by_severity = {}
    for sev in SEVERITY_ORDER:
        cnt = sum(1 for f in merged if f["severity"] == sev)
        if cnt:
            by_severity[sev] = cnt

    total = len(merged)
    noun = "finding" if total == 1 else "findings"
    dup_noun = "duplicate" if duplicates_merged == 1 else "duplicates"
    if by_severity:
        sev_text = ", ".join(f"{cnt} {sev}" for sev, cnt in by_severity.items())
        counts_text = f"{total} {noun} ({sev_text}; {duplicates_merged} {dup_noun} merged)"
    else:
        counts_text = f"0 findings ({duplicates_merged} {dup_noun} merged)"

    models_text = ", ".join(models) if models else "none"
    what_text = f"{target} ({SAME_FAMILY_LABEL})" if same_family else target
    receipt = f"wiz-review: {what_text} · {counts_text} · {models_text}"

    lines = [f"## Wiz Review: {target}"]
    if same_family:
        lines.append("")
        lines.append(f"**{SAME_FAMILY_LABEL}** — only one model family was available; findings are not cross-model.")
    lines.append("")
    lines.append(f"Reviewers: {models_text}")
    lines.append("")
    if not merged:
        lines.append("No findings.")
    else:
        for f in merged:
            rev_list = ", ".join(f["reviewers"])
            lines.append(f"- **[{f['severity']}]** `{f['location']}` — {f['claim']} (reviewers: {rev_list})")
            lines.append(f"  - Why: {f['why']}")
            if f["repro"]:
                lines.extend(render_repro_lines(f["repro"]))
    lines.append("")
    lines.append(receipt)
    markdown = "\n".join(lines) + "\n"
    report_digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

    return {
        "schema": "openwiz.wiz-review.v1",
        "target": target,
        "same_family": same_family,
        "label": label,
        "models": models,
        "summary": {
            "total": total,
            "by_severity": by_severity,
            "duplicates_merged": duplicates_merged,
        },
        "findings": merged,
        "markdown": markdown,
        "report_digest": report_digest,
        "receipt": receipt,
    }


def filter_files(raw_lines):
    kept = []
    excluded = []
    seen = set()
    for raw in raw_lines:
        if not isinstance(raw, str):
            raise Refusal("file list entry must be a string")
        stripped = raw.strip()
        if not stripped:
            continue
        norm = normalize_rel_path(stripped)
        if norm in seen:
            continue
        seen.add(norm)
        if path_segments_are_secret(norm):
            excluded.append(norm)
        else:
            kept.append(norm)
    return {"files": kept, "excluded_secrets": excluded}


def validate_repo(repo):
    if not isinstance(repo, str) or not SAFE_REPO_RE.fullmatch(repo) or ".." in repo or repo.startswith("-"):
        raise Refusal(f"invalid --repo: {repo!r}")
    return repo


def validate_pr_number(raw_pr):
    if not isinstance(raw_pr, str) or not POS_INT_RE.fullmatch(raw_pr):
        raise Refusal(f"invalid --pr: {raw_pr!r}")
    return int(raw_pr)


def extract_target_destination(target):
    repos = set()
    prs = set()
    for m in TARGET_URL_RE.finditer(target):
        repos.add(m.group(1))
        prs.add(int(m.group(2)))
    for m in TARGET_REPO_PR_RE.finditer(target):
        repos.add(m.group(1))
        prs.add(int(m.group(2)))
    for m in TARGET_PR_WORD_RE.finditer(target):
        prs.add(int(m.group(1)))
    m_hash = TARGET_HASH_RE.match(target.strip())
    if m_hash:
        prs.add(int(m_hash.group(1)))
    if len(repos) > 1 or len(prs) > 1:
        raise Refusal(f"ambiguous report target destination: {target!r}")
    return (next(iter(repos), None), next(iter(prs), None))


def compute_preview_digest(repo, pr_num, markdown):
    payload = json.dumps(
        {
            "schema": "openwiz.wiz-review-post.v1",
            "repo": repo,
            "pr": pr_num,
            "markdown": markdown,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def run_post_gate(report, repo_raw, pr_raw, confirm, digest_arg, body_out, report_source=None):
    if not isinstance(report, dict) or report.get("schema") != "openwiz.wiz-review.v1":
        raise Refusal("invalid wiz-review report schema")
    target = report.get("target")
    markdown = report.get("markdown")
    receipt = report.get("receipt")
    stored_digest = report.get("report_digest")
    same_family = report.get("same_family")
    if not isinstance(target, str) or not target.strip():
        raise Refusal("report missing target")
    if not isinstance(same_family, bool):
        raise Refusal("report same_family must be a boolean")
    if not isinstance(markdown, str) or not markdown.strip() or not isinstance(receipt, str) or not receipt.strip():
        raise Refusal("report missing markdown or receipt")
    md_lines = markdown.splitlines()
    if md_lines[0] != f"## Wiz Review: {target}":
        raise Refusal("report markdown header target mismatch")
    if md_lines[-1] != receipt:
        raise Refusal("report markdown receipt line mismatch")
    actual_digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    if stored_digest != actual_digest:
        raise Refusal("report digest mismatch; report appears corrupted or modified")

    repo = validate_repo(repo_raw)
    pr_num = validate_pr_number(pr_raw)
    target_repo, target_pr = extract_target_destination(target)
    if target_repo is not None and target_repo.lower() != repo.lower():
        raise Refusal(f"report target repo {target_repo} does not match --repo {repo}")
    if target_pr is not None and target_pr != pr_num:
        raise Refusal(f"report target PR #{target_pr} does not match --pr {pr_num}")

    preview_digest = compute_preview_digest(repo, pr_num, markdown)

    if confirm is None:
        return 0, {
            "allowed": False,
            "outcome": "preview",
            "repo": repo,
            "pr": pr_num,
            "same_family": same_family,
            "label": report.get("label"),
            "preview_digest": preview_digest,
            "report_digest": actual_digest,
            "comment_body": markdown,
            "command": None,
            "receipt": receipt,
        }

    if confirm != "yes":
        return 3, {
            "allowed": False,
            "outcome": "refused",
            "reason": "exact 'yes' required to post PR comment",
            "repo": repo,
            "pr": pr_num,
            "preview_digest": preview_digest,
            "report_digest": actual_digest,
            "command": None,
            "receipt": receipt,
        }

    if not isinstance(digest_arg, str) or not DIGEST_RE.fullmatch(digest_arg) or digest_arg != preview_digest:
        return 3, {
            "allowed": False,
            "outcome": "reconfirm",
            "reason": "preview digest missing or changed for this destination; preview again before confirming",
            "repo": repo,
            "pr": pr_num,
            "preview_digest": preview_digest,
            "report_digest": actual_digest,
            "command": None,
            "receipt": receipt,
        }

    if not body_out:
        raise Refusal("--body-out is required when posting is confirmed")

    refuse_io_collision([report_source], body_out, "report", "body-out")
    exclusive_write_text(body_out, markdown, "body-out")
    return 0, {
        "allowed": True,
        "outcome": "approved",
        "repo": repo,
        "pr": pr_num,
        "preview_digest": preview_digest,
        "report_digest": actual_digest,
        "body_file": body_out,
        "command": ["gh", "pr", "comment", str(pr_num), "--repo", repo, "--body-file", body_out],
        "receipt": receipt,
    }


def build_parser():
    parser = argparse.ArgumentParser(prog="merge_findings.py")
    sub = parser.add_subparsers(dest="command", required=True)

    sel = sub.add_parser("select-reviewers")
    sel.add_argument("--author-family", required=True)
    sel.add_argument("--models")
    sel.add_argument("--cli", action="append", default=[])
    sel.add_argument("--path", default=None)

    flt = sub.add_parser("filter-files")
    flt.add_argument("--input", required=True)
    flt.add_argument("--format", choices=("lines", "json"), default="lines")

    mrg = sub.add_parser("merge")
    mrg.add_argument("--target")
    mrg.add_argument("--input", action="append", required=True)
    mrg.add_argument("--author-family")
    mrg.add_argument("--same-family", action="store_true")
    mrg.add_argument("--line-tolerance", type=int, default=2)
    mrg.add_argument("--format", choices=("json", "markdown"), default="json")
    mrg.add_argument("--output")

    pg = sub.add_parser("post-gate")
    pg.add_argument("--report", required=True)
    pg.add_argument("--repo", required=True)
    pg.add_argument("--pr", required=True)
    pg.add_argument("--confirm", default=None)
    pg.add_argument("--digest", default=None)
    pg.add_argument("--body-out", default=None)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    stdin_cache = {"used": False}
    try:
        if args.command == "select-reviewers":
            models_data = None
            if args.models is not None:
                raw = read_text_source(args.models, "models", stdin_cache)
                models_data = parse_json_strict(raw, "models")
            path_value = os.environ.get("PATH", "") if args.path is None else args.path
            result = select_reviewers(args.author_family, models_data, path_value, args.cli)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if args.command == "filter-files":
            raw = read_text_source(args.input, "input", stdin_cache)
            if args.format == "json":
                items = parse_json_strict(raw, "input")
                if not isinstance(items, list):
                    raise Refusal("JSON file list must be an array")
            else:
                items = raw.splitlines()
            print(json.dumps(filter_files(items), indent=2, ensure_ascii=False))
            return 0

        if args.command == "merge":
            if args.output:
                refuse_secret_fs_path(args.output, "output")
                refuse_io_collision(args.input, args.output, "input", "output")
            payloads = []
            for src in args.input:
                raw = read_text_source(src, "input", stdin_cache)
                payloads.append(parse_json_strict(raw, f"input {src}"))
            result = merge_findings(
                payloads,
                target_arg=args.target,
                author_family_arg=args.author_family,
                force_same_family=args.same_family,
                line_tolerance=args.line_tolerance,
            )
            rendered = result["markdown"] if args.format == "markdown" else json.dumps(result, indent=2, ensure_ascii=False) + "\n"
            if args.output:
                refuse_io_collision(args.input, args.output, "input", "output")
                atomic_write_text(args.output, rendered, "output")
            sys.stdout.write(rendered)
            return 0

        if args.command == "post-gate":
            raw = read_text_source(args.report, "report", stdin_cache)
            report = parse_json_strict(raw, "report")
            code, payload = run_post_gate(
                report,
                repo_raw=args.repo,
                pr_raw=args.pr,
                confirm=args.confirm,
                digest_arg=args.digest,
                body_out=args.body_out,
                report_source=args.report,
            )
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return code
    except Refusal as err:
        print(f"wiz-review: {err}", file=sys.stderr)
        return err.code
    return 2


if __name__ == "__main__":
    sys.exit(main())

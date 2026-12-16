import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

SHA = re.compile(r"[0-9a-f]{40}")
VERDICT = re.compile(r"VERDICT: (APPROVE|CHANGES) at ([0-9a-f]{40})")
VERDICT_LINE = re.compile(
    r"^ {0,3}(?:[-*] +)?(?:\*\*|`)?VERDICT:(?:\*\*)? +(APPROVE|CHANGES)(?:\*\*)? +at +`?([0-9a-f]{7,40})`?(?:\*\*|`)?\s*$",
    re.I,
)
FINDING = re.compile(r"- \*\*(R[1-9][0-9]*) \[([a-z-]+)\]\*\* (.*)")
NEW = re.compile(r"`[^`\s]+:[1-9][0-9]*` \((?:Standards|Spec|Sweep)\) \S")
STATUSES = ("resolved at ", "withdrawn: ", "still open after the ", "disputed, kept: ", "Polish issue: #",
            "Pre-existing issue: #")
BLOCKER_STATUSES = ("resolved at ", "withdrawn: ", "still open after the ", "disputed, kept: ")
POLISH_STATUSES = ("Polish issue: #", "withdrawn: ")
OPEN = ("still open after the ", "disputed, kept: ")
USER = re.compile(r"User path: \S.*")
CLASS = re.compile(r"Class: (.*)")
CLASS_WORD = re.compile(r"input|error-path|guard|output|state|files|process|credential|other: [a-z]+(?:-[a-z]+)*")
GUARD_LINE = re.compile(r"^[ \t]*Class:[ \t]*guard[ \t]*$", re.M | re.I)
RISK = re.compile(r"Risk: (?:security|privacy|data loss): \S.*")
POLISH = re.compile(r"Polish issue: #[1-9][0-9]*\.?$")
PRE = re.compile(r"Pre-existing issue: #[1-9][0-9]*\.?$")
LATE = re.compile(r"Late: \S.*")
HELD = re.compile(r"[0-9]+ findings on unchanged code held back as pre-existing\.")
LOGGED = re.compile(r".*\bLogged as follow-up #[1-9][0-9]*\.$")
MARK = re.compile(r"- \*\*Ruling ([1-9][0-9]*)\*\* (?:upheld|overturned as (R[1-9][0-9]*)): \S.*")
IDS = r"R[1-9][0-9]*(?:(?:, R[1-9][0-9]*)* and R[1-9][0-9]*)?"
NEXT = {"builder": rf"Next: the builder fixes or disputes ({IDS}) once, then one re-check\.",
        "fresh": rf"Next: a fresh, stronger builder fixes ({IDS}) once, then one final check\.",
        "park": rf"Next: park ({IDS}) as a decision for Jake\.",
        "merge": r"Next: none open\. It merges by the project's merge rules\."}
ROUNDS = {"full": ("Full review by ", ("builder", "merge"), "the builder line or none open"),
          "re-check": ("Re-check of ", ("fresh", "merge"), "the fresh line or none open"),
          "final": ("Final check of ", ("park", "merge"), "the park line or none open"),
          "log-and-merge": ("Final check of ", ("merge",), "none open")}
DECISION = re.compile(rf"\*\*Orchestrator decision:\*\* (fix once more|log and merge): ({IDS}) at ([0-9a-f]{{40}})\."
                      r"(?: Polish issues: (#[1-9][0-9]*(?:, #[1-9][0-9]*)*)\.)? Why: \S.*", re.S)
ADDITIONAL = re.compile(r"\*\*Additional\b[^*\n]*? check: `([^`]+)`")
CLOSES = re.compile(r"(?im)^\s*(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+((?:[\w.-]+/[\w.-]+)?#[1-9][0-9]*)\b")
TICKET = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9])*/[A-Za-z0-9._-]+#[1-9][0-9]*")
PART_OF = re.compile(rf"^[ \t]*Part of[ \t]+({TICKET.pattern})[ \t]*$")
EXPLICIT_REF = re.compile(rf"^[ \t]*(?:Refs|Part of)[ \t]+({TICKET.pattern})[ \t]*$")
LOGIN = r"`[A-Za-z0-9](?:-?[A-Za-z0-9])*(?:\[bot\])?`"
AUTHORS_CELL = re.compile(rf"\s*{LOGIN}(?:\s*,\s*{LOGIN})*\s*")
FACT_FIELD = re.compile(r"(?:[-*+] +)?(\*\*[A-Za-z][A-Za-z /-]*:\*\*|[A-Za-z][A-Za-z /-]*:)[ \t]*(.*)")
TEST_RULE = re.compile(r"\b(?:catches|no new test): \S")
SELF_CHECK = re.compile(r"(?i) {0,3}##[ \t]+self-check[ \t]*")
SECTION_END = re.compile(r" {0,3}#{1,2}(?:[ \t]|$)")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
PROBES = ("undo", "error", "guard", "privacy", "data", "consumer")
PROBE_LABEL = re.compile(r"\s*(?:[-*+]\s+)?(?:\*\*)?([^:`*]+?)(?:\*\*)?:(?:\*\*)?\s*")
COMMAND = re.compile(r"`([ \t]*[^\s`][^`]*)`.*?\bprinted\b[^A-Za-z0-9`]*[A-Za-z0-9`]")
NOT_APPLICABLE = re.compile(r"n/a:[^A-Za-z0-9]*[A-Za-z0-9]", re.I)
METADATA = re.compile(r"(?:^|[\s/'\"])(?:\.changeset/|changesets\.py\b|comment-check\b|context_budget\.py\b)")
SHELL_QUOTED = r"""(?:\\.|'[^']*'|"(?:\\.|[^"\\])*")"""
UNDO_STEP = re.compile(rf"""(?:{SHELL_QUOTED}|[^"'\\;&|])+""")
GIT_VALUE = rf"""(?:{SHELL_QUOTED}|[^"'\\\s;&|])+"""
GIT_GLOBAL = (rf"(?:-[Cc]\s+{GIT_VALUE}|--(?:git-dir|work-tree|namespace|config-env)(?:=|\s+){GIT_VALUE}"
              rf"|--exec-path={GIT_VALUE}|-[pP]|--(?:bare|no-pager|paginate|no-replace-objects|no-optional-locks"
              r"|no-lazy-fetch|no-advice|(?:literal|glob|noglob|icase)-pathspecs))")
UNDO_SETUP = re.compile(rf"(?:git\s+(?:{GIT_GLOBAL}\s+)*(?:restore|checkout|revert|switch|worktree|reset|apply)"
                        r"|cd)(?:\s|$)")
NON_CODE = re.compile(r"(?:^|/)(?:\.changeset/|tests?/|test[-_][^/]*$|test\.[^/]+$|[^/]+\.test\.[^/]+$|"
                      r"[^/]+_test\.[^/]+$|[^/]+\.(?:md|mdx|rst|txt)$)")
PRIVATE = re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{8,}|\bthr_[A-Za-z0-9]{4,}|(?i:\bbearer\s+[A-Za-z0-9._-]{8,})")
FAMILY_TRAILER = re.compile(r"^(?:Built-by|Fixed-by):[ \t]+(\S.*)$", re.I)
MODEL_FAMILY = re.compile(
    r"\b(?:claude|anthropic|opus|sonnet|fable|haiku|codex|openai|gpt|sol"
    r"|gemini|google|neon|antigravity|grok|xai|deepseek|qwen|kimi|glm|llama|mistral)\b",
    re.I,
)


class Refusal(Exception):
    pass


class Stop(Exception):
    pass


def gh(*args, data=None):
    try:
        out = subprocess.run(["gh", "api", *args], input=data, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 1, None
    try:
        return out.returncode, json.loads(out.stdout) if out.stdout.strip() else None
    except json.JSONDecodeError:
        return 1, None


def get(url):
    code, value = gh(url)
    if code or value is None:
        raise Refusal(f"cannot read {url.split('?')[0]}")
    return value


def pages(url):
    code, value = gh("--paginate", "--slurp", url)
    if code or not isinstance(value, list):
        raise Refusal(f"cannot read {url.split('?')[0]}")
    return [item for page in value for item in page]


def setting(repo, ref, path):
    data = get(f"repos/{repo}/contents/{path}?ref={quote(ref, safe='')}")
    return base64.b64decode(data["content"]).decode()


def section(text, heading):
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.strip() == heading
        elif inside:
            lines.append(line)
    return lines


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else []


def record_authors(fleet):
    heading, rows = None, []
    for line in fleet.splitlines():
        if line.startswith("## "):
            heading = line.strip()
        elif heading == "## GitHub identity" and re.match(r"\| *Record authors *\|", line):
            rows.append(line)
    row = rows[0].split("|") if len(rows) == 1 else []
    if not (len(row) == 4 and not row[3].strip() and AUTHORS_CELL.fullmatch(row[2])):
        raise Refusal("docs/agents/fleet.md has no single valid record authors row; trust nobody and ask on the ticket")
    return {x.lower() for x in re.findall(r"`([^`]*)`", row[2])}


def required_checks(fleet):
    lines = section(fleet, "## CI checks")
    names = [m[1] for line in lines if (row := cells(line)) and (m := re.fullmatch(r"`([^`]+)`", row[0]))]
    names += [n for n in ADDITIONAL.findall("\n".join(lines)) if n not in names]
    if not names:
        raise Refusal("docs/agents/fleet.md's ## CI checks names no required check")
    return names


def ids_text(ids):
    ids = list(ids)
    return "none" if not ids else ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1]


def parse(text):
    lines = text.replace("\r\n", "\n").split("\n")
    paras = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
    verdict = VERDICT.fullmatch(lines[0].strip()) if lines else None
    findings = []
    for i, raw in enumerate(lines):
        m = FINDING.fullmatch(raw.strip())
        if not m:
            continue
        more = []
        for line in lines[i + 1:]:
            if not line.strip() or not line[:1].isspace():
                break
            more.append(line.strip())
        rest = m[3]
        findings.append({"id": m[1], "grade": m[2], "new": bool(NEW.match(rest)), "text": rest,
                         "status": next((s for s in STATUSES if rest.startswith(s)), None),
                         "user": any(USER.fullmatch(x) for x in more), "risk": any(RISK.fullmatch(x) for x in more),
                         "polish": bool(POLISH.search(rest)), "pre": bool(PRE.search(rest)),
                         "late": any(LATE.fullmatch(x) for x in more), "logged": bool(LOGGED.fullmatch(rest)),
                         "classes": [c[1] for x in more if (c := CLASS.fullmatch(x))]})
    nxt = paras[-1] if paras and paras[-1].startswith("Next:") else None
    state = next((s for s, p in NEXT.items() if nxt and re.fullmatch(p, nxt)), None)
    named = re.findall(r"R[1-9][0-9]*", nxt or "") if state != "merge" else []
    return {"verdict": verdict[1] if verdict else None, "head": verdict[2] if verdict else None,
            "paras": paras, "findings": findings, "state": state, "named": named,
            "marks": [(int(m[1]), m[2]) for x in lines if (m := MARK.fullmatch(x.strip()))],
            "no_rulings": any(x.strip() == "Rulings: none." for x in lines),
            "none": any(x.strip() == "No findings." for x in lines)}


def open_blockers(report):
    return [f["id"] for f in report["findings"] if f["grade"] == "blocking" and not f["logged"]
            and (f["new"] or f["status"] is None or (f["status"] or "").startswith(OPEN))]


def rulings_lines(text):
    lines = description_section(text, "## Rulings")
    return None if lines is None else [line.strip() for line in lines]


def description_rulings(text):
    return [int(m[1]) for line in rulings_lines(text) or [] if (m := re.match(r"([1-9][0-9]*)\. ", line))]


def check(text, description, mode, head, earlier, decision=None, changed=None, counts=None, untouched=None,
          first=None):
    r, problems, late = parse(text), [], []
    if r["verdict"] is None:
        problems.append("the first line is VERDICT: APPROVE or CHANGES at the 40-character head")
    elif r["head"] != head:
        problems.append(f"VERDICT names {r['head']}, not the pinned head {head}")
    start, allowed, wording = ROUNDS[mode]
    second = r["paras"][1] if len(r["paras"]) > 1 else ""
    if not second.startswith(start):
        problems.append(f"the second paragraph starts {start.strip()}")
    elif "CI green on this commit: " not in second:
        problems.append("the second paragraph says CI green on this commit: <the required checks>")
    if not any(p.startswith("Intent: ") for p in r["paras"]):
        problems.append("no Intent: paragraph")
    ids = [f["id"] for f in r["findings"]]
    if not ids and not r["none"]:
        problems.append("no findings and no No findings. line")
    if ids != [f"R{n}" for n in range(1, len(ids) + 1)]:
        problems.append("ids run R1, R2, ... with no gap or repeat")
    before = {f["id"]: f for f in earlier["findings"]} if earlier else {}
    logged_ids = set(decision["ids"]) if decision and decision["kind"] == "log and merge" else set()
    problems += [f"{i}: a re-check gives every earlier id its status"
                 for i in sorted(set(before) - set(ids), key=lambda x: int(x[1:]))]
    for f in r["findings"]:
        i, blocking = f["id"], f["grade"] == "blocking"
        if f["grade"] not in ("blocking", "polish", "pre-existing"):
            problems.append(f"{i}: the grade is blocking, polish or pre-existing")
        elif i in before and f["new"]:
            problems.append(f"{i}: an earlier id takes a status, not a new finding")
        elif i in before and not (f["status"] or f["logged"]):
            problems.append(f"{i}: an earlier id takes one status from the table")
        elif i not in before and not f["new"]:
            problems.append(f"{i}: a new finding names `file:line` and its check (Standards, Spec or Sweep)")
        elif f["new"] and blocking and not (f["user"] or f["risk"]):
            problems.append(f"{i}: a new blocking finding needs its User path: or Risk: line")
        elif f["new"] and f["grade"] == "polish" and not f["polish"]:
            problems.append(f"{i}: a new polish finding ends with Polish issue: #<n>")
        elif f["new"] and f["grade"] == "pre-existing" and not f["pre"]:
            problems.append(f"{i}: a new pre-existing finding ends with Pre-existing issue: #<n>")
        if f["new"] and f["risk"] and not blocking:
            problems.append(f"{i}: a finding with a Risk: line is graded blocking")
        words, kept = f["classes"], (before.get(i) or {}).get("classes", [])
        if blocking and not words:
            problems.append(f"{i}: a blocker names its class: one Class: line from references/verdict.md")
        elif blocking and len(words) > 1:
            problems.append(f"{i}: a blocker carries exactly one Class: line")
        elif blocking and not CLASS_WORD.fullmatch(words[0]):
            problems.append(f"{i}: Class: {words[0]} is not a word from references/verdict.md; "
                            "use Class: other: <word> when none fits")
        elif blocking and len(kept) == 1 and before[i]["grade"] == "blocking" and words != kept:
            problems.append(f"{i}: keeps its earlier class, {kept[0]}")
        where = re.match(r"`([^`\s]+):([1-9][0-9]*)`", f["text"]) if f["new"] and i not in before else None
        spot = where and untouched and untouched(where[1], int(where[2]))
        if spot:
            late.append(f)
            if not (f["grade"] == "pre-existing" or (blocking and f["risk"])):
                problems.append(f"{i}: `{spot}` is unchanged since {first[:7]}; a re-check raises a "
                                "new finding there only as a Risk: security, privacy or data-loss blocker")
            elif not f["late"]:
                problems.append(f"{i}: a new finding on code unchanged since {first[:7]} needs its Late: line")
        elif where and (f["late"] or f["grade"] == "pre-existing"):
            problems.append(f"{i}: Late: and [pre-existing] are only for a re-check's new finding on unchanged code")
        elif where and changed is not None and where[1] not in changed and not (blocking and f["risk"]):
            problems.append(f"{i}: `{where[1]}` is unchanged since {earlier['head'][:7]}; a re-check raises a new "
                            "finding there only as a Risk: security, privacy or data-loss blocker")
        old = before.get(i)
        if i in logged_ids:
            if not (f["grade"] == "polish" and f["status"] == "Polish issue: #"
                    and re.search(r"#[1-9][0-9]*", f["text"])[0] in decision["polish"]):
                problems.append(f"{i}: the decision grades it polish with Polish issue: {' or '.join(decision['polish'])}")
            continue
        if old and f["grade"] != old["grade"] and f["grade"] in ("blocking", "polish", "pre-existing"):
            problems.append(f"{i}: keeps its earlier grade, {old['grade']}")
        elif old and f["grade"] == "pre-existing" and f["status"] != "Pre-existing issue: #":
            problems.append(f"{i}: a pre-existing finding's status is Pre-existing issue: #<n>")
        elif old and blocking and f["status"] and f["status"] not in BLOCKER_STATUSES:
            problems.append(f"{i}: a blocker's status is resolved, withdrawn, still open, disputed or logged")
        elif old and f["grade"] == "polish" and f["status"] and f["status"] not in POLISH_STATUSES:
            problems.append(f"{i}: a polish finding's status is Polish issue: #<n> or withdrawn")
        if old and old["risk"] and f["user"] and not f["risk"]:
            problems.append(f"{i}: keeps its Risk: line")
        if f["logged"] and (f["risk"] or not blocking):
            problems.append(f"{i}: a Risk: blocker is never logged" if f["risk"] else f"{i}: only a blocker is logged")
        elif f["logged"] and "guard" in f["classes"]:
            problems.append(f"{i}: a Class: guard blocker is never logged; it goes to the fresh round like a Risk: blocker")
        elif blocking and not f["new"] and (f["logged"] or (f["status"] or "").startswith(OPEN)) \
                and not (f["user"] or f["risk"]):
            problems.append(f"{i}: an open or logged blocker restates its User path: or Risk: line")
    held = sum(f["grade"] == "pre-existing" for f in late)
    line = f"{held} findings on unchanged code held back as pre-existing."
    shown = [p for p in r["paras"] if HELD.fullmatch(p)]
    if (held or shown) and shown != [line]:
        problems.append(f"the report says `{line}`")
    if counts is not None:
        counts.update(late=len(late), held=held)
    opened = open_blockers(r)
    risky = {f["id"] for f in r["findings"] if f["risk"] or "guard" in f["classes"]}
    if mode != "full":
        problems += [f"{i}: only a Risk: blocker goes to the fresh round; log a User path: blocker"
                     for i in opened if i not in risky]
    if r["verdict"] and (r["verdict"] == "CHANGES") != bool(opened):
        problems.append("VERDICT is CHANGES exactly while a blocker is open")
    if r["state"] is None:
        problems.append("the last paragraph is one of the four Next: lines")
    elif r["state"] not in allowed:
        problems.append(f"a {'full review' if mode == 'full' else mode.replace('final', 'final check')}'s "
                        f"Next: is {wording}")
    elif set(r["named"]) != set(opened):
        problems.append(f"Next: names {ids_text(r['named'])}, but the open blockers are {ids_text(opened)}")
    listed, marked = description_rulings(description), [n for n, _ in r["marks"]]
    problems += [f"Ruling {n}: listed in the description but not marked" for n in listed if n not in marked]
    problems += [f"Ruling {n}: marked but not listed in the description" for n in sorted(set(marked) - set(listed))]
    problems += [f"Ruling {n}: marked twice" for n in sorted({n for n in marked if marked.count(n) > 1})]
    problems += [f"Ruling {n}: overturned as {i}, which is not a finding" for n, i in r["marks"] if i and i not in ids]
    named = [i for _, i in r["marks"] if i]
    problems += [f"{i}: named by two overturned rulings" for i in sorted({i for i in named if named.count(i) > 1})]
    if r["no_rulings"] and marked:
        problems.append("Rulings: none. stands beside a ruling mark")
    if not listed and not r["no_rulings"]:
        problems.append("with no rulings listed, the report says Rulings: none.")
    disproved = [x.strip() for x in text.replace("\r\n", "\n").split("\n") if x.strip().startswith("Disproved:")]
    checked = next((n for n, p in enumerate(r["paras"]) if p.startswith("Checked:")), None)
    if not disproved:
        problems.append("no Disproved: line; write Disproved: <n> candidate findings dropped. before Checked:")
    elif len(disproved) > 1:
        problems.append(f"{len(disproved)} Disproved: lines; write exactly one")
    elif not re.fullmatch(r"Disproved: (?:0|[1-9][0-9]*) candidate findings dropped\.", disproved[0]):
        problems.append("the Disproved: line reads Disproved: <n> candidate findings dropped.")
    elif disproved[0] not in r["paras"] or checked is None or r["paras"].index(disproved[0]) > checked:
        problems.append("the Disproved: line is its own paragraph before Checked:")
    if PRIVATE.search(text):
        problems.append("private material: a token or thread id")
    return problems


def authored(comment, authors):
    return ((comment.get("user") or {}).get("login") or "").lower() in authors


def same(comment, text):
    return (comment.get("body") or "").replace("\r\n", "\n").strip() == text.strip()


def unfenced_matches(pattern, text):
    return [m[1] for _, line in unfenced(text) if (m := pattern.fullmatch(line))]


def pull_snapshot(repo, number, assigned, ticket):
    if ticket is not None and not TICKET.fullmatch(ticket):
        raise Refusal(f"--ticket must be OWNER/NAME#N, not {ticket!r}")
    pr = get(f"repos/{repo}/pulls/{number}")
    head = pr["head"]["sha"]
    if pr.get("state") != "open":
        raise Stop(f"stop: {'merged' if pr.get('merged') else 'closed'}; archive your own thread")
    if pr.get("draft"):
        raise Stop("stop: draft")
    body = (pr.get("body") or "").replace("\r\n", "\n")
    if ticket is not None:
        if ticket not in unfenced_matches(EXPLICIT_REF, body):
            raise Stop(f"stop: no Refs {ticket} line names the assigned ticket")
    elif closes := CLOSES.search(body):
        ticket = closes[1] if not closes[1].startswith("#") else repo + closes[1]
    elif parts := list(dict.fromkeys(unfenced_matches(PART_OF, body))):
        if len(parts) > 1:
            raise Stop(f"stop: multiple Part of lines name different tickets ({', '.join(parts)})")
        ticket = parts[0]
    else:
        raise Stop("stop: no Closes line names a ticket")
    if head != assigned:
        raise Stop(f"stop: the head is {head}, not the assigned {assigned}")
    return pr, ticket


def check_runs(repo, head):
    url = f"repos/{repo}/commits/{head}/check-runs?per_page=100"
    code, value = gh("--paginate", "--slurp", url)
    if code or not isinstance(value, list) or not value or not all(
        isinstance(page, dict) and isinstance(page.get("check_runs"), list) for page in value
    ):
        raise Refusal(f"cannot read {url.split('?')[0]}")
    return [run for page in value for run in page["check_runs"]]


def require_green(repo, head, names):
    runs = check_runs(repo, head)
    statuses = None
    bad = []
    for name in names:
        mine = [x for x in runs if x.get("name") == name]
        latest = max(mine, key=lambda x: (x.get("started_at") or "", x.get("id") or 0), default=None)
        if latest:
            if (latest.get("status"), latest.get("conclusion")) != ("completed", "success"):
                bad.append(name)
            continue
        if statuses is None:
            statuses = pages(f"repos/{repo}/commits/{head}/statuses?per_page=100")
        mine_s = [x for x in statuses if x.get("context") == name]
        latest_s = max(mine_s, key=lambda x: (x.get("updated_at") or x.get("created_at") or "", x.get("id") or 0),
                       default=None)
        if not latest_s or latest_s.get("state") != "success":
            bad.append(name)
    if bad:
        raise Stop(f"stop: {', '.join(bad)} is not green at {head}")


def verdict_heads(text):
    return [m[2].lower() for _, line in unfenced(text.replace("\r\n", "\n")) if (m := VERDICT_LINE.fullmatch(line))]


def admit(repo, number, assigned, skip=None, ticket=None):
    pr, ticket = pull_snapshot(repo, number, assigned, ticket)
    head = pr["head"]["sha"]
    fleet = setting(repo, pr["base"]["ref"], "docs/agents/fleet.md")
    authors, names = record_authors(fleet), required_checks(fleet)
    require_green(repo, head, names)
    comments = pages(f"repos/{repo}/issues/{number}/comments?per_page=100")
    records = [c for c in comments if authored(c, authors)]
    reports = [(n, parse(c["body"].replace("\r\n", "\n"))) for n, c in enumerate(records)
               if VERDICT.fullmatch((c.get("body") or "").partition("\n")[0].rstrip())
               and not (skip and same(c, skip))]
    head_lower = head.lower()
    existing_at_head = [n for n, c in enumerate(records)
                        if not (skip and same(c, skip))
                        and any(head_lower.startswith(sha) for sha in verdict_heads(c.get("body") or ""))]
    at, last = reports[-1] if reports else (None, None)
    decision, mode = None, "full"
    if last is not None and last["state"] == "park":
        for c in records[at + 1:]:
            m = DECISION.fullmatch((c.get("body") or "").strip())
            if m and m[3] == last["head"] and set(re.findall(r"R[1-9][0-9]*", m[2])) == set(last["named"]):
                decision = {"kind": m[1], "ids": last["named"], "id": c.get("id"),
                            "polish": re.findall(r"#[1-9][0-9]*", m[4] or "")}
        if decision is None or (decision["kind"] == "log and merge" and not decision["polish"]):
            raise Stop(f"stop: {ids_text(last['named'])} is parked as a decision for Jake")
        if decision["kind"] == "log and merge":
            if head != last["head"]:
                raise Stop(f"stop: the log-and-merge decision is for {last['head']}, not {head}")
            mode = "log-and-merge"
        else:
            mode = "final"
    else:
        if existing_at_head or (last is not None and last["head"] == head):
            raise Stop(f"stop: already reported at {head}")
        if last is not None and last["state"] is None:
            raise Stop("stop: the last report has no Next: line; ask the orchestrator")
        if last is not None:
            mode = "final" if last["state"] == "fresh" else "re-check"
    if mode == "log-and-merge":
        if any(n != at for n in existing_at_head):
            raise Stop(f"stop: already reported at {head}")
    elif existing_at_head or (last is not None and last["head"] == head):
        raise Stop(f"stop: already reported at {head}")
    return {"pr": pr, "head": head, "ticket": ticket, "checks": names, "authors": authors,
            "comments": comments, "last": last, "first": reports[0][1] if reports else None, "mode": mode,
            "decision": decision}


def pin(repo, number, assigned, ticket=None):
    s = admit(repo, number, assigned, ticket=ticket)
    line = f"review {s['mode']} #{number} at {s['head']}; ticket {s['ticket']}; checks {', '.join(s['checks'])}"
    if s["last"] is not None:
        ids = [int(f["id"][1:]) for f in s["last"]["findings"]]
        line += (f"; last read {s['last']['head']}; open {ids_text(open_blockers(s['last']))}; "
                 f"next id R{max(ids, default=0) + 1}")
    return line


def has_commit(sha):
    try:
        return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def changed_since(base, last, head):
    for sha in (base, last, head):
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise Refusal(f"cannot read the pull request's own changes: {sha!r} is not a commit")
        if not has_commit(sha):
            try:
                git("fetch", "--quiet", "--no-tags", "origin", sha)
            except Refusal:
                pass
            if not has_commit(sha):
                raise Refusal(f"cannot read the pull request's own changes: commit {sha} is not in this "
                              "checkout and origin does not give it")

    def names(*spec):
        out = git("diff", "--name-only", "--no-renames", "--ignore-submodules=none", "-z", *spec, "--",
                  what=f"cannot read the pull request's own changes: git diff {' '.join(spec)}")
        return set(filter(None, out.split("\0")))
    return names(last, head) & (names(f"{base}...{last}") | names(f"{base}...{head}"))


def report_problems(path, repo, number, assigned, ticket=None, counts=None):
    text = Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")
    s = admit(repo, number, assigned, skip=text, ticket=ticket)
    changed = untouched = first = None
    if s["mode"] != "full":
        base, first = s["pr"]["base"].get("sha"), s["first"]["head"]
        changed = changed_since(base, s["last"]["head"], s["head"]) if s["mode"] != "log-and-merge" else set()
        untouched = untouched_lines(first, s["head"], changed_since(base, first, s["head"]))
    return text, s, check(text, s["pr"].get("body") or "", s["mode"], s["head"], s["last"], s["decision"], changed,
                          counts, untouched, first)


def untouched_lines(first, head, touched):
    seen = {}

    def edits(path):
        try:
            size = len(git("cat-file", "blob", f"{head}:{path}").splitlines())
            diff = git("--literal-pathspecs", "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", first, head,
                       "--", path, what=f"cannot read the pull request's own changes: git diff {first} {head}")
        except (Refusal, UnicodeDecodeError):
            return None
        spans = [(int(m[1]), int(m[1]) + int(m[2] or 1)) for m in re.finditer(r"(?m)^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff)]
        return size, spans

    def spot(path, line):
        if path not in touched:
            return path
        info = seen[path] = seen[path] if path in seen else edits(path)
        if info is None or line > info[0] or any(a <= line < b for a, b in info[1]):
            return None
        return f"{path}:{line}"
    return spot


def git(*args, what=None):
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        out, why = None, f"git did not run ({type(e).__name__})"
    if out is None or out.returncode:
        why = (out.stderr.strip().splitlines() or [f"exit {out.returncode}"])[-1] if out else why
        raise Refusal(f"{what} failed: {why}" if what else f"cannot read {args[-1]} with git")
    return out.stdout


def unfenced(description):
    fence = None
    for number, line in enumerate(description.split("\n"), 1):
        mark = FENCE.match(line)
        if fence is None and mark:
            fence = mark[1]
        elif fence is None:
            yield number, line
        elif mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not line.strip().strip(fence[0]):
            fence = None


def description_section(description, heading):
    lines = None
    for _, line in unfenced(description):
        if lines is None:
            if line.strip() == heading:
                lines = []
        elif SECTION_END.match(line):
            break
        else:
            lines.append(line)
    return lines


def facts_fields(description):
    fields = {}
    name = None
    for line in description_section(description, "## Facts") or []:
        if field := FACT_FIELD.fullmatch(line):
            name = field[1].strip("*").removesuffix(":")
            fields.setdefault(name, []).append(field[2].strip())
        elif name in ("Test", "Tests") and line.startswith(("  ", "\t")):
            fields[name][-1] += "\n" + line
        elif line.strip():
            name = None
    return fields


def self_check_misses(description, production=False):
    lines, inside, found = [], False, False
    for number, line in unfenced(description):
        if SELF_CHECK.fullmatch(line) and not found:
            inside = found = True
        elif inside and SECTION_END.match(line):
            inside = False
        elif inside and line.strip():
            lines.append((number, line))
    if not found:
        return ["no ## Self-check section with one line per probe"]
    if not lines:
        return ["the ## Self-check section has no probe lines"]
    required = PROBES + (("rulings",) if description_rulings(description) else ())
    concrete = {"rulings"} if "rulings" in required else set()
    if production:
        concrete.update(("undo", "guard"))
    seen, misses = set(), []
    for n, line in lines:
        label = PROBE_LABEL.match(line)
        name = label[1].strip().lower() if label else ""
        probe = next((key for key in PROBES if name.startswith(key)), None)
        if name.startswith("overwrite"):
            probe = "data"
        elif name.startswith("ruling"):
            probe = "rulings"
        seen.add(probe)
        evidence = line[label.end():] if label else ""
        if NOT_APPLICABLE.match(evidence):
            if probe in concrete:
                misses.append(f"the {probe} probe at description line {n} needs a command, not n/a")
        elif not (command := COMMAND.match(evidence)):
            misses.append(f"the ## Self-check line at description line {n} has neither a `command` with what it "
                          "printed nor n/a: <why>")
        elif production and probe == "undo":
            steps = [step.strip() for step in UNDO_STEP.findall(command[1]) if step.strip()]
            if not steps or all(METADATA.search(step) or UNDO_SETUP.match(step) for step in steps):
                misses.append(f"undo at description line {n} must rerun a production proof, not just metadata gates")
    return misses + [f"missing {key} probe in ## Self-check" for key in required if key not in seen]


def family_trailer_misses(base):
    raw = git("--no-replace-objects", "log", "--reverse", "-z",
              "--format=%H%x1f%P%x1f%B", f"{base}..HEAD")
    misses = []
    for record in raw.split("\0"):
        if not record:
            continue
        fields = record.split("\x1f", 2)
        if len(fields) != 3:
            raise Refusal(f"cannot read {base}..HEAD with git")
        sha, parents, message = fields
        if len(parents.split()) >= 2:
            continue
        paragraphs = [part for part in re.split(r"\r?\n[ \t]*\r?\n", message.strip()) if part.strip()]
        trailer_lines = paragraphs[-1].splitlines() if len(paragraphs) >= 2 else []
        values = [m[1].strip() for line in trailer_lines for m in (FAMILY_TRAILER.fullmatch(line.strip()),) if m]
        if not values:
            misses.append(f"commit {sha[:12]} is missing a Built-by: or Fixed-by: model-family trailer")
        elif not any(MODEL_FAMILY.search(v) for v in values):
            misses.append(f"commit {sha[:12]} Built-by:/Fixed-by: trailer names no recognized model family")
    return misses


def self_check(path, base):
    try:
        description = Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        raise Refusal(f"cannot read {path}")
    head = git("rev-parse", "--verify", "HEAD^{commit}").strip()
    diff = git("-c", "core.quotePath=false", "diff", "--unified=0", "--no-color", "--no-ext-diff", f"{base}...HEAD")
    misses, rulings = [], rulings_lines(description)
    has_closes = bool(CLOSES.search(description))
    explicit = list(dict.fromkeys(unfenced_matches(EXPLICIT_REF, description)))
    parts = list(dict.fromkeys(unfenced_matches(PART_OF, description)))
    if not has_closes and not explicit:
        misses.append("no Closes line names the ticket; the review cannot start")
    elif not has_closes and len(parts) > 1:
        misses.append(f"multiple Part of lines name different tickets ({', '.join(parts)})")
    if rulings is None or not (description_rulings(description) or {"none", "`none`"} & set(rulings)):
        misses.append("no ## Rulings section with numbered rulings or exactly none")
    facts = facts_fields(description)
    if facts.get("Head") not in ([head], [f"`{head}`"]):
        misses.append(f"the description does not name the head {head}")
    if not any(TEST_RULE.search(entry) for key in ("Test", "Tests") for entry in facts.get(key, [])):
        misses.append("no `catches: <the bug>` or `no new test: <why>` line")
    paths = git("diff", "--no-renames", "--name-only", "-z", "--no-ext-diff", f"{base}...HEAD")
    production = any(path and not NON_CODE.search(path) for path in paths.split("\0"))
    misses += self_check_misses(description, production)
    leaks = ["the description"] if PRIVATE.search(description) else []
    name, header = None, False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            header = True
        elif header and line.startswith("+++ "):
            name = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            header = False
        elif not header and line.startswith("+") and PRIVATE.search(line) and name not in leaks:
            leaks.append(name)
    misses += [f"private material (a token or thread id) in {x}" for x in leaks]
    misses += family_trailer_misses(base)
    lines = [f"miss: {m}" for m in misses]
    return lines + [f"self-check: {len(misses)} miss{'es' if len(misses) != 1 else ''}" if misses else "self-check: ok"]


def post(path, repo, number, assigned, ticket=None):
    text, s, problems = report_problems(path, repo, number, assigned, ticket)
    mine = [c for c in s["comments"] if authored(c, s["authors"]) and same(c, text)]
    if mine and parse(text)["head"] == assigned:
        return f"already posted {mine[0]['id']}"
    if problems:
        raise Stop("\n".join(problems))
    before = {c.get("id") for c in s["comments"]}
    current, current_ticket = pull_snapshot(repo, number, assigned, ticket)
    if current_ticket != s["ticket"]:
        raise Stop("stop: the ticket changed")
    base_changed = any(current["base"].get(key) != s["pr"]["base"].get(key) for key in ("ref", "sha"))
    if base_changed or current.get("body") != s["pr"].get("body"):
        raise Stop("stop: the base or description changed")
    require_green(repo, assigned, s["checks"])
    code, made = gh("-X", "POST", f"repos/{repo}/issues/{number}/comments", "--input", "-",
                    data=json.dumps({"body": text}))
    if code == 0 and isinstance(made, dict) and made.get("id") is not None:
        back = gh(f"repos/{repo}/issues/comments/{made['id']}")[1]
        found = back if isinstance(back, dict) and same(back, text) else None
    else:
        found = next((c for c in pages(f"repos/{repo}/issues/{number}/comments?per_page=100")
                      if c.get("id") not in before and same(c, text)), None)
    if not found:
        raise Stop("unknown: not found on read-back; read the comments before posting again")
    if not authored(found, s["authors"]):
        raise Stop(f"posted {found['id']} by an account that is not a record author; it will not count")
    return f"posted {found['id']}"


def paced(where, *args):
    spec = importlib.util.spec_from_file_location(
        "launch_fleet_post", Path(__file__).resolve().parents[2] / "launch-fleet" / "scripts" / "post.py")
    post = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(post)
    except (OSError, ImportError):
        raise Refusal("launch-fleet's write pacer (scripts/post.py) cannot be loaded; nothing was filed")
    try:
        return post.write(where, *args)
    except post.Stop as e:
        raise Stop(str(e)) from None


def parse_pr_repo(pr, default_repo):
    text = pr.strip()
    if re.fullmatch(r"#?[1-9][0-9]*", text):
        return default_repo
    m = re.fullmatch(r"([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)#[1-9][0-9]*", text)
    if m:
        return m.group(1)
    m = re.fullmatch(r"https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pull/[1-9][0-9]*(?:[/?#].*)?", text)
    if m:
        return m.group(1)
    raise Refusal("pr must be #N, OWNER/NAME#N or a GitHub pull request URL")


def read_follow_up_visibility(repo):
    code, data = gh(f"repos/{repo}")
    if code == 0 and isinstance(data, dict):
        visibility = data.get("visibility")
        if visibility in ("public", "private", "internal") and data.get("private") is (visibility != "public"):
            return data, visibility
    raise Stop("pr: repository visibility could not be verified")


def follow_up_repo_info(repo, pr_repo):
    if pr_repo.lower() == repo.lower():
        return get(f"repos/{repo}")
    repo_info, ticket_visibility = read_follow_up_visibility(repo)
    _, pr_visibility = read_follow_up_visibility(pr_repo)
    if ticket_visibility == "private" or pr_visibility == "public":
        return repo_info
    if ticket_visibility == "public" and pr_visibility == "private":
        raise Refusal("pr links a private repository on a public ticket")
    raise Refusal("pr links a non-public repository on a public or internal ticket")


def follow_up(a):
    finding = Path(a.finding).read_text(encoding="utf-8").strip()
    if a.class_word is not None and not a.logged:
        raise Refusal("--class is only for a --logged blocker")
    if a.class_word is not None and not CLASS_WORD.fullmatch(a.class_word):
        raise Refusal(f"--class {a.class_word!r} is not a word from references/verdict.md")
    if a.logged and (a.class_word == "guard" or GUARD_LINE.search(finding)):
        raise Refusal("a Class: guard blocker is never logged; "
                      "it stays open for a fresh, stronger builder like a Risk: blocker")
    repo = a.repo
    pr_repo = parse_pr_repo(a.pr, repo)
    repo_info = follow_up_repo_info(repo, pr_repo)
    labels = setting(repo, repo_info["default_branch"], "docs/agents/triage-labels.md")
    found = [row[1].strip("` ") for line in labels.splitlines()
             if len(row := cells(line)) >= 2 and row[0] == "`needs-triage`"]
    if len(found) != 1 or not found[0]:
        raise Refusal("docs/agents/triage-labels.md names no single needs-triage label; the project needs the setup skill")
    if re.search(r"[`$\"]", a.title):
        raise Refusal("keep backticks, $ and double quotes out of the title")
    finding += "" if finding.endswith(".") else "."
    marker = f"Follow-up of #{a.ticket} (spec #{a.spec})"
    head = marker + "\n\n"
    legacy_title = None
    if a.logged:
        if not a.user_path:
            raise Refusal("a logged blocker carries its --user-path")
        title = marker
        legacy_title = f"{a.title} (follow-up for #{a.ticket}, {a.id})"
        body = (head + f"{finding}\nUser path: {a.user_path}\n\nStill open after the {a.logged} of pull request "
                f"{a.pr} at {a.head}; logged, so it did not block the merge.\n\nFinding: {a.id}.\n")
    else:
        title = f"{a.title} (polish for #{a.ticket}, {a.id})"
        body = head + f"{finding} Found in pull request {a.pr} at {a.head}; it is polish and did not block the merge.\n"
    if PRIVATE.search(title + body):
        raise Refusal("private material: a token or thread id")
    url = f"repos/{repo}/issues?state=all&per_page=100"
    labeled_url = f"{url}&labels={quote(found[0], safe='')}"
    recent_url = f"{url}&sort=created&direction=desc"
    labeled_recent_url = f"{labeled_url}&sort=created&direction=desc"
    needles = ([title, f"(follow-up for #{a.ticket}, {a.id})"]
               if a.logged else [f"(polish for #{a.ticket}, {a.id})"])

    def matches(issue):
        if (not isinstance(issue, dict) or "pull_request" in issue
                or type(issue.get("number")) is not int or issue["number"] <= 0):
            return False
        issue_title = issue.get("title")
        if issue_title == title and (not a.logged or same(issue, body)):
            return True
        return bool(legacy_title and issue_title == legacy_title)

    def search_existing():
        for needle in needles:
            q = f'repo:{repo} is:issue "{needle}" in:title'
            code, res = gh(f"search/issues?q={quote(q, safe='')}&per_page=100")
            if (code != 0 or not isinstance(res, dict) or res.get("incomplete_results") is not False
                    or not isinstance(res.get("items"), list)
                    or not isinstance(res.get("total_count"), int)
                    or res["total_count"] > len(res["items"])):
                return None, False
            for issue in res["items"]:
                if matches(issue):
                    return issue, True
        return None, True

    def existing(*, recovering=False):
        first_url = labeled_recent_url if recovering else recent_url
        page_url = labeled_url if recovering else url
        code, recent = gh(first_url)
        if code == 0 and isinstance(recent, list):
            for issue in recent:
                if matches(issue):
                    return issue
            found_issue, complete = search_existing()
            if found_issue is not None or (complete and not recovering):
                return found_issue
        for issue in pages(page_url):
            if matches(issue):
                return issue
        return None

    if issue := existing():
        return f"already filed #{issue['number']}"
    raw = paced(f"{repo}'s issues", "--method", "POST", f"repos/{repo}/issues", "-f", f"title={title}",
                "-f", f"body={body}", "-f", f"labels[]={found[0]}")
    try:
        made = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
    except ValueError:
        made = None
    created = made.get("number") if isinstance(made, dict) else None
    for delay in (0, 1, 2):
        if delay:
            time.sleep(delay)
        if type(created) is int and created > 0:
            code, back = gh(f"repos/{repo}/issues/{created}")
            if (code == 0 and isinstance(back, dict) and type(back.get("number")) is int
                    and back["number"] == created and back.get("title") == title
                    and isinstance(back.get("body"), str) and same(back, body)):
                return f"filed #{created}"
        else:
            try:
                issue = existing(recovering=True)
            except Refusal:
                continue
            if issue is not None:
                return f"filed #{issue['number']}"
    raise Stop("unknown: not found on read-back; list the issues before filing again")


RULES_FILE = "docs/agents/review-rules.md"
NEVER_LINE = re.compile(r"- (.+?): declined ([1-9][0-9]*), ([0-9]{4}-[0-9]{2}-[0-9]{2})")
PATH_LINE = re.compile(r"- `([^`]+)`: (\S.*)")


def glob_regex(glob):
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            out.append({"*": "[^/]*", "?": "[^/]"}.get(glob[i], re.escape(glob[i])))
            i += 1
    return re.compile("".join(out))


def review_rules(base, head, findings):
    def git(*args):
        return subprocess.run(["git", *args], text=True, capture_output=True)
    shown = git("show", f"{base}:{RULES_FILE}")
    if shown.returncode != 0:
        if git("rev-parse", "--verify", "-q", f"{base}^{{commit}}").returncode != 0:
            raise Refusal(f"no commit {base} in this checkout")
        return [f"review rules: none at {base}"] + [f"report: {f}" for f in findings]
    diff = git("diff", "--name-only", "-z", f"{base}...{head}")
    if diff.returncode != 0:
        raise Refusal(f"git diff {base}...{head} failed")
    changed = [path for path in diff.stdout.split("\0") if path]
    never, lines, section = {}, [], None
    for raw in shown.stdout.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:]
        elif section in ("Never flag", "Path rules") and line.startswith("- "):
            if section == "Never flag" and (m := NEVER_LINE.fullmatch(line)):
                name = m[1].strip("`").strip()
                never[name.casefold()] = name
                lines.append(f"never flag: {name} (declined {m[2]}, {m[3]})")
            elif section == "Path rules" and (m := PATH_LINE.fullmatch(line)):
                if any(glob_regex(m[1]).fullmatch(path) for path in changed):
                    lines.append(f"path rule: `{m[1]}`: {m[2]}")
            else:
                raise Refusal(f"{RULES_FILE} at {base}: unreadable {section} line: {line}")
    return lines + [("skip: " if f.strip().casefold() in never else "report: ") + f for f in findings]


DESCRIPTION = (
    'Review mechanics for review-ticket: pin the head, check and post the report, file a follow-up.\n'
    '\n'
    '  pin --repo O/R --pr N --head SHA           which review is due at the assigned head, or why none is\n'
    "  check REPORT --repo O/R --pr N --head SHA  admission, then the report's contract lines\n"
    '  post REPORT --repo O/R --pr N --head SHA   admission and check again, post once, read back\n'
    '  follow-up --repo TICKET_REPO ...   file one polish issue or logged blocker for triage, once\n'
    "  self-check DESCRIPTION [--base REF]       the builder's own pass on its checkout, before any review:\n"
    "                                            the description's form, one ## Self-check line per probe\n"
    "                                            (a `command` with what it printed, or n/a: <why>), no leaks\n"
    '  snapshot FILE                             record HEAD and the working tree of this checkout in FILE\n'
    '  verify FILE                               refuse when HEAD or the working tree moved since snapshot\n'
    '\n'
    'pin, check and post take --ticket OWNER/NAME#N for an explicitly assigned\n'
    "ticket, admitted by an exact `Refs OWNER/NAME#N` or `Part of OWNER/NAME#N` line;\n"
    "without it, a Closes line or an unambiguous exact `Part of OWNER/NAME#N` line names it.\n"
    'Each review command admits the pull request (open, ready, a ticket, the assigned\n'
    'head, every required check green there). Post checks these again before writing.\n'
    'Self-check reads only the local checkout and description. Settings are read from\n'
    "the base branch, never the pull request's head.\n"
    "A re-check's changed files come from git in this checkout, never GitHub's capped compare.\n"
    'Only comments by the `Record authors` row of docs/agents/fleet.md count. Exit 0\n'
    'done, 1 a stop, report problems or an unknown write, 2 a refusal (unreadable\n'
    'or invalid settings, arguments). Python 3.11+ standard library and `gh`.\n'
)


def checkout_state():
    top = Path(git("rev-parse", "--show-toplevel", what="reading the checkout").strip())
    head = git("rev-parse", "HEAD", what="reading HEAD").strip()
    records = git("-C", str(top), "status", "--porcelain=v1", "-z", "--untracked-files=all",
                  what="reading the working tree").split("\0")
    status = {}
    while records:
        record = records.pop(0)
        if not record:
            continue
        path = record[3:]
        if record[0] in "RC" and records:
            records.pop(0)
        status[path] = [record[:2], content(top / path)]
    return {"top": str(top), "head": head, "status": status}


def content(path):
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        raise Refusal(f"cannot read working-tree file ({type(e).__name__})")
    return None


def snapshot(path):
    state = checkout_state()
    target = Path(path).resolve()
    if target.is_relative_to(Path(state["top"]).resolve()):
        raise Refusal("the snapshot must live outside the checkout, in the run's temp folder")
    try:
        target.write_text(json.dumps(state), encoding="utf-8")
    except OSError as e:
        raise Refusal(f"cannot write the snapshot ({type(e).__name__})")
    return "snapshot: ok"


def load_snapshot(path):
    try:
        old = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refusal(f"cannot read the snapshot ({type(e).__name__}); take one with snapshot first")
    if (not isinstance(old, dict) or set(old) != {"top", "head", "status"}
            or not isinstance(old["top"], str) or not old["top"]
            or not isinstance(old["head"], str) or not SHA.fullmatch(old["head"])
            or not isinstance(old["status"], dict)
            or not all(isinstance(k, str) and isinstance(v, list) and len(v) == 2
                       and isinstance(v[0], str) and len(v[0]) == 2
                       and (v[1] is None or isinstance(v[1], str))
                       for k, v in old["status"].items())):
        raise Refusal("cannot read the snapshot (invalid shape); take one with snapshot first")
    return old["top"], old["head"], old["status"]


def verify(path):
    old_top, old_head, old_status = load_snapshot(path)
    now = checkout_state()
    if now["top"] != old_top:
        raise Refusal("this is not the checkout the snapshot was taken in")
    changed = []
    if now["head"] != old_head:
        changed.append("HEAD")
        diff = git("-C", now["top"], "diff", "--name-only", "-z", old_head, now["head"],
                   what="comparing HEAD with the snapshot")
        changed += sorted(filter(None, diff.split("\0")))
    for name in sorted(set(old_status) | set(now["status"])):
        if old_status.get(name) != now["status"].get(name) and name not in changed:
            changed.append(name)
    if changed:
        raise Stop("reviewer changed the checkout: " + ", ".join(changed))
    return "verify: ok"


def main(argv=None):
    p = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("pin", "check", "post"):
        c = sub.add_parser(name)
        if name != "pin":
            c.add_argument("report")
        c.add_argument("--repo", required=True)
        c.add_argument("--pr", required=True, type=int)
        c.add_argument("--head", required=True, help="the assigned head, all 40 characters")
        c.add_argument("--ticket", help="an explicitly assigned OWNER/NAME#N, taken only from its exact "
                                        "`Refs OWNER/NAME#N` line in the description")
    f = sub.add_parser("follow-up")
    for name in ("repo", "ticket", "spec", "pr", "head", "id", "title", "finding"):
        f.add_argument("--" + name, required=True)
    f.add_argument("--logged", choices=("re-check", "final check"))
    f.add_argument("--user-path")
    f.add_argument("--class", dest="class_word", help="a logged blocker's Class: word; guard is refused")
    c = sub.add_parser("self-check")
    c.add_argument("description", help="the pull request description you will hand back, as a file")
    c.add_argument("--base", default="origin/main")
    for name in ("snapshot", "verify"):
        c = sub.add_parser(name, help=f"{name} the reviewer's checkout: HEAD and the working tree")
        c.add_argument("file", help="the snapshot file, in the run's temp folder outside the checkout")
    r = sub.add_parser("rules")
    r.add_argument("--base", default="origin/main")
    r.add_argument("--head", default="HEAD")
    r.add_argument("--finding", action="append", default=[], help="a candidate finding's class; repeat")
    a = p.parse_args(argv)
    try:
        if a.command in ("snapshot", "verify"):
            print((snapshot if a.command == "snapshot" else verify)(a.file))
            return 0
        if a.command == "self-check":
            lines = self_check(a.description, a.base)
            print("\n".join(lines))
            return 0 if lines == ["self-check: ok"] else 1
        if a.command == "rules":
            print("\n".join(review_rules(a.base, a.head, a.finding)))
            return 0
        if a.command == "pin":
            print(pin(a.repo, a.pr, a.head, a.ticket))
        elif a.command == "check":
            counts = {}
            problems = report_problems(a.report, a.repo, a.pr, a.head, a.ticket, counts)[2]
            ok = "report ok" + (f"; late: {counts['late']}; held back: {counts['held']}" if counts.get("late") else "")
            print("\n".join(problems) if problems else ok)
            return 1 if problems else 0
        elif a.command == "post":
            print(post(a.report, a.repo, a.pr, a.head, a.ticket))
        else:
            print(follow_up(a))
    except Stop as e:
        print(e)
        return 1
    except Refusal as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

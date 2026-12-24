import re


class Unproven(Exception):
    pass


WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml")
KEY = re.compile(r"""(?:([A-Za-z0-9_.-]+)|"([A-Za-z0-9_./ -]+)"|'([A-Za-z0-9_./ -]+)'):(?= |$)""")
BLOCK_HEADER = re.compile(r"[|>][+-]?")
CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f  ﻿]")
FLOW_NODE_MARK = re.compile(r"(?:^|[\[{,:])\s*[&*!]")
SILENCER = re.compile(r"ignore|disable|allow|noqa|nosec|skip|suppress|off", re.I)

MAX_DEFAULT_TIMEOUT = 360
CACHE_TAG = re.compile(r"actions/cache@v[0-9]+(?:\.[0-9]+){0,2}")
CACHE_COMMIT = re.compile(r"actions/cache@[0-9a-f]{40}")
DOWNLOAD_CACHES = frozenset((
    "~/.npm", "~/.cache/yarn", "~/.pnpm-store", "~/.local/share/pnpm/store", "~/.cache/pip", "~/.cache/uv",
    "~/.cargo/registry/index", "~/.cargo/registry/cache", "~/.cargo/git/db", "~/go/pkg/mod",
    "~/.nuget/packages", "~/.cache/ms-playwright", "~/.cache/Cypress",
))
STEP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .,()/-]*")
KEY_TEXT = re.compile(r"[A-Za-z0-9_.-]+")
KEY_VALUE = re.compile(r"\$\{\{ *(?:runner\.os|runner\.arch|matrix\.[A-Za-z0-9_-]+|(hashFiles\('[A-Za-z0-9_./*-]+'(?:, *'[A-Za-z0-9_./*-]+')*\))) *\}\}")
SETUP_CACHES = {"actions/setup-node": ("npm", "yarn", "pnpm"), "actions/setup-python": ("pip",)}
SHARD_COMMAND = re.compile(r"(?:npx (?:--no-install |--no )?|pnpm exec )(?:jest|vitest run|playwright test)(?: [A-Za-z0-9_@%+=:,./-]+)*")
SHARD_JOB_KEYS = frozenset(("name", "runs-on", "steps", "needs", "if", "env", "permissions", "timeout-minutes", "container", "services", "defaults"))
MAX_SHARDS = 64

LABELS = {
    "needs": "needs_changed", "if": "condition_changed", "continue-on-error": "failure_ignored", "run": "command_changed",
    "uses": "command_changed", "shell": "command_changed", "timeout-minutes": "timeout_raised", "strategy": "matrix_changed",
}


class Reader:
    def __init__(self, text):
        if CONTROL.search(text):
            raise Unproven("control characters or line endings the gate does not read")
        self.lines = text.split("\n")
        self.at = 0
        self.comments = []

    def fail(self, why):
        raise Unproven(f"line {self.at + 1}: {why}")

    def note(self, comment):
        self.comments.append((comment.strip(), self.lines[self.at].strip()))

    def peek(self):
        while self.at < len(self.lines):
            line = self.lines[self.at]
            body = line.lstrip(" ")
            if body.startswith("\t"):
                self.fail("a tab in the indentation")
            if body.startswith("#"):
                after = (line for line in self.lines[self.at:] if line.strip() and not line.lstrip(" ").startswith("#"))
                self.comments.append((body.rstrip(), next(after, "").strip()))
            elif body.strip():
                if re.match(r"(?:---|\.\.\.)(?:\s|$)|%", line):
                    self.fail("a document marker")
                return len(line) - len(body), body
            self.at += 1
        return None

    def document(self):
        first = next((i for i, line in enumerate(self.lines) if line.strip() and not line.startswith("#")), None)
        if first is not None and self.lines[first] == "---":
            self.lines[first] = ""
        node = self.nested(-1)
        if not isinstance(node, dict) or self.peek() is not None:
            self.fail("not one mapping")
        return node

    def nested(self, parent, sequence_floor=None):
        found = self.peek()
        if found is None:
            return ""
        indent, body = found
        is_item = body == "-" or body.startswith("- ")
        if indent > parent:
            return self.sequence(indent) if is_item else self.mapping(indent)
        if is_item and sequence_floor is not None and indent == sequence_floor:
            return self.sequence(indent)
        return ""

    def sequence(self, indent):
        items = []
        while True:
            found = self.peek()
            if found is None or found[0] < indent:
                return items
            here, body = found
            if here > indent:
                self.fail("unexpected indentation")
            if not (body == "-" or body.startswith("- ")):
                return items
            rest = body[1:].lstrip(" ")
            if not rest or rest.startswith("#"):
                if rest:
                    self.note(rest)
                self.at += 1
                items.append(self.nested(indent))
                continue
            inner = here + len(body) - len(rest)
            if rest == "-" or rest.startswith("- "):
                self.fail("a list written inside a list item")
            if KEY.match(rest):
                self.lines[self.at] = " " * inner + rest
                items.append(self.mapping(inner))
            else:
                items.append(self.value(rest, indent))

    def mapping(self, indent):
        out = {}
        while True:
            found = self.peek()
            if found is None or found[0] < indent:
                return out
            here, body = found
            if here > indent:
                self.fail("unexpected indentation")
            if out and (body == "-" or body.startswith("- ")):
                return out
            match = KEY.match(body)
            if not match:
                self.fail("a line that is not a plain `key: value`")
            key = next(part for part in match.groups() if part is not None)
            if key in out:
                self.fail(f"duplicate key `{key}`")
            rest = body[match.end():].lstrip(" ")
            if not rest or rest.startswith("#"):
                if rest:
                    self.note(rest)
                self.at += 1
                out[key] = self.nested(indent, sequence_floor=indent)
            else:
                out[key] = self.value(rest, indent)

    def value(self, rest, indent):
        head = rest[0]
        if head in "&*!@`%" or rest.startswith(("? ", "<<")):
            self.fail("an anchor, alias, tag or reserved character")
        if head in "|>":
            return self.block(rest, indent)
        end = self.end_of_value(rest)
        tail = rest[end:]
        if tail.strip():
            if not re.match(r"\s+#", tail):
                self.fail("text after a value")
            self.note(tail)
        text = rest[:end].rstrip()
        if head not in "\"'[{" and (": " in text or text.endswith(":")):
            self.fail("a plain value holding `: `")
        self.at += 1
        found = self.peek()
        if found is not None and found[0] > indent:
            self.fail("a value that continues on the next line")
        return text

    def end_of_value(self, rest):
        if rest[0] not in "\"'[{":
            match = re.search(r"\s+#", rest)
            return match.start() if match else len(rest)
        depth, quote, index = 0, "", 0
        while index < len(rest):
            char = rest[index]
            if quote:
                if quote == '"' and char == "\\":
                    index += 1
                elif char == quote:
                    if quote == "'" and rest[index + 1:index + 2] == "'":
                        index += 1
                    else:
                        quote = ""
                        if depth == 0:
                            return index + 1
            elif char in "\"'":
                quote = char
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
                if depth == 0:
                    if FLOW_NODE_MARK.search(rest[:index]):
                        self.fail("an anchor, alias or tag")
                    return index + 1
            elif char == "#":
                self.fail("a comment inside a value")
            index += 1
        self.fail("a value that continues on the next line")

    def block(self, rest, indent):
        header = rest.split(" ", 1)[0]
        tail = rest[len(header):].strip()
        if not BLOCK_HEADER.fullmatch(header) or (tail and not tail.startswith("#")):
            self.fail("a block header the gate does not read")
        if tail:
            self.note(tail)
        self.at += 1
        body, depth = [], None
        while self.at < len(self.lines):
            line = self.lines[self.at]
            here = len(line) - len(line.lstrip(" "))
            if line.strip(" "):
                if here <= indent:
                    break
                if depth is None:
                    if any(len(blank) > here for blank in body):
                        self.fail("a blank line indented past its block")
                    depth = here
                if here < depth:
                    self.fail("uneven block indentation")
            body.append(line)
            self.at += 1
        if depth is None:
            self.fail("an empty block")
        text = "\n".join(line[depth:] for line in body)
        return header + "\n" + (text if "+" in header else text.rstrip("\n"))


def read(text):
    reader = Reader(text)
    try:
        return reader.document(), reader.comments
    except RecursionError:
        raise Unproven("nested too deeply") from None


def plain(value):
    if isinstance(value, str) and len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        inner = value[1:-1]
        return None if value[0] in inner or "\\" in inner else inner
    return value if isinstance(value, str) else None


def whole(value):
    return int(value) if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,5}", value) else None


class Comparison:
    def __init__(self, old_uses):
        self.old_uses = old_uses
        self.problems = []
        self.changes = set()

    def refuse(self, where, label, why):
        self.problems.append((label, f"{where}: {why}"))

    def workflow(self, old, new):
        for key in sorted(old.keys() | new.keys()):
            if key == "jobs" or old.get(key) == new.get(key) and key in old and key in new:
                continue
            label = "trigger_changed" if key == "on" else "unproven_change"
            self.refuse(key, label, "changed; only a cache, a full shard set or a lower timeout can be proven safe")
        before, after = old.get("jobs"), new.get("jobs")
        if not isinstance(before, dict) or not isinstance(after, dict):
            self.refuse("jobs", "unproven_change", "missing or not a mapping")
            return
        for name in before:
            if name not in after:
                self.refuse(name, "job_removed", "this job no longer runs")
        for name in after:
            if name not in before:
                self.refuse(name, "unproven_change", "a new job")
            elif before[name] != after[name]:
                self.job(name, before[name], after[name], any(waits_for(job, name) for job in before.values()))
        if [n for n in before if n in after] != [n for n in after if n in before]:
            self.refuse("jobs", "unproven_change", "jobs reordered")

    def job(self, name, old, new, needed):
        if not isinstance(old, dict) or not isinstance(new, dict):
            self.refuse(name, "unproven_change", "not a mapping")
            return
        shards = None
        if "strategy" not in old and "strategy" in new:
            shards = self.shard_strategy(name, old, new)
        for key in sorted((old.keys() | new.keys()) - {"steps"}):
            if key in old and key in new and old[key] == new[key]:
                continue
            if key == "timeout-minutes" and not needed and self.lower_timeout(old, new):
                self.changes.add("timeout")
            elif not (key == "strategy" and shards):
                self.refuse(f"{name}.{key}", LABELS.get(key, "unproven_change"), "changed in a way that is not provably safe")
        before, after = old.get("steps"), new.get("steps")
        if before != after or shards:
            if isinstance(before, list) and isinstance(after, list):
                self.steps(name, before, after, shards, "continue-on-error" in old)
            else:
                self.refuse(name, "step_removed", "its steps were removed or replaced")

    def lower_timeout(self, old, new):
        if "timeout-minutes" not in new or "continue-on-error" in old:
            return False
        limit = whole(old["timeout-minutes"]) if "timeout-minutes" in old else MAX_DEFAULT_TIMEOUT
        value = whole(new["timeout-minutes"])
        return limit is not None and value is not None and value <= limit

    def shard_strategy(self, name, old, new):
        strategy = new["strategy"]
        if not old.keys() <= SHARD_JOB_KEYS or not isinstance(strategy, dict):
            return None
        matrix = strategy.get("matrix")
        if not strategy.keys() <= {"matrix", "fail-fast"} or strategy.get("fail-fast", "true") not in ("true", "false"):
            return None
        if not isinstance(matrix, dict) or len(matrix) != 1:
            return None
        (axis, values), = matrix.items()
        if axis in ("include", "exclude") or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", axis):
            return None
        if isinstance(values, str) and re.fullmatch(r"\[[0-9, ]*\]", values):
            values = [part.strip() for part in values[1:-1].split(",")]
        if not isinstance(values, list) or not 2 <= len(values) <= MAX_SHARDS:
            return None
        if values != [str(number) for number in range(1, len(values) + 1)]:
            return None
        return f" --shard=${{{{ matrix.{axis} }}}}/{len(values)}"

    def steps(self, name, old, new, shards, ignored):
        at = 0
        sharded = None
        for index, step in enumerate(new):
            where = f"{name}.steps[{index}]"
            if at < len(old):
                if step == old[at]:
                    at += 1
                    continue
                if shards and sharded is None and self.sharded_step(old[at], step, shards):
                    sharded = at
                    at += 1
                    continue
                if self.same_step_made_safer(old[at], step, ignored):
                    at += 1
                    continue
            if self.download_cache(step):
                self.changes.add("caching")
                continue
            self.explain_step(where, old[at] if at < len(old) else None, step)
            return
        if at < len(old):
            self.refuse(f"{name}.steps", "step_removed", f"{len(old) - at} step(s) no longer run")
        if shards:
            if sharded is None or any(isinstance(step, dict) and "run" in step for step in old[sharded + 1:]):
                self.refuse(name, "matrix_changed", "a shard set needs one sharded test command with no later command in the job")
            else:
                self.changes.add("sharding")

    def explain_step(self, where, old, new):
        if isinstance(old, dict) and isinstance(new, dict) and (old.keys() & new.keys()):
            changed = [key for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key) or (key in old) != (key in new)]
            for key in changed:
                self.refuse(f"{where}.{key}", LABELS.get(key, "unproven_change"), "changed in a way that is not provably safe")
        else:
            self.refuse(where, "unproven_change", "a step added, removed or moved")

    def sharded_step(self, old, new, suffix):
        if not isinstance(old, dict) or not isinstance(new, dict) or old.keys() != new.keys():
            return False
        if any(old[key] != new[key] for key in old if key != "run") or "continue-on-error" in old:
            return False
        command = old.get("run")
        if not isinstance(command, str) or not SHARD_COMMAND.fullmatch(command):
            return False
        words = command.split(" ")
        if "--" in words or any(word.lower().startswith(("--shard", "--passwithnotests", "--pass-with-no-tests")) for word in words):
            return False
        return new["run"] == command + suffix

    def same_step_made_safer(self, old, new, ignored):
        if not isinstance(old, dict) or not isinstance(new, dict):
            return False
        changed = {key for key in old.keys() | new.keys() if (key in old) != (key in new) or old.get(key) != new.get(key)}
        found = set()
        if "timeout-minutes" in changed and not ignored and self.lower_timeout(old, new):
            changed.discard("timeout-minutes")
            found.add("timeout")
        if changed == {"with"} and self.setup_cache(old, new):
            changed.clear()
            found.add("caching")
        if changed:
            return False
        self.changes |= found
        return True

    def setup_cache(self, old, new):
        managers = SETUP_CACHES.get(str(old.get("uses", "")).split("@", 1)[0])
        before, after = old.get("with", {}), new.get("with")
        if managers is None or not isinstance(before, dict) or not isinstance(after, dict):
            return False
        added = after.keys() - before.keys()
        if any(before[key] != after.get(key) for key in before) or "cache" not in added:
            return False
        lockfile = plain(after.get("cache-dependency-path", "x"))
        return (added <= {"cache", "cache-dependency-path"} and plain(after["cache"]) in managers
                and lockfile is not None and re.fullmatch(r"[A-Za-z0-9_./*-]+", lockfile) is not None)

    def download_cache(self, step):
        if not isinstance(step, dict) or not {"uses", "with"} <= step.keys() <= {"name", "uses", "with"}:
            return False
        uses, given = step["uses"], step["with"]
        if not STEP_NAME.fullmatch(plain(step.get("name", "x")) or ""):
            return False
        if not isinstance(uses, str) or not isinstance(given, dict) or not {"path", "key"} <= given.keys() <= {"path", "key", "restore-keys"}:
            return False
        if not (CACHE_TAG.fullmatch(uses) or (CACHE_COMMIT.fullmatch(uses) and uses in self.old_uses)):
            return False
        paths, restore = lines_of(given["path"]), lines_of(given.get("restore-keys", "x"))
        return (bool(paths) and all(path in DOWNLOAD_CACHES for path in paths)
                and cache_key(plain(given["key"]), needs_lockfile=True)
                and bool(restore) and all(cache_key(key) for key in restore))


def lines_of(value):
    if not isinstance(value, str):
        return []
    if value.startswith(("|\n", "|-\n")):
        return [line.strip() for line in value.split("\n")[1:] if line.strip()]
    text = plain(value)
    return [text] if text else []


def cache_key(text, needs_lockfile=False):
    if not text:
        return False
    at, lockfile = 0, False
    while at < len(text):
        value = KEY_VALUE.match(text, at)
        match = value or KEY_TEXT.match(text, at)
        if not match:
            return False
        lockfile = lockfile or bool(value and value.group(1))
        at = match.end()
    return lockfile or not needs_lockfile


def waits_for(job, name):
    if not isinstance(job, dict) or "needs" not in job:
        return False
    needs = job["needs"]
    return any(name in re.findall(r"[A-Za-z0-9_-]+", item) for item in (needs if isinstance(needs, list) else [needs]))


def every_uses(node):
    if isinstance(node, dict):
        found = {node["uses"]} if isinstance(node.get("uses"), str) else set()
        return found.union(*(every_uses(child) for child in node.values()))
    return set().union(*(every_uses(child) for child in node)) if isinstance(node, list) else set()


def comments_kept(old, new):
    rest = iter(text for text, _ in new)
    if not all(any(other == text for other in rest) for text, _ in old):
        return False
    return [c for c in old if SILENCER.search(c[0])] == [c for c in new if SILENCER.search(c[0])]


def compare(old_text, new_text):
    old, old_comments = read(old_text)
    new, new_comments = read(new_text)
    result = Comparison(every_uses(old))
    result.workflow(old, new)
    if not comments_kept(old_comments, new_comments):
        result.refuse("comments", "unproven_change", "a comment was removed, or one that can silence a linter was added or moved")
    return result.problems, sorted(result.changes)

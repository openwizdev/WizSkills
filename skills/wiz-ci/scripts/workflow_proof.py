import re
import unicodedata


class Unproven(Exception):
    pass


WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml")
KEY = re.compile(r"""(?:([A-Za-z0-9_.-]+)|"([A-Za-z0-9_./ -]+)"|'([A-Za-z0-9_./ -]+)'):(?= |$)""")
BLOCK_HEADER = re.compile(r"[|>][+-]?")
FLOW_NODE_MARK = re.compile(r"(?:^|[\[{,:])\s*[&*!]")
VERSION_COMMENT = re.compile(r"# v?[0-9]+(?:\.[0-9]+){0,2}")

MAX_DEFAULT_TIMEOUT = 360
CACHE_TAG = re.compile(r"actions/cache@v[0-9]+(?:\.[0-9]+){0,2}")
CACHE_COMMIT = re.compile(r"actions/cache@[0-9a-f]{40}")
BROWSERS = frozenset(("~/.cache/ms-playwright", "~/.cache/Cypress"))
CACHES = {
    "package-lock.json": BROWSERS | {"~/.npm/_cacache"},
    "npm-shrinkwrap.json": BROWSERS | {"~/.npm/_cacache"},
    "pnpm-lock.yaml": BROWSERS | {"~/.pnpm-store", "~/.local/share/pnpm/store"},
    "yarn.lock": BROWSERS,
    "Cargo.lock": frozenset(("~/.cargo/registry/index", "~/.cargo/registry/cache", "~/.cargo/git/db")),
}
SOURCE = re.compile(r"""^source = "([^"]*)"|"(?:resolved|version)": *"([^"]*)"|(?:^ *resolved |\btarball: *)["']?([^"'\s,}]+)""", re.M)
PUBLIC_SOURCE = re.compile(
    r"https://registry\.(?:npmjs\.org|yarnpkg\.com)/.+|npm:[^:]+|registry\+https://github\.com/rust-lang/crates\.io-index"
    r"|sparse\+https://index\.crates\.io/|git\+https://[^#]+#[0-9a-f]{40}")
CHECKOUT = re.compile(r"actions/checkout@[A-Za-z0-9_.-]+")
CHECKOUT_KEYS = frozenset(("clean", "fetch-depth", "fetch-tags", "lfs", "persist-credentials", "show-progress", "submodules"))
STEP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .,:&+()/-]*")
KEY_TEXT = re.compile(r"[A-Za-z0-9_.-]+")
KEY_VALUE = re.compile(r"\$\{\{ *(?:runner\.os|runner\.arch|matrix\.[A-Za-z_][A-Za-z0-9_-]*|(hashFiles\('[A-Za-z0-9_./*-]+'(?:, *'[A-Za-z0-9_./*-]+')*\))) *\}\}")
SETUP_NODE = re.compile(r"actions/setup-node@[A-Za-z0-9_.-]+")
SETUP_CACHES = {"pnpm": "pnpm-lock.yaml"}
SHARD_COMMAND = re.compile(r"(?:npx (?:--no-install |--no )?|pnpm exec )(?:jest|vitest run|playwright test)(?: [A-Za-z0-9_@%+=:,./-]+)*")
SHARD_JOB_KEYS = frozenset(("name", "runs-on", "steps", "needs", "if", "env", "permissions", "timeout-minutes", "container", "services", "defaults"))
MAX_SHARDS = 64

LABELS = {
    "needs": "needs_changed", "if": "condition_changed", "continue-on-error": "failure_ignored", "run": "command_changed",
    "uses": "command_changed", "shell": "command_changed", "timeout-minutes": "timeout_changed", "strategy": "matrix_changed",
}


class Reader:
    def __init__(self, text):
        if any(char not in " \n\t" and unicodedata.category(char)[0] in "CZ" for char in text):
            raise Unproven("hidden characters, odd spaces or line endings the gate does not read")
        self.lines = text.split("\n")
        self.at = 0
        self.path = ()
        self.waiting = []
        self.comments = []

    def fail(self, why):
        raise Unproven(f"line {self.at + 1}: {why}")

    def note(self, comment):
        self.comments.append(("inline", self.path, comment.strip()))

    def enter(self, path):
        self.path = path
        self.comments += [("above", path, comment) for comment in self.waiting]
        self.waiting.clear()

    def peek(self):
        while self.at < len(self.lines):
            line = self.lines[self.at]
            body = line.lstrip(" ")
            if "\t" in line:
                self.fail("a tab")
            if body.startswith("#"):
                self.waiting.append(body.rstrip())
            elif body:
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
        self.enter(("end",))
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
        items, base = [], self.path
        while True:
            found = self.peek()
            if found is None or found[0] < indent:
                return items
            here, body = found
            if here > indent:
                self.fail("unexpected indentation")
            if not (body == "-" or body.startswith("- ")):
                return items
            self.enter((*base, len(items)))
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
        out, base = {}, self.path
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
            self.enter((*base, key))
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
            if not re.match(r" +#", tail):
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
            match = re.search(r" +#", rest)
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
    def __init__(self, old_uses, lockfiles, public):
        self.old_uses = old_uses
        self.lockfiles = lockfiles
        self.public = public
        self.origin = {}
        self.problems = []
        self.changes = set()

    def refuse(self, where, label, why):
        self.problems.append((label, f"{where}: {why}"))

    def workflow(self, old, new):
        for key in sorted(old.keys() | new.keys()):
            if key == "jobs" or old.get(key) == new.get(key) and key in old and key in new:
                continue
            label = "trigger_changed" if key == "on" else "unproven_change"
            self.refuse(key, label, "changed; only a cache, a full shard set or a lower step timeout can be proven safe")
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
                self.job(name, before[name], after[name])
        if [n for n in before if n in after] != [n for n in after if n in before]:
            self.refuse("jobs", "unproven_change", "jobs reordered")

    def job(self, name, old, new):
        if not isinstance(old, dict) or not isinstance(new, dict):
            self.refuse(name, "unproven_change", "not a mapping")
            return
        shards = None
        if "strategy" not in old and "strategy" in new:
            shards = self.shard_strategy(name, old, new)
        for key in sorted((old.keys() | new.keys()) - {"steps"}):
            if key in old and key in new and old[key] == new[key]:
                continue
            if not (key == "strategy" and shards):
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
        if not old.keys() <= SHARD_JOB_KEYS or not isinstance(strategy, dict) or re.search(r"matrix|strategy", repr(old), re.I):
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
        origin = self.origin[name] = {}
        for index, step in enumerate(new):
            where = f"{name}.steps[{index}]"
            if at < len(old):
                origin[index] = at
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
            origin[index] = None
            if self.download_cache(step) and any(checks_out(earlier) for earlier in new[:index]):
                self.changes.add("caching")
                continue
            self.explain_step(where, old[at] if at < len(old) else None, step)
            return
        if at < len(old):
            self.refuse(f"{name}.steps", "step_removed", f"{len(old) - at} step(s) no longer run")
        if shards:
            if sharded is None or sharded != len(old) - 1:
                self.refuse(name, "matrix_changed", "a shard set needs one sharded test command as the last step of the job")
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
        command = plain(old.get("run"))
        if command is None or not SHARD_COMMAND.fullmatch(command):
            return False
        words = command.split(" ")
        if "--" in words or any(word.lower().startswith(("--shard", "--passwithnotests", "--pass-with-no-tests")) for word in words):
            return False
        return plain(new["run"]) == command + suffix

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
        before, after = old.get("with", {}), new.get("with")
        if "id" in old or not SETUP_NODE.fullmatch(plain(old.get("uses")) or "") or not isinstance(before, dict) or not isinstance(after, dict):
            return False
        added = after.keys() - before.keys()
        if any(before[key] != after.get(key) for key in before) or added & {key.lower() for key in before}:
            return False
        if "cache" not in added or not added <= {"cache", "cache-dependency-path"}:
            return False
        name = SETUP_CACHES.get(plain(after["cache"]))
        return name is not None and self.locked(plain(after.get("cache-dependency-path", name))) == name

    def locked(self, pattern):
        folder, _, name = (pattern or "").rpartition("/")
        if name not in CACHES or not self.public:
            return None
        found = any(path.rpartition("/")[2] == name for path in self.lockfiles) if folder == "**" else pattern in self.lockfiles
        return name if found else None

    def cache_key(self, text):
        if not text:
            return None
        at, names = 0, set()
        while at < len(text):
            value = KEY_VALUE.match(text, at)
            match = value or KEY_TEXT.match(text, at)
            if not match:
                return None
            if value and value.group(1):
                names |= {self.locked(pattern) for pattern in re.findall(r"'([^']*)'", value.group(1))}
            at = match.end()
        return None if None in names else names

    def comments(self, old, new):
        moved = []
        for kind, path, text in new:
            if path[:1] == ("jobs",) and path[2:3] == ("steps",) and len(path) > 3 and path[1] in self.origin:
                step = self.origin[path[1]].get(path[3], path[3])
                if step is None and kind == "inline" and path[4:] == ("uses",) and VERSION_COMMENT.fullmatch(text):
                    continue
                path = (*path[:3], step, *path[4:])
            moved.append((kind, path, text))
        if moved != old:
            self.refuse("comments", "comment_changed", "a comment was added, removed or moved; only a version comment on a new cache step is allowed")

    def download_cache(self, step):
        if not isinstance(step, dict) or not {"uses", "with"} <= step.keys() <= {"name", "uses", "with"}:
            return False
        uses, given = plain(step["uses"]) or "", step["with"]
        if not STEP_NAME.fullmatch(plain(step.get("name", "x")) or ""):
            return False
        if not isinstance(given, dict) or not {"path", "key"} <= given.keys() <= {"path", "key", "restore-keys"}:
            return False
        if not (CACHE_TAG.fullmatch(uses) or (CACHE_COMMIT.fullmatch(uses) and uses in self.old_uses)):
            return False
        paths, restore = lines_of(given["path"]), lines_of(given.get("restore-keys", "x"))
        locks = self.cache_key(plain(given["key"]))
        return (bool(paths) and bool(locks) and all(any(path.rstrip("/") in CACHES[name] for name in locks) for path in paths)
                and bool(restore) and all(self.cache_key(key) is not None for key in restore))


def lines_of(value):
    if not isinstance(value, str):
        return []
    if value.startswith(("|\n", "|-\n")):
        return [line.strip() for line in value.split("\n")[1:] if line.strip()]
    text = plain(value)
    return [text] if text else []


def checks_out(step):
    if not isinstance(step, dict) or not {"uses"} <= step.keys() <= {"name", "uses", "with"}:
        return False
    given = step.get("with", {})
    return (CHECKOUT.fullmatch(plain(step["uses"]) or "") is not None
            and isinstance(given, dict) and given.keys() <= CHECKOUT_KEYS)


def every_uses(node):
    if isinstance(node, dict):
        found = {plain(node["uses"])} if isinstance(node.get("uses"), str) else set()
        return found.union(*(every_uses(child) for child in node.values()))
    return set().union(*(every_uses(child) for child in node)) if isinstance(node, list) else set()


def public_sources(text):
    found = [next(filter(None, match.groups()), "") for match in SOURCE.finditer(text)]
    return re.search(r"(?<![\w-])file:", text) is None and all(":" not in source or PUBLIC_SOURCE.fullmatch(source) for source in found)


def compare(old_text, new_text, lockfiles, public):
    old, old_comments = read(old_text)
    new, new_comments = read(new_text)
    result = Comparison(every_uses(old), lockfiles, public)
    result.workflow(old, new)
    result.comments(old_comments, new_comments)
    return result.problems, sorted(result.changes)

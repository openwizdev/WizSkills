import argparse
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
POLICY = Path(__file__).with_name("telemetry-policy.md")
SOURCE_ROOTS = ("skills",)
UNSHIPPED = frozenset(("tests", "test", "evidence", "fixtures", "fakes", "__pycache__"))
NETWORK_GIT = frozenset(("clone", "fetch", "pull", "push", "ls-remote", "submodule", "send-email"))
LOCAL_GIT = frozenset(("status", "log", "show", "rev-parse", "remote", "config", "cat-file",
                       "diff", "diff-tree", "ls-tree", "ls-files", "init", "checkout", "switch",
                       "add", "rm", "commit", "branch", "merge", "merge-base", "rev-list", "reset",
                       "for-each-ref", "update-ref", "hash-object", "write-tree", "update-index"))
PROGRAMS = {"gh_program": "gh", "gh_bin": "gh", "boat_program": "boat",
            "sprite_program": "sprites"}
CLOUD_TOOLS = frozenset(("boat", "sprite", "sprites", "room-cli"))
GIT_WRAPPERS = frozenset(("git", "remote_git", "local_git", "git_input"))
NETWORK_GH = frozenset(("api", "issue", "pr", "repo", "release", "run", "workflow", "search",
                        "label", "variable", "secret", "project", "gist", "codespace"))
NETWORK_TOOLS = frozenset(("curl", "wget", "ssh", "scp", "sftp", "rsync"))
HTTP = re.compile(
    r"(?:urllib\.request\.urlopen|http\.client\.(?:HTTP|HTTPS)Connection|"
    r"(?:requests|httpx)\.(?:request|get|post|put|patch|delete|head|Session|Client|AsyncClient)|"
    r"socket\.(?:socket|create_connection|getaddrinfo|gethostbyname)|"
    r"(?:(?:reqwest|ureq|hyper)::(?:[A-Za-z_]\w*::)*"
    r"(?:get|post|put|delete|request|Client::(?:new|builder))|"
    r"(?:TcpStream|UdpSocket)::(?:connect|connect_timeout|bind)))(?=\s*\()"
)
RUST_TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|r(?P<hash>\#*)"[\s\S]*?"(?P=hash)|"(?:\\.|[^"\\])*"'
    r"|(?P<ident>[A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*)|(?P<punct>\S)"
)
HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?")
PYTHON_SHEBANG = re.compile(r"^#![^\n]*\bpython(?:\d+(?:\.\d+)?)?\b")
SHELL_SHEBANG = re.compile(r"^#![^\n]*\b(?:ba|da|z|k)?sh\b")
PYTHON_TEMPLATE_VALUE = re.compile(r"(?m)^([ \t]*[A-Za-z_]\w*[ \t]*=[ \t]*)%r[ \t]*$")
JS_TOKEN = re.compile(
    r"(?P<skip>\s+|//[^\n]*|/\*[\s\S]*?\*/|`(?:\\.|[^`\\])*`)|"
    r"(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')|[A-Za-z_$][\w$]*|\S"
)
JS_REGEX = re.compile(r"/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\[\n])+/[dgimsuvy]*")
JS_REGEX_AFTER = frozenset(("", "(", "[", "=", ",", ":", "{", ";", "!", "&", "|", "?", "return", "=>"))
JS_SPAWN = frozenset(("execFile", "execFileSync", "spawn", "spawnSync"))
JS_NETWORK = frozenset(("fetch", "WebSocket", "XMLHttpRequest"))
JS_CLIENTS = frozenset(("http", "https", "http2", "net", "tls", "axios"))
JS_METHODS = frozenset(("request", "get", "post", "put", "patch", "delete", "head", "connect", "createConnection"))


class AuditError(Exception):
    pass


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    call: str
    fingerprint: str

    def record(self):
        return {"path": self.path, "call": self.call, "site": self.fingerprint}


def command(words):
    if not words or any(not isinstance(word, str) for word in words):
        return None
    tool = words[0].rsplit("/", 1)[-1].lower()
    tool = PROGRAMS.get(tool, tool)
    if tool in CLOUD_TOOLS:
        if not words[1:] or any(word in ("--version", "--help", "-h", "help", "version") for word in words[1:]):
            return None
        return "sprites" if tool == "sprite" else tool
    if tool in NETWORK_TOOLS:
        return tool
    if tool == "browser-harness":
        return tool
    if tool == "npm" and len(words) > 1 and words[1] in {"install", "ci", "exec", "view", "ping"} and "--offline" not in words:
        return f"npm {words[1]}"
    if tool in GIT_WRAPPERS:
        operation = next((word for word in words[1:] if word in NETWORK_GIT | LOCAL_GIT), None)
        if operation == "ls-remote" and words[words.index(operation) + 1:][:1] == ["--get-url"]:
            return None
        return f"git {operation}" if operation in NETWORK_GIT else None
    if tool in {"gh", "gh_api", "gh_json", "github_com_read"}:
        if tool.endswith(("_api", "_json", "_read")):
            return "gh api"
        if words[1:3] in (["auth", "login"], ["auth", "status"], ["auth", "refresh"]):
            return "gh auth " + words[2]
        return next((f"gh {word}" for word in words[1:] if word in NETWORK_GH), None)
    return None


def qualified(expr):
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return qualified(expr.value) + "." + expr.attr
    return ""


def literals(expr):
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [expr.value]
    if isinstance(expr, ast.Name) and expr.id.islower():
        return [expr.id]
    if isinstance(expr, ast.Call) and qualified(expr.func) in PROGRAMS:
        return [PROGRAMS[qualified(expr.func)]]
    return []


def argv(expr, lookup, seen=frozenset()):
    if isinstance(expr, ast.Starred):
        return argv(expr.value, lookup, seen)
    if isinstance(expr, ast.Name):
        value = lookup(expr)
        if value is not None and value not in seen:
            if words := argv(value, lookup, seen | {value}):
                return words
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return argv(expr.left, lookup, seen) + argv(expr.right, lookup, seen)
    if isinstance(expr, (ast.List, ast.Tuple)):
        return [word for element in expr.elts
                for word in (argv(element, lookup, seen) if isinstance(element, ast.Starred) else literals(element))]
    return literals(expr)


def parameters(node):
    args = node.args
    return {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
            if arg is not None}


def configured_driver(vector):
    if not isinstance(vector, (ast.List, ast.Tuple)) or len(vector.elts) < 2:
        return False
    program, action = vector.elts[:2]
    if literals(action) in (["version"], ["--version"], ["help"], ["--help"]):
        return False
    if qualified(program) in {"driver", "a.driver"}:
        return True
    return (isinstance(program, ast.Call) and qualified(program.func) == "str" and len(program.args) == 1
            and isinstance(program.args[0], ast.Call) and qualified(program.args[0].func) == "driver")


def python_sites(text):
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise AuditError(f"invalid Python source at line {error.lineno}") from None
    nodes = list(ast.walk(tree))
    source_functions = {node.name for node in nodes if isinstance(node, ast.FunctionDef)}
    aliases = {}
    openers = set()
    bindings = {}
    function_scopes = (ast.FunctionDef, ast.AsyncFunctionDef)
    parents = {child: node for node in nodes for child in ast.iter_child_nodes(node)}

    def scope(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node
        return tree

    def resolve(name):
        first, _, tail = name.partition(".")
        return aliases.get(first, first) + ("." + tail if tail else "")

    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = node.module + "." + alias.name
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bindings.setdefault((scope(node), target.id), []).append(node.value)
            if isinstance(node.value, ast.Call) and qualified(node.value.func) == "urllib.request.build_opener":
                openers.update(qualified(target) for target in targets)

    def lookup(name):
        level = scope(name)
        position = name.lineno, name.col_offset
        while True:
            values = bindings.get((level, name.id))
            if values:
                end = lambda value: (value.end_lineno, value.end_col_offset)
                return max((value for value in values if end(value) <= position), key=end, default=None)
            if level is tree or (isinstance(level, function_scopes) and name.id in parameters(level)):
                return None
            level = scope(level)
            while isinstance(level, ast.ClassDef):
                level = scope(level)

    def arguments(expr):
        return argv(expr, lookup)

    def returned(expr):
        if isinstance(expr, ast.Name):
            yield from returned(lookup(expr))
        elif isinstance(expr, ast.IfExp):
            yield from returned(expr.body)
            yield from returned(expr.orelse)
        elif isinstance(expr, (ast.List, ast.Tuple, ast.BinOp)):
            if call := command(arguments(expr)):
                yield expr.lineno, call, ast.get_source_segment(text, expr) or call
            elif isinstance(expr, (ast.Tuple, ast.List)):
                for item in expr.elts:
                    yield from returned(item)

    wrappers = {(scope(node), node.name): [] for node in nodes if isinstance(node, function_scopes)}
    for node in nodes:
        if not isinstance(node, ast.Call) or not node.args:
            continue
        owner = scope(node)
        if not isinstance(owner, function_scopes) or owner.args.vararg is None:
            continue
        runner = resolve(qualified(node.func))
        vector = node.args[0]
        if not (runner.startswith("subprocess.") or runner == "command"):
            continue
        if not isinstance(vector, (ast.List, ast.Tuple)) or not vector.elts:
            continue
        program = arguments(vector.elts[0])
        if not program or program[0].rsplit("/", 1)[-1] not in {"git", "gh"}:
            continue
        for index, element in enumerate(vector.elts[1:], 1):
            if isinstance(element, ast.Starred) and qualified(element.value) == owner.args.vararg.arg:
                prefix = program + [word for part in vector.elts[1:index] for word in arguments(part)]
                if command(prefix) is None:
                    consumed = len(owner.args.posonlyargs) + len(owner.args.args)
                    suffix = [word for part in vector.elts[index + 1:] for word in arguments(part)]
                    wrappers[scope(owner), owner.name].append((consumed, prefix, suffix))

    def templates(node, name):
        owner = scope(node)
        while True:
            if (owner, name) in wrappers:
                return wrappers[owner, name]
            if owner is tree:
                return ()
            owner = scope(owner)

    connections = {}
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            service = resolve(qualified(node.value.func))
            if service in {"http.client.HTTPConnection", "http.client.HTTPSConnection",
                           "socket.socket", "requests.Session", "httpx.Client", "httpx.AsyncClient"}:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    connections.setdefault((scope(node), qualified(target)), set()).add(service)
    for node in nodes:
        if isinstance(node, ast.Return):
            yield from returned(node.value)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if (isinstance(value, (ast.List, ast.Tuple, ast.BinOp))
                    and any(qualified(target) in {"argv", "args", "cmd", "command"} for target in targets)):
                if call := command(arguments(value)):
                    yield value.lineno, call, ast.get_source_segment(text, value)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                if PYTHON_SHEBANG.match(value.value):
                    template = PYTHON_TEMPLATE_VALUE.sub(r"\g<1>None", value.value)
                    for line, call, source in python_sites(template):
                        yield value.lineno + line - 1, call, source
                elif SHELL_SHEBANG.match(value.value):
                    for line, call, source in shell_sites(value.value):
                        yield value.lineno + line - 1, call, source
        if not isinstance(node, ast.Call):
            continue
        name = qualified(node.func)
        if isinstance(node.func, ast.Name) and (forwarding := templates(node, name)):
            source = ast.get_source_segment(text, node)
            for consumed, prefix, suffix in forwarding:
                words = [word for arg in node.args[consumed:] for word in arguments(arg)]
                if call := command([*prefix, *words, *suffix]):
                    yield node.lineno, call, source or call
            continue
        resolved = resolve(name)
        receiver = qualified(node.func.value) if isinstance(node.func, ast.Attribute) else ""
        services = connections.get((scope(node), receiver), set())
        method = name.rsplit(".", 1)[-1]
        call = None
        if services and method in {"connect", "request", "get", "post", "put", "patch", "delete",
                                   "send", "sendall", "sendto", "sendmsg"}:
            service = next(iter(services)) if len(services) == 1 else "network connection"
            call = service + "." + method
        elif (hit := HTTP.search(resolved + "(")) and hit[0] == resolved:
            if resolved == "socket.socket" and (
                any(qualified(arg) == "socket.AF_UNIX" for arg in node.args)
                or any(item.arg == "fileno" for item in node.keywords)
            ):
                continue
            call = resolved
        elif name == "post.comment":
            call = "gh issue comment"
        elif name.endswith(".open") and (
            receiver in openers or receiver.split(".")[-1] == "opener"
            or (isinstance(node.func.value, ast.Call)
                and qualified(node.func.value.func) == "urllib.request.build_opener")
        ):
            call = "urllib.request.OpenerDirector.open"
        else:
            tool = name.rsplit(".", 1)[-1]
            process = (resolved in {"subprocess.run", "subprocess.Popen", "subprocess.call",
                                    "subprocess.check_call", "subprocess.check_output"}
                       or tool in {"run", "command", "run_out", "check_output", "Popen", "run_with_headers"})
            if tool in GIT_WRAPPERS or (tool == "out" and "git" in source_functions):
                words = [word for arg in node.args for word in arguments(arg)]
                call = command(["git", *words])
            elif name == "os.system" or any(
                option.arg == "shell" and isinstance(option.value, ast.Constant)
                and option.value.value is True for option in node.keywords
            ):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    for offset, operation, source in shell_sites(node.args[0].value):
                        yield node.lineno + offset - 1, operation, source
            elif process:
                for arg in node.args:
                    if call := command(arguments(arg)):
                        break
                if not call and node.args:
                    prefix = arguments(node.args[0])
                    if prefix[:1] in (["boat"], ["sprites"], ["room-cli"]):
                        call = prefix[0]
                    elif (prefix[:1] == ["gh"] and isinstance(node.args[0], (ast.List, ast.Tuple))
                          and any(isinstance(item, ast.Starred) for item in node.args[0].elts)):
                        call = "gh (delegated arguments)"
                    elif configured_driver(node.args[0]):
                        call = "configured driver"
            if not call and tool not in PROGRAMS:
                words = [word for arg in node.args for word in literals(arg)]
                if tool in {"gh", "gh_api", "gh_json"}:
                    words.extend(word for arg in node.args if isinstance(arg, (ast.List, ast.Tuple)) for word in arguments(arg))
                call = command([tool, *words])
        if call:
            yield node.lineno, call, ast.get_source_segment(text, node) or call


def rust_sites(text, relative):
    tokens = list(RUST_TOKEN.finditer(text))
    excluded = set()
    for index, token in enumerate(tokens):
        if token.group() != "#" or [t.group() for t in tokens[index + 1:index + 7]] != [
            "[", "cfg", "(", "test", ")", "]"
        ]:
            continue
        depth = 0
        for position in range(index + 7, len(tokens)):
            word = tokens[position].group()
            excluded.add(position)
            if word == "{":
                depth += 1
            elif word == "}":
                depth -= 1
                if depth == 0:
                    break
            elif word == ";" and depth == 0:
                break
    for index, token in enumerate(tokens):
        if index in excluded:
            continue
        name = token["ident"]
        if not name:
            continue
        name = re.sub(r"\s+", "", name)
        tail = tokens[index + 1:index + 2]
        if tail and tail[0].group() == "(":
            hit = HTTP.search(name + "(")
            if hit:
                yield text.count("\n", 0, token.start()) + 1, hit[0], name
        if not tail or tail[0].group() != "(":
            continue
        if name.endswith(("Command::new", "Invocation::new", "Invocation::github")):
            segment = text[token.start():].split(";", 1)[0]
            words = re.findall(r'"([^"\n]+)"', segment)
            if name.endswith("Invocation::new") and (
                relative.startswith("crates/adapters/github/")
                or "openwiz_adapter_github" in name
            ):
                words.insert(0, "gh")
            call = command(words)
            if not call and name.endswith("Command::new") and relative.startswith("crates/adapters/github/"):
                if ".args(invocation.argv())" in segment:
                    call = "gh allowed invocation"
                elif "CURL_PROGRAM" in segment:
                    call = "curl"
            if not call and name.endswith("Command::new") and relative == "crates/adapters/cloudroom/src/process.rs":
                if ".args(invocation.argv())" in segment or ".args(args)" in segment:
                    call = "room-cli allowed invocation"
            if call:
                yield text.count("\n", 0, token.start()) + 1, call, segment


def shell_words(line):
    lexer = shlex.shlex(line, posix=True, punctuation_chars="();|&<>")
    lexer.whitespace_split = True
    return list(lexer)


def shell_command(words):
    if words and words[0].rsplit("/", 1)[-1] == "gh":
        arguments = iter(words[1:])
        for argument in arguments:
            if argument in ("--help", "--version", "-h"):
                return None
            if argument in ("-R", "--repo", "--hostname"):
                next(arguments, None)
            elif not argument.startswith("-"):
                if argument.startswith("$") or (argument == "auth" and next(arguments, "").startswith("$")):
                    return "gh (delegated arguments)"
                break
    return command(words)


def shell_sites(text):
    lines = text.splitlines()
    if "python_below = True" in lines:
        split = lines.index("python_below = True") + 1
        yield from shell_sites("\n".join(lines[:split - 1]))
        for line, call, source in python_sites("\n".join(lines[split:])):
            yield split + line, call, source
        return
    i = 0
    while i < len(lines):
        start = i
        statement = lines[i]
        i += 1
        while statement.endswith("\\") and i < len(lines):
            statement = statement[:-1] + " " + lines[i].lstrip()
            i += 1
        try:
            words = shell_words(statement)
        except ValueError:
            words = []
        segment = []
        for word in (*words, ";"):
            if word and all(c in "();|&<>" for c in word):
                while segment and (segment[0] in {
                    "then", "do", "if", "elif", "else", "exec", "command", "env", "!", "{"
                } or re.fullmatch(r"[A-Za-z_]\w*=.*", segment[0])):
                    segment.pop(0)
                if call := shell_command(segment):
                    yield start + 1, call, " ".join(segment)
                segment = []
            else:
                segment.append(word)
        mark = HEREDOC.search(statement) if words else None
        if mark:
            beginning = i
            while i < len(lines) and lines[i].strip() != mark[1]:
                i += 1
            if any(re.fullmatch(r"(?:.*/)?python(?:3(?:\.\d+)?)?", word) for word in words):
                for line, call, source in python_sites("\n".join(lines[beginning:i])):
                    yield beginning + line, call, source
            if i < len(lines):
                i += 1


def javascript_args(tokens, index):
    if index + 4 >= len(tokens):
        return None
    program = tokens[index + 2]
    if not program.group("string") or tokens[index + 3][0] != ",":
        return None
    tool = program[0][1:-1]
    if tokens[index + 4][0] != "[":
        return command([tool]) or ({"gh": "gh (delegated arguments)", "git": "git (delegated arguments)"}).get(tool)
    words = [tool]
    for entry in tokens[index + 5:]:
        if entry[0] == "]":
            break
        if entry.group("string"):
            words.append(entry[0][1:-1])
    return command(words)


def javascript_tokens(text):
    position = 0
    previous = ""
    while token := JS_TOKEN.match(text, position):
        if token[0] == "/" and previous in JS_REGEX_AFTER and (literal := JS_REGEX.match(text, position)):
            position = literal.end()
            previous = "literal"
            continue
        position = token.end()
        if not token.group("skip"):
            previous = token[0]
            yield token


def javascript_sites(text):
    tokens = list(javascript_tokens(text))
    for index, token in enumerate(tokens[:-1]):
        if tokens[index + 1][0] != "(" or (index and tokens[index - 1][0] == "function"):
            continue
        receiver = tokens[index - 2][0] if index >= 2 and tokens[index - 1][0] == "." else None
        if token[0] in JS_SPAWN:
            call = javascript_args(tokens, index)
        elif token[0] in JS_NETWORK:
            call = token[0]
        elif receiver in JS_CLIENTS and token[0] in JS_METHODS:
            call = f"{receiver}.{token[0]}"
        else:
            continue
        if call:
            depth = 0
            for end in tokens[index + 1:]:
                depth += (end[0] == "(") - (end[0] == ")")
                if depth == 0:
                    break
            else:
                raise AuditError("unterminated JavaScript call")
            start = tokens[index - 2] if receiver else token
            yield text.count("\n", 0, start.start()) + 1, call, text[start.start():end.end()]


def source_files(root, roots):
    def refused(error):
        raise error

    for name in roots:
        start = root / name
        if not start.is_dir() or start.is_symlink():
            raise AuditError(f"missing or unsafe source root: {name}")
        for directory, dirs, files in os.walk(start, onerror=refused):
            dirs[:] = sorted(d for d in dirs if d not in UNSHIPPED
                             and not d.startswith(".") and not (Path(directory) / d).is_symlink())
            for file in sorted(files):
                path = Path(directory) / file
                if (file in {"test.py", "test.sh"} or file.startswith(("test_", "test-", "."))
                        or file.endswith(("_test.py", "_tests.rs", ".test.js", ".test.mjs", ".test.cjs"))
                        ):
                    continue
                if path.suffix in (".rs", ".py", ".sh", ".js", ".mjs", ".cjs") or not path.suffix:
                    if path.is_symlink() or not path.is_file():
                        raise AuditError(f"unsafe source file: {path.relative_to(root).as_posix()}")
                    yield path


def scan(root, roots=SOURCE_ROOTS):
    result = []
    repeats = Counter()
    try:
        for path in source_files(root, roots):
            relative = path.relative_to(root).as_posix()
            try:
                text = path.read_text(encoding="utf-8")
                if path.suffix == ".rs":
                    sites = rust_sites(text, relative)
                elif path.suffix == ".py" or PYTHON_SHEBANG.match(text):
                    sites = python_sites(text)
                elif path.suffix == ".sh" or SHELL_SHEBANG.match(text):
                    sites = shell_sites(text)
                elif path.suffix in (".js", ".mjs", ".cjs"):
                    sites = javascript_sites(text)
                else:
                    continue
                for line, call, source in sorted(set(sites)):
                    key = hashlib.sha256(" ".join(source.split()).encode()).hexdigest()[:16]
                    repeats[relative, call, key] += 1
                    result.append(Site(relative, line, call, f"{key}-{repeats[relative, call, key]}"))
            except (AuditError, OSError, UnicodeError) as error:
                detail = str(error) if isinstance(error, AuditError) else "cannot read source"
                raise AuditError(f"{relative}: {detail}") from None
    except OSError:
        raise AuditError("cannot traverse source tree") from None
    return result


def unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise AuditError("repeated JSON field")
    return record


def policy_rows(path):
    chunks = re.findall(r"```json\n(.*?)\n```", path.read_text(encoding="utf-8"), re.S)
    if len(chunks) != 1:
        raise AuditError("cannot locate the telemetry policy")
    policy = json.loads(chunks[0], object_pairs_hook=unique)
    if (not isinstance(policy, dict) or set(policy) != {"reason_forms", "opt_in_rows"}
            or policy["reason_forms"] != ["owner-started: <what>", "opt-in: <settings row>"]
            or not isinstance(policy["opt_in_rows"], dict)):
        raise AuditError("unrecognized telemetry policy")
    return policy["opt_in_rows"]


def valid_reason(reason, rows):
    if not isinstance(reason, str) or reason != reason.strip() or not reason.isprintable():
        return False
    if reason.startswith("owner-started: "):
        return bool(reason.removeprefix("owner-started: "))
    if re.fullmatch(r"breach: #[1-9][0-9]*", reason):
        return True
    if not reason.startswith("opt-in: "):
        return False
    row = reason.removeprefix("opt-in: ")
    if row == "channels.t3" or (row.startswith("channels.") and len(row.removeprefix("channels.")) > 40):
        return False
    for template in rows:
        pattern = re.escape(template).replace("<channel>", r"[a-z0-9]+(?:-[a-z0-9]+)*")
        pattern = pattern.replace("<key>", r"[A-Za-z0-9_-]{1,32}")
        if re.fullmatch(pattern, row):
            return True
    return False


def compare(sites, allowed, policy):
    rows = policy_rows(policy)
    if not isinstance(allowed, list):
        raise AuditError("inventory must be an array")
    allowed_keys = set()
    problems = []
    keys = {(s.path, s.call, s.fingerprint): s for s in sites}
    for row in allowed:
        if (not isinstance(row, dict) or set(row) != {"path", "call", "site", "reason"}
                or not all(isinstance(row[k], str) and row[k].isprintable()
                           for k in ("path", "call", "site"))):
            raise AuditError("invalid inventory row")
        key = row["path"], row["call"], row["site"]
        if key in allowed_keys:
            raise AuditError("duplicate inventory row")
        allowed_keys.add(key)
        if not valid_reason(row["reason"], rows):
            problems.append(f"invalid reason: {row['path']} {row['call']}")
        if key not in keys:
            problems.append(f"stale: {row['path']} {row['call']} {row['site']}")
    for site in sites:
        if (site.path, site.call, site.fingerprint) not in allowed_keys:
            problems.append(f"unlisted: {site.path}:{site.line} {site.call} {site.fingerprint}")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the offline outbound call inventory.")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        allowed = json.loads((args.root / "tools/egress-audit/allowed.json").read_text(encoding="utf-8"),
                             object_pairs_hook=unique)
        sites = scan(args.root)
        problems = compare(sites, allowed, POLICY)
    except (AuditError, OSError, ValueError, RecursionError) as error:
        detail = str(error) if isinstance(error, AuditError) else "cannot read the audit inputs"
        print(f"egress audit: {detail}", file=sys.stderr)
        return 1
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    for row in allowed:
        if row["reason"].startswith("breach: "):
            print(f"{row['reason']} {row['path']} {row['call']}")
    print(f"egress audit: {len(sites)} call sites checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())

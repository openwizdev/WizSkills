#!/usr/bin/env python3
import argparse
import base64
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

sys.dont_write_bytecode = True
STATUS = importlib.util.spec_from_file_location("ping_status", Path(__file__).with_name("status.py"))
status = importlib.util.module_from_spec(STATUS)
STATUS.loader.exec_module(status)
grants = status.load_read_helper("grants")

NUMBER = r"[1-9][0-9]{0,9}"
AGENT = re.compile(rf"(?:(builder|fleet)-({NUMBER})|(reviewer|fixer)-({NUMBER})-({NUMBER}))")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+")
SHA = r"[0-9a-f]{40}"
STARTED = re.compile(r"launch-fleet: (?:started|start checked, branch ([A-Za-z0-9._/-]+))")
OLD_ARCHIVE = re.compile(r"launch-fleet: old builder archived, start ([1-9][0-9]*)")
START_REVIEW = re.compile(rf"launch-fleet: review started {SHA}(?:: .+)?")
GAVE_UP = re.compile(rf"launch-fleet: review given up {SHA}(?:: .+)?")
FRESH_START = re.compile(rf"launch-fleet: findings sent {SHA}: fresh round started, branch \S+")
FRESH_CLAIM = re.compile(rf"launch-fleet: fresh starting {SHA}\b")
FRESH_FAILED = re.compile(r"launch-fleet: fresh (?:failed|refused|withdrawn)\b")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z")
PRIVATE_OR_CONTROL = re.compile(
    r"@|(?:thr|thread|loop|proj|prj|mch|usr|acct|auto|org|cr)_[a-z0-9]"
    r"|(?:gh[pousr]_|github_pat_|xox[baprs]-|sk-[a-z0-9]|AKIA[0-9A-Z]{16}|eyJ[a-z0-9_-]{8,}\.)"
    r"|-----BEGIN|(?:/home/|/Users/)|\b[A-Za-z0-9_-]{40,}\b"
    r"|\b(?:key|api[_ -]?key|password|secret|(?:access[_ -]?)?token|"
    r"credential|account|login|transcript|authorization|assistant|user|system|developer|tool)\s*[:=]"
    r"|(?:launch-fleet|openwiz):|\b(?:re|un)?claim(?:s|ed|ing)?\b",
    re.IGNORECASE,
)
ACTIONS = (r"start|stop|restart|resume|cancel|merge|approve|release|deploy|dispatch|"
           r"assign|terminate|archive|enqueue|ignore|execute|run")
CONTROL = re.compile(
    rf"(?:^|[.!?;]\s*|\b(?:please|kindly)\s+|\b(?:can|could|would|will) you\s+)(?:{ACTIONS})\b"
    rf"|\b(?:{ACTIONS})\s+(?:work\b|(?:this|the) (?:ticket|pr|pull request)\b|"
    r"(?:the )?(?:builder|reviewer|fixer|fleet)\b|#[0-9]+\b)",
    re.IGNORECASE,
)
HEADER = "openwiz:ping v1"

FIELDS = "pageInfo { hasNextPage } nodes"
REF = "number repository { nameWithOwner }"
PULL = (f"number state isDraft headRefName baseRefName repository {{ nameWithOwner isPrivate defaultBranchRef {{ name }} }} "
        f"closingIssuesReferences(first: 100) {{ {FIELDS} {{ {REF} }} }}")
ISSUE = (f"query PingIssue($owner: String!, $repo: String!, $number: Int!) {{ "
         f"repository(owner: $owner, name: $repo) {{ isPrivate issue(number: $number) {{ number state parent {{ number }} "
         f"subIssues(first: 100) {{ {FIELDS} {{ {REF} }} }} "
         f"closedByPullRequestsReferences(first: 100, includeClosedPrs: true) {{ {FIELDS} {{ {PULL} }} }} }} }} }}")
PULLS = (f"query PingPulls($owner: String!, $number: Int!) {{ repositoryOwner(login: $owner) {{ "
         f"repositories(first: 100, privacy: PUBLIC) {{ totalCount {FIELDS} {{ nameWithOwner "
         f"item: issueOrPullRequest(number: $number) {{ __typename ... on PullRequest {{ {PULL} }} }} }} }} }} }}")


class Refused(Exception):
    pass


class Unreadable(Refused):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def agent(name):
    match = AGENT.fullmatch(name)
    require(match is not None, "use one derived agent name")
    role, issue, pr_role, pr, round_no = match.groups()
    number = int(issue or pr)
    require(number <= 2147483647, "agent number is out of range")
    return role or pr_role, number, int(round_no or 1)


def message(text):
    normalized = unicodedata.normalize("NFKC", text)
    require(text.strip() and all(not unicodedata.category(ch).startswith("C") and ch not in "\u2028\u2029" for ch in text),
            "use one nonblank line of ordinary text")
    require(not (PRIVATE_OR_CONTROL.search(normalized) or CONTROL.search(normalized.strip())),
            "pings cannot carry private data, mentions, or work instructions")
    return text


def wire(sender, target, text):
    if sender != "wiz":
        agent(sender)
    agent(target)
    return f"{HEADER}\nSender: {sender}\nTarget: {target}\nMessage: {message(text)}"


def pending(body):
    lines = body.split("\n")
    if len(lines) != 4 or lines[0] != HEADER:
        return None
    fields = ("Sender: ", "Target: ", "Message: ")
    if not all(line.startswith(key) for line, key in zip(lines[1:], fields)):
        return None
    sender, target, text = (line[len(key):] for line, key in zip(lines[1:], fields))
    try:
        wire(sender, target, text)
    except Refused:
        return None
    return sender, target, text


def nodes(connection):
    found = connection["nodes"]
    if (connection["pageInfo"]["hasNextPage"] is not False or not isinstance(found, list)
            or not all(isinstance(row, dict) for row in found)):
        raise Unreadable("GitHub returned an incomplete list")
    return found


def repository(node):
    name = node["repository"]["nameWithOwner"]
    require(REPO.fullmatch(name) and name.split("/")[1] not in (".", ".."), "GitHub returned an invalid repository")
    return name.lower()


def reference(node):
    number = node["number"]
    if type(number) is not int or not 1 <= number <= 2147483647:
        raise Unreadable("GitHub returned an invalid record number")
    return repository(node), number


def comments_path(location):
    repo, number = location
    return f"repos/{repo}/issues/{number}/comments"


def author(comment, allowed):
    return grants.authored((comment.get("user") or {}).get("login"), allowed)


def query(document, variables, missing_pulls=False):
    run = subprocess.run(["gh", "api", "--method", "POST", "graphql", "--input", "-"],
                         input=json.dumps({"query": document, "variables": variables}),
                         capture_output=True, text=True, timeout=60)
    answer = json.loads(run.stdout)
    errors = answer.get("errors", [])
    if missing_pulls:
        repos = nodes(answer["data"]["repositoryOwner"]["repositories"])
        missing = [["repositoryOwner", "repositories", "nodes", i, "item"]
                   for i, row in enumerate(repos) if row["item"] is None]
        if (len(errors) != len(missing) or any(error.get("type") != "NOT_FOUND" for error in errors)
                or any(sum(error.get("path") == path for error in errors) != 1 for path in missing)
                or (run.returncode not in (0, 1)) or (run.returncode and not errors)):
            raise Unreadable("could not read matching pull requests")
    elif run.returncode or errors:
        raise Unreadable("could not read the named issue")
    return answer["data"]


def rounds(lines):
    spans = []
    for line in lines:
        if START_REVIEW.fullmatch(line):
            if spans:
                spans[-1] = False
            spans.append(True)
        elif GAVE_UP.fullmatch(line):
            require(spans and spans[-1], "the reviewer start history is ambiguous")
            spans[-1] = False
    return spans


def fresh_fixer(lines):
    found = None
    for line in lines:
        if FRESH_CLAIM.match(line) or FRESH_FAILED.match(line):
            found = False
        elif FRESH_START.match(line):
            found = True
    return found


class Records:
    def __init__(self, repo):
        self.repo = repo.lower()
        self.owner, self.name = self.repo.split("/")

    @lru_cache
    def authors(self, repo):
        try:
            data = status.get(f"repos/{repo}/contents/docs/agents/fleet.md")
        except status.Failed as error:
            if repo != self.repo and "HTTP 404" in str(error):
                return self.authors(self.repo)
            raise
        require(data["encoding"] == "base64", "cannot read record authors")
        encoded = "".join(data["content"].splitlines())
        return grants.record_authors(base64.b64decode(encoded, validate=True).decode("utf-8"))

    @lru_cache
    def comments(self, location):
        path = comments_path(location)
        result = status.ghcache.pages(f"{path}?per_page=100")
        ids = [c["id"] for c in result]
        require(all(type(i) is int and i > 0 for i in ids) and len(ids) == len(set(ids)),
                "GitHub returned an incomplete comment list")
        require(all(isinstance(c["body"], str) and STAMP.fullmatch(c["created_at"]) for c in result),
                "GitHub returned an unreadable comment")
        return sorted(result, key=lambda c: (c["created_at"], c["id"]))

    def trusted_lines(self, location):
        trusted = self.authors(location[0])
        return [(c["id"], c["body"].partition("\n")[0]) for c in self.comments(location) if author(c, trusted)]

    def lines(self, location):
        return [line for _, line in self.trusted_lines(location)]

    @lru_cache
    def issue(self, number):
        result = query(ISSUE, {"owner": self.owner, "repo": self.name, "number": number})["repository"]
        item = result["issue"]
        require(result["isPrivate"] is False and item and item["number"] == number, "no readable public issue")
        require(item["state"] in ("OPEN", "CLOSED"), "issue state is unavailable")
        return item

    def closing(self, number):
        found = []
        for pull in nodes(self.issue(number)["closedByPullRequestsReferences"]):
            refs = nodes(pull["closingIssuesReferences"])
            if (self.repo, number) in map(reference, refs):
                require(pull["repository"]["isPrivate"] is False, "the closing pull request is not public")
                found.append(pull)
        merged = [pr for pr in found if pr["state"] == "MERGED"
                  and pr["baseRefName"] == (pr["repository"]["defaultBranchRef"] or {}).get("name")]
        choices = merged or [pr for pr in found if pr["state"] == "OPEN"]
        require(len(choices) <= 1, "the ticket has ambiguous closing pull requests")
        return choices[0] if choices else None

    @lru_cache
    def numbered_pulls(self, number):
        found = query(PULLS, {"owner": self.owner, "number": number}, missing_pulls=True)
        collection = found["repositoryOwner"]["repositories"]
        entries = nodes(collection)
        names = {r["nameWithOwner"].lower() for r in entries}
        if len(entries) != collection["totalCount"] or len(names) != len(entries) or self.repo not in names:
            raise Unreadable("the public repository list is incomplete")
        pulls = []
        for row in entries:
            pull = row["item"]
            if pull and pull["__typename"] == "PullRequest":
                if reference(pull) != (row["nameWithOwner"].lower(), number) or pull["repository"]["isPrivate"] is not False:
                    raise Unreadable("GitHub returned an unexpected pull request")
                pulls.append(pull)
        return pulls

    @lru_cache
    def resolve(self, name):
        role, number, round_no = agent(name)
        if role in ("builder", "fleet"):
            location = self.repo, number
            require(self.issue(number)["state"] == "OPEN", "the agent's issue is closed")
            if role == "fleet":
                require(f"launch-fleet: fleet active, loop fleet-{number}" in self.lines(location),
                        "fleet has no confirmed start")
                return location
            started = None
            for ident, line in self.trusted_lines(location):
                if match := STARTED.fullmatch(line):
                    started = ident, match[1]
                elif (archived := OLD_ARCHIVE.fullmatch(line)) and started and archived[1] == str(started[0]):
                    started = None
                elif line.startswith(("launch-fleet: archived", "launch-fleet: starting",
                                      "launch-fleet: start refused", "launch-fleet: start not tried",
                                      "launch-fleet: start failed", "launch-fleet: start withdrawn")):
                    started = None
            require(started, "builder has no confirmed active start")
            pull = self.closing(number)
            if pull:
                require(pull["state"] == "OPEN" and (not started[1] or started[1] == pull["headRefName"]),
                        "builder is not assigned to the current pull request")
                require(not any(FRESH_START.match(line) for line in self.lines(reference(pull))),
                        "builder was replaced by the fresh fixer")
            return location

        matches = []
        saw_multi_ticket = False
        for pull in self.numbered_pulls(number):
            if pull["state"] != "OPEN":
                continue
            tickets = [n for repo, n in map(reference, nodes(pull["closingIssuesReferences"])) if repo == self.repo]
            if not tickets:
                continue
            multi_ticket = len(tickets) > 1
            saw_multi_ticket |= multi_ticket
            location = reference(pull)
            lines = self.lines(location)
            if role == "reviewer":
                spans = rounds(lines)
                if round_no > len(spans):
                    continue
                active = spans[round_no - 1]
            else:
                state = fresh_fixer(lines)
                if round_no != 2 or state is None:
                    continue
                active = state
            if not multi_ticket or active:
                matches.append((location, active, tickets))
        require(len(matches) == 1, "pull request has ambiguous tracker tickets" if not matches and saw_multi_ticket
                else "pull request agent is unknown or ambiguous")
        location, active, tickets = matches[0]
        require(len(tickets) == 1, "pull request has ambiguous tracker tickets")
        require(active, "pull request agent is not active")
        selected = self.closing(tickets[0])
        require(selected and reference(selected) == location, "pull request is no longer assigned to its ticket")
        return location

    def due(self, spec):
        issue = self.issue(spec)
        if issue["state"] == "CLOSED":
            return []
        locations = {(self.repo, spec)}
        for member in nodes(issue["subIssues"]):
            repo, number = reference(member)
            require(repo == self.repo, "the spec has a ticket outside the tracker")
            locations.add((repo, number))
            pull = self.closing(number)
            if pull and pull["state"] == "OPEN":
                locations.add(reference(pull))
        found = []
        for location in sorted(locations):
            for comment in self.comments(location):
                ping = pending(comment["body"])
                if not ping or not author(comment, self.authors(location[0])):
                    continue
                sender, target, text = ping
                role, number, _ = agent(target)
                if number != location[1] or (role in ("builder", "fleet") and location[0] != self.repo):
                    continue
                try:
                    resolved = self.resolve(target)
                except Unreadable:
                    raise
                except Refused:
                    continue
                if resolved == location:
                    found.append({"repo": location[0], "number": location[1], "id": comment["id"],
                                  "sender": sender, "target": target, "message": text})
        return found


def send(records, sender, target, text):
    body = wire(sender, target, text)
    location = records.resolve(target)
    if sender != "wiz":
        records.resolve(sender)
    repo, number = location
    allowed = records.authors(repo)
    login = status.viewer()
    require(login is None or grants.authored(login, allowed), "acting GitHub login is not a record author")
    seen = {comment["id"] for comment in records.comments(location)}
    try:
        made = status.send("POST", comments_path(location), {"body": body})
        ident = made["id"]
        if type(ident) is not int or ident <= 0 or ident in seen:
            raise Unreadable("no new comment receipt")
        path = f"repos/{repo}/issues/comments/{ident}"
        confirmed = status.get(path)
        if confirmed["id"] != ident or confirmed["body"] != body:
            raise Unreadable("could not verify the new comment")
        if not author(confirmed, allowed):
            status.send("DELETE", path)
            raise Refused("the untrusted GitHub actor's comment was removed")
    except (Unreadable, status.Failed, status.ghcache.Error, KeyError, TypeError, AttributeError, ValueError, OSError):
        raise Refused(f"the write outcome is unknown for {repo}#{number}; reconcile before retrying") from None
    return {"repo": repo, "number": number, "id": ident}


class Arguments(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "ping.py: expected send <agent> <message> --sender <name> or due <spec>\n")


def main():
    parser = Arguments()
    parser.add_argument("--repo", default=os.environ.get("GH_REPO", ""))
    verbs = parser.add_subparsers(dest="command", required=True)
    outgoing = verbs.add_parser("send")
    outgoing.add_argument("target")
    outgoing.add_argument("message")
    outgoing.add_argument("--sender", required=True)
    verbs.add_parser("due").add_argument("spec")
    args = parser.parse_args()
    try:
        require(REPO.fullmatch(args.repo) and args.repo.split("/")[1] not in (".", ".."), "set GH_REPO to the public tracker")
        records = Records(args.repo)
        if args.command == "send":
            result = send(records, args.sender, args.target, args.message)
        else:
            _, number, _ = agent(f"fleet-{args.spec}")
            result = records.due(number)
        print(json.dumps(result, ensure_ascii=False))
    except Refused as error:
        print(f"ping.py: {error}", file=sys.stderr)
        return 1
    except (status.Failed, status.ghcache.Error, ValueError, KeyError, TypeError, OSError, AttributeError, subprocess.TimeoutExpired):
        print("ping.py: GitHub records could not be read completely", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

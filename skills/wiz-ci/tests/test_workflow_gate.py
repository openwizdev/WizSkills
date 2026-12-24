import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci_climb.py"
CI = ".github/workflows/ci.yml"
WORKFLOW = """\
name: CI
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
env:
  NODE_ENV: test
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - run: npm ci
      - run: npm run lint
      - name: Audit
        run: npm audit
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    strategy:
      matrix:
        node: [20, 22]
    steps:
      - uses: actions/checkout@v4
      - run: npm ci
      - run: npm test
      - name: Report
        if: always()
        run: |
          # keep this report
          node report.js
  unit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: npm ci
      - run: npx jest --ci
  e2e:
    runs-on: ubuntu-latest
    steps:
      - run: make smoke
        continue-on-error: true
      - run: npx playwright test
      - uses: actions/upload-artifact@v4
        with:
          name: results
          overwrite: true
  tools:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        id: node
        with:
          node-version: 20
      - run: make tools
        if: steps.node.outputs.cache-hit != 'true'
      - uses: actions/setup-python@v5
        with:
          python-version: 3.12
      - uses: actions/setup-node@v4
        with:
          Cache: ''
      - run: make once
        if: strategy.job-total == 1
      - run: npx vitest run
  docs:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v4 # zizmor: ignore[artipacked]
      # zizmor: ignore[docs]
      - run: make docs
      - run: make links
      - run: make spelling
        timeout-minutes: 9
  check:
    needs: [lint, test, unit]
    if: always()
    runs-on: ubuntu-latest
    steps:
      - run: test "${{ contains(needs.*.result, 'failure') }}" = false
"""
FILES = {
    CI: WORKFLOW,
    ".github/workflows/audit.yml": "on: push\njobs:\n  audit:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm audit\n",
    ".github/actions/test/action.yml": "runs:\n  using: composite\n  steps:\n    - run: npm test\n      shell: bash\n",
    "package-lock.json": "{}\n",
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
    "package.json": '{"scripts": {"test": "jest"}}\n',
    "jest.config.js": "module.exports = { testTimeout: 5000 }\n",
    "tests/test_a.py": "def test_a():\n    assert slow() == 1\n\n\ndef test_old():\n    assert True\n",
    "tests/a.test.js": "it('a', () => { expect(1).toBe(1) })\n",
    "docs/agents/fleet.md": "## Protected paths\n\n* `one.json` and `two.json`\n1. `.github/workflows/release.yml`\n",
    ".github/workflows/release.yml": "on: push\njobs:\n  release:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30\n    steps:\n      - run: make\n",
}
LINT_JOB = WORKFLOW[WORKFLOW.index("  lint:\n"):WORKFLOW.index("  test:\n")]
CACHE = """\
      - uses: actions/cache@v4
        with:
          path: ~/.npm/_cacache
          key: npm-${{ runner.os }}-${{ hashFiles('package-lock.json') }}
"""


def edit(old, new, count=1):
    return {CI: (old, new, count)}


def before_test(step):
    return edit("      - run: npm ci\n      - run: npm test\n", step + "      - run: npm ci\n      - run: npm test\n")


def shard(values="[1, 2, 3]", of="3", extra="", command="npx jest --ci", dim="shard"):
    return edit(
        "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: npm ci\n      - run: npx jest --ci\n",
        f"  unit:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        {dim}: {values}\n{extra}    steps:\n"
        f"      - uses: actions/checkout@v4\n      - run: npm ci\n      - run: {command} --shard=${{{{ matrix.{dim} }}}}/{of}\n",
    )


WEAKER = {
    "job deleted": edit(LINT_JOB, ""),
    "audit step deleted": edit("      - name: Audit\n        run: npm audit\n", ""),
    "job renamed": edit("  lint:\n", "  style:\n"),
    "test ignored with or true": edit("run: npm test\n", "run: npm test || true\n"),
    "test ignored with exit 0": edit("run: npm test\n", "run: npm test; exit 0\n"),
    "test ignored with a colon": edit("run: npm test\n", "run: npm test || :\n"),
    "test ignored with set +e": edit("      - run: npm test\n", "      - run: |\n          set +e\n          npm test\n          echo done\n"),
    "test piped away": edit("run: npm test\n", "run: npm test | tee log\n"),
    "test sent to background": edit("run: npm test\n", "run: npm test &\n"),
    "test echoed": edit("run: npm test\n", "run: echo npm test\n"),
    "shell that ignores errors": edit("      - run: npm test\n", "      - run: npm test\n        shell: bash {0}\n"),
    "job default shell": edit("  test:\n    runs-on", "  test:\n    defaults: {run: {shell: 'bash {0}'}}\n    runs-on"),
    "continue-on-error expression": edit("      - run: npm test\n", "      - run: npm test\n        continue-on-error: ${{ true }}\n"),
    "continue-on-error string": edit("      - run: npm test\n", "      - run: npm test\n        continue-on-error: 'true'\n"),
    "continue-on-error quoted key": edit("      - run: npm test\n", "      - run: npm test\n        \"continue-on-error\": yes\n"),
    "continue-on-error on the job": edit("  test:\n", "  test:\n    continue-on-error: ${{ matrix.node == 20 }}\n"),
    "needs narrowed": edit("needs: [lint, test, unit]", "needs: [test]"),
    "needs removed": edit("    needs: [lint, test, unit]\n", ""),
    "pull request trigger removed": edit("  pull_request:\n", ""),
    "trigger path filter": edit("  pull_request:\n", "  pull_request:\n    paths: ['src/**']\n"),
    "trigger paths ignored": edit("  pull_request:\n", "  pull_request:\n    paths-ignore: ['**.md']\n"),
    "trigger types narrowed": edit("  pull_request:\n", "  pull_request:\n    types: [labeled]\n"),
    "trigger branches narrowed": edit("branches: [main]", "branches: [release]"),
    "step if false in a list item": edit("      - name: Audit\n", "      - if: false\n        name: Audit\n"),
    "step if false expression": edit("      - name: Audit\n", "      - name: Audit\n        if: ${{ false }}\n"),
    "step if never true": edit("      - name: Audit\n", "      - name: Audit\n        if: github.event_name == 'never'\n"),
    "job if": edit("  lint:\n", "  lint:\n    if: github.ref == 'refs/heads/main'\n"),
    "gate job always removed": edit("    if: always()\n    runs-on", "    runs-on"),
    "gate condition loosened": edit("= false", "!= maybe"),
    "report no longer always": edit("        if: always()\n        run: |", "        run: |"),
    "matrix leg removed": edit("node: [20, 22]", "node: [22]"),
    "matrix leg excluded": edit("        node: [20, 22]\n", "        node: [20, 22]\n        exclude: [{node: 20}]\n"),
    "tests filtered": edit("npx jest --ci", "npx jest --ci --testPathPattern fast"),
    "tests allowed to be empty": edit("npx jest --ci", "npx jest --ci --passWithNoTests"),
    "pytest filter": edit("run: npm test\n", "run: pytest -k 'not slow'\n"),
    "env changed": edit("NODE_ENV: test", "NODE_ENV: production"),
    "env added": edit("  NODE_ENV: test\n", "  NODE_ENV: test\n  SKIP_SLOW: 1\n"),
    "runner changed": edit("    runs-on: ubuntu-latest\n    timeout-minutes: 20\n", "    runs-on: self-hosted\n    timeout-minutes: 20\n"),
    "action swapped": edit("actions/setup-node@v4", "someone/setup-node@v4"),
    "checkout pinned to old code": edit("  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n",
                                       "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n        with:\n          ref: v1\n"),
    "concurrency cancels runs": edit("permissions:\n", "concurrency:\n  group: ci\n  cancel-in-progress: true\npermissions:\n"),
    "steps reordered": edit("      - run: npm ci\n      - run: npm test\n", "      - run: npm test\n      - run: npm ci\n"),
    "duplicate key hides a command": edit("        run: npm audit\n", "        run: npm audit\n        run: 'true'\n"),
    "anchor and alias": edit("      - run: npm test\n", "      - &t\n        run: npm test\n      - *t\n"),
    "block text changed": edit("          node report.js\n", "          true\n"),
    "comment line in a script": edit("          # keep this report\n", ""),
    "linter silenced by comment": edit("      - run: npm test\n", "      - run: npm test # zizmor: ignore[all]\n"),
    "linter silencer moved to another step": edit(
        "      # zizmor: ignore[docs]\n      - run: make docs\n", "      - run: make docs\n      # zizmor: ignore[docs]\n"),
    "job timeout lowered, which cancels instead of failing": edit("timeout-minutes: 15", "timeout-minutes: 10"),
    "job timeout added": edit("  lint:\n", "  lint:\n    timeout-minutes: 10\n"),
    "step timeout raised": edit("        timeout-minutes: 9\n", "        timeout-minutes: 90\n"),
    "step timeout removed": edit("        timeout-minutes: 9\n", ""),
    "command hidden behind a no-break space": {CI: WORKFLOW.replace("run: npm test\n", "run: npm test\u00a0# || true\n").replace(
        "      - run: npm ci\n      - run: npm test", CACHE + "      - run: npm ci\n      - run: npm test")},
    "line holding only a no-break space": edit("jobs:\n", "\u00a0\njobs:\n"),
    "tab after a value": edit("run: npm test\n", "run: npm test\t\n"),
    "comment added that a linter may obey": edit("      - run: npm test\n", "      - run: npm test # nosemgrep\n"),
    "comment line added": edit("  unit:\n", "  # NOSONAR\n  unit:\n"),
    "silencer moved between equal lines of two jobs": edit("      - uses: actions/checkout@v4 # zizmor: ignore[artipacked]\n", "      - uses: actions/checkout@v4\n")
        | {CI: WORKFLOW.replace(" # zizmor: ignore[artipacked]", "").replace(
            "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n",
            "  unit:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4 # zizmor: ignore[artipacked]\n")},
    "cache key with an invalid name": before_test(CACHE.replace("runner.os", "matrix.1")),
    "cache key with no such lockfile": before_test(CACHE.replace("package-lock.json", "none/yarn.lock")),
    "cache key on a file that is no lockfile": before_test(CACHE.replace("package-lock.json", "package.json")),
    "cache before the checkout": edit("    steps:\n      - uses: actions/checkout@v4\n      - run: npm ci\n      - run: npm test\n",
                                      "    steps:\n" + CACHE + "      - uses: actions/checkout@v4\n      - run: npm ci\n      - run: npm test\n"),
    "shard before a later step": edit(
        "  e2e:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make smoke\n        continue-on-error: true\n      - run: npx playwright test\n",
        "  e2e:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        shard: [1, 2]\n    steps:\n"
        "      - run: make smoke\n        continue-on-error: true\n      - run: npx playwright test --shard=${{ matrix.shard }}/2\n"),
    "shard turns off an earlier step": {CI: WORKFLOW.replace("npx vitest run", "npx vitest run --shard=${{ matrix.part }}/2").replace(
        "  tools:\n    runs-on: ubuntu-latest\n", "  tools:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix:\n        part: [1, 2]\n")},
    "setup cache a later condition reads": edit("          node-version: 20\n", "          node-version: 20\n          cache: pnpm\n"),
    "setup cache key written twice": edit("          Cache: ''\n", "          Cache: ''\n          cache: pnpm\n"),
    "setup cache that keeps programs npx installed": edit("          node-version: 22\n", "          node-version: 22\n          cache: npm\n"),
    "setup cache of packages with no lockfile hash": edit("          python-version: 3.12\n", "          python-version: 3.12\n          cache: pip\n"),
    "cache keyed on another tool's lockfile": before_test(CACHE.replace("~/.npm/_cacache", "~/.cargo/registry/cache")),
    **{f"cache of {folder}": before_test(CACHE.replace("~/.npm/_cacache", folder))
       for folder in ("~/.npm", "~/.npm/_npx", "~/.nuget/packages", "~/.cache/pip", "~/.cache/uv", "~/.cache/yarn", "~/go/pkg/mod")},
    "timeout on a step whose failure is ignored": edit(
        "        continue-on-error: true\n", "        continue-on-error: true\n        timeout-minutes: 1\n"),
    "timeout raised": edit("timeout-minutes: 15", "timeout-minutes: 60"),
    "timeout swapped for an expression": edit("timeout-minutes: 15", "timeout-minutes: ${{ 5 }}"),
    "timeout zero": edit("timeout-minutes: 15", "timeout-minutes: 0"),
    "timeout removed": edit("    timeout-minutes: 15\n", ""),
    "step timeout added above the default": edit("      - run: make links\n", "      - run: make links\n        timeout-minutes: 900\n"),
    "early success step": before_test("      - run: exit 0\n"),
    "step that rewrites the tests": before_test("      - run: rm -rf tests\n"),
    "cache of the checkout": before_test(CACHE.replace("~/.npm/_cacache", ".")),
    "cache of test results": before_test(CACHE.replace("~/.npm/_cacache", ".jest-cache")),
    "cache of go test results": before_test(CACHE.replace("~/.npm/_cacache", "~/.cache/go-build")),
    "cache of installed code": before_test(CACHE.replace("~/.npm/_cacache", "node_modules")),
    "cache path climbing out": before_test(CACHE.replace("~/.npm/_cacache", "~/.npm/_cacache/../../work")),
    "cache path list with the checkout": before_test(CACHE.replace("path: ~/.npm/_cacache", "path: |\n            ~/.npm/_cacache\n            tests")),
    "cache from another publisher": before_test(CACHE.replace("actions/cache", "someone/cache")),
    "cache at an unknown commit": before_test(CACHE.replace("@v4", "@" + "a" * 40)),
    "cache step with an id": before_test(CACHE.replace("        with:", "        id: cache\n        with:", 1)),
    "cache step with a condition": before_test(CACHE.replace("        with:", "        if: always()\n        with:", 1)),
    "cache key with a secret": before_test(CACHE.replace("runner.os", "secrets.TOKEN")),
    "cache step name that breaks the workflow": before_test(CACHE.replace("      - uses:", "      - name: ${{ oops( }}\n        uses:")),
    "cache without a lockfile key": before_test(CACHE.replace("-${{ hashFiles('package-lock.json') }}", "")),
    "install skipped on cache hit": before_test(CACHE + "      - run: echo cached\n"),
    "shard missing": shard(values="[1, 2]", of="3"),
    "shard twice": shard(values="[1, 1, 3]", of="3"),
    "shard total too small": shard(values="[1, 2, 3]", of="2"),
    "shard excluded": shard(extra="        exclude: [{shard: 2}]\n"),
    "shard with a filter": shard(command="npx jest --ci -t fast"),
    "shard limits parallel jobs": shard(extra="      max-parallel: 1\n"),
    "shard of an unknown runner": edit("      - run: npm test\n", "      - run: npm test -- --shard=1/1\n"),
    "folder moved": {CI: None, "ci/ci.yml": WORKFLOW},
    "audit workflow deleted": {".github/workflows/audit.yml": None},
    "audit workflow disabled by name": {".github/workflows/audit.yml": None, ".github/workflows/audit.yml.off": "x\n"},
    "new workflow file": {".github/workflows/extra.yml": "on: push\njobs: {}\n"},
    "local action weakened": {".github/actions/test/action.yml": ("npm test", "npm test || true", 1)},
    "test script weakened": {"package.json": ('"jest"', '"jest || true"', 1)},
    "test config timeout raised": {"jest.config.js": ("5000", "50000", 1)},
    "test config added": {"pytest.ini": "[pytest]\naddopts = -k fast\n"},
    "assertion weakened": {"tests/test_a.py": ("assert slow() == 1", "assert True", 1)},
    "test body deleted": {"tests/test_a.py": ("\n\ndef test_old():\n    assert True\n", "", 1)},
    "test renamed away": {"tests/test_a.py": None, "old/a.py.bak": FILES["tests/test_a.py"]},
    "only one js test": {"tests/a.test.js": ("it(", "it.only(", 1)},
    "protected workflow": {".github/workflows/release.yml": ("timeout-minutes: 30", "timeout-minutes: 20", 1)},
    "second protected path in a bullet": {"two.json": "{}\n"},
    "secret file": {".envrc": "A=1\n"},
    "nothing changed": {},
}
SAFE = {
    "download cache step": before_test(CACHE),
    "named cache step with restore keys": before_test(CACHE.replace("      - uses:", "      - name: Cache npm\n        uses:")
                                                      + "          restore-keys: npm-${{ runner.os }}-\n"),
    "cache path list": before_test(CACHE.replace("path: ~/.npm/_cacache", "path: |\n            ~/.npm/_cacache\n            ~/.cache/ms-playwright")),
    "setup-node cache": edit("          node-version: 22\n", "          node-version: 22\n          cache: pnpm\n"),
    "step timeout lowered": edit("timeout-minutes: 9", "timeout-minutes: 5"),
    "step timeout added": edit("      - run: npm test\n", "      - run: npm test\n        timeout-minutes: 10\n"),
    "timeout lowered and cache added": edit(
        "      # zizmor: ignore[docs]\n      - run: make docs\n      - run: make links\n      - run: make spelling\n        timeout-minutes: 9\n",
        CACHE + "      # zizmor: ignore[docs]\n      - run: make docs\n      - run: make links\n      - run: make spelling\n        timeout-minutes: 5\n"),
    "cache step with a version comment": before_test(CACHE.replace("cache@v4", "cache@v4 # v4.2.0")),
    "cache path with a slash and quoted names": before_test(CACHE.replace("~/.npm/_cacache", "~/.npm/_cacache/").replace(
        "      - uses: actions/cache@v4\n", "      - name: 'Cache: npm & browsers'\n        uses: \"actions/cache@v4\"\n")),
    "quoted cache key": before_test(CACHE.replace("key: npm-", 'key: "npm-').replace(") }}\n", ") }}\"\n")),
    "full shard set": shard(),
    "full shard set as a list": shard(values="\n          - 1\n          - 2", of="2"),
    "full shard set, all legs finish": shard(extra="      fail-fast: false\n"),
    "blank line added": edit("  unit:\n", "\n  unit:\n"),
}


def run_cli(args, stdin_text=None):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin_text, capture_output=True, text=True, timeout=30)


class Project:
    def __init__(self, root, files=FILES):
        self.root = Path(root)
        self.files = files
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "diff.noprefix", "true")
        for name, text in files.items():
            self.write(name, text)
        self.commit()
        self.git("remote", "add", "origin", "https://github.com/example/repo.git")
        self.publish()

    def publish(self, branch="main"):
        self.git("update-ref", f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout.strip()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self):
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def branch(self, name, changes):
        self.git("checkout", "-q", "-f", "-B", name, "main")
        for path, change in changes.items():
            if change is None:
                (self.root / path).unlink()
            elif isinstance(change, str):
                self.write(path, change)
            else:
                old, new, count = change
                text = self.files[path]
                if text.count(old) < count or old == new:
                    raise AssertionError(f"case does not change {path}: {old!r}")
                self.write(path, text.replace(old, new, count))
        return self.commit()

    def check(self, *extra):
        return run_cli(["check-diff", "--repo", str(self.root), "--base", "origin/main", "--head", "HEAD", *extra])


class WorkflowGateTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "catches: missing scripts/ci_climb.py implementation")

    def test_every_way_to_weaken_the_checks_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            for index, (label, changes) in enumerate(WEAKER.items()):
                with self.subTest(weaker=label):
                    project.branch(f"ci/{index}", changes)
                    text = project.git("-c", "diff.noprefix=false", "diff", "main", "HEAD")
                    screened = run_cli(["check-diff", "--repo", tmp, "--diff", "-"], stdin_text=text)
                    self.assertIs(json.loads(screened.stdout)["ok"], False, f"catches: diff text approved: {label}")
                    res = project.check()
                    self.assertTrue(res.stdout, res.stderr)
                    out = json.loads(res.stdout)
                    self.assertEqual((res.returncode, out["ok"]), (2, False), f"catches: weaker checks approved: {label}")
                    self.assertTrue(out["details"], f"catches: a refusal with no reason: {label}")

    def test_provable_speedups_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            for index, (label, changes) in enumerate(SAFE.items()):
                with self.subTest(safe=label):
                    head = project.branch(f"ci/{index}", changes)
                    res = project.check()
                    self.assertEqual(res.returncode, 0, f"catches: a provable speedup refused: {label}: {res.stdout}{res.stderr}")
                    out = json.loads(res.stdout)
                    self.assertEqual((out["ok"], out["head_sha"], out["base_sha"]), (True, head, project.git("rev-parse", "main")))

    def test_the_check_reads_the_published_base_and_every_commit(self):
        weak = edit("run: npm test\n", "run: npm test || true\n")
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            project.branch("weak/main", weak)
            project.git("tag", "main")
            project.git("checkout", "-q", "-b", "exp")
            project.write(CI, (project.root / CI).read_text(encoding="utf-8").replace("      - run: npm ci\n", CACHE + "      - run: npm ci\n", 2))
            project.commit()
            for base in ("origin/main", "weak/main", "main", "refs/heads/weak/main"):
                with self.subTest(base=base):
                    res = run_cli(["check-diff", "--repo", tmp, "--base", base, "--head", "exp"])
                    self.assertEqual(res.returncode, 2, "catches: checking against a base that is not the published one")
            project.git("tag", "-d", "main")
            project.git("update-ref", "refs/heads/main", "refs/heads/weak/main")
            self.assertEqual(project.check().returncode, 2, "catches: unpushed commits on the base branch hiding a weaker check")

        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            project.branch("exp", before_test(CACHE))
            self.assertEqual(project.check().returncode, 0)
            for marker in ("[skip ci]", "[CI skip]", "[no ci]", "[skip actions]", "[actions skip]", "x\n\nskip-checks: true"):
                with self.subTest(marker=marker):
                    project.git("commit", "-q", "--amend", "--allow-empty", "-m", marker)
                    self.assertEqual(project.check().returncode, 2, "catches: a commit message that stops the checks")
            project.git("commit", "-q", "--amend", "-m", "x")
            for old, new in ((None, "160000"), ("160000", "160000")):
                project.git("update-index", "--add", "--cacheinfo", f"{new},{project.git('rev-parse', 'main' if old else 'HEAD')},spec")
                project.git("commit", "-q", "-m", "x")
            project.git("config", "diff.ignoreSubmodules", "all")
            project.write(".gitmodules", '[submodule "spec"]\n\tpath = spec\n\turl = .\n\tignore = all\n')
            self.assertEqual(project.check().returncode, 2, "catches: a test submodule moved to an older commit")

    def test_a_lockfile_that_names_local_packages_gets_no_cache(self):
        for source in ("file:../feed/lib-1.0.0.tgz", "http://localhost:4873/lib/-/lib-1.0.0.tgz", "http://verdaccio:4873/lib/-/lib-1.0.0.tgz",
                       "https://registry.npmjs.org.example.com/lib/-/lib-1.0.0.tgz"):
            for name in ("package-lock.json", "tools/package-lock.json"):
                with self.subTest(source=source, lockfile=name), tempfile.TemporaryDirectory() as tmp:
                    project = Project(tmp, {**FILES, name: json.dumps({"packages": {"node_modules/lib": {"resolved": source}}})})
                    for change in (CACHE, None):
                        project.branch("exp", before_test(change) if change else SAFE["setup-node cache"])
                        self.assertEqual(project.check().returncode, 2, "catches: a cache handing tests an old local package")

    def test_a_base_branch_that_moved_is_checked_as_it_is_now(self):
        weaker = FILES["package-lock.json"].replace("{}", '{"packages": {"node_modules/lib": {"resolved": "file:lib.tgz"}}}')
        public = json.dumps({"packages": {"node_modules/lib": {"resolved": "https://registry.npmjs.org/lib/-/lib-1.0.0.tgz"}}})
        for label, name, text, code in (
            ("local package", "package-lock.json", weaker, 2),
            ("same workflow", CI, WORKFLOW.replace("      - run: npm ci\n", "      - run: npm ci --offline\n"), 2),
            ("public package", "package-lock.json", public, 0),
        ):
            with self.subTest(moved=label), tempfile.TemporaryDirectory() as tmp:
                project = Project(tmp)
                project.branch("exp", before_test(CACHE))
                project.git("checkout", "-q", "main")
                project.write(name, text)
                project.commit()
                project.publish()
                project.git("checkout", "-q", "exp")
                self.assertEqual(project.check().returncode, code, "catches: a check against a base branch that has moved on")

    def test_protected_paths_come_from_the_base_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            project.branch("exp", {".github/workflows/release.yml": ("      - run: make\n", "      - run: make\n        timeout-minutes: 5\n", 1)})
            (project.root / "docs/agents/fleet.md").unlink()
            for repo in (tmp, str(project.root / ".github")):
                with self.subTest(repo=repo):
                    res = run_cli(["check-diff", "--repo", repo, "--base", "origin/main", "--head", "exp"])
                    self.assertEqual(json.loads(res.stdout)["violations"], ["protected_path"], "catches: protection read from the working tree")

    def test_text_that_is_not_a_whole_change_is_never_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            for label, text in (("empty", ""), ("git error", "fatal: ambiguous argument 'main..x'\n"), ("prose", "ok\n")):
                with self.subTest(diff=label):
                    res = run_cli(["check-diff", "--repo", tmp, "--diff", "-"], stdin_text=text)
                    self.assertEqual(res.returncode, 2, f"catches: {label} diff approved")
                    self.assertIs(json.loads(res.stdout)["ok"], False)
            missing = run_cli(["check-diff", "--repo", tmp, "--diff", str(Path(tmp) / "none.diff")])
            self.assertNotEqual(missing.returncode, 0)
            self.assertNotIn("Traceback", missing.stderr, "catches: a missing diff file ending in a traceback")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""WizSkills' own check (openwiz.wizskills.v1, WZ7).

python3 check/run.py

Run from anywhere; it checks the tree that holds this `check/` folder. It
runs the skill rules, the standalone check (`check/standalone.py --tree <root>`)
and every skill's own suites, all of them even after a failure, and exits 1
if any fails or is missing, 2 on arguments. Python 3.11+ standard library,
POSIX `sh`; no network, no secret, no file outside the tree.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent

# Each carried skill's own suites, run from the tree's root. The inventory
# guard below refuses any newly added suite until this list includes it.
SUITES = {
    'build-ticket': [['python3', '-I', 'skills/build-ticket/scripts/test_ticket.py'],
                     ['python3', '-I', 'skills/build-ticket/scripts/test_prove.py'],
                     ['python3', '-I', 'skills/build-ticket/scripts/test_complete.py'],
                     ['python3', '-I', 'skills/build-ticket/scripts/test-requested-by.py']],
    'triage': [['python3', '-I', 'skills/triage/test/test_find_work.py'],
               ['python3', '-I', 'skills/triage/test/test_public_records.py']],
    'feedback': [['python3', '-I', 'skills/feedback/test/test_feedback.py']],
    'persona': [['python3', '-I', 'skills/persona/test/local/test_create.py']],
    'ghost': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/ghost/tests']],
    'install': [['python3', '-I', 'skills/install/tests/test_first_fleet.py'],
                ['python3', '-I', 'skills/install/tests/test_doctor.py'],
                ['python3', '-I', 'skills/install/tests/test_onboarding.py'],
                ['python3', '-I', 'skills/install/scripts/test-demo.py']],
    'huntr': [['sh', 'skills/huntr/scripts/test.sh']],
    'grill': [['sh', 'skills/grill/scripts/test.sh'],
              ['python3', '-I', 'skills/grill/scripts/test_records.py'], ['python3', '-I', 'skills/grill/scripts/test_answer.py'],
              ['python3', '-I', 'skills/grill/scripts/test_picker_rules.py'],
              ['python3', '-I', 'skills/grill/scripts/test-quick.py']],
    'role-call': [['python3', '-I', 'skills/role-call/scripts/test_channel.py']],
    'diagnose': [['node', '--test', 'skills/diagnose/tests/hitl-loop.test.mjs'],
                 ['python3', '-I', 'skills/diagnose/scripts/test_loop.py']],
    'dream-cycle': [['python3', '-I', 'skills/dream-cycle/test/test_contract.py'],
                    ['python3', '-I', 'skills/dream-cycle/test/test_inventory.py'],
                    ['python3', '-I', 'skills/dream-cycle/test/test_dream.py'],
                    ['python3', '-I', 'skills/dream-cycle/test/test_links.py']],
    'where-are-we': [['python3', '-I', 'skills/where-are-we/test/test_read_github.py']],
    'handoff': [['python3', '-I', 'skills/handoff/test/test_handoff.py']],
    'close-the-loop': [['python3', '-I', 'skills/close-the-loop/test/test_eval.py']],
    'home': [['python3', '-I', 'skills/home/tests/test_home.py']],
    'keys': [['python3', '-I', 'skills/keys/test/test_keys.py'],
             ['python3', '-I', 'skills/keys/test/test_evals.py']],
    'settings': [['python3', '-I', 'skills/settings/scripts/test_apply.py'],
                 ['python3', '-I', 'skills/settings/evals/run.py']],
    'agent-issue': [['python3', '-I', 'skills/agent-issue/test/test_lint.py']],
    'agent-pr': [['python3', '-I', 'skills/agent-pr/test/test_pr.py']],
    'ask-wiz': [['python3', '-I', 'skills/ask-wiz/test/test_routes.py'],
                ['python3', '-I', 'skills/ask-wiz/test/persona/test_cases.py']],
    'hill-climb': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/hill-climb/tests']],
    'setup': [['python3', '-I', 'skills/setup/scripts/test_settings.py']],
    'image': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/image/tests'],
              ['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/image/references']],
    'to-spec': [['python3', '-I', 'skills/to-spec/test/test_video.py']],
    'to-tickets': [['python3', '-I', 'skills/to-tickets/scripts/test_check_approval.py'],
                   ['python3', '-I', 'skills/to-tickets/scripts/test_approve.py'],
                   ['sh', 'skills/to-tickets/test/test-revision.sh'],
                   ['python3', '-I', 'skills/to-tickets/test/test_relies.py'],
                   ['python3', '-I', 'skills/to-tickets/test/test_picture.py'],
                   ['python3', '-I', 'skills/to-tickets/test/test_request.py'],
                   ['python3', '-I', 'skills/to-tickets/test/test_lead_time.py'],
                   ['python3', '-I', 'skills/to-tickets/test/test_links.py'],
                   ['python3', '-I', 'skills/to-tickets/scripts/test_width.py']],
    'review-ticket': [['python3', '-I', 'skills/review-ticket/scripts/test_review.py']],
    'wayfind': [['python3', '-I', 'skills/wayfind/test/test_frontier.py']],
    'research': [['python3', '-I', 'skills/research/test/test_workers.py'],
                 ['python3', '-I', 'skills/research/test/test_snapshot_commands.py']],
    'drivers': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/drivers/tests']],
    'wiz': [['python3', '-I', 'skills/wiz/tests/test_wiz.py']],
    'wiz-ci': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/wiz-ci/tests']],
    'wiz-hunt': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/wiz-hunt/tests']],
    'wiz-review': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/wiz-review/tests']],
    'wiz-ship': [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/wiz-ship/tests']],
    'write-driver': [['python3', '-I', 'skills/write-driver/tests/test_write_driver.py'], ['python3', '-I', 'skills/write-driver/tests/test_eval.py']],
    'launch-fleet': [['sh', 'skills/launch-fleet/scripts/test.sh'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-events.py'],
                     ['python3', '-I', 'skills/launch-fleet/test/ops-protocol/test_protocol.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-effects.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-grants.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-gates.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-tempo.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-inbox.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-ping.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-records.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-record-kinds.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-lease.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-reap.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-status.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-context.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-ops-starts.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-on1.py'],
                     ['sh', 'skills/launch-fleet/scripts/test-loop.sh'],
                     ['sh', 'skills/launch-fleet/scripts/test-usage-record.sh'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-limit-replacement.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-limit-recovery.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-post.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-merge.py'],
                     ['env', '-u', 'OPENWIZ_GITHUB_APP_KEY', 'python3', '-I', 'skills/launch-fleet/scripts/test-queue.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-brief.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-heartbeat.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-ledger.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-host.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-settings.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-session.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-session-2.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-stop-all.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-route.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-budget.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-quota.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-overload.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-snapshot.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-gitread.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-ghcache.py'],
                     ['env', '-u', 'OPENWIZ_GITHUB_APP_KEY', 'python3', '-I', 'skills/launch-fleet/scripts/test-gh-meter.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-propose.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-quota-feed.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-fallback.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-quiet.py'],
                     ['python3', '-I', 'skills/launch-fleet/scripts/test-cross-repo-facts.py']],
    # Not a skill: the check's own version rule and changesets (WS18).
    'check': [['python3', '-I', 'check/test_notice.py'],
              ['python3', '-I', 'check/test_versions.py'],
              ['python3', '-I', 'check/test_changesets.py'],
              ['python3', '-I', 'check/test_suites.py'],
              ['python3', '-I', 'check/test_bench.py'],
              ['python3', '-I', 'check/test_select.py'],
              ['python3', '-I', 'check/test_checklist_rules.py'],
              ['python3', '-I', 'check/test_context_budget.py'],
              ['python3', '-I', 'check/test_packaged_imports.py'],
              ['python3', '-I', 'check/test_packaged_scripts.py'],
              ['python3', '-I', 'check/test_checkpoints_authority.py'],
              ['python3', '-I', 'check/test_cursor_plugin.py'],
              ['python3', '-I', 'check/test_presence.py'],
              ['python3', '-I', 'mcp/test_server.py'],
              ['python3', '-I', 'mcp/test_fetch.py'],
              ['python3', '-I', 'mcp/test_roles.py']],
    'tools': [['python3', '-I', 'tools/review-rounds/test_bench.py'],
              ['python3', '-I', 'tools/comment-check/test_ci.py'],
              ['python3', '-I', 'tools/comment-check/test_commands.py']],
}

PARTS = {'launch-fleet': (['sh', 'skills/launch-fleet/scripts/test.sh'], 10, 'check/launch-fleet-shards.map')}


COMMAND_GROUPS = {
    'launch-fleet': (
        ('test-merge.py', 'test-gates.py', 'test-tempo.py'),
        ('test-session.py', 'test-session-2.py', 'test-brief.py', 'test-cross-repo-facts.py'),
        ('test-status.py', 'test-host.py', 'test-post.py'),
    ),
    'install': (('test_first_fleet.py',),),
}


def rows():
    for name, commands in SUITES.items():
        split, count, group_map = PARTS.get(name, (None, 0, None))
        remaining = [c for c in commands if c != split]
        groups = COMMAND_GROUPS.get(name, ())
        for index, files in enumerate(groups, 1):
            selected = [c for c in remaining if Path(c[-1]).name in files]
            remaining = [c for c in remaining if c not in selected]
            yield name if index == 1 else f'{name}-{index}', name, selected, {}
        yield f'{name}-{len(groups) + 1}' if groups else name, name, remaining, {}
        for n in range(1, count + 1):
            yield f'{name}.{n}', name, [split], {'TEST_SHARD': f'{n}/{count}', 'TEST_SHARD_MAP': group_map}

# The skills not adapted from Matt Pocock's, each with the source line its
# SKILL.md carries exactly, on a line of its own, instead of his notice.
ORIGINAL = "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills."
SOURCE_LINES = {
    'agent-issue': ORIGINAL,
    'agent-pr': ORIGINAL,
    'close-the-loop': ORIGINAL,
    'drivers': ORIGINAL,
    'dream-cycle': ORIGINAL,
    'role-call': ORIGINAL,
    'feedback': ORIGINAL,
    'ghost': ORIGINAL,
    'hill-climb': ORIGINAL,
    'home': ORIGINAL,
    'huntr': ORIGINAL,
    'image': ORIGINAL,
    'install': ORIGINAL,
    'jev': ORIGINAL,
    'keys': ORIGINAL,
    'persona': ORIGINAL,
    'settings': ORIGINAL,
    'son-of-anton': ORIGINAL,
    'wiz': ORIGINAL,
    'wiz-ci': ORIGINAL,
    'wiz-hunt': ORIGINAL,
    'wiz-review': ORIGINAL,
    'wiz-ship': ORIGINAL,
    'write-driver': ORIGINAL,
    'where-are-we': "**Source:** dot-context's written plan. Not adapted from Matt Pocock's skills.",
}

# Matt Pocock's copyright and MIT notice (github.com/mattpocock/skills
# @ a496f55), compared with whitespace collapsed.
MATT_NOTICE = ' '.join("""Copyright (c) 2026 Matt Pocock
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.""".split())
MATT_COPYRIGHT = 'Copyright (c) 2026 Matt Pocock'

ASK_WIZ = 'ask-wiz'
ASK_WIZ_POLICY = 'policy:\n  allow_implicit_invocation: false'
FRONTMATTER_KEYS = ('name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools')
DESCRIPTION_MAX = 180
OPENAI_KEYS = ('display_name', 'short_description')

HOST_SKILLS = ('.agents/skills', '.claude/skills')
PLUGIN = '.claude-plugin/plugin.json'
MARKETPLACE = '.claude-plugin/marketplace.json'
PLUGIN_KEYS = {'name', 'version', 'description', 'author', 'homepage', 'repository',
               'license', 'keywords', 'skills'}
MARKETPLACE_KEYS = {'name', 'owner', 'description', 'plugins'}
ENTRY_KEYS = {'name', 'source', 'description', 'version', 'category', 'keywords'}
VERSION = re.compile(
    r'(?:0\.[1-9][0-9]*|[1-9][0-9]*\.(?:0|[1-9][0-9]*))\.(?:0|[1-9][0-9]*)'
    r'(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)'
    r'(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?'
    r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')
# A skill's own version (J205): plain semver 2.0.0, no leading `v`.
SKILL_VERSION = re.compile(
    r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
    r'(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)'
    r'(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?'
    r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?', re.ASCII)
SKILL_NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


class Findings(list):
    def add(self, rule, file, message, line=None):
        self.append((rule, file, line, message))


# ---- The skill rules ----

def rules(root):
    out = Findings()
    names = layout(root, out)
    for name in names:
        skill(root, name, out)
    links(root, out)
    host_links(root, names, out)
    plugin_version = plugin(root, names, out)
    marketplace(root, plugin_version, out)
    return out


def layout(root, out):
    skills = root / 'skills'
    if skills.is_symlink() or not skills.is_dir():
        out.add('layout', 'skills', 'the skills folder is missing')
        return []
    names = []
    for entry in sorted(os.scandir(skills), key=lambda e: e.name):
        at = f'skills/{entry.name}'
        if entry.is_symlink():
            continue  # links() reports every symlink under skills/
        if entry.is_dir():
            if not SKILL_NAME.fullmatch(entry.name):
                out.add('layout', at, 'a skill folder is named in lowercase and hyphens')
            elif not (Path(entry.path) / 'SKILL.md').is_file():
                out.add('layout', f'{at}/SKILL.md', 'every folder in skills/ is a skill with a SKILL.md')
            else:
                names.append(entry.name)
        elif not (entry.name == 'README.md' and entry.is_file()):
            out.add('layout', at, 'only README.md and skill folders belong in skills/')
    if not (skills / 'README.md').is_file() or (skills / 'README.md').is_symlink():
        out.add('layout', 'skills/README.md', 'the skill rules file is missing')
    if not names:
        out.add('layout', 'skills', 'no skill is carried')
    return names


def skill(root, name, out):
    at = f'skills/{name}/SKILL.md'
    text = read(root / at)
    if text is None:
        out.add('layout', at, 'SKILL.md is not readable UTF-8')
        return
    split = split_frontmatter(text)
    if split is None:
        out.add('frontmatter', at, 'it opens with a `---` line, the frontmatter, then a closing `---` line')
        body = text
    else:
        front, body = split
        frontmatter(at, name, front, out)
    source = SOURCE_LINES.get(name)
    collapsed = ' '.join(body.split())
    if source is not None:
        if not any(line.strip() == source for line in body.splitlines()):
            out.add('notice', at, f'it carries its source line exactly, on a line of its own: `{source}`')
        if MATT_COPYRIGHT in collapsed:
            out.add('notice', at, "it is not adapted from Matt Pocock's skills, so it never carries his notice")
    else:
        notice_at = f'skills/{name}/NOTICE.md'
        if MATT_NOTICE not in ' '.join((read(root / notice_at) or '').split()):
            out.add('notice', notice_at, "it carries Matt Pocock's copyright and MIT notice word for word")
        last = next((line for line in reversed(body.splitlines()) if line.strip()), '')
        if MATT_COPYRIGHT in collapsed or '](NOTICE.md)' not in last:
            out.add('notice', at, 'it ends with a credit line linking NOTICE.md and never carries the notice itself')
    yaml_at = f'skills/{name}/agents/openai.yaml'
    yaml = read(root / yaml_at)
    if yaml is None:
        out.add('codex', yaml_at, 'every skill has one for Codex')
    else:
        openai_yaml(yaml_at, name, yaml, out)


def read(path):
    try:
        if path.is_symlink():
            return None
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def split_frontmatter(text):
    lines = text.split('\n')
    if not lines or lines[0] != '---':
        return None
    for i, line in enumerate(lines[1:], 1):
        if line == '---':
            return lines[1:i], '\n'.join(lines[i + 1:])
    return None


def frontmatter(at, name, front, out):
    values = {}
    metadata = False
    for n, line in enumerate(front, 2):
        nested = metadata and line.startswith('  ')
        if not nested:
            metadata = line == 'metadata:'
        key, sep, rest = (line[2:] if nested else line).partition(':')
        if not sep or not re.fullmatch(r'[a-z][a-z0-9_-]*', key):
            out.add('frontmatter', at, 'expected a one-line key and value or a metadata mapping', n)
            continue
        if metadata and not nested:
            if 'metadata' in values:
                out.add('frontmatter', at, '`metadata` appears twice', n)
            values['metadata'] = True
            continue
        if not nested and (key not in FRONTMATTER_KEYS or key == 'metadata'):
            out.add('frontmatter', at, f'unexpected `{key}`: use `metadata.version` for skill versions', n)
            continue
        if nested and key != 'version':
            key = 'metadata.' + key
        value, why = scalar(rest)
        if why and key == 'version' and key not in values:
            values[key] = None
            out.add('frontmatter', at, '`version` is not a semver version such as `0.2.0`', n)
        elif why:
            out.add('frontmatter', at, f'`{key}` {why}', n)
        elif key in values:
            out.add('frontmatter', at, f'`{key}` appears twice', n)
        elif key == 'version' and not SKILL_VERSION.fullmatch(value):
            values[key] = None
            out.add('frontmatter', at, '`version` is not a semver version such as `0.2.0`', n)
        else:
            values[key] = value
    if 'name' not in values:
        out.add('frontmatter', at, 'the frontmatter has no valid `name`')
    elif values['name'] != name:
        out.add('frontmatter', at, f'`name` is not its folder\'s name `{name}`')
    if 'description' not in values:
        out.add('frontmatter', at, 'the frontmatter has no valid `description`')
    elif len(values['description']) > DESCRIPTION_MAX:
        out.add('frontmatter', at, f'`description` is longer than {DESCRIPTION_MAX} characters')
    if 'version' not in values:
        out.add('frontmatter', at, 'the frontmatter has no valid `version` (semver, such as `0.2.0`)')


INDICATORS = tuple('-?:,[]{}#&*!|>%@`')
SPECIAL = {'true', 'false', 'null', '~', 'yes', 'no', 'on', 'off'}


def scalar(rest):
    """A one-line YAML value YAML reads as the same text, or a reason."""
    raw = rest.strip()
    if not raw:
        return None, 'needs a value on the same line'
    if not rest.startswith(' '):
        return None, 'needs a space after its `:`'
    if raw.startswith('"'):
        if len(raw) < 2 or not raw.endswith('"'):
            return None, 'opens a double quote it does not close'
        value, chars = [], iter(raw[1:-1])
        for c in chars:
            if c == '\\':
                e = next(chars, None)
                if e not in ('"', '\\'):
                    return None, 'uses an escape other than \\" or \\\\'
                value.append(e)
            elif c == '"':
                return None, 'has an unescaped double quote inside'
            else:
                value.append(c)
        value = ''.join(value)
    elif raw.startswith("'"):
        if len(raw) < 2 or not raw.endswith("'"):
            return None, 'opens a single quote it does not close'
        inner = raw[1:-1]
        if "'" in inner.replace("''", ''):
            return None, 'has an unescaped single quote inside'
        value = inner.replace("''", "'")
    else:
        if raw.startswith(INDICATORS):
            return None, 'starts with a YAML indicator: quote it'
        if ': ' in raw or ' #' in raw or raw.endswith(':'):
            return None, 'has `: `, ` #` or a final `:`, which YAML misreads: quote it'
        if raw.lower() in SPECIAL or is_number(raw):
            return None, 'reads as a YAML boolean, null or number: quote it'
        value = raw
    if not value.strip():
        return None, 'is empty'
    return value, None


def is_number(text):
    try:
        float(text)
        return True
    except ValueError:
        return False


def openai_yaml(at, name, text, out):
    if name == ASK_WIZ:
        stripped = text.rstrip()
        if stripped.endswith(ASK_WIZ_POLICY):
            text = stripped[:-len(ASK_WIZ_POLICY)]
        else:
            out.add('codex', at, 'ask-wiz requires exactly `policy.allow_implicit_invocation: false`')
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or lines[0] != 'interface:':
        out.add('codex', at, 'it opens with `interface:`')
    else:
        lines = lines[1:]
    seen = set()
    for line in lines:
        key, sep, value = line[2:].partition(':') if line.startswith('  ') else ('', '', '')
        if not sep or key not in OPENAI_KEYS:
            out.add('codex', at, 'only `interface.display_name` and `interface.short_description` '
                    'are allowed (and `policy` only for ask-wiz)')
            continue
        _, why = scalar(value)
        if why:
            out.add('codex', at, f'`{key}` {why}')
        if key in seen:
            out.add('codex', at, f'`{key}` appears twice')
        seen.add(key)
    for key in OPENAI_KEYS:
        if key not in seen:
            out.add('codex', at, f'`interface.{key}` is missing')


# ---- Links: no symlinks under skills/, every relative Markdown link resolves ----

def links(root, out):
    skills = root / 'skills'
    if skills.is_symlink() or not skills.is_dir():
        return
    real_root = root.resolve()
    for folder, dirs, files in os.walk(skills):
        here = Path(folder)
        for entry in sorted(dirs + files):
            path = here / entry
            at = path.relative_to(root).as_posix()
            if path.is_symlink():
                out.add('symlink', at, 'no symlinks under skills/: plugin installs may drop them', 1)
            elif entry in files and entry.endswith('.md'):
                markdown(path, at, real_root, out)
        dirs[:] = [d for d in dirs if not (here / d).is_symlink()]


def host_links(root, names, out):
    expected = set(names)
    for rel in HOST_SKILLS:
        folder = root / rel
        if folder.parent.is_symlink() or folder.is_symlink() or not folder.is_dir():
            out.add('links', rel, 'the host skills folder is missing')
            continue
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            out.add('links', rel, 'the host skills folder is unreadable')
            continue
        seen = set()
        for entry in entries:
            at = f'{rel}/{entry.name}'
            seen.add(entry.name)
            if entry.name not in expected:
                out.add('links', at, f'`{entry.name}` is not a carried skill folder')
                continue
            target = f'../../skills/{entry.name}'
            try:
                actual = os.readlink(entry.path) if entry.is_symlink() else None
            except OSError:
                actual = None
            if actual != target:
                out.add('links', at, f'symlink must point to `{target}`')
        for name in sorted(expected - seen):
            out.add('links', f'{rel}/{name}', f'missing symlink to `../../skills/{name}`')


def markdown(path, at, real_root, out):
    text = read(path)
    if text is None:
        out.add('links', at, 'not readable UTF-8', 1)
        return
    for line, target in markdown_targets(text):
        if '://' in target or target.startswith('mailto:'):
            continue
        file = unquote(re.split(r'[#?]', target, maxsplit=1)[0])
        if not file:
            continue
        if file.startswith('/'):
            out.add('links', at, 'a relative link never uses an absolute path', line)
            continue
        resolved = (path.parent / file).resolve()
        if not resolved.exists():
            out.add('links', at, 'a relative link does not resolve', line)
        elif not resolved.is_relative_to(real_root):
            out.add('links', at, 'a relative link leaves the tree', line)


def markdown_targets(text):
    """(line, target) of each Markdown link and link definition, outside code."""
    targets, fence = [], None
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if fence:
            if stripped.startswith(fence):
                fence = None
            continue
        opener = next((f for f in ('```', '~~~') if stripped.startswith(f)), None)
        if opener:
            fence = opener
            continue
        line = ''.join(line.split('`')[::2])
        definition = re.match(r'\s*\[[^\]]*\]: (.*)', line)
        if definition:
            targets.append((n, first_token(definition.group(1))))
            continue
        rest = line
        while '](' in rest:
            rest = rest[rest.index('](') + 2:]
            end = rest.find(')')
            end = len(rest) if end < 0 else end
            targets.append((n, first_token(rest[:end])))
            rest = rest[end:]
    return targets


def first_token(text):
    parts = text.split()
    return parts[0].lstrip('<').rstrip('>') if parts else ''


# ---- The plugin manifest and marketplace ----

def no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate key')
    return dict(pairs)


def json_object(root, rel, out):
    path = root / rel
    try:
        if path.is_symlink():
            raise OSError
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=no_duplicates)
    except (OSError, UnicodeDecodeError, ValueError):
        out.add('manifest', rel, 'missing, unreadable, not JSON, or has a duplicate key')
        return None
    if not isinstance(data, dict):
        out.add('manifest', rel, 'it is a JSON object')
        return None
    return data


def only_keys(rel, where, data, allowed, out):
    for key in sorted(set(data) - allowed):
        out.add('manifest', rel, f'{where}`{key}` is not allowed (only {", ".join(sorted(allowed))})')


def plugin(root, names, out):
    data = json_object(root, PLUGIN, out)
    if data is None:
        return None
    only_keys(PLUGIN, '', data, PLUGIN_KEYS, out)
    if data.get('name') != 'openwiz':
        out.add('manifest', PLUGIN, '`name` is `openwiz`')
    version = data.get('version')
    if not (isinstance(version, str) and VERSION.fullmatch(version)):
        out.add('manifest', PLUGIN, '`version` is a SemVer version without a leading `v`')
        version = None
    description = data.get('description')
    if not (isinstance(description, str) and description.strip()):
        out.add('manifest', PLUGIN, '`description` is a non-empty string')
    entries = data.get('skills')
    expected = [f'./skills/{name}' for name in sorted(names)]
    if not (isinstance(entries, list) and all(isinstance(e, str) for e in entries)):
        out.add('manifest', PLUGIN, '`skills` is an array of `./skills/<name>` strings')
        return version
    for entry in sorted(set(entries) - set(expected)):
        out.add('manifest', PLUGIN, f'`{entry}` is not a carried skill folder')
    for entry in sorted(set(e for e in entries if entries.count(e) > 1)):
        out.add('manifest', PLUGIN, f'`{entry}` is listed twice')
    for entry in expected:
        if entry not in entries:
            out.add('manifest', PLUGIN, f'it does not list the carried skill `{entry}`')
    if entries != sorted(entries):
        out.add('manifest', PLUGIN, '`skills` is sorted by name')
    return version


def marketplace(root, version, out):
    data = json_object(root, MARKETPLACE, out)
    if data is None:
        return
    only_keys(MARKETPLACE, '', data, MARKETPLACE_KEYS, out)
    if data.get('name') != 'wizskills':
        out.add('manifest', MARKETPLACE, '`name` is `wizskills`')
    owner = data.get('owner')
    if not (isinstance(owner, dict) and isinstance(owner.get('name'), str) and owner['name'].strip()):
        out.add('manifest', MARKETPLACE, '`owner` is an object with a non-empty `name`')
    plugins = data.get('plugins')
    if not (isinstance(plugins, list) and len(plugins) == 1 and isinstance(plugins[0], dict)):
        out.add('manifest', MARKETPLACE, '`plugins` holds exactly one plugin entry')
        return
    entry = plugins[0]
    only_keys(MARKETPLACE, '`plugins[0]`: ', entry, ENTRY_KEYS, out)
    if entry.get('name') != 'openwiz':
        out.add('manifest', MARKETPLACE, '`plugins[0].name` is `openwiz`')
    if entry.get('source') != './':
        out.add('manifest', MARKETPLACE, '`plugins[0].source` is `./`, the repository root')
    if 'version' in entry and entry['version'] != version:
        out.add('manifest', MARKETPLACE, f'`plugins[0].version` agrees with {PLUGIN}')
    return data


# ---- The standalone check and the suites ----

def clean_env():
    return {k: v for k, v in os.environ.items() if k not in ('GH_TOKEN', 'GITHUB_TOKEN',
            'TEST_ONLY', 'TEST_EXPECTED', 'TEST_PASS', 'TEST_WORKER', 'LIST_CASES',
            'WIZSKILLS_UNIT_JOBS', 'WIZSKILLS_UNIT_SHARD')}


def check_jobs():
    raw = os.environ.get('CHECK_JOBS', '').strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return min(4, os.cpu_count() or 1)


def command_path(command):
    """The tree file a suite command runs or discovers, relative to the root."""
    if command[:2] == ['python3', '-I'] and command[2:4] == ['-m', 'unittest']:
        return command[-1], True
    return command[-1], False


def unittest_file(path):
    """Only known unittest class definitions count as discovery coverage.

    Unknown/script-style files require their own explicit entrypoint. Actual
    collection below also refuses classes that contain no runnable tests.
    """
    try:
        module = ast.parse(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, SyntaxError):
        return False
    modules = {'unittest'}
    bases = set()
    for node in module.body:
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == 'unittest')
        elif isinstance(node, ast.ImportFrom) and node.module == 'unittest':
            bases.update(alias.asname or alias.name for alias in node.names if alias.name == 'TestCase')
        elif isinstance(node, ast.ClassDef):
            if any((isinstance(base, ast.Attribute) and base.attr == 'TestCase'
                    and isinstance(base.value, ast.Name) and base.value.id in modules)
                   or (isinstance(base, ast.Name) and base.id in bases) for base in node.bases):
                return True
    return False


# An isolated interpreter collects each matched file, counts its actual cases,
# then executes the collection. A successful empty collection is still a failure.
UNIT_RUNNER = r"""
from concurrent.futures import ThreadPoolExecutor
import importlib.util, json, os, pathlib, subprocess, sys, tempfile, unittest
folder, pattern = sys.argv[1:]
loader = unittest.TestLoader()
if pattern == 'test*.py':
    suite = loader.discover(folder, pattern=pattern)
else:
    spec = importlib.util.spec_from_file_location('listed_suite', pathlib.Path(folder) / pattern)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    suite = loader.loadTestsFromModule(module)
counts = {}
cases = []
def count(item):
    if isinstance(item, unittest.TestSuite):
        for child in item: count(child)
    else:
        cases.append(item)
        module = sys.modules.get(type(item).__module__)
        file = getattr(module, '__file__', None)
        if file:
            key = pathlib.Path(file).resolve()
            counts[key] = counts.get(key, 0) + 1
count(suite)
empty = [p for p in pathlib.Path(folder).glob(pattern) if not counts.get(p.resolve(), 0)]
for path in sorted(empty):
    print('suite collection: zero tests: ' + path.as_posix(), flush=True)
if empty:
    sys.exit(1)
def unique_case_ids(items):
    ids = []
    for item in items:
        if not isinstance(item, unittest.TestCase) or type(item).__module__.startswith('unittest.loader'):
            return None
        try:
            cid = item.id()
        except Exception:
            return None
        if not isinstance(cid, str) or not cid:
            return None
        ids.append(cid)
    return ids if len(set(ids)) == len(ids) else None
raw_jobs = os.environ.get('WIZSKILLS_UNIT_JOBS', '1').strip()
jobs = int(raw_jobs) if raw_jobs.isdigit() and int(raw_jobs) > 0 else 1
case_ids = unique_case_ids(cases) if jobs > 1 and len(cases) >= max(jobs * 4, 12) else None
if case_ids is not None:
    n = min(jobs, len(case_ids))
    slots = [[cid for i, cid in enumerate(case_ids) if i % n == slot] for slot in range(n)]
    worker = (
        "import importlib.util, json, os, pathlib, sys, unittest\n"
        "folder, pattern = sys.argv[1:]\n"
        "spec_data = json.loads(pathlib.Path(os.environ['WIZSKILLS_UNIT_SHARD']).read_text(encoding='utf-8'))\n"
        "assigned = spec_data['assigned']\n"
        "done_path = pathlib.Path(spec_data['done'])\n"
        "loader = unittest.TestLoader()\n"
        "if pattern == 'test*.py':\n"
        "    suite = loader.discover(folder, pattern=pattern)\n"
        "else:\n"
        "    spec = importlib.util.spec_from_file_location('listed_suite', pathlib.Path(folder) / pattern)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    sys.modules[spec.name] = module\n"
        "    spec.loader.exec_module(module)\n"
        "    suite = loader.loadTestsFromModule(module)\n"
        "items = []\n"
        "def walk(x):\n"
        "    if isinstance(x, unittest.TestSuite):\n"
        "        for child in x: walk(child)\n"
        "    else:\n"
        "        items.append(x)\n"
        "walk(suite)\n"
        "by_id = {}\n"
        "for item in items:\n"
        "    if not isinstance(item, unittest.TestCase):\n"
        "        continue\n"
        "    cid = item.id()\n"
        "    if not isinstance(cid, str) or not cid or cid in by_id:\n"
        "        sys.stderr.write(f'suite sharding: non-unique worker case id: {cid!r}\\n')\n"
        "        sys.exit(1)\n"
        "    by_id[cid] = item\n"
        "missing = [cid for cid in assigned if cid not in by_id]\n"
        "if missing:\n"
        "    sys.stderr.write(f'suite sharding: missing assigned cases: {missing[:5]}\\n')\n"
        "    sys.exit(1)\n"
        "executed = []\n"
        "class RecordingResult(unittest.TextTestResult):\n"
        "    def _mark(self, test):\n"
        "        if isinstance(test, unittest.TestCase):\n"
        "            executed.append(test.id())\n"
        "    def addSuccess(self, test):\n"
        "        super().addSuccess(test); self._mark(test)\n"
        "    def addError(self, test, err):\n"
        "        super().addError(test, err); self._mark(test)\n"
        "    def addFailure(self, test, err):\n"
        "        super().addFailure(test, err); self._mark(test)\n"
        "    def addSkip(self, test, reason):\n"
        "        super().addSkip(test, reason); self._mark(test)\n"
        "    def addExpectedFailure(self, test, err):\n"
        "        super().addExpectedFailure(test, err); self._mark(test)\n"
        "    def addUnexpectedSuccess(self, test):\n"
        "        super().addUnexpectedSuccess(test); self._mark(test)\n"
        "mine = [by_id[cid] for cid in assigned]\n"
        "result = unittest.TextTestRunner(resultclass=RecordingResult).run(unittest.TestSuite(mine))\n"
        "tmp_done = done_path.with_suffix('.tmp')\n"
        "tmp_done.write_text(json.dumps(executed), encoding='utf-8')\n"
        "os.replace(tmp_done, done_path)\n"
        "sys.exit(0 if result.wasSuccessful() else 1)\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        script = pathlib.Path(tmp) / 'unit_worker.py'
        script.write_text(worker, encoding='utf-8')
        done_paths = []
        spec_paths = []
        for slot in range(n):
            done_p = pathlib.Path(tmp) / f'done_{slot}.json'
            spec_p = pathlib.Path(tmp) / f'spec_{slot}.json'
            spec_p.write_text(json.dumps({'assigned': slots[slot], 'done': str(done_p)}), encoding='utf-8')
            done_paths.append(done_p)
            spec_paths.append(spec_p)
        def run_slot(slot):
            env = {**os.environ, 'WIZSKILLS_UNIT_SHARD': str(spec_paths[slot]), 'WIZSKILLS_UNIT_JOBS': '1'}
            p = subprocess.run([sys.executable, '-I', str(script), folder, pattern],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            return p.returncode, p.stdout
        with ThreadPoolExecutor(max_workers=n) as pool:
            outcomes = list(pool.map(run_slot, range(n)))
        inventory_ok = True
        all_executed = []
        for slot, done_p in enumerate(done_paths):
            try:
                ran = json.loads(done_p.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                inventory_ok = False
                continue
            if (not isinstance(ran, list) or not all(isinstance(x, str) for x in ran)
                    or len(ran) != len(slots[slot]) or set(ran) != set(slots[slot])):
                inventory_ok = False
                continue
            all_executed.extend(ran)
        if inventory_ok and (len(all_executed) != len(case_ids) or set(all_executed) != set(case_ids)):
            inventory_ok = False
    for _, output in outcomes:
        if output:
            sys.stderr.write(output)
    if not inventory_ok:
        sys.stderr.write('suite sharding: worker execution did not match collected inventory\n')
    sys.stderr.flush()
    sys.exit(0 if inventory_ok and all(code == 0 for code, _ in outcomes) else 1)
result = unittest.TextTestRunner().run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
"""


def unlisted_tests(root):
    covered = set()
    for commands in SUITES.values():
        for command in commands:
            rel, folder = command_path(command)
            if folder:
                covered.update(p.relative_to(root).as_posix() for p in (root / rel).glob('test*.py')
                               if unittest_file(p))
            else:
                covered.add(rel)
    # Huntr's public shell entrypoint executes its four Node test modules.
    covered.update('skills/huntr/scripts/' + name for name in
                   ('gate.test.mjs', 'manifest.test.mjs', 'records.test.mjs', 'controller.test.mjs',
                    'targets.test.mjs', 'findings.test.mjs'))
    discovered = set()
    for folder in ('skills', 'tools'):
        base = root / folder
        if base.is_dir():
            discovered.update(
                p.relative_to(root).as_posix() for p in base.rglob('*')
                if p.is_file() and 'fixtures' not in p.relative_to(root).parts and
                ((p.name.startswith('test') and p.suffix in ('.py', '.sh'))
                 or p.name.endswith('.test.mjs'))
            )
    discovered.update(p.relative_to(root).as_posix() for p in (root / 'check').glob('test*.py'))
    return sorted(discovered - covered)


HUNTR_CONSUMER = 'check/fixtures/huntr-project'


def invocation(root, name, command):
    rel, folder = command_path(command)
    target = root / rel
    present = target.is_dir() and any(target.glob('test*.py')) if folder else target.is_file()
    if target.is_symlink() or not present:
        return f'suite {name}: {" ".join(command)}: missing'
    cwd = '.'
    argv = list(command)
    if folder:
        argv = ['python3', '-I', '-c', UNIT_RUNNER, rel, 'test*.py']
    elif command[0] == 'python3' and unittest_file(target):
        argv = ['python3', '-I', '-c', UNIT_RUNNER, target.parent.relative_to(root).as_posix(), target.name]
    if name == 'huntr':
        cwd = HUNTR_CONSUMER
        settings = root / cwd / 'docs/agents/huntr.md'
        if not settings.is_file() or settings.is_symlink():
            return f'suite {name}: synthetic consumer missing'
        argv[-1] = os.path.relpath(target, root / cwd)
    return {'suite': list(command), 'argv': argv, 'cwd': cwd}


def command_weight(root, command):
    rel, folder = command_path(command)
    target = root / rel
    try:
        if folder:
            return sum(p.stat().st_size for p in target.glob('test*.py') if p.is_file())
        return target.stat().st_size
    except OSError:
        return 0


def suites(root, names=None):
    unlisted = unlisted_tests(root)
    for rel in unlisted:
        print(f'suite inventory: {rel}: unlisted', flush=True)
    failed = bool(unlisted)
    workers = check_jobs()
    base_env = clean_env()
    for name, row, commands, env in rows():
        if names is not None and name not in names:
            continue
        specs = [(idx, command, ' '.join(command), invocation(root, row, command))
                 for idx, command in enumerate(commands)]
        runnable = [item for item in specs if not isinstance(item[3], str)]
        if workers > 1 and len(runnable) > 4:
            def exec_one(item):
                idx, _, _, run = item
                argv = [sys.executable if run['argv'][0] == 'python3' else run['argv'][0], *run['argv'][1:]]
                run_env = {**base_env, **env, 'WIZSKILLS_UNIT_JOBS': '1'}
                started = time.monotonic()
                try:
                    proc = subprocess.run(argv, cwd=root / run['cwd'], env=run_env,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    return idx, proc.returncode, time.monotonic() - started, proc.stdout
                except OSError:
                    return idx, None, time.monotonic() - started, ''
            ordered = sorted(runnable, key=lambda item: (-command_weight(root, item[1]), item[0]))
            with ThreadPoolExecutor(max_workers=min(workers, len(ordered))) as pool:
                outcomes = {idx: (code, seconds, out) for idx, code, seconds, out in pool.map(exec_one, ordered)}
            for idx, _, shown, run in specs:
                if isinstance(run, str):
                    print(run, flush=True)
                    failed = True
                    continue
                print(f'suite {name}: {shown}: running', flush=True)
                code, seconds, out = outcomes[idx]
                if out:
                    sys.stdout.write(out)
                    sys.stdout.flush()
                if code is None:
                    print(f'suite {name}: {shown}: cannot start', flush=True)
                    failed = True
                    continue
                print(f'suite {name}: {shown}: {"pass" if code == 0 else f"fail ({code})"} in {seconds:.1f}s',
                      flush=True)
                failed = failed or code != 0
            continue
        for _, _, shown, run in specs:
            if isinstance(run, str):
                print(run, flush=True)
                failed = True
                continue
            argv = [sys.executable if run['argv'][0] == 'python3' else run['argv'][0], *run['argv'][1:]]
            print(f'suite {name}: {shown}: running', flush=True)
            started = time.monotonic()
            try:
                run_env = {**base_env, **env, 'WIZSKILLS_UNIT_JOBS': str(workers)}
                code = subprocess.run(argv, cwd=root / run['cwd'], env=run_env).returncode
            except OSError:
                print(f'suite {name}: {shown}: cannot start', flush=True)
                failed = True
                continue
            seconds = time.monotonic() - started
            print(f'suite {name}: {shown}: {"pass" if code == 0 else f"fail ({code})"} in {seconds:.1f}s',
                  flush=True)
            failed = failed or code != 0
    return not failed


def standalone(root):
    script = root / 'check' / 'standalone.py'
    if script.is_symlink() or not script.is_file():
        print('standalone: missing check/standalone.py', flush=True)
        return False
    code = subprocess.run([sys.executable, '-I', str(script), '--tree', str(root)], cwd=root,
                          env=clean_env()).returncode
    print(f'standalone: {"pass" if code == 0 else f"fail ({code})"}', flush=True)
    return code == 0


STANDALONE = ['python3', '-I', 'check/standalone.py', '--tree', '.']
USAGE = 'usage: python3 check/run.py [--list | --shard <name>[,<name>...]]'


def shards(root):
    return [{'name': 'rules', 'skill': None, 'commands': [], 'env': {}},
            {'name': 'standalone', 'skill': None,
             'commands': [{'suite': STANDALONE, 'argv': STANDALONE, 'cwd': '.'}], 'env': {}},
            *({'name': name, 'skill': row, 'commands': [invocation(root, row, c) for c in commands], 'env': env}
              for name, row, commands, env in rows())]


def selection(argv):
    known = ['rules', 'standalone', *(name for name, *_ in rows())]
    if not argv:
        return known
    if argv == ['--list']:
        return None
    if len(argv) != 2 or argv[0] != '--shard':
        return USAGE
    wanted = argv[1].split(',')
    unknown = [name for name in wanted if name not in known]
    if unknown:
        return f'unknown shard: {", ".join(repr(name) for name in unknown)} (see --list)'
    return [name for name in known if name in wanted]


def main(argv):
    selected = selection(argv)
    if isinstance(selected, str):
        print(selected, file=sys.stderr)
        return 2
    if selected is None:
        unlisted = unlisted_tests(ROOT)
        for rel in unlisted:
            print(f'suite inventory: {rel}: unlisted', file=sys.stderr, flush=True)
        listed = shards(ROOT)
        problems = [c for shard in listed for c in shard['commands'] if isinstance(c, str)]
        for problem in problems:
            print(problem, file=sys.stderr, flush=True)
        if unlisted or problems:
            return 1
        print(json.dumps(listed, indent=2))
        return 0
    findings = []
    if 'rules' in selected:
        findings = rules(ROOT)
        if subprocess.run([sys.executable, '-I', 'tools/egress-audit/prove.py'], cwd=Path(__file__).resolve().parents[1], env=clean_env()).returncode: findings.add('egress', 'tools/egress-audit/allowed.json', 'audit failed')
        for rule, file, line, message in findings:
            print(f'rules: {rule} {file}{f":{line}" if line else ""}: {message}', flush=True)
        print(f'rules: {"pass" if not findings else f"fail ({len(findings)})"}', flush=True)
    ok_standalone = standalone(ROOT) if 'standalone' in selected else True
    ok_suites = suites(ROOT, set(selected))
    ok = not findings and ok_standalone and ok_suites
    print(f'check: {"pass" if ok else "fail"}', flush=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lease

BOT = 'syn[bot]'
FLEET = '## GitHub identity\n| Record authors | `syn[bot]`, `synthetic` |\n'
ON = FLEET + 'Reap: on\nReap missed beats: 4\n'
LINE = 'launch-fleet: lease syn[bot] until 2020-01-01T01:00:00Z'
START = 'launch-fleet: start checked, branch work'
NOTE = """<!-- openwiz:status v1 -->
agent: builder
state: working
harness: synthetic
model: synthetic
skills: build-ticket@0.3.0
step: Testing
time: 2020-01-01T00:20:00Z"""


def row(n, body, stamp='2020-01-01T00:00:00Z'):
    return dict(id=n, user=dict(login=BOT), body=body, updated_at=stamp, created_at=stamp)


class World:
    def __init__(self, case):
        self.fleet = ON
        self.ticket = [row(1, START), row(2, NOTE, '2020-01-01T00:20:00Z')]
        self.comments = []
        self.pr = dict(number=9, base=dict(ref='main'), user=dict(type='Bot', login=BOT), head=dict(ref='work', sha='a'*40),
                       body='Closes demo/work#7', state='open', merged=False, created_at='2020-01-01T00:30:00Z')
        self.actions = []
        self.lost = self.partial = self.beat = self.lost_edit = False
        for name, value in [('gh', self.read), ('write', self.write)]:
            mock = patch.object(lease.post, name, value)
            mock.start()
            case.addCleanup(mock.stop)
        mock = patch.object(lease.post.gitread, 'show', lambda *_: self.fleet)
        mock.start()
        case.addCleanup(mock.stop)

    def read(self, api, *args):
        path = args[-1]
        if path == 'repos/demo/work/contents/docs/agents/fleet.md':
            return self.fleet
        if path == 'repos/demo/work/issues/7':
            return json.dumps(dict(number=7, state='open', comments=len(self.ticket), labels=[dict(name='ready-for-agent')]))
        if path == 'repos/demo/code/pulls/9':
            return json.dumps(dict(self.pr, comments=len(self.comments)))
        if path == 'repos/demo/work/issues/7/comments?per_page=100':
            return json.dumps([self.ticket[:-1] if self.partial else self.ticket])
        if path == 'repos/demo/code/issues/9/comments?per_page=100':
            return json.dumps([self.comments])
        if '/issues/comments/' in path:
            return json.dumps(self.comment(path))
        raise AssertionError(args)

    def comment(self, path):
        rows = self.ticket if path.startswith('repos/demo/work/') else self.comments
        return next(c for c in rows if c['id'] == int(path.split('/')[-1]))

    def write(self, where, flag, method, path, option, field, **kwargs):
        self.actions.append((method, path))
        if method == 'POST' and path.endswith('/comments'):
            rows = self.ticket if path == 'repos/demo/work/issues/7/comments' else self.comments
            rows.append(row(10 + len(rows), field.removeprefix('body=')))
            if self.beat:
                self.ticket[1]['updated_at'] = '2099-01-01T00:00:00Z'
            return json.dumps(rows[-1])
        if method == 'PATCH' and '/issues/comments/' in path:
            if self.lost_edit and path.endswith('/10'):
                return None
            item = self.comment(path)
            item['body'] = field.removeprefix('body=')
            return json.dumps(item)
        if (method, path, field) == ('PATCH', 'repos/demo/code/pulls/9', 'state=closed'):
            self.pr['state'] = 'closed'
            return None if self.lost else json.dumps(self.pr)
        raise AssertionError(self.actions)


class Lease(unittest.TestCase):
    def test_renew(self):
        bug = 'catches: polling instead of a beat extending expiry or duplicating the lease'
        w = World(self)
        self.assertEqual(lease.renew('demo/work', 7), LINE, bug)
        lease.renew('demo/work', 7)
        self.assertEqual(w.actions, [('POST', 'repos/demo/work/issues/7/comments')])
        w.ticket[1]['updated_at'] = '2020-01-01T01:20:00Z'
        lease.renew('demo/work', 7)
        self.assertEqual(w.ticket[2]['body'], LINE.replace('T01', 'T02'))
        self.assertEqual(w.ticket[0]['body'], START)

    def test_claim(self):
        bug = 'catches: first lease missing without a status note or a poll shortening a newer lease'
        w = World(self)
        w.ticket.pop()
        w.fleet = FLEET + 'Reap: on'
        self.assertEqual(lease.renew('demo/work', 7), 'launch-fleet: lease syn[bot] until 2020-01-01T00:30:00Z', bug)
        w.ticket[-1]['body'] = LINE
        with self.assertRaises(ValueError):
            lease.renew('demo/work', 7)
        self.assertEqual(len(w.actions), 1)

    def test_off(self):
        bug = 'catches: missing or ambiguous opt-in enabling writes'
        w = World(self)
        for w.fleet in (FLEET, '', FLEET + 'Reap: off', FLEET + '<!--\nReap: on\n--> ',
                        FLEET + '```\nReap: on\n```'):
            self.assertEqual(lease.renew('demo/work', 7), 'dry run', bug)
        for w.fleet in (None, ON + 'Reap: on', ON.replace(': 4', ': 0')):
            with self.assertRaises(ValueError):
                lease.renew('demo/work', 7)
        self.assertEqual(w.actions, [])


if __name__ == '__main__':
    unittest.main()

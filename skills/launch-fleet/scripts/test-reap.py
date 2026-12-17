import contextlib
import io
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lease
import reap

fixture = runpy.run_path(str(HERE / 'test-lease.py'))
ARGS = ('demo/work', 7, 'demo/code', 9)


class Reaper(unittest.TestCase):
    def setUp(self):
        self.w = fixture['World'](self)
        self.w.ticket.append(fixture['row'](3, fixture['LINE'], '2020-01-01T00:21:00Z'))

    def test_refusals(self):
        bug = 'catches: the listed human or an unlisted bot passing the bot gate'
        for login, kind in [('synthetic', 'User'), ('syn[bot]', 'User'), ('other[bot]', 'Bot')]:
            self.w.pr['user'] = dict(login=login, type=kind)
            self.assertEqual(reap.reap(*ARGS), 'ineligible', bug)
        self.assertEqual(self.w.actions, [])

    def test_off_and_beat(self):
        bug = 'catches: a dry run writing or a late heartbeat losing to an expired record'
        self.w.fleet = fixture['FLEET']
        self.assertEqual(reap.reap(*ARGS), 'dry run', bug)
        self.w.fleet = fixture['ON']
        self.w.ticket[1]['updated_at'] = '2099-01-01T00:00:00Z'
        self.assertEqual(reap.reap(*ARGS), 'fresh', bug)
        self.assertEqual(self.w.actions, [])

    def test_race(self):
        self.w.beat = True
        with self.assertRaises(ValueError, msg='catches: no heartbeat recheck between comment and close'):
            reap.reap(*ARGS)
        self.assertEqual(self.w.actions, [('POST', 'repos/demo/code/issues/9/comments')])

    def test_success(self):
        bug = 'catches: a successful reap doing more work on the next wake'
        self.assertEqual(reap.reap(*ARGS), 'requeued', bug)
        self.assertEqual(reap.reap(*ARGS), 'already reaped', bug)
        self.assertEqual(len(self.w.actions), 4)
        self.assertEqual(self.w.pr['state'], 'closed')

    def test_finish_receipt(self):
        bug = 'catches: losing the completion edit after withdrawal leading to another close'
        self.w.lost_edit = True
        with self.assertRaises(reap.post.Stop, msg=bug):
            reap.reap(*ARGS)
        self.w.lost_edit = False
        self.assertEqual(reap.reap(*ARGS), 'requeued')
        self.assertEqual(self.w.actions[3:], [('PATCH', 'repos/demo/code/issues/comments/10')] * 2)

    def test_wrong_target(self):
        bug = 'catches: selecting a different branch or ticket by number alone or crashing on null/non-string PR body'
        for key, value, want in [('body', 'Closes demo/work#70', 'wrong ticket link'),
                                 ('body', '```\nCloses demo/work#7\n```', 'wrong ticket link'),
                                 ('body', None, 'wrong ticket link'),
                                 ('body', '', 'wrong ticket link'),
                                 ('body', 123, 'wrong ticket link'),
                                 ('head', dict(ref='other', sha='a'*40), 'wrong branch')]:
            old = self.w.pr[key]
            self.w.pr[key] = value
            with self.assertRaises(lease.Refusal, msg=bug) as caught:
                reap.reap(*ARGS)
            self.assertEqual(str(caught.exception), want, bug)
            self.w.pr[key] = old
        self.assertEqual(self.w.actions, [])

    def test_null_body_cli_refusal_and_safe_retry(self):
        bug = 'catches: null PR body reporting incomplete operation in reap CLI instead of wrong ticket link'
        self.w.pr['body'] = None
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', ['reap.py', 'demo/work', '7', 'demo/code', '9']), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as exited:
                reap.main(reap.reap, 'OWNER/REPO TICKET PR_OWNER/PR_REPO PR')
        self.assertEqual(exited.exception.code, 1, bug)
        self.assertEqual(out.getvalue(), '', bug)
        self.assertEqual(err.getvalue(), 'fleet: wrong ticket link\n', bug)
        self.assertEqual(self.w.actions, [], bug)
        self.assertEqual(self.w.pr['state'], 'open', bug)
        self.assertEqual(self.w.ticket[0]['body'], fixture['START'], bug)

        self.w.pr['body'] = 'Closes demo/work#7'
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', ['reap.py', 'demo/work', '7', 'demo/code', '9']), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            reap.main(reap.reap, 'OWNER/REPO TICKET PR_OWNER/PR_REPO PR')
        self.assertEqual(out.getvalue(), 'requeued\n', bug)
        self.assertEqual(err.getvalue(), '', bug)
        self.assertEqual(self.w.pr['state'], 'closed', bug)
        self.assertEqual(len(self.w.actions), 4, bug)

    def test_actions(self):
        bug = 'catches: repeated comments, wrong claim withdrawn or branch deletion on retry'
        w = self.w
        w.ticket.insert(0, fixture['row'](8, 'ordinary discussion'))
        w.lost = True
        with self.assertRaises(ValueError):
            reap.reap(*ARGS)
        self.assertEqual(w.ticket[1]['body'], fixture['START'])
        self.assertEqual(reap.reap(*ARGS), 'requeued', bug)
        self.assertEqual(w.actions, [('POST', 'repos/demo/code/issues/9/comments'),
                                     ('PATCH', 'repos/demo/code/pulls/9'),
                                     ('PATCH', 'repos/demo/work/issues/comments/1'),
                                     ('PATCH', 'repos/demo/code/issues/comments/10')], bug)
        self.assertEqual(w.ticket[0]['body'], 'ordinary discussion')
        self.assertEqual(w.ticket[1]['body'], 'launch-fleet: start withdrawn')
        self.assertEqual(len(w.comments), 1)
        self.assertIn('lease expired at 2020-01-01T01:00:00Z; closing so #7 can start; reopen to resume',
                      w.comments[0]['body'])
        self.assertTrue(w.comments[0]['body'].startswith('launch-fleet: reap '))

    def test_incomplete_or_duplicate(self):
        bug = 'catches: selecting a claim from incomplete or conflicting records'
        w = self.w
        w.partial = True
        with self.assertRaises(ValueError, msg=bug):
            reap.reap(*ARGS)
        w.partial = False
        w.ticket.append(fixture['row'](4, fixture['START']))
        with self.assertRaises(ValueError, msg=bug):
            reap.reap(*ARGS)
        self.assertEqual(w.actions, [])


if __name__ == '__main__':
    unittest.main()

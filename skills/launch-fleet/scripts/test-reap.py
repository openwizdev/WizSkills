import runpy
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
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

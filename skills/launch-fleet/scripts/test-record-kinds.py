import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import post
from record_kinds import format_record, parse

TIME = '2028-02-29T23:59:59Z'


class Records(unittest.TestCase):
    def test_public_lines(self):
        bug = "catches: field drift that post.check misses because it only checks the prefix and privacy."
        for line, fields in [
            ('launch-fleet: lease syn-bot[bot] until 2028-02-29T23:59:59Z', ('lease', 'syn-bot[bot]', TIME)),
            ('launch-fleet: lease a until 2028-02-29T23:59:59Z', ('lease', 'a', TIME)),
            ('launch-fleet: reap expired: ticket #7', ('reap', 'expired: ticket #7')),
            ('launch-fleet: standing reviewed-merge: CI: passed', ('standing', 'reviewed-merge', 'CI: passed')),
            ('launch-fleet: standing dead-bot-reap: PR #3', ('standing', 'dead-bot-reap', 'PR #3')),
            ('launch-fleet: standing lock-sync: #4', ('standing', 'lock-sync', '#4')),
        ]:
            self.assertEqual(parse(line), fields, bug)
            self.assertEqual(format_record(*fields), line)
            post.check(format_record(*parse(line)))

    def test_bad_fields(self):
        bug = "catches: impossible dates, blank payloads and unapproved classes that still round-trip."
        for stamp in ('', '2027-02-29T00:00:00Z', '2028-2-29T00:00:00Z', TIME[:-1], '2028-01-01T24:00:00Z'):
            self.refuse(f'launch-fleet: lease a until {stamp}', 'lease', 'a', stamp, msg=bug)
        for login in ('', '-bad', 'a--b', 'a b', 'a' * 40):
            self.refuse(f'launch-fleet: lease {login} until {TIME}', 'lease', login, TIME)
        for text in ('', ' ', ' x', 'x ', 'x\n', 'x\rnext', 'x\u2028next', 'x\0'):
            self.refuse('launch-fleet: reap ' + text, 'reap', text)
            self.refuse('launch-fleet: standing lock-sync: ' + text, 'standing', 'lock-sync', text)
        self.refuse('launch-fleet: standing unknown: ok', 'standing', 'unknown', 'ok')

    def refuse(self, line, *fields, msg=None):
        with self.assertRaises(ValueError, msg=msg):
            parse(line)
        with self.assertRaises(ValueError, msg=msg):
            format_record(*fields)

    def test_closed_grammar(self):
        bug = "catches: accepting unrelated fleet records or silently dropping extra fields on format."
        for line in (None, '', 'launch-fleet: started', 'launch-fleet: reap', 'launch-fleet: standing lock-sync:x'):
            with self.assertRaises(ValueError, msg=bug):
                parse(line)
        for fields in ((), ('started',), ('reap',), ('reap', None), ('reap', 'x', 'y'), ('lease', 'a'),
                       ('standing', 'lock-sync: extra', 'ok')):
            with self.assertRaises(ValueError, msg=bug):
                format_record(*fields)

    def test_retry_after_incomplete_read(self):
        bug = "catches: a failed read changing an existing lease or poisoning a retry at the login limit."
        login = 'a' * 39 + '[bot]'
        saved = f'launch-fleet: lease {login} until {TIME}'
        first = parse(saved)
        with self.assertRaises(ValueError, msg=bug):
            parse(saved[:-1])
        self.assertEqual(first, ('lease', login, TIME))
        self.assertEqual(format_record(*parse(saved)), saved)

    def test_private_fields(self):
        bug = "catches: leaking an identity before a caller reaches the posting guard."
        for secret in ('thr_' + 'synbuilder', 'loop_synjob', 'ghp_' + 'synthetic', 'github_pat_' + 'synthetic'):
            self.refuse(f'launch-fleet: lease {secret} until {TIME}', 'lease', secret, TIME)
            self.refuse(f'launch-fleet: lease a until {secret}', 'lease', 'a', secret, msg=bug)
            self.refuse(f'launch-fleet: reap see {secret}', 'reap', 'see ' + secret)
            self.refuse(f'launch-fleet: standing {secret}: ok', 'standing', secret, 'ok')
            self.refuse(f'launch-fleet: standing lock-sync: {secret}', 'standing', 'lock-sync', secret, msg=bug)


if __name__ == '__main__':
    unittest.main()

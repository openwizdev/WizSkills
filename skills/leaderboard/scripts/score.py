#!/usr/bin/env python3
"""Red skeleton: counts every merged pull request, with no rule and no guard."""
import argparse, json, subprocess, sys


class Refused(Exception):
    pass


def gh(args, timeout):
    return json.loads(subprocess.run(['gh', *args], capture_output=True, text=True, timeout=timeout).stdout or 'null')


def score_rule(data, handle):
    prs = [p for p in data['pull_requests'] if p['merged_at']]
    return {'version': 'openwiz.leaderboard.v1', 'handle': handle, 'period': data['period'],
            'pull_requests': len(prs), 'points': len(prs), 'by_size': {'S': len(prs), 'M': 0, 'L': 0}}


def main():
    p = argparse.ArgumentParser()
    for a in ('--handle', '--from', '--to', '--out'):
        p.add_argument(a)
    p.add_argument('--repo', action='append')
    p.add_argument('--record-author', action='append')
    p.add_argument('--budget')
    p.add_argument('--replace', action='store_true')
    a = p.parse_args()
    prs = []
    for repo in a.repo:
        for pr in gh(['pr', 'list', '--repo', repo], 5) or []:
            prs.append({'merged_at': pr['mergedAt'], 'repository': repo})
    data = {'period': {'from': a.__dict__['from'], 'to': a.to}, 'pull_requests': prs}
    open(a.out, 'w').write(json.dumps(score_rule(data, a.handle)))


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
import json
import os
import re
import sys
import time

path = os.environ['FAKE_GH_WORLD']
with open(path, encoding='utf-8') as f:
    world = json.load(f)
args = sys.argv[1:]
world.setdefault('calls', []).append(args)


def save():
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(world, f)


def answer(value, code=0):
    save()
    print(json.dumps(value))
    sys.exit(code)


def fail(message='', code=1):
    save()
    if message:
        print(message, file=sys.stderr)
    sys.exit(code)


def number(api_path):
    return re.search(r'/(?:issues|pulls)/(\d+)', api_path).group(1)


if args[:2] == ['issue', 'view']:
    limited = world.get('graphql_rate_limit')
    if limited is True or (isinstance(limited, list) and args[2] in [str(x) for x in limited]):
        fail('GraphQL: API rate limit already exceeded (HTTP 403)')
    issue = world.get('issues', {}).get(args[2])
    if issue is None or world.get('fail_reads'):
        fail()
    answer(issue)
if args[:2] == ['repo', 'view']:
    answer({'nameWithOwner': world['checkout_repo']})
if args == ['api', 'rate_limit']:
    if world.get('fail_rate_limit'):
        fail('gh: internal error (HTTP 500)')
    answer({'resources': world.get('rate_limit', {})})
if args == ['api', 'user']:
    answer(world['user'])
if args[:1] == ['api'] and args[-1].endswith('/comments') and '--paginate' in args:
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    if world.get('fail_reads'):
        fail()
    comments = world.get('comments', {}).get(number(args[-1]), [])
    answer([comments[:2], comments[2:]] if '--slurp' in args else comments)
if args[:1] == ['api'] and args[-1].endswith('/dependencies/blocked_by') and '--paginate' in args:
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    if 'rest_blocked_by' not in world or world.get('fail_reads'):
        fail()
    items = world['rest_blocked_by'].get(number(args[-1]), [])
    answer([items[:2], items[2:]] if '--slurp' in args else items)
if args[:1] == ['api'] and args[-1].endswith('/dependencies/blocking') and '--paginate' in args:
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    if 'rest_blocking' not in world or world.get('fail_reads'):
        fail()
    items = world['rest_blocking'].get(number(args[-1]), [])
    answer([items[:2], items[2:]] if '--slurp' in args else items)
if args[:1] == ['api'] and args[-1].endswith('/parent'):
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    if 'rest_parent' not in world or world.get('fail_reads'):
        fail()
    parent = world['rest_parent'].get(number(args[-1]))
    if parent is None:
        fail('gh: No parent issue found (HTTP 404)')
    answer(parent)
if args[:1] == ['api'] and re.fullmatch(r'repos/[^/]+/[^/]+/issues/\d+', args[-1]):
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    if 'rest_issues' not in world or world.get('fail_reads'):
        fail()
    item = world['rest_issues'].get(number(args[-1]))
    if item is None:
        fail('gh: Not Found (HTTP 404)')
    answer(item)
if args[:1] == ['api'] and re.fullmatch(r'repos/[^/]+/[^/]+', args[-1]):
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    item = (world.get('repos') or {}).get(args[-1])
    if item is None or world.get('fail_reads'):
        fail('gh: Not Found (HTTP 404)')
    answer(item)
if args[:1] == ['api'] and re.fullmatch(r'repos/[^/]+/[^/]+/contents/docs/agents/fleet\.md(?:\?ref=[^&]+)?', args[-1]):
    if world.get('rest_rate_limit'):
        fail('gh: API rate limit exceeded (HTTP 403)')
    item = (world.get('contents') or {}).get(args[-1])
    if item is None or world.get('fail_reads'):
        fail('gh: Not Found (HTTP 404)')
    answer(item)
if args[:1] == ['api'] and '/pulls/' in args[-1]:
    answer({'head': {'sha': world['pr_head']}})
if args[:3] == ['api', '--method', 'POST']:
    target = next(a for a in args if a.startswith('repos/'))
    body = next(a[len('body='):] for a in args if a.startswith('body='))
    if world.get('refuse_post'):
        save()
        sys.exit(1)
    comments = world.setdefault('comments', {}).setdefault(number(target), [])
    comment = {'id': 9000 + len(comments), 'user': {'login': world.get('poster', 'owner-1')},
               'body': body}
    comments.append(comment)
    lost = world.pop('lose_post_response', None)
    if world.get('fail_reads_after_post'):
        world['fail_reads'] = True
    save()
    if lost == 'timeout':
        time.sleep(float(world.get('hang_seconds', 60)))
    if lost:
        sys.exit(1)
    print(json.dumps(comment))
    sys.exit(0)
save()
sys.exit(9)

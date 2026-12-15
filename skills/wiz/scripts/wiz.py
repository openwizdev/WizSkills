#!/usr/bin/env python3
import argparse
import json
import re
import shutil
import subprocess
import sys

COMMAND_LINE = re.compile(r'^\s{2,}market(?:\s|$)')
SECTION_HEADER = re.compile(r'^(?:commands|subcommands)\s*:', re.I)


def non_negative_int(raw):
    try:
        value = int(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError('must be a non-negative integer') from err
    if value < 0:
        raise argparse.ArgumentTypeError('must be a non-negative integer')
    return value


def positive_int(raw):
    try:
        value = int(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError('must be a positive integer') from err
    if value < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return value


def has_market_command(help_text):
    in_commands = False
    saw_section = False
    for line in help_text.splitlines():
        if SECTION_HEADER.match(line.strip()):
            in_commands = True
            saw_section = True
            continue
        if in_commands:
            if not line.strip():
                in_commands = False
                continue
            if not line[0].isspace():
                in_commands = False
                continue
            if COMMAND_LINE.match(line):
                return True
    if saw_section:
        return False
    return any(COMMAND_LINE.match(line) for line in help_text.splitlines())


def cmd_decide(args):
    if args.files >= 3 or args.split:
        tickets = args.tickets if args.tickets is not None else max(2, args.files)
        out = {
            'mode': 'fleet-offer',
            'card': f'about {tickets} tickets: run it as a fleet? yes/no',
            'handoff': 'launch-fleet',
            'banner': False,
            'hook': False,
        }
    else:
        out = {
            'mode': 'quick-fix',
            'card': None,
            'handoff': None,
            'banner': False,
            'hook': False,
        }
    print(json.dumps(out))
    return 0


def cmd_market(args):
    query = args.query.strip()
    if not query:
        print('wiz: query must not be empty', file=sys.stderr)
        return 2
    exe = args.openwiz if args.openwiz is not None else shutil.which('openwiz')
    if not exe:
        print(json.dumps({'available': False, 'skipped': True, 'results': []}))
        return 0
    try:
        probe = subprocess.run(
            [exe, '--help'],
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        print(json.dumps({'available': False, 'skipped': True, 'results': []}))
        return 0
    if probe.returncode != 0 or not has_market_command(probe.stdout + '\n' + probe.stderr):
        print(json.dumps({'available': False, 'skipped': True, 'results': []}))
        return 0
    try:
        search = subprocess.run(
            [exe, 'market', 'search', '--json', '--', query],
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        print('wiz: openwiz market search timed out', file=sys.stderr)
        return 1
    except OSError:
        print('wiz: could not run openwiz market search', file=sys.stderr)
        return 1
    if search.returncode != 0:
        print(f'wiz: openwiz market search failed with exit {search.returncode}', file=sys.stderr)
        return 1
    try:
        results = json.loads(search.stdout)
    except ValueError:
        print('wiz: openwiz market search returned invalid JSON', file=sys.stderr)
        return 1
    print(json.dumps({'available': True, 'skipped': False, 'results': results}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='wiz.py')
    sub = parser.add_subparsers(dest='command', required=True)

    p_decide = sub.add_parser('decide')
    p_decide.add_argument('--files', type=non_negative_int, required=True)
    p_decide.add_argument('--split', action='store_true')
    p_decide.add_argument('--tickets', type=positive_int, default=None)
    p_decide.set_defaults(func=cmd_decide)

    p_market = sub.add_parser('market')
    p_market.add_argument('--query', required=True)
    p_market.add_argument('--openwiz', default=None)
    p_market.add_argument('--timeout', type=positive_int, default=15)
    p_market.set_defaults(func=cmd_market)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())

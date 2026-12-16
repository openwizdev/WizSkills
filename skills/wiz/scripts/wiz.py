#!/usr/bin/env python3
import argparse
import json
import math
import re
import shutil
import subprocess
import sys

DEFAULT_HELP_TIMEOUT = 15.0
DEFAULT_SEARCH_TIMEOUT = 75.0

USAGE_HEADER = re.compile(r'^usage\s*:', re.I)
COMMANDS_HEADER = re.compile(r'^(?:commands|subcommands)\s*:', re.I)
USAGE_MARKET_SEARCH = re.compile(r'^\s+openwiz\s+market\s+search(?:\s|$)')
COMMAND_MARKET_LINE = re.compile(r'^\s{2,}(?:openwiz\s+)?market(?:\s|$)')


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


def positive_float(raw):
    try:
        value = float(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError('must be a positive number') from err
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be a positive number')
    return value


def catalogue_has_market_search(text):
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get('commands'), list):
        return None
    if data.get('schema') not in (None, 'openwiz.cli.v1'):
        return None
    if data.get('kind') not in (None, 'catalogue'):
        return None
    for entry in data['commands']:
        if not isinstance(entry, dict):
            continue
        argv = entry.get('argv')
        if isinstance(argv, list):
            if argv == ['market', 'search']:
                return True
            continue
        if entry.get('name') == 'market.search':
            return True
    return False


def help_lists_market_search(help_text):
    section = None
    for line in help_text.splitlines():
        stripped = line.strip()
        if not stripped:
            section = None
            continue
        if USAGE_HEADER.match(stripped):
            section = 'usage'
            if USAGE_MARKET_SEARCH.match(' ' + stripped.split(':', 1)[1].lstrip()):
                return True
            continue
        if COMMANDS_HEADER.match(stripped):
            section = 'commands'
            continue
        if not line[0].isspace():
            section = None
            continue
        if section == 'usage' and USAGE_MARKET_SEARCH.match(line):
            return True
        if section == 'commands' and COMMAND_MARKET_LINE.match(line):
            return True
    return False


def probe_market_search(exe, help_timeout):
    try:
        cat = subprocess.run(
            [exe, 'help', '--agent'],
            capture_output=True,
            text=True,
            timeout=help_timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if cat.returncode == 0:
        found = catalogue_has_market_search(cat.stdout)
        if found is not None:
            return found
    try:
        probe = subprocess.run(
            [exe, '--help'],
            capture_output=True,
            text=True,
            timeout=help_timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if probe.returncode != 0:
        return False
    return help_lists_market_search(probe.stdout + '\n' + probe.stderr)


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
    if not probe_market_search(exe, args.help_timeout):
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
    p_market.add_argument('--timeout', type=positive_float, default=DEFAULT_SEARCH_TIMEOUT)
    p_market.add_argument('--help-timeout', type=positive_float, default=DEFAULT_HELP_TIMEOUT)
    p_market.set_defaults(func=cmd_market)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())

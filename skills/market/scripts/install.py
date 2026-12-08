#!/usr/bin/env python3
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
REPO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$')
DATE_RE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
URL_RE = re.compile(r'^https://[^\s\x00-\x1f\x7f]+$')
CATEGORIES = frozenset((
    'driver', 'harness', 'agent-cloud', 'compute', 'ci', 'model-provider',
    'skill', 'loop', 'plugin', 'tool', 'factory', 'persona',
))
STATUSES = frozenset(('verified', 'listed', 'experimental', 'unverified'))
FORBIDDEN_KEYS = frozenset(('command', 'install_command', 'shell', 'script', 'run'))


class UsageError(ValueError):
    pass


class MarketError(RuntimeError):
    pass


def unique_pairs(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise MarketError('duplicate JSON key in WizMarket index')
    return out


def parse_json(text):
    try:
        return json.loads(text, object_pairs_hook=unique_pairs)
    except (ValueError, RecursionError) as err:
        raise MarketError('unreadable JSON from WizMarket') from err


def git_blob(raw):
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()


def timeout_seconds():
    raw = os.environ.get('OPENWIZ_MARKET_TIMEOUT', '').strip()
    if not raw:
        return 30
    try:
        val = int(raw)
    except ValueError:
        return 30
    return val if 1 <= val <= 120 else 30


def gh_api(*args):
    try:
        proc = subprocess.run(['gh', 'api', *args], capture_output=True, text=True, timeout=timeout_seconds())
    except subprocess.TimeoutExpired as err:
        raise MarketError('timed out reading WizMarket via gh') from err
    except OSError as err:
        raise MarketError('could not run gh') from err
    if proc.returncode != 0:
        raise MarketError('gh api call to WizMarket failed')
    return proc.stdout


def verify_main_commit(repo, commit):
    status = gh_api(f'repos/{repo}/compare/{commit}...main', '--jq', '.status').strip()
    if status not in ('identical', 'ahead'):
        raise MarketError(f'commit {commit} is not on {repo} main (status: {status or "unknown"})')


def fetch_index(repo, commit, index_path):
    verify_main_commit(repo, commit)
    meta = parse_json(gh_api(f'repos/{repo}/contents/{index_path}?ref={commit}'))
    if (not isinstance(meta, dict) or meta.get('type') != 'file'
            or not isinstance(meta.get('content'), str) or not isinstance(meta.get('sha'), str)):
        raise MarketError('invalid WizMarket index metadata')
    try:
        raw = base64.b64decode(meta['content'].encode('ascii'))
    except (UnicodeError, ValueError) as err:
        raise MarketError('corrupt base64 in WizMarket index') from err
    if git_blob(raw) != meta['sha']:
        raise MarketError('WizMarket index blob digest mismatch')
    try:
        index = parse_json(raw.decode('utf-8'))
    except UnicodeError as err:
        raise MarketError('WizMarket index is not UTF-8') from err
    if (not isinstance(index, dict) or index.get('contract') != 'listing.v1'
            or index.get('commit') != commit or not isinstance(index.get('listings'), list)):
        raise MarketError('WizMarket index envelope does not match named commit')
    return index['listings']


def one_line(val):
    return isinstance(val, str) and bool(val.strip()) and '\n' not in val and '\r' not in val and not any(
        ord(c) < 32 or ord(c) == 127 for c in val
    )


def validate_listing(row):
    if not isinstance(row, dict):
        raise MarketError('invalid listing record')
    if FORBIDDEN_KEYS & set(row):
        raise MarketError('listing carries a forbidden raw command field')
    if (row.get('contract') != 'listing.v3' or not one_line(row.get('id')) or not one_line(row.get('name'))
            or not one_line(row.get('summary')) or not one_line(row.get('publisher'))
            or not one_line(row.get('plugs_into')) or row.get('category') not in CATEGORIES
            or row.get('status') not in STATUSES or not isinstance(row.get('url'), str)
            or not URL_RE.fullmatch(row['url'])):
        raise MarketError('listing failed listing.v3 validation')
    if row['status'] == 'unverified':
        if not one_line(row.get('reason')) or not isinstance(row.get('since'), str) or not DATE_RE.fullmatch(row['since']):
            raise MarketError('unverified listing is missing reason or since date')
    if row['status'] == 'experimental' and not one_line(row.get('gate_result')):
        raise MarketError('experimental listing is missing gate_result')
    ref = row.get('referral')
    if ref is not None:
        if (not isinstance(ref, dict) or ref.get('label') != 'referral'
                or not one_line(ref.get('vendor')) or not isinstance(ref.get('url'), str)
                or not URL_RE.fullmatch(ref['url'])):
            raise MarketError('listing has invalid referral block')
    links = row.get('links')
    if links is not None:
        if not isinstance(links, list) or any(
                not isinstance(lk, dict) or not one_line(lk.get('label'))
                or not isinstance(lk.get('url'), str) or not URL_RE.fullmatch(lk['url']) for lk in links):
            raise MarketError('listing has invalid links block')
    return row


def select_listing(listings, query):
    exact = [r for r in listings if isinstance(r, dict) and r.get('id') == query]
    matches = exact if exact else [
        r for r in listings if isinstance(r, dict) and isinstance(r.get('name'), str)
        and r['name'].casefold() == query.casefold()
    ]
    if not matches:
        raise MarketError(f'listing {query!r} not found')
    if len(matches) > 1:
        raise MarketError(f'ambiguous selection: multiple listings match {query!r}')
    return validate_listing(matches[0])


def format_status(listing):
    status = listing['status']
    if status == 'unverified':
        return f"Status: unverified (reason: {listing['reason']}; since: {listing['since']})"
    if status == 'experimental':
        return f"Status: experimental (gate_result: {listing['gate_result']})"
    return f'Status: {status}'


def confirmation_question(listing):
    status = listing['status']
    if status == 'unverified':
        detail = f"status: unverified — reason: {listing['reason']}, since: {listing['since']}"
    elif status == 'experimental':
        detail = f"status: experimental — {listing['gate_result']}"
    else:
        detail = f'status: {status}'
    return f"Proceed with {listing['id']} ({listing['category']}, {detail})? Type yes to continue: "


def load_installer(category):
    path = SCRIPTS_DIR / f"install_{category.replace('-', '_')}.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"market_install_{category.replace('-', '_')}", path)
    if spec is None or spec.loader is None:
        raise MarketError(f'could not load installer for {category}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if getattr(module, 'CATEGORY', None) != category or not callable(getattr(module, 'preview', None)) or not callable(getattr(module, 'execute', None)):
        raise MarketError(f'invalid installer interface for {category}')
    return module


def main(argv=None):
    parser = argparse.ArgumentParser(description='Preview and install a WizMarket v3 listing after plain yes.')
    parser.add_argument('listing')
    parser.add_argument('--commit', required=True)
    parser.add_argument('--repo', default='openwizdev/WizMarket')
    parser.add_argument('--index-path', default='index.json')
    try:
        args = parser.parse_args(argv)
        if not one_line(args.listing):
            raise UsageError('invalid listing query')
        if not SHA_RE.fullmatch(args.commit):
            raise UsageError('--commit must be a 40-character lowercase hex SHA')
        if not REPO_RE.fullmatch(args.repo):
            raise UsageError('invalid --repo value')
        if args.index_path.startswith('/') or '..' in Path(args.index_path).parts or not args.index_path.strip():
            raise UsageError('invalid --index-path value')
    except (SystemExit, UsageError) as err:
        if isinstance(err, SystemExit):
            return 2 if err.code else 0
        print(f'market: {err}', file=sys.stderr)
        return 2

    try:
        listings = fetch_index(args.repo, args.commit, args.index_path)
        listing = select_listing(listings, args.listing)
        installer = load_installer(listing['category'])
    except MarketError as err:
        print(f'market: {err}', file=sys.stderr)
        return 1

    print(f"{listing['name']} ({listing['id']}) — category: {listing['category']}, publisher: {listing['publisher']}")
    print(format_status(listing))
    if installer is None:
        print(f"Category '{listing['category']}' is not installable yet. Nothing was changed.")
        return 0

    plan = installer.preview(listing, commit=args.commit)
    print('Will install: ' + (', '.join(plan['will_install']) if plan['will_install'] else 'nothing'))
    print('Will change: ' + (', '.join(plan['will_change']) if plan['will_change'] else 'nothing'))
    for step in plan['steps']:
        print(f'- {step}')
    sys.stdout.write(confirmation_question(listing))
    sys.stdout.flush()
    reply = sys.stdin.readline()
    if reply.strip().lower() != 'yes':
        print('\nCancelled: nothing was changed.')
        return 0

    outcome = installer.execute(listing, commit=args.commit)
    for line in outcome['lines']:
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())

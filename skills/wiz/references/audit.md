# `/wiz audit`

Explains the user's own local `openwiz audit` report in plain words. Runs only what is installed on this machine, makes no estimate of its own, claims nothing about another product or another way of working, and sends nothing anywhere.

## Gate and rules

1. **Check availability first** (the same gate used for market search): run `openwiz help --agent` and look for `audit` in the `openwiz.cli.v1` catalogue (`argv: ["audit"]` or `name: "audit"`). Only if `help --agent` is unavailable or does not return a valid catalogue, fall back to `openwiz --help` and check its `Usage:` / `Commands:` lines (ignoring prose).
2. **When `openwiz` is missing or does not list `audit`:** say `openwiz audit is not available in the installed version yet.` and stop. Run nothing else and make no estimate.
3. **When `audit` is listed:** run `openwiz audit --json` (read-only) and explain the four sections of `contracts/audit.v1.md` in order:
   - **Context trimmed** (`context_trimmed`): measured launch-loaded tokens trimmed across applied recommendations, always labelled `(estimate)`, with `method` (`utf8-bytes-div-4-ceil`) and `source` (`context-apply-records`).
   - **Usage** (`usage`): measured readings over the 14-day history window (readings, not savings), with `method` (`usage-history-14d`), `source` (`usage-history`), and each lane's readings and window percentages.
   - **Waste avoided** (`waste_avoided`): measured event counts from fleet receipts (duplicate starts, unapproved agents, left running, and caught before merge beside the total), with `method` (`receipt-event-count`) and `source` (`fleet-receipts`).
   - **Spend** (`spend`): measured credits across metered tickets, with `method` (`metered-cost-sum`) and `source` (`fleet-cost-records`); unmetered tickets stay unmetered and are reported as left out, never counted as 0.
4. **Exact numbers and `unknown`:** quote `method` and `source` for every measured number, keep numbers unrounded, and show every `unknown` section as `unknown` with its reason, never as `0`. End with `Measured on this machine. Nothing was sent.`

## Run and explain

```sh
python3 -I - "$@" <<'PY'
import argparse, json, math, re, shutil, subprocess, sys
from decimal import Decimal, InvalidOperation

FOOTER = 'Measured on this machine. Nothing was sent.'
USAGE_HDR, CMDS_HDR = re.compile(r'^usage\s*:', re.I), re.compile(r'^(?:commands|subcommands)\s*:', re.I)
USAGE_AUDIT, CMD_AUDIT = re.compile(r'^\s+openwiz\s+audit(?:\s|$)'), re.compile(r'^\s{2,}(?:openwiz\s+)?audit(?:\s|$)')
LANE_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*:[A-Za-z0-9._-]+:[A-Za-z0-9_-]{1,32}$')
WIN_LABEL_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}$')
PUBLIC_TEXT_BAD_RE = re.compile(
    r'[@\x00-\x1f\x7f]|(?:^|[^A-Za-z0-9])(?:acct|org|usr|mch|prj|proj|thr|auto)_[A-Za-z0-9_-]+'
    r'|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_|glpat-|xox[abprs]-'
    r'|AKIA[0-9A-Z]{16}|AIza[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.|-----BEGIN|[A-Za-z0-9+=_-]{40,}'
)
SECTIONS = ('context_trimmed', 'usage', 'waste_avoided', 'spend')
SPEC = {
    'context_trimmed': (('tokens', 'utf8-bytes-div-4-ceil', 'context-apply-records'), {'no-records', 'no-before-state', 'unreadable'}),
    'usage': (('readings', 'usage-history-14d', 'usage-history'), {'no-records', 'unreadable'}),
    'waste_avoided': (('events', 'receipt-event-count', 'fleet-receipts'), {'no-records', 'unreadable', 'incomplete-read'}),
    'spend': (('credits', 'metered-cost-sum', 'fleet-cost-records'), {'no-records', 'unreadable', 'incomplete-read', 'unmetered'}),
}
REASONS = {
    'no-records': 'no local records found',
    'no-before-state': 'an applied recommendation had no recorded launch load beforehand',
    'unreadable': 'local records could not be read or validated',
    'incomplete-read': 'not all required local records could be read',
    'unmetered': 'every cost record is unmetered',
}
def pos_float(raw):
    try: v = float(raw)
    except ValueError as err: raise argparse.ArgumentTypeError('must be a positive number') from err
    if not math.isfinite(v) or v <= 0: raise argparse.ArgumentTypeError('must be a positive number')
    return v
class ReportError(ValueError): pass
def parse_dec(tok):
    try: f, d = float(tok), Decimal(tok)
    except (ValueError, InvalidOperation) as err: raise ReportError('invalid JSON number') from err
    if not math.isfinite(f) or not d.is_finite() or (d != 0 and not (-324 <= d.adjusted() <= 308)):
        raise ReportError('overflowed JSON number')
    return d
def loads_strict(text):
    def no_dups(pairs):
        out = {}
        for k, v in pairs:
            if k in out: raise ReportError('duplicate JSON key')
            out[k] = v
        return out
    def no_nonfinite(_tok): raise ReportError('non-finite JSON number')
    try: return json.loads(text, object_pairs_hook=no_dups, parse_float=parse_dec, parse_constant=no_nonfinite)
    except ReportError: raise
    except (ValueError, RecursionError) as err: raise ReportError('malformed JSON') from err
def is_num(v, integer=False):
    if isinstance(v, bool): return False
    if isinstance(v, int): return True
    if not isinstance(v, Decimal) or not v.is_finite(): return False
    if not integer or v == 0: return True
    t = v.as_tuple()
    return t.exponent >= 0 or not any(t.digits[t.exponent:])
def is_public_text(v): return isinstance(v, str) and bool(v) and PUBLIC_TEXT_BAD_RE.search(v) is None
def fmt(v):
    if isinstance(v, Decimal):
        if v == 0: return '0'
        s = format(v, 'f')
        return s.rstrip('0').rstrip('.') if '.' in s else s
    return str(v)
def plural(n, word): return f'{fmt(n)} {word}' if n == 1 else f'{fmt(n)} {word}s'
def catalogue_has_audit(text):
    try: data = loads_strict(text)
    except ValueError: return None
    if not isinstance(data, dict) or not isinstance(data.get('commands'), list): return None
    if data.get('schema') not in (None, 'openwiz.cli.v1') or data.get('kind') not in (None, 'catalogue'): return None
    for entry in data['commands']:
        if not isinstance(entry, dict): continue
        argv = entry.get('argv')
        if isinstance(argv, list):
            if argv == ['audit']: return True
            continue
        if entry.get('name') == 'audit': return True
    return False
def help_has_audit(text):
    sec = None
    for line in text.splitlines():
        s = line.strip()
        if not s: sec = None; continue
        if USAGE_HDR.match(s):
            sec = 'usage'
            if USAGE_AUDIT.match(' ' + s.split(':', 1)[1].lstrip()): return True
            continue
        if CMDS_HDR.match(s): sec = 'commands'; continue
        if not line[0].isspace(): sec = None; continue
        if (sec == 'usage' and USAGE_AUDIT.match(line)) or (sec == 'commands' and CMD_AUDIT.match(line)): return True
    return False
def probe_audit(exe, timeout):
    try: cat = subprocess.run([exe, 'help', '--agent'], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired): return False
    if cat.returncode == 0:
        found = catalogue_has_audit(cat.stdout)
        if found is not None: return found
    try: hp = subprocess.run([exe, '--help'], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired): return False
    return hp.returncode == 0 and help_has_audit(hp.stdout + '\n' + hp.stderr)
def render(doc):
    if not isinstance(doc, dict) or doc.get('schema') != 'openwiz.audit.v1' or doc.get('kind') != 'report':
        raise ValueError('unexpected report schema or kind')
    if doc.get('scope') != 'this-machine' or doc.get('sent') is not False or doc.get('footer') != FOOTER:
        raise ValueError('report failed local-only invariants')
    secs = doc.get('sections')
    if not isinstance(secs, dict) or set(secs.keys()) != set(SECTIONS):
        raise ValueError('report sections must be context_trimmed, usage, waste_avoided, spend')
    lines, titles = [], {'context_trimmed': 'Context trimmed', 'usage': 'Usage', 'waste_avoided': 'Waste avoided', 'spend': 'Spend'}
    for name in SECTIONS:
        sec = secs[name]
        if not isinstance(sec, dict) or sec.get('state') not in ('measured', 'unknown'): raise ValueError(f'{name}: invalid state')
        (unit, method, source), reasons = SPEC[name]
        if sec['state'] == 'unknown':
            if set(sec.keys()) != {'state', 'reason'} or sec.get('reason') not in reasons: raise ValueError(f'{name}: invalid unknown')
            lines.append(f'{titles[name]}: unknown ({sec["reason"]}: {REASONS[sec["reason"]]})')
            continue
        if (sec.get('unit'), sec.get('method'), sec.get('source')) != (unit, method, source):
            raise ValueError(f'{name}: missing or unexpected unit, method, or source')
        val = sec.get('value')
        if name == 'context_trimmed':
            applied = sec.get('applied')
            if (not is_num(val, True) or val < 0 or sec.get('label') != 'estimate' or not isinstance(applied, list) or not applied
                    or not all(isinstance(r, dict) and is_num(r.get('before'), True) and is_num(r.get('after'), True)
                               and 0 <= r['after'] <= r['before'] for r in applied)
                    or sum(int(r['before']) - int(r['after']) for r in applied) != int(val)):
                raise ValueError('context_trimmed: invalid measured fields')
            lines.append(f'Context trimmed: {fmt(val)} {unit} (estimate) from {plural(len(applied), "applied recommendation")} [method: {method}, source: {source}]')
        elif name == 'usage':
            win, lanes = sec.get('window'), sec.get('lanes')
            if not is_num(val, True) or val < 1 or not isinstance(win, dict) or not is_num(win.get('days')) or win['days'] != 14 or not isinstance(lanes, list) or not lanes:
                raise ValueError('usage: invalid measured fields')
            lines.append(f'Usage: {fmt(val)} {unit} over {fmt(win["days"])} days (readings, not savings) [method: {method}, source: {source}]')
            total = 0
            for lane in lanes:
                lane_id = lane.get('lane') if isinstance(lane, dict) else None
                if (not isinstance(lane, dict) or not is_public_text(lane_id) or len(lane_id) > 120
                        or not LANE_RE.fullmatch(lane_id) or not is_num(lane.get('readings'), True) or lane['readings'] < 1):
                    raise ValueError('usage: invalid lane')
                total += int(lane['readings'])
                wins = lane.get('windows')
                if not isinstance(wins, list) or not wins: raise ValueError('usage: invalid lane windows')
                parts = []
                for w in wins:
                    w_label = w.get('label') if isinstance(w, dict) else None
                    if (not isinstance(w, dict) or not is_public_text(w_label) or not WIN_LABEL_RE.fullmatch(w_label)
                            or not is_num(w.get('latest_used_percent')) or not is_num(w.get('max_used_percent'))
                            or not (0 <= w['latest_used_percent'] <= w['max_used_percent'] <= 100)):
                        raise ValueError('usage: invalid window')
                    parts.append(f'{w_label}: latest {fmt(w["latest_used_percent"])}%, max {fmt(w["max_used_percent"])}%')
                lines.append(f'  {lane_id}: {plural(lane["readings"], "reading")} ({"; ".join(parts)})')
            if total != int(val): raise ValueError('usage: lane readings disagree with total')
        elif name == 'waste_avoided':
            counts, receipts = sec.get('counts'), sec.get('receipts')
            keys = ('duplicate_starts', 'unapproved_agents', 'left_running', 'caught_before_merge')
            if (not is_num(val, True) or val < 0 or not is_num(receipts, True) or receipts < 1 or not isinstance(counts, dict)
                    or set(counts.keys()) != set(keys) or not all(is_num(counts[k], True) and counts[k] >= 0 for k in keys)
                    or sum(int(counts[k]) for k in keys) != int(val)):
                raise ValueError('waste_avoided: invalid measured fields')
            lines.append(
                f'Waste avoided: {fmt(val)} {unit} across {plural(receipts, "receipt")} '
                f'(duplicate starts: {fmt(counts["duplicate_starts"])}, unapproved agents: {fmt(counts["unapproved_agents"])}, '
                f'left running: {fmt(counts["left_running"])}, caught before merge: {fmt(counts["caught_before_merge"])}) '
                f'[method: {method}, source: {source}]'
            )
        elif name == 'spend':
            mc, uc, tickets = sec.get('metered_count'), sec.get('unmetered_count'), sec.get('tickets')
            if not is_num(val) or val < 0 or not is_num(mc, True) or mc < 1 or not is_num(uc, True) or uc < 0 or not isinstance(tickets, list) or len(tickets) != int(mc) + int(uc):
                raise ValueError('spend: invalid measured fields')
            extra = f'; {plural(uc, "unmetered ticket")} left out' if uc > 0 else ''
            lines.append(f'Spend: {fmt(val)} {unit} across {plural(mc, "metered ticket")}{extra} [method: {method}, source: {source}]')
    lines.append(FOOTER)
    return '\n'.join(lines) + '\n'
def main():
    p = argparse.ArgumentParser(prog='wiz-audit')
    p.add_argument('--help-timeout', type=pos_float, default=15.0)
    p.add_argument('--timeout', type=pos_float, default=60.0)
    args = p.parse_args()
    exe = shutil.which('openwiz')
    if not exe or not probe_audit(exe, args.help_timeout):
        print('openwiz audit is not available in the installed version yet.')
        return 0
    try: res = subprocess.run([exe, 'audit', '--json'], capture_output=True, text=True, timeout=args.timeout)
    except subprocess.TimeoutExpired: print('wiz audit: openwiz audit --json timed out', file=sys.stderr); return 1
    except OSError: print('wiz audit: could not run openwiz audit --json', file=sys.stderr); return 1
    if res.returncode != 0:
        print(f'wiz audit: openwiz audit --json failed with exit {res.returncode}', file=sys.stderr); return 1
    try:
        doc = loads_strict(res.stdout)
        out = render(doc)
    except ValueError as err:
        print(f'wiz audit: invalid audit report: {err}', file=sys.stderr); return 1
    sys.stdout.write(out)
    return 0
sys.exit(main())
PY
```

import importlib.util
import os
import re
import signal
import sys

START = re.compile(r'^start #([1-9][0-9]{0,8}): ')
LIMIT_SECONDS = 10


class TimedOut(Exception):
    pass


def _alarm(signum, frame):
    raise TimedOut()


class Ok:
    def __repr__(self):
        return 'ok()'


class Hold:
    def __init__(self, reason):
        self.reason = reason

    def __repr__(self):
        return 'hold(%r)' % (self.reason,)


_OK = Ok()


def ok():
    return _OK


def hold(reason):
    return Hold(reason)


def one_line(text):
    text = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(text)).strip()
    return text[:200] or 'no reason given'


def bounded(fn):
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(LIMIT_SECONDS)
    try:
        return fn()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def guarded(fn):
    try:
        return bounded(fn)
    except TimedOut:
        return 'timed out after %d seconds' % LIMIT_SECONDS
    except BaseException as e:
        if isinstance(e, KeyboardInterrupt):
            raise
        return 'failed (%s)' % type(e).__name__


def load(folder, name):
    spec = importlib.util.spec_from_file_location('gates.' + name, os.path.join(folder, name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    check = getattr(module, 'check', None)
    return check if callable(check) else None


def discover(folder):
    try:
        names = sorted(n[:-3] for n in os.listdir(folder)
                       if n.endswith('.py') and n != '__init__.py' and not n.startswith('.'))
    except OSError:
        return [('gates', 'could not be loaded')]
    gates = []
    for name in names:
        check = guarded(lambda: load(folder, name))
        if check is None or (isinstance(check, str) and not check.startswith('timed out')):
            check = 'could not be loaded'
        gates.append((name, check))
    return gates


def judge(check, start):
    result = check(dict(start))
    if isinstance(result, Ok):
        return None
    if isinstance(result, Hold):
        return one_line(result.reason)
    return 'returned neither ok() nor hold()'


def verdict(gates, start):
    for name, check in gates:
        reason = check if isinstance(check, str) else guarded(lambda: judge(check, start))
        if reason is not None:
            return 'gate %s: %s' % (name, reason)
    return None


def filter_lines(lines, gates):
    for line in lines:
        m = START.match(line)
        if m:
            reason = verdict(gates, {'number': int(m.group(1)), 'line': line.rstrip('\n')})
            if reason is not None:
                yield 'look #%s: start held by %s; tried again on the next wake\n' % (m.group(1), reason)
                continue
        yield line


def main():
    folder = os.path.dirname(os.path.abspath(__file__))
    sys.modules.setdefault('gates', sys.modules[__name__])
    gates = discover(folder)
    sys.stdout.writelines(filter_lines(sys.stdin, gates))
    return 0


if __name__ == '__main__':
    sys.exit(main())

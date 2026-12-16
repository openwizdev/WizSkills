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


def discover(folder):
    try:
        names = sorted(n[:-3] for n in os.listdir(folder)
                       if n.endswith('.py') and n != '__init__.py' and not n.startswith('.'))
    except OSError:
        return [('gates', None)]
    gates = []
    for name in names:
        try:
            spec = importlib.util.spec_from_file_location('gates.' + name, os.path.join(folder, name + '.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            check = getattr(module, 'check', None)
            gates.append((name, check if callable(check) else None))
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            gates.append((name, None))
    return gates


def verdict(gates, start):
    for name, check in gates:
        if check is None:
            return 'gate %s: could not be loaded' % name
        previous = signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(LIMIT_SECONDS)
        try:
            result = check(dict(start))
        except TimedOut:
            return 'gate %s: timed out after %d seconds' % (name, LIMIT_SECONDS)
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            return 'gate %s: failed (%s)' % (name, type(e).__name__)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        if isinstance(result, Ok):
            continue
        if isinstance(result, Hold):
            return 'gate %s: %s' % (name, one_line(result.reason))
        return 'gate %s: returned neither ok() nor hold()' % name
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

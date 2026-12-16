"""Start gates for launch-fleet (openwizdev/OpenWiz#6011).

Drop a gate in as one file, ``gates/<name>.py``, with ``check(start)``. It
returns ``ok()`` to let the start through, or ``hold(reason)`` to leave it for
the next wake. ``start`` is a dict: ``number`` (the ticket, an int) and
``line`` (the whole ``start #N: ...`` due line). Import the helpers with
``from gates import ok, hold``.

fleet.sh pipes its due lines through this file only when a gate exists. Each
``start #N:`` line is checked by every gate in name order; the first hold
turns the line into ``look #N: start held by gate <name>: <reason>``, which
starts nothing, so the next wake prints the start again. Every other line
passes through unchanged. A gate that fails to load, raises, takes more
than LIMIT seconds, or returns anything but ok() or hold() holds the start:
gates fail closed.
"""
import importlib.util
import os
import re
import signal
import sys

START = re.compile(r'^start #([1-9][0-9]{0,8}): ')
LIMIT = 10  # seconds per check() call; a slower gate holds the start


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
    """A reason printed on one due line: no control characters, at most 200."""
    text = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(text)).strip()
    return text[:200] or 'no reason given'


def discover(folder):
    """The gates in folder, as [(name, check or None)], sorted by name.

    A gate that can't be loaded or has no callable check() comes back with
    check None, so every start holds until it is fixed."""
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
        except BaseException as e:  # a broken gate holds every start, never crashes the read
            if isinstance(e, KeyboardInterrupt):
                raise
            gates.append((name, None))
    return gates


def verdict(gates, start):
    """None when every gate lets the start through, else the hold reason."""
    for name, check in gates:
        if check is None:
            return 'gate %s: could not be loaded' % name
        previous = signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(LIMIT)
        try:
            result = check(dict(start))
        except TimedOut:
            return 'gate %s: timed out after %d seconds' % (name, LIMIT)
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
    # Gates import their helpers as `gates`, from this very file.
    sys.modules.setdefault('gates', sys.modules[__name__])
    gates = discover(folder)
    sys.stdout.writelines(filter_lines(sys.stdin, gates))
    return 0


if __name__ == '__main__':
    sys.exit(main())

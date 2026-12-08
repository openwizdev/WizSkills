#!/usr/bin/env python3
import sys

sys.dont_write_bytecode = True


class Stop(Exception):
    pass


def card_body(transition):
    return None


def write_card(repo, number, transition, authors_repo=None):
    return 'skipped: stub, no card is written'


def main(argv):
    print(write_card(*argv[:3]) if len(argv) == 3 else 'skipped: stub, no card is written')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

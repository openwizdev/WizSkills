#!/usr/bin/env python3
import sys

sys.dont_write_bytecode = True


def main():
    print('not implemented', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())

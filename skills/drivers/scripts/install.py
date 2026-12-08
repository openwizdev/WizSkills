#!/usr/bin/env python3
import sys

sys.dont_write_bytecode = True


def main(argv=None):
    print("Install stopped because the runner is not implemented yet.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
import argparse
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"


def main():
    parser = argparse.ArgumentParser(description="Check persona packs against the persona and theme schema.")
    parser.add_argument("packs", nargs="?", type=Path, default=ROOT / "personas")
    packs = parser.parse_args().packs
    try:
        validator = runpy.run_path(str(CONTRACTS / "fixtures" / "value-meter" / "test_fixtures.py"))
        load, errors = validator["load"], validator["errors"]
        schema = load(CONTRACTS / "persona.v1.schema.json")
        folders = sorted(path for path in packs.iterdir() if path.is_symlink() or path.is_dir())
    except (OSError, ValueError):
        print("persona packs: could not read the schema or pack directory", file=sys.stderr)
        return 1
    if not folders:
        print("persona packs: no packs found", file=sys.stderr)
        return 1

    failed = False
    for index, folder in enumerate(folders, 1):
        for role in ("persona", "theme"):
            file = folder / f"{role}.json"
            try:
                if folder.is_symlink() or file.is_symlink() or not file.is_file():
                    raise ValueError()
                document = load(file)
                valid = not errors(document, schema["$defs"][role], schema) and document["id"] == folder.name
            except (OSError, ValueError, OverflowError, RecursionError):
                valid = False
            if not valid:
                print(f"persona pack {index}: invalid or unreadable {file.name}", file=sys.stderr)
                failed = True
    if failed:
        return 1
    print(f"persona packs: {len(folders)} valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())

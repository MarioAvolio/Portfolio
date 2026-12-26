"""Runs the end-to-end checks against a running stack.

uv run --directory scripts python smoke.py [--only NAME]
"""

import argparse
import importlib
import pkgutil
import sys

import checks


def main() -> int:
    names = sorted(m.name for m in pkgutil.iter_modules(checks.__path__) if m.name != "common")
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=names)
    only = parser.parse_args().only
    failed = 0
    for name in [only] if only else names:
        try:
            importlib.import_module(f"checks.{name}").run()
        except Exception as exc:  # noqa: BLE001 - report every check, whatever broke it
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

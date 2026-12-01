"""`python -m kiwi` and the `kiwi` console script — the front door.

    kiwi            chat in the terminal (the CLI gateway)
    kiwi version    print the version
"""

from __future__ import annotations

import sys


def main() -> int:
    command = sys.argv[1].strip().lower() if len(sys.argv) > 1 else "chat"
    if command == "chat":
        from kiwi.gateway.cli import main as cli_main

        cli_main()
        return 0
    if command == "version":
        from kiwi import __version__

        print(f"kiwi {__version__}")
        return 0
    print(f"Unknown command '{command}'. Usage: kiwi [chat|version]")
    return 1


if __name__ == "__main__":
    sys.exit(main())

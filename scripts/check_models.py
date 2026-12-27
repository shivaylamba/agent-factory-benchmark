"""Check that configured model IDs are live. Same as `cnf models check`."""

import sys

from cnf.cli import main

sys.exit(main(["models", "check", *sys.argv[1:]]))

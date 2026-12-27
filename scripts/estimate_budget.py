"""Dry-run cost estimate for the matrix. Same as `cnf estimate`."""

import sys

from cnf.cli import main

sys.exit(main(["estimate", *sys.argv[1:]]))

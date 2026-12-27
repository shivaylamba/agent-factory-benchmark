"""Print the live model catalog. Same as `cnf catalog`."""

import sys

from cnf.cli import main

sys.exit(main(["catalog", *sys.argv[1:]]))

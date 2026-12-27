"""Run the cache study. Same as `cnf cache-probe`."""

import sys

from cnf.cli import main

sys.exit(main(["cache-probe", *sys.argv[1:]]))

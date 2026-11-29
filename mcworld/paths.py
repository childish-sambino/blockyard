"""Where Blockyard's code and data live. The data (server.toml, worlds/, blueprints/, server/ and tmp/) is in
BLOCKYARD_HOME, else ~/.local/share/blockyard, and never next to the code."""

import os
import sys
from pathlib import Path

DATA = Path(os.environ.get("BLOCKYARD_HOME") or "~/.local/share/blockyard").expanduser().resolve()
CODE = Path(__file__).resolve().parent.parent  # the folder holding the blockyard launcher and mcworld/


def launcher():
    """The command this process was started as, unresolved: Homebrew's bin/blockyard stays valid across upgrades,
    where the versioned Cellar path it points at doesn't."""
    return Path(os.path.abspath(sys.argv[0]))

"""Point Blockyard's data dir at a temp folder before any mcworld module is imported, so no test can touch a real
one. Every test file imports this first."""

import os
import tempfile

os.environ["BLOCKYARD_HOME"] = os.path.join(tempfile.gettempdir(), "blockyard-tests")

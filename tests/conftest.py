import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os, tempfile
os.environ.setdefault("OPPORTUNITIES_DB", os.path.join(tempfile.mkdtemp(prefix="the-system-tests-"), "opportunities.db"))

#!/usr/bin/env python3
"""
abridge.py

Speeds up the no-dialog parts of a video while keeping dialog gentle, and
resyncs subtitles to the new timeline. Implementation lives in abridge_core/.
"""

import sys
from pathlib import Path

# Ensure sibling package imports work regardless of current working directory.
_APP_DIR = str(Path(__file__).resolve().parent)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from abridge_core import *  # noqa: F401,F403,E402
from abridge_core.cli import main  # noqa: E402

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)

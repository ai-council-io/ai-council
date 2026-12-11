"""Allow ``python -m council_agent`` in addition to the console-script."""
from __future__ import annotations

import sys

from council_agent.main import main

if __name__ == "__main__":
    sys.exit(main())

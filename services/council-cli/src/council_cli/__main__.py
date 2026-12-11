"""Allow ``python -m council_cli`` in addition to the console-script."""
from __future__ import annotations

from council_cli.main import app

if __name__ == "__main__":
    app()

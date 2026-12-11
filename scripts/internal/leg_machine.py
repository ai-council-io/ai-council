"""Forget the computer an agent leg's install reported to the origin, when the run ends.

Every install reports the machine it ran on (HK-D11) and records its id in the hooks root of the
run's HOME; a leg that does not forget it leaves one computer on the stand per run. Asked with the
smoke's session, so it works after the run's key is revoked. A failure is said on stderr and never
raised: a leg's verdict does not depend on its clean-up.
"""
from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path

#: Where the install keeps the id it reported, under the run's HOME.
MACHINE_ID = Path(".claude") / "hooks" / ".ai-council-machine-id"


def forget(origin: str, token: str, home: Path) -> None:
    """DELETE the computer the install under ``home`` reported; nothing when it reported none."""
    machine = home / MACHINE_ID
    if not machine.is_file():
        return
    request = urllib.request.Request(f"{origin}/api/v1/profile/machines/{machine.read_text().strip()}",
                                     method="DELETE", headers={"Authorization": f"Bearer {token}"})
    try:
        urllib.request.urlopen(request, timeout=10).close()  # noqa: S310 — the smoke's own origin
    except (urllib.error.URLError, OSError) as exc:
        print(f"forgetting the run's computer {machine.read_text().strip()} failed: {exc}", file=sys.stderr)

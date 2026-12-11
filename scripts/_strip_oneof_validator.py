#!/usr/bin/env python3
"""Strip betterproto's broken ``check_oneof`` validator from generated stubs.

See ``scripts/gen-proto.sh`` for the rationale. Idempotent — safe to
re-run on already-stripped files.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Match the validator block exactly as betterproto emits it. Tolerant
# to varying indentation in case of nested classes.
VALIDATOR_RE = re.compile(
    r"\n[ \t]*@model_validator\(mode=\"after\"\)\n"
    r"[ \t]*def check_oneof\(cls, values\):\n"
    r"[ \t]*return cls\._validate_field_groups\(values\)\n",
)

# Once no validators remain in a file, the import is dead — drop it so
# the file passes ``ruff F401``. Anchored at line start (no leading \n
# requirement) so we catch the pattern regardless of where it lands.
IMPORT_RE = re.compile(r"^from pydantic import model_validator\n", flags=re.MULTILINE)


def strip_file(path: Path) -> bool:
    original = path.read_text()
    new_text, n_validators = VALIDATOR_RE.subn("\n", original)
    # If the validator block no longer occurs in the file, the
    # ``model_validator`` import becomes dead.
    if "@model_validator" not in new_text:
        new_text = IMPORT_RE.sub("", new_text)
    if new_text == original:
        return False
    path.write_text(new_text)
    return True


def main(target_dir: str) -> int:
    root = Path(target_dir)
    if not root.exists():
        print(f"target dir not found: {root}", file=sys.stderr)
        return 1
    changed = 0
    for py in root.rglob("*.py"):
        if strip_file(py):
            changed += 1
    print(f"[strip-oneof-validator] patched {changed} file(s) under {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))

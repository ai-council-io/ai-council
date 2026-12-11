"""The PATH a machine without some programs would have — macOS has no `setsid`, for one.

`path_without` builds it by linking every program on this PATH except those, for the tests that
run something on such a machine.
"""

from __future__ import annotations

import os
from pathlib import Path


def path_without(programs: frozenset[str], where: Path) -> str:
    """This PATH minus *programs*: each directory holding one of them is replaced, in place, by a
    directory of links to everything else in it (made in *where*); the others stay as they are.

    Directories keep their order and their own paths, because some programs on PATH find their
    target by searching PATH while skipping a directory they know: a pyenv shim linked into a
    directory of its own finds itself and execs itself forever. Only a name looked up on PATH is
    taken away: a script that spells a program with an absolute path still finds it.
    """
    stem = f"path-without-{'-'.join(sorted(programs))}"
    parts = []
    for index, directory in enumerate(os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)):
        source = Path(directory)
        if not directory or not source.is_dir():
            continue
        if not any((source / program).exists() for program in programs):
            parts.append(directory)
            continue
        view = where / f"{stem}-{index}"
        view.mkdir()
        for entry in source.iterdir():
            if entry.name not in programs:
                (view / entry.name).symlink_to(entry)
        parts.append(str(view))
    return os.pathsep.join(parts)

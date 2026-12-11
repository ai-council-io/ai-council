"""The identity of a piece of this product's own code: a digest of its source.

Which source is named depends on how a module is given. A `SourceSnapshot` names what the module's
file held when the snapshot was taken: taken while the module is being imported, that is the code the
process loaded, and a later edit of the file does not move the identity until the process starts
again. A module given as an object or by its dotted name is read from its file at every call — right
only for code the process itself reads anew, like a Temporal workflow module, which the sandbox
imports again for every run.

What it does not see: code the named modules import — name every module whose change should count. A
snapshot is read from the file a moment after the interpreter loaded the module, so an edit made
between the two is taken for the loaded code. A module with no readable source (a frozen build, a zip
without sources) makes the identity unknown (""), and an unknown identity is never equal to another
one: a reader that compares identities must treat "" as "cannot tell", not as "unchanged".

Used to tell whether the code that FAILED a piece of work has changed since (knowledge review: a
request failed by Council's own instrument is asked again once the instrument's code is another,
`claim_review_queue.reopen_instrument_failures`). It is computed in the process that runs the code —
the host worker for its half, the orchestrator for its own.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

#: Hex characters kept: enough to tell two versions of a few modules apart, short enough to log.
IDENTITY_CHARS = 16


@dataclass(frozen=True)
class SourceSnapshot:
    """A module's name and what its file held when the snapshot was taken; ``source`` is None when
    there was no readable source."""

    name: str
    source: bytes | None


def source_snapshot(module: ModuleType | str) -> SourceSnapshot:
    """What the file of ``module`` (an object, or a dotted name — found without importing it) holds
    now, kept: `code_identity` answers from a snapshot and does not read the file again.

    Never raises — it is taken while a module is imported. No readable source, or a name nothing
    answers to, is kept as such, and the identity is then "".
    """
    try:
        source = _source_file(module).read_bytes()
    except (OSError, TypeError, ImportError, ValueError):
        source = None
    return SourceSnapshot(module if isinstance(module, str) else module.__name__, source)


def code_identity(*modules: ModuleType | str | SourceSnapshot) -> str:
    """A digest over the source of ``modules`` (by name, so the order of the arguments is not part of
    it); "" when any of them has no readable source.

    A snapshot gives the source it holds; a module object or a dotted name is read now. One digest
    over both, so a process names the code it loaded once and the code it reads anew as one identity.
    A name is how an activity names the workflow module it must not import (RF-3.1).
    """
    digest = hashlib.sha256()
    parts = (part if isinstance(part, SourceSnapshot) else source_snapshot(part) for part in modules)
    for part in sorted(parts, key=lambda snapshot: snapshot.name):
        if part.source is None:
            return ""
        digest.update(part.name.encode())
        digest.update(b"\0")
        digest.update(part.source)
    return digest.hexdigest()[:IDENTITY_CHARS]


def _source_file(module: ModuleType | str) -> Path:
    if isinstance(module, str):
        spec = importlib.util.find_spec(module)
        return Path(spec.origin if spec is not None and spec.origin else "")
    return Path(inspect.getsourcefile(module) or "")


__all__ = ["IDENTITY_CHARS", "SourceSnapshot", "code_identity", "source_snapshot"]

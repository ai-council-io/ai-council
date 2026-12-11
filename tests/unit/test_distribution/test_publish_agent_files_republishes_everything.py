"""``publish-agent-files`` must republish everything the stage produces, not a list of it.

The dev ``agent-files`` compose service runs the ``agent-files`` stage one-shot
with ``infrastructure/agent-artifacts/`` bind-mounted at ``/out``, so a
``docker compose up -d --build`` refreshes the host directory nginx serves at
``/agent/``. What it copies is therefore what remote installs and VMs receive.

## The defect this gate exists for

It copied a hand-written list of names, and ``ai-council-hooks.tar.gz.sha256`` was
absent from all three of them (rm, cp, chmod). The stage writes that digest beside
the tarball; the script republished the tarball and left the PREVIOUS digest in
place. Measured on the dev host 2026-09-02:

    ai-council-hooks.tar.gz         12:32   root    <- publish-agent-files
    ai-council-hooks.tar.gz.sha256  08-28   wirbi   <- the shell packager

    advertised  0314e3ce…      served over HTTP
    actual      27334745…      served over HTTP

The program's ``self-update`` compares exactly those two numbers, and it is the ONLY update
trigger a download-mode install ever gets: an install made while the old tarball
was served sees advertised == installed and never updates again, while one made
after sees a mismatch it can never resolve. Either way the fix does not arrive.

## Why the gate is shaped like this

The list was the defect, not the missing entry — the fourth hand-maintained file
list to drift in ``ui/Dockerfile``. So this test does not check that the digest is
mentioned; it derives what the stage WRITES into ``/agent-files`` from the Dockerfile
itself and requires the publisher to cover each one. A glob covers everything by
construction and passes trivially, which is the point: the gate makes the cheap
correct shape the easy one, and refuses a return to enumeration that omits a
member.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
UI_DOCKERFILE = ROOT / "ui" / "Dockerfile"

#: Files the ``agent-files`` stage writes into /agent-files, read off the Dockerfile.
#: Covers the three shapes it uses: a redirect (`> /agent-files/x`), a tar target
#: (`tar czf /agent-files/x`), and a copy destination (`cp … /agent-files/`).
_STAGED_TARGET = re.compile(r"/agent-files/(?P<name>[\w][\w.\-]*)")

#: The publish script is embedded as one `printf '…'` argument.
_PUBLISH = re.compile(r"RUN printf '(?P<body>#!/bin/sh.*?)' *\\\n", re.S)


def _publish_script() -> str:
    match = _PUBLISH.search(UI_DOCKERFILE.read_text(encoding="utf-8"))
    assert match is not None, (
        "no `RUN printf '#!/bin/sh…'` publish-agent-files script found in ui/Dockerfile — "
        "it was renamed or restructured, and this gate just went blind"
    )
    return match.group("body").replace("\\n", "\n")


def _stage_outputs() -> set[str]:
    """Every /agent-files/<name> the Dockerfile names outside the publish script."""
    text = UI_DOCKERFILE.read_text(encoding="utf-8")
    script = _publish_script()
    # The publish script names /agent-files itself; excluding it keeps the two sides of
    # the seam independent, so the script cannot vouch for its own coverage.
    outside = text.replace(script.replace("\n", "\\n"), "")
    names = {m.group("name") for m in _STAGED_TARGET.finditer(outside)}
    assert len(names) >= 3, (
        f"only {len(names)} artefacts parsed out of the agent-files stage — the "
        "shape changed and this gate is measuring nothing"
    )
    return names


def test_the_publisher_covers_every_artefact_the_stage_writes() -> None:
    """A member the stage produces and the publisher skips is served stale forever."""
    script = _publish_script()
    copy_lines = [line for line in script.splitlines() if line.lstrip().startswith("cp ")]
    assert copy_lines, f"publish-agent-files copies nothing:\n{script}"
    copied = " ".join(copy_lines)

    # Token-exact, never a substring: `/agent-files/*.tar.zst` CONTAINS "/agent-files/*", so a
    # containment test passes on the very enumeration this gate exists to refuse.
    # Caught by mutation — the first version of this check was green against the old list.
    if "/agent-files/*" in copied.split():
        return  # a glob covers every member by construction

    uncovered = sorted(name for name in _stage_outputs() if name not in copied)
    assert not uncovered, (
        "publish-agent-files enumerates what it copies and misses artefacts the stage "
        f"writes: {uncovered}. Copy /agent-files/* instead — the omission of "
        "ai-council-hooks.tar.gz.sha256 from exactly such a list is why this gate exists."
    )


def test_the_publisher_clears_what_it_is_about_to_replace() -> None:
    """A stale file left in /out is served next to its fresh replacement.

    Same failure as the missing copy, one step earlier: the digest survived because
    nothing removed it either.
    """
    script = _publish_script()
    removals = " ".join(line for line in script.splitlines() if line.lstrip().startswith("rm "))
    assert removals, f"publish-agent-files removes nothing before republishing:\n{script}"

    if "/out/*" in removals.split():  # token-exact, see the note above
        return

    uncovered = sorted(name for name in _stage_outputs() if name not in removals)
    assert not uncovered, f"publish-agent-files leaves stale copies of: {uncovered}"


def test_hidden_files_in_out_survive_a_republish() -> None:
    """``/out`` is a bind mount of a tracked directory — its .gitignore must live.

    The glob is what makes this true (``*`` does not match dotfiles), so it is
    asserted rather than assumed: a future `rm -rf /out` or `cp -a /agent-files/.` would
    delete a tracked file on the developer's machine.
    """
    script = _publish_script()
    for forbidden in ("rm -rf /out", "/out/.[!.]*", "/agent-files/.", "cp -a /agent-files/. "):
        assert forbidden not in script, (
            f"publish-agent-files reaches hidden entries via {forbidden!r} — "
            "infrastructure/agent-artifacts/.gitignore is tracked and would be destroyed"
        )

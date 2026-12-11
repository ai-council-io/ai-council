"""Build-only apk tooling must be installed BEFORE the heavy runtime packages.

apk-tools 3.x — which Alpine 3.24 ships, and which every image here inherited the
day `python:3.11-alpine` rolled from 3.22 to 3.24 — leaves the NEXT transaction
unable to fetch after a large one. Measured 2026-08-21 on the scan-service images:

    #15 528.6 ERROR: unzip-6.0-r16: DNS: transient error (try again later)
    #15 533.6 ERROR: libunistring-1.4.2-r0: DNS: transient error (try again later)

The first `apk add` had just installed two JDKs (270 MB) without a complaint; the
`--virtual .fetch-deps` add five seconds later died on two packages of a few
hundred KB. Not flakiness: `dotnet` failed this way 3 builds out of 3, always on
the same packages, and both files answered HTTP 200 to `curl` at that moment. It
reproduces with no buildkit involved at all::

    docker run --rm --entrypoint sh python:3.11-alpine -c '
        apk update && apk add openjdk21-jre-headless nodejs ca-certificates
        apk add --virtual .t bash curl'          # -> 2 errors

Swapping the two adds — small build-only transaction first, heavy runtime set
second — makes both succeed, and rebuilt the `dotnet` image on the first attempt
after three straight failures.

## Why a gate rather than a comment

The order carries no visible meaning: nothing about `apk add unzip curl` says it
must precede the JDKs, and every instinct says list runtime deps first. A future
edit tidying these lines back into "logical" order would restore a build that
fails on some machines and not others, with an error message that names DNS and
means nothing of the sort. This test reads the Dockerfiles rather than holding a
list of them, so a fourth flavor is covered the day it is written.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.repo_files import repo_files

REPO_ROOT = Path(__file__).resolve().parents[3]

# A build-only transaction is the one apk itself is told to group for removal.
VIRTUAL_ADD = re.compile(r"apk add\s+--virtual\b")
RUNTIME_ADD = re.compile(r"apk add\s+(?!--virtual\b)")


def _dockerfiles() -> list[Path]:
    return repo_files("Dockerfile*")


def _run_blocks(text: str) -> list[str]:
    """Split into RUN instructions, honouring backslash line continuations."""
    blocks: list[str] = []
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if current is None:
            if line.startswith("RUN "):
                current = [line]
                if not line.endswith("\\"):
                    blocks.append("\n".join(current))
                    current = None
            continue
        current.append(line)
        if not line.endswith("\\"):
            blocks.append("\n".join(current))
            current = None
    if current is not None:
        blocks.append("\n".join(current))
    return blocks


def _offending_blocks(text: str) -> list[str]:
    offenders = []
    for block in _run_blocks(text):
        virtual = VIRTUAL_ADD.search(block)
        runtime = RUNTIME_ADD.search(block)
        if virtual and runtime and runtime.start() < virtual.start():
            offenders.append(block)
    return offenders


@pytest.mark.parametrize("dockerfile", _dockerfiles(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_build_only_apk_add_precedes_the_runtime_one(dockerfile: Path) -> None:
    offenders = _offending_blocks(dockerfile.read_text(encoding="utf-8"))
    assert not offenders, (
        f"{dockerfile.relative_to(REPO_ROOT)}: a runtime `apk add` runs before the "
        f"build-only `apk add --virtual` one. Under apk-tools 3.x the second "
        f"transaction cannot fetch after a large first one, and the build dies on a "
        f"handful of small packages with a misleading `DNS: transient error`. Put "
        f"the `--virtual` add first.\n\n" + "\n\n".join(offenders)
    )


def test_the_gate_sees_the_order_it_is_meant_to_catch() -> None:
    """The check must fail on the shape that actually broke, and pass on the fix."""
    broken = (
        "RUN apk update \\\n"
        "    && apk add openjdk21-jdk nodejs \\\n"
        "    && apk add --virtual .fetch-deps unzip curl \\\n"
        "    && apk del .fetch-deps\n"
    )
    fixed = (
        "RUN apk update \\\n"
        "    && apk add --virtual .fetch-deps unzip curl \\\n"
        "    && apk add openjdk21-jdk nodejs \\\n"
        "    && apk del .fetch-deps\n"
    )
    assert _offending_blocks(broken), "gate blind to the order that broke the build"
    assert not _offending_blocks(fixed), "gate rejects the order that fixed the build"


def test_the_walk_finds_the_dockerfiles_that_run_apk() -> None:
    """Guard the discovery: a walk that found nothing would pass every Dockerfile.

    Known answer: the analysis worker's image runs `apk add`, so a walk that reaches
    the Dockerfiles of the services reaches it.
    """
    covered = {p.relative_to(REPO_ROOT).as_posix() for p in _dockerfiles()}
    assert "services/analysis-worker/Dockerfile" in covered
    assert "apk add" in (REPO_ROOT / "services/analysis-worker/Dockerfile").read_text(encoding="utf-8")

"""The host's pnpm and the image's pnpm must not be different majors.

**What this does NOT do.** It cannot see which pnpm a developer's shell will
actually run — `npx pnpm` resolves the latest published version and honours no
declaration in this repository. So this gate does not PREVENT the mismatch; it
turns the mismatch's silent consequence into a red test, which is the strongest
thing available from inside the repo.

## The failure it exists against, measured 2026-09-10

    host   pnpm 10.30.3   (npx pnpm resolves the latest)
    image  pnpm@9         (ui/Dockerfile)

`ui/package.json` carries `pnpm.onlyBuiltDependencies: ["esbuild"]` — the pnpm 9
spelling, correct for the image. pnpm 10 does not read that key there; instead it
WRITES `ui/pnpm-workspace.yaml` carrying `allowBuilds:` and no `packages:`. Inside
the image, pnpm 9 reads that file as a workspace root, finds no `packages`, and
refuses:

    docker compose build ui   exit 17   ERROR packages field missing or empty

And the pair that makes it expensive: the next `docker compose up -d ui` returns
ZERO and re-creates the container from the PREVIOUS image, so the whole thing
reads as a successful deploy while the container runs old code. Full analysis:
`knowledge/note/da92bbeb472e43739400550b633c3ac8`.

Nobody writes that file by hand, it does not reproduce on the host, and it is not
in `.gitignore` — so it appears, breaks the image build, and the error names a
`packages` field the reader never heard of.

## The decision this pins

The image stays on pnpm 9. Raising it would rewrite a `lockfileVersion: '9.0'`
lockfile consumed with `--frozen-lockfile`, i.e. re-resolve every dependency in
the shipping path, for no product benefit. So `packageManager` is declared in the
manifest — corepack honours it, `npx` does not — and this gate holds the two
sides to the same major.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

_UI = Path(__file__).resolve().parents[3] / "ui"
_DOCKERFILE = _UI / "Dockerfile"
_PACKAGE_JSON = _UI / "package.json"
_WORKSPACE = _UI / "pnpm-workspace.yaml"


def _image_pnpm_major() -> str:
    """The major the image installs, read off the Dockerfile line that installs it."""
    text = _DOCKERFILE.read_text(encoding="utf-8")
    found = re.findall(r"npm install -g pnpm@(\d+)", text)
    assert len(found) == 1, (
        f"expected exactly one pnpm install line in {_DOCKERFILE}, found {found} — "
        "this gate reads the version from the code that installs it, so a second "
        "line (or a renamed one) makes the reading arbitrary rather than wrong"
    )
    return found[0]


def _declared_pnpm_major() -> str:
    manifest = json.loads(_PACKAGE_JSON.read_text(encoding="utf-8"))
    declared = manifest.get("packageManager", "")
    assert declared.startswith("pnpm@"), (
        f"ui/package.json must declare packageManager as pnpm@<version>; got "
        f"{declared!r}. Without it the intended version lives only in the "
        "Dockerfile, where no host tool looks."
    )
    return declared.removeprefix("pnpm@").split(".", 1)[0]


def test_the_manifest_and_the_image_name_the_same_pnpm_major() -> None:
    assert _declared_pnpm_major() == _image_pnpm_major(), (
        "the manifest and the image disagree about pnpm; a host that honours the "
        "manifest would then produce a lockfile the image refuses"
    )


def test_the_lockfile_belongs_to_that_major() -> None:
    """The third side of the same fact, and the one that actually ships.

    `--frozen-lockfile` makes the lockfile's format part of the contract: a
    lockfile written by another major fails the build rather than being upgraded.
    """
    first = (_UI / "pnpm-lock.yaml").read_text(encoding="utf-8").splitlines()[0]
    assert first == "lockfileVersion: '9.0'", (
        f"lockfile header is {first!r}; if pnpm was deliberately upgraded, this "
        "gate's three sides move together — the Dockerfile, the manifest and this"
    )


@pytest.mark.skipif(not _WORKSPACE.exists(), reason="the file pnpm 10 leaves is absent")
def test_a_workspace_file_left_by_the_wrong_pnpm_is_caught_here_not_in_the_build() -> None:
    """`pnpm-workspace.yaml` without `packages` is the pnpm-10 artefact.

    Skipped when the file is absent, which is the healthy state and the reason
    the skip is DECLARED rather than the test being written to pass on nothing:
    a reader must be able to tell "not present" from "present and fine".

    Committing the file with `packages: ['.']` is not the fix — that declares a
    workspace root the image's pnpm 9 would then read, changing the build's
    semantics to solve a problem the image does not have.
    """
    content = yaml.safe_load(_WORKSPACE.read_text(encoding="utf-8")) or {}

    assert "packages" in content, (
        f"{_WORKSPACE} exists with no `packages` key — this is what pnpm 10 "
        "writes when it ignores `pnpm.onlyBuiltDependencies`, and the image's "
        "pnpm 9 refuses it with `ERR_PNPM_IGNORED_BUILDS` / `packages field "
        "missing or empty`. Delete the file and install with the declared "
        f"pnpm major ({_declared_pnpm_major()}), e.g. `npx pnpm@"
        f"{_declared_pnpm_major()} install`."
    )

"""Every service build must survive a slow link.

A task stand reaches pypi over whatever the host's VPN is doing at that moment.
Measured 2026-07-29 from inside one: a single ``pypi.org`` request took 34.9 s
during a dip, ``uv sync`` gave up after its 30 s default, and the whole stack
became unbuildable — which the worker correctly reported as BLOCKED and could do
nothing about. Minutes later the same request took 0.9 s. The link recovers on
its own; the build just has to outlast the dip.

This is a registry-with-a-test: the hardening is one ENV line per Dockerfile,
which is exactly the kind of thing a new service copies from a neighbour and
silently omits. The test is what makes it a rule rather than a habit.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.repo_files import repo_files

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SERVICES = _REPO_ROOT / "services"
_INFRA_DOCKER = _REPO_ROOT / "infrastructure" / "docker"


def _python_service_dockerfiles() -> list[Path]:
    """Every Dockerfile in the repo that installs Python dependencies with uv.

    Node services are out of scope — they do not run ``uv``, and pnpm carries its
    own retry policy.

    Two widenings, each of which exposed real defects the day it was made:

    * ``Dockerfile*``, not ``Dockerfile``. A service may build one image per
      flavor from ``Dockerfile.<flavor>``; the bare pattern skipped every such
      file, and the four it skipped the day it was widened had been missing the
      network hardening below for as long as this test had existed.
    * ``infrastructure/docker`` as well as ``services``. The VM worker images
      that lived there (worker-claude / -codex / -gemini, removed by ADR-221)
      were full Python+Node images that nothing here was checking; before they
      moved to Alpine, worker-claude carried **17 CRITICAL + 67 HIGH**. No image
      under ``infrastructure/docker`` installs Python dependencies today, and
      the root stays in the walk so the next one is checked the day it lands.

    A guard that cannot see a file cannot guard it. Widen the net before
    trusting the green.
    """
    roots = (_SERVICES.glob("*/Dockerfile*"), _INFRA_DOCKER.glob("*/Dockerfile*"))

    def installs_python_deps(path: Path) -> bool:
        # Directives only. Selecting on raw text let a Dockerfile qualify because
        # a COMMENT mentioned `uv sync`, which is how vector-service's base
        # stayed in scope by accident after it stopped running one. `pip install`
        # counts too: the base fetches the embedding model that way.
        code = _directives(path.read_text(encoding="utf-8"))
        return "uv sync" in code or "pip install" in code

    return sorted(p for group in roots for p in group if installs_python_deps(p))


def _directives(text: str) -> str:
    """The Dockerfile with its comments removed.

    Every check below asks "does this file DO X", and a comment saying why it
    does not do X answers that question wrongly. Three gates in this file were
    already fooled that way: a comment reading "``uv sync`` builds the venv" made
    the uv-timeout check fire on a file that no longer runs it, and "NOT ``pip
    install`` uv" made the tooling check believe pip was installed. Grep the
    directives, never the prose.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def _identifier(path: Path) -> str:
    """`scan-service` alone is ambiguous — it has four Dockerfiles."""
    return path.name if path.name != "Dockerfile" else path.parent.name


def test_there_are_python_services_to_check() -> None:
    """Guards the guard: a glob that silently matches nothing passes everything."""
    assert len(_python_service_dockerfiles()) >= 10


@pytest.mark.parametrize(
    "dockerfile",
    _python_service_dockerfiles(),
    ids=_identifier,
)
def test_dependency_install_outlasts_a_network_dip(dockerfile: Path) -> None:
    """Every network step in a build must survive a slow link, not just a fast one.

    Each knob is required only where the tool it governs is actually used. Asking
    every Dockerfile for every timeout looks stricter but is not: it produces
    settings that govern nothing, and the day a file legitimately stops using a
    tool the gate fails for a reason that has nothing to do with resilience.
    vector-service's base stopped running `uv sync` when uv became a copied
    binary — that is not a regression to report.
    """
    code = _directives(dockerfile.read_text(encoding="utf-8"))
    if "uv sync" in code:
        assert "UV_HTTP_TIMEOUT" in code, (
            f"{dockerfile.relative_to(_REPO_ROOT)} runs `uv sync` without raising "
            "UV_HTTP_TIMEOUT. The 30 s default fails the build on a link that is "
            "merely slow, and the failure reads as a broken dependency rather than "
            "a broken minute."
        )
    if "pip install" in code:
        assert "PIP_DEFAULT_TIMEOUT" in code, (
            f"{dockerfile.relative_to(_REPO_ROOT)} does not raise pip's 15 s read "
            "timeout, which fails the same way one layer earlier."
        )
    if "apt-get install" in code:
        assert "Acquire::Retries" in code, (
            f"{dockerfile.relative_to(_REPO_ROOT)} runs apt-get without "
            "`Acquire::Retries`. apt is a third network path in the build and "
            "fails the same way the other two do on a flaky link."
        )


#: The mount every service's deps stage shares. One cache for the whole repo is
#: deliberate — without it a single `uv.lock` bump re-downloads every wheel once
#: per service — and sharing is also what makes the wait below necessary.
_UV_CACHE_MOUNT = "cache,target=/root/.cache/uv"

#: uv's own default wait for a lock in that cache, from the message it printed
#: when the wait ran out: "Timeout (300s) when waiting for lock on …". Sized for
#: a datacentre, exactly like the 30 s HTTP timeout this file already raises.
_UV_LOCK_TIMEOUT_DEFAULT_S = 300


def _uv_cache_mounted_dockerfiles() -> list[Path]:
    """Every Dockerfile whose `uv sync` runs against the SHARED uv cache.

    Derived from the MOUNT rather than from "installs Python deps", because the
    mount is what creates the shared state: a build without one has nothing to
    queue on, and the worker/workspace images built on machines this repo does
    not provision are deliberately unmounted (that exemption is pinned by
    tests/unit/test_release_context/test_cache_mounts_have_a_builder.py).
    Requiring a lock timeout there would be a setting that governs nothing.
    """
    return [
        path
        for path in repo_files("Dockerfile*")
        if _UV_CACHE_MOUNT in _directives(path.read_text(encoding="utf-8"))
    ]


def test_the_uv_cache_population_is_found() -> None:
    """Guards the guard, and carries a row whose answer is known in advance:
    telemetry-service was one of the three images the 2026-10-14 release died
    on, so a walk that cannot see it is a broken walk, not a clean repo."""
    found = {_identifier(p) for p in _uv_cache_mounted_dockerfiles()}
    assert len(found) >= 15, f"only {len(found)} Dockerfiles mount the uv cache: {found}"
    assert "telemetry-service" in found, found


@pytest.mark.parametrize(
    "dockerfile",
    _uv_cache_mounted_dockerfiles(),
    ids=_identifier,
)
def test_a_wait_for_the_shared_cache_outlasts_one_cold_download(dockerfile: Path) -> None:
    """A shared cache is a queue, and the wait must outlast the work ahead of it.

    uv takes a per-wheel lock in the cache these builds share, so when several
    deps stages run at once the slowest download is what everyone else waits
    for. Measured 2026-10-14 on release-2026-10-14-1941-x86-64-v2, on a cache
    the day's disk cleanup had emptied: nineteen `uv sync` processes shared one
    link, the holder of the `grpcio` lock needed longer than 300 s to fetch it,
    and three services failed with `Failed to acquire lock on the distribution
    cache` — after lint, the unit suite and e2e had all passed.

    Waiting is always the right answer here, unlike on a network: the lock is
    held by a live process, and if that process dies the kernel releases it. So
    the only question is how long. The companion half is `RELEASE_BUILD_JOBS`,
    which bounds how many stages queue at all.
    """
    code = _directives(dockerfile.read_text(encoding="utf-8"))
    where = dockerfile.relative_to(_REPO_ROOT)
    match = re.search(r"UV_LOCK_TIMEOUT=(\d+)", code)
    assert match is not None, (
        f"{where} runs `uv sync` against the shared uv cache without raising "
        "UV_LOCK_TIMEOUT. On a cold cache uv's 300 s default turns another "
        "build's download into this build's failure, and the message names a "
        "wheel rather than the queue."
    )
    assert int(match.group(1)) > _UV_LOCK_TIMEOUT_DEFAULT_S, (
        f"{where} sets UV_LOCK_TIMEOUT={match.group(1)}, which is not longer than "
        f"uv's own {_UV_LOCK_TIMEOUT_DEFAULT_S} s default — the knob is present and "
        "changes nothing."
    )


@pytest.mark.parametrize(
    "dockerfile",
    _python_service_dockerfiles(),
    ids=_identifier,
)
def test_the_runtime_stage_ships_no_installer_tooling(dockerfile: Path) -> None:
    """A runtime image must not carry pip / setuptools / wheel.

    They are not ours and they are not installed by us: ``python:3.x-*`` bundles
    pip 24.0, setuptools 79.0.1 and wheel 0.46.3 in
    ``/usr/local/lib/python3.11/site-packages``. That is easy to misread — the
    Dockerfiles say ``RUN pip install uv``, so the natural conclusion is that uv
    dragged them in, and removing uv would fix it. It would not.

    A service runs out of ``/app/.venv`` and installs nothing, so this is pure
    reported-CVE surface: wheel CVE-2026-24049 and the jaraco.context vendored
    inside setuptools, CVE-2026-23949, in EVERY Python image. Stripping them is
    what takes an Alpine service image from 2 HIGH to a clean zero.

    This is the same class of rule as the network hardening above: one block per
    Dockerfile, exactly what a new service copies from a neighbour and silently
    drops.

    Applies to the WINDOWS flavor too, which is why there is no exclusion list.
    It reaches the same end by different means: a single-stage image (the .NET
    Framework SDK base is 10 GB — splitting it would double that), Python from
    Chocolatey rather than a `python:` base, and the strip written in PowerShell.
    The assertion is on the shared substring, so it does not care.
    Stripping is one way to satisfy this, not the requirement itself. A base that
    never had pip satisfies it better — there is nothing to forget to remove.
    vector-service takes that route: Ubuntu ships no pip, uv arrives as a static
    binary, and ``uv sync`` builds the venv without one. Demanding the strip
    command there would be demanding a remedy for an absent disease, so the check
    below asks for EITHER, and reports which one it expected.
    """
    text = dockerfile.read_text(encoding="utf-8")
    code = _directives(text)
    strips = "pip uninstall -y pip setuptools wheel" in code

    # Where pip could come from: a `python:` base bundles it, and an explicit
    # install introduces it. The model/deps stages of a multi-stage build do not
    # count — only what the FINAL stage inherits or installs survives.
    final_stage = code.rsplit("\nFROM ", 1)[-1]
    from_python_base = "FROM python:" in code
    installs_pip = (
        "pip install" in final_stage
        or "python3-pip" in final_stage
        or "get-pip" in final_stage
    )
    can_have_pip = from_python_base or installs_pip

    assert strips or not can_have_pip, (
        f"{dockerfile.relative_to(_REPO_ROOT)} ships the interpreter's bundled "
        "pip / setuptools / wheel into its runtime stage. Either strip them "
        "(`RUN python -m pip uninstall -y pip setuptools wheel` plus the "
        "pkg_resources / _distutils_hack / distutils-precedence.pth leftovers), "
        "or use a base that never had them — as vector-service does."
    )


@pytest.mark.parametrize(
    "dockerfile",
    _python_service_dockerfiles(),
    ids=_identifier,
)
def test_a_python_base_image_is_alpine(dockerfile: Path) -> None:
    """Whatever a service builds FROM ``python:``, it must be the Alpine tag.

    Measured 2026-08-11 with Trivy: ``python:3.11-slim`` carries 4 CRITICAL +
    21 HIGH from the base alone — perl-base, ncurses, util-linux, gzip — and
    Debian marks essentially all of them ``affected`` / ``fix_deferred``, so
    rebuilding on a *fresher* slim tag changes nothing. ``python:3.11-alpine``
    measures 0/0 once the tooling above is stripped.

    The rule keys off the ``python:`` prefix rather than a list of services,
    which is what lets vector-service opt out honestly: it builds FROM
    ``${VECTOR_BASE_IMAGE}`` because onnxruntime publishes no musllinux wheels,
    so it never matches and needs no exception entry. Same for the Windows
    dotnet-fw flavor. An allowlist here would be one more thing to remember.

    Alpine is not the only clean base, and this rule should not be read as
    saying so. What actually matters is a distro that SHIPS the patches: measured
    2026-08-12, ``ubuntu:24.04`` is also 0/0, and vector-service now sits on it
    precisely because it cannot use musl. This gate stays alpine-specific only
    because every service it applies to already runs there, and "must contain
    alpine" is checkable without running a scanner. A service that needs glibc
    takes its base from an ARG and documents the measurement, as vector-service
    does.
    """
    text = dockerfile.read_text(encoding="utf-8")
    python_bases = [
        line.split()[1]
        for line in text.splitlines()
        if line.startswith("FROM python:")
    ]
    for base in python_bases:
        assert "alpine" in base, (
            f"{dockerfile.relative_to(_REPO_ROOT)} builds FROM {base}. Debian "
            "slim carries ~25 CRIT/HIGH that Debian will not fix; use the "
            "-alpine tag. If this service genuinely cannot run on musl, it must "
            "not build FROM python: at all — say why in the Dockerfile and take "
            "its base from an ARG, as vector-service does for onnxruntime."
        )


def test_the_embedding_base_is_buildable_from_a_clean_clone() -> None:
    """The base image must not depend on a copy that exists on one machine.

    It used to: ``FROM ai-council/vector-base:...`` is a bare name, so a stand
    resolved it to Docker Hub, got "pull access denied", and could not bring the
    stack up at all. The fix is that compose BUILDS the base, and the base builds
    with or without a populated model cache in the context.
    """
    base = (_SERVICES / "vector-service" / "Dockerfile.base").read_text(encoding="utf-8")
    baker = (_SERVICES / "vector-service" / "bake_models.py").read_text(encoding="utf-8")
    # The context dir is COPYed unconditionally, so it must exist in git even
    # when empty — otherwise a clean clone fails at COPY.
    assert (_SERVICES / "vector-service" / "model" / ".gitkeep").is_file()
    # The fetch-or-reuse decision moved OUT of the Dockerfile and into the baker when the
    # image began carrying more than one model: `if [ -d <cache dir> ]` encoded fastembed's
    # internal layout in shell and could not tell a complete model from a half-fetched one.
    # The properties it guarded are unchanged and are asserted where they now live.
    assert "bake_models.py" in base, (
        "the base image no longer runs the model baker, so nothing decides whether the "
        "vendored cache is enough or a fetch is needed"
    )
    # An empty (or incomplete) cache is a fetch with retries, not a failure…
    assert "_ATTEMPTS" in baker and "retrying in" in baker
    # …and whichever branch ran, a modelless image must not ship: it starts cleanly and only
    # breaks on the first embedding call. The check is now a LOAD, offline, which a directory
    # test could not do.
    assert 'os.environ["HF_HUB_OFFLINE"] = "1"' in baker
    assert "return 1" in baker, "the baker cannot fail the build, so a bad image ships"

    compose = (
        _REPO_ROOT / "infrastructure" / "docker-compose.yml"
    ).read_text(encoding="utf-8")
    assert "vector-base:" in compose, (
        "vector-base must be a compose service so `docker compose build` "
        "produces it before the image that FROMs it."
    )
    assert "service_completed_successfully" in compose


# --- The base image is a moving target, and the tag does not move with it ------

# A local ACME test fixture: never built by the release, never in a bundle, and
# reachable only by a developer running the DNS-01 experiment by hand. Named
# here with its reason because an undocumented exemption cannot be told apart
# from an oversight — the next reader either "fixes" it or copies the omission
# into an image that does ship.
_NOT_SHIPPED = frozenset({"infrastructure/caddy/acme-local-test/Dockerfile.caddy-rfc2136"})

# FROM targets that name a stage earlier in the same file rather than a registry
# image. Only an EXTERNAL base can carry vendor packages we must refresh.
_STAGE_NAMES = frozenset(
    {"base", "deps", "runtime", "builder", "build", "final", "dist", "app"}
)


def _external_bases(text: str) -> list[str]:
    images = []
    for line in _directives(text).splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        image = stripped.split()[1]
        if image.split(":")[0].lower() in _STAGE_NAMES:
            continue
        images.append(image)
    return images


def _layers_an_image_passed_in(text: str) -> bool:
    """Whether the stage that ships is `FROM ${...}` — a layer over an image built elsewhere.

    Such a file ships that image's packages, not those of its own build stages, and the image it
    is handed is judged by these rules at its own Dockerfile. Its Alpine build stage, if it has
    one, never reaches what is shipped.
    """
    froms = [line.split()[1] for line in _directives(text).splitlines() if line.strip().upper().startswith("FROM ")]
    return bool(froms) and froms[-1].startswith("${")


def _alpine_based_dockerfiles() -> list[Path]:
    """Every Dockerfile in the repo built on an external Alpine image.

    Derived by walking the tree, not listed: the population this rule governs is
    exactly "files that inherit Alpine's package set", and a hand-kept list would
    miss the next service the way it missed twenty-four of them.
    """
    out = []
    # The files git sees, not an rglob: that also walked agent worktrees nested under
    # .claude/ and failed on their stale copies (tests/unit/repo_files.py).
    for path in repo_files("Dockerfile*"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if rel in _NOT_SHIPPED:
            continue
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if _layers_an_image_passed_in(text):
            continue
        if any("alpine" in image.lower() for image in _external_bases(text)):
            out.append(path)
    return out


def test_a_layer_over_an_image_passed_in_ships_that_image_and_not_its_build_stage() -> None:
    builder_then_layer = "ARG BASE\nFROM node:20-alpine AS web\nRUN true\nFROM ${BASE}\nCOPY --from=web /a /b\n"
    alpine_runtime = "FROM node:20-alpine AS web\nRUN true\nFROM nginx:alpine\nCOPY --from=web /a /b\n"

    assert _layers_an_image_passed_in(builder_then_layer)
    # Control: an Alpine stage that ships stays in the population, whatever builds before it.
    assert not _layers_an_image_passed_in(alpine_runtime)


_ALPINE_FROM_LINE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*\S*alpine", re.IGNORECASE | re.MULTILINE)


def _alpine_by_text() -> set[str]:
    """The same population read a second, cruder way: a FROM line whose image names alpine.

    The check below compares the two instead of holding a count: a count written by hand
    stopped matching the moment a tree with fewer services (the open tree, without the paid part) ran it.
    """
    found = set()
    for path in repo_files("Dockerfile*"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if rel in _NOT_SHIPPED or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not _layers_an_image_passed_in(text) and _ALPINE_FROM_LINE.search(text):
            found.add(rel)
    return found


def test_the_alpine_population_is_found() -> None:
    """A matcher that finds nothing would pass every assertion below forever."""
    found = {p.relative_to(_REPO_ROOT).as_posix() for p in _alpine_based_dockerfiles()}
    by_text = _alpine_by_text()
    assert found == by_text, (
        f"the matcher and a plain FROM-line read disagree — matcher broke: "
        f"missed {sorted(by_text - found)}, extra {sorted(found - by_text)}"
    )
    # Known members, one per shape, so a narrowing of the walk fails by name.
    for expected in (
        "services/api-gateway/Dockerfile",  # python:3.11-alpine, the common shape
        "services/diagram-validator/Dockerfile",  # node:22-alpine
        "ui/Dockerfile",  # nginx:alpine runtime behind a non-Alpine builder
        "infrastructure/docker/pg-migrator/Dockerfile",  # postgres:15-alpine
        "infrastructure/caddy/Dockerfile",  # caddy:*-alpine, outside services/
    ):
        assert expected in found, f"{expected} dropped out of the walk"


@pytest.mark.parametrize(
    "dockerfile", _alpine_based_dockerfiles(), ids=lambda p: _identifier(p)
)
def test_an_alpine_base_is_upgraded(dockerfile: Path) -> None:
    """Alpine publishes fixes into the branch repo; the base tag does not move.

    So pinning a base and rebuilding is NOT enough — the rebuild reproduces the
    same package versions the tag shipped with. Measured 2026-09-02 on the local
    images: 24 of ours carried libcrypto3/libssl3 3.5.7-r0 while 3.5.8-r0
    (CVE-2026-14456) had been published, 60 HIGH in total, and the only two
    images reading 0 were the Temporal pair — the only two that ran this line.
    The release gate refuses a non-zero count in our own images, so the release
    would have failed on its own gate.

    Read from DIRECTIVES: this rule's own comment contains the words `apk
    upgrade`, so a check over raw text would pass on a file that only explains
    the upgrade it no longer performs. Three gates in this module were fooled
    exactly that way before `_directives` existed.
    """
    code = _directives(dockerfile.read_text(encoding="utf-8"))
    assert "apk upgrade" in code, (
        f"{dockerfile.relative_to(_REPO_ROOT)} builds on Alpine and never upgrades it. "
        f"Add `RUN apk upgrade --no-cache` to the stage that ships; the base tag "
        f"does not move when Alpine publishes a fix, so a rebuild alone keeps the "
        f"vulnerable package."
    )


# --- …and the upgrade must RUN, not be served from Docker's layer cache -------

_SCRIPTS = _REPO_ROOT / "scripts"

# What a build site carries when it legitimately has nothing to refresh. It
# lives AT THE SITE rather than in a list here, for the reason every exemption
# in this file is written where it applies: a list kept in the test is one the
# next author never opens.
_EXEMPT_MARKER = "# no-security-refresh:"

# `docker builder prune` contains the substring `docker build`. A predicate that
# missed that once already classified a cache cleanup as a build.
_DOCKER_BUILD = re.compile(r"(?:^|[\s;]|&&|\|\|)docker build(?:\s|$)")


def _joined(lines: list[str]) -> list[str]:
    """The lines with backslash-continuations folded into one string each."""
    out: list[str] = []
    buf = ""
    for line in lines:
        buf += line
        if buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1] + " "
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


def _stages(text: str) -> list[tuple[str, str]]:
    """``(FROM line, body)`` per stage — directives only, continuations folded.

    Per STAGE, because an ``ARG`` is scoped to the stage that declares it. A
    whole-file check would pass a three-stage file that declares the ARG once
    and leaves the other two upgrades frozen — which is the shape
    diagram-validator actually has.
    """
    stages: list[tuple[str, str]] = []
    header: str | None = None
    body: list[str] = []
    for line in _joined(_directives(text).splitlines()):
        if line.strip().upper().startswith("FROM "):
            if header is not None:
                stages.append((header, "\n".join(body)))
            header, body = line.strip(), []
        elif header is not None:
            body.append(line)
    if header is not None:
        stages.append((header, "\n".join(body)))
    return stages


@pytest.mark.parametrize(
    "dockerfile", _alpine_based_dockerfiles(), ids=lambda p: _identifier(p)
)
def test_the_upgrade_layer_cannot_be_served_from_cache(dockerfile: Path) -> None:
    """``--no-cache`` is APK's flag, not Docker's — the layer must be invalidated.

    A ``RUN apk upgrade --no-cache`` layer that Docker serves from its cache does
    not execute at all: it ships the package set it froze on the day it first
    built, and says nothing. Measured 2026-09-07 on api-gateway with one pinned
    CVE database, three arms of the same image:

        released image (control, known answer 7)    7 findings   libuuid 2.42.1-r0
        rebuilt from this tree, layer `#11 CACHED`  7 findings   libuuid 2.42.1-r0
        rebuilt with the layer executed             0 findings   libuuid 2.42.3-r1

    114 packages scanned in all three arms, so the scanner looked every time and
    the control holds. release-2026-09-02-1702 rebuilt all 24 images from source
    and still shipped that libuuid — 154 of the customer report's 179 findings.

    The remedy is an ARG referenced IN the command string: BuildKit's cache key
    covers the command text, so an ARG the command never mentions changes
    nothing. Hence the ``echo`` — it is the reference, not decoration.

    The other half of this rule (every build site passes the flag) is
    ``test_every_docker_build_site_decides_about_the_upgrade_layer`` below. Each
    is useless alone: an ARG nobody passes caches at ``unset`` forever, and a
    flag nothing declares is an unconsumed-build-arg warning.
    """
    upgrading = [
        (header, body) for header, body in _stages(dockerfile.read_text(encoding="utf-8"))
        if "apk upgrade" in body
    ]
    # Guards the guard: if the stage split lost the line, every loop below is
    # vacuous and this parametrisation passes for the wrong reason.
    assert upgrading, (
        f"{dockerfile.relative_to(_REPO_ROOT)} is Alpine-based but no stage runs "
        "`apk upgrade` — either the file regressed, or _stages() broke."
    )
    for header, body in upgrading:
        where = f"{dockerfile.relative_to(_REPO_ROOT)}, stage `{header}`"
        assert "ARG SECURITY_REFRESH" in body, (
            f"{where} upgrades Alpine but declares no `ARG SECURITY_REFRESH`. "
            "ARG is scoped to its stage, so declaring it in a sibling stage does "
            "not reach this one. Without it the layer caches on the day it first "
            "built and never runs again."
        )
        for line in body.splitlines():
            if "apk upgrade" not in line:
                continue
            assert "SECURITY_REFRESH" in line, (
                f"{where} declares the ARG and does not USE it in the upgrade "
                "command. BuildKit keys the layer on the command TEXT, so an ARG "
                "the command never mentions changes no cache key and the layer "
                "stays frozen. Prefix it: "
                '`RUN echo "apk security refresh: ${SECURITY_REFRESH}" && apk upgrade …`'
            )


def _docker_build_sites(root: Path = _SCRIPTS) -> list[tuple[Path, int, str, str]]:
    """Every ``docker build`` invocation in the scripts under ``root`` — ``scripts/`` unless named.

    ``(script, line number, the folded invocation, the comment block above it)``.
    Derived by walking the tree so a build script written next month is in scope
    the day it is written — the population this rule governs is "everything that
    builds an image we ship", and a list of scripts would miss the next one.

    ``docker compose … --build`` is deliberately not here: it builds the local
    dev stack, whose images reach no registry and no bundle. If that ever ships,
    this docstring is the thing that has to change.
    """
    sites: list[tuple[Path, int, str, str]] = []
    for path in sorted(root.rglob("*.sh")):
        lines = path.read_text(encoding="utf-8").splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.lstrip().startswith("#") or not _DOCKER_BUILD.search(line):
                i += 1
                continue
            start = i
            invocation = line
            while invocation.rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
                invocation = invocation.rstrip()[:-1] + " " + lines[i]
            j = start - 1
            preamble: list[str] = []
            while j >= 0 and lines[j].lstrip().startswith("#"):
                preamble.append(lines[j])
                j -= 1
            sites.append((path, start + 1, invocation, "\n".join(preamble)))
            i += 1
    return sites


def _site_id(site: tuple[Path, int, str, str]) -> str:
    return f"{site[0].relative_to(_REPO_ROOT).as_posix()}:{site[1]}"


def _scripts_naming_a_build(root: Path = _SCRIPTS) -> set[str]:
    """Every script with ``docker build`` on a line that is not a comment.

    A second, plainer reading of the same population: two words in a row after
    splitting on whitespace, no regex and no continuation folding. A walk that
    loses a site loses its file here too, and the two answers are compared.
    """
    named: set[str] = set()
    for path in sorted(root.rglob("*.sh")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            words = line.split()
            if any(a == "docker" and b == "build" for a, b in zip(words, words[1:], strict=False)):
                named.add(path.relative_to(_REPO_ROOT).as_posix())
                break
    return named


def test_the_build_sites_are_found() -> None:
    """A parser that matches nothing passes the rule below forever.

    The size of the population is deliberately NOT written here. It differs
    between the full tree and the open one, and a number remembered from one of
    them goes stale the day a build script is added or removed — the open tree's
    unit run is where that surfaces, months later, as a release that will not go
    out. Compared instead are two independent readings of the same population,
    plus one member whose presence is known in advance.
    """
    walked = {site[0].relative_to(_REPO_ROOT).as_posix() for site in _docker_build_sites()}
    missed = _scripts_naming_a_build() - walked
    assert not missed, (
        f"the walk reports no site in {sorted(missed)}, where a plain line scan finds "
        "`docker build` on a line that is not a comment — the matcher, the root or "
        "the continuation folding broke"
    )
    assert "scripts/build-vector-base.sh" in walked, (
        "scripts/build-vector-base.sh (the embedding model's base image) dropped out of the walk"
    )


def test_the_exempt_kind_of_build_site_exists() -> None:
    """The positive control for the rule below, on the sites of the open tree.

    Its assertion is a disjunction, so a marker check gone vacuous would keep it
    green. This says the exempt arm is genuinely populated. No script of the open
    tree builds an image we ship, so none passes the flag: the passing arm lives in
    the release tooling and is held by the paid build's tests.
    """
    sites = _docker_build_sites()
    exempt = [s for s in sites if _EXEMPT_MARKER in s[3]]
    assert len(exempt) >= 3, f"only {len(exempt)} sites are exempt"


@pytest.mark.parametrize("site", _docker_build_sites(), ids=_site_id)
def test_every_docker_build_site_decides_about_the_upgrade_layer(
    site: tuple[Path, int, str, str],
) -> None:
    """Either pass ``--build-arg SECURITY_REFRESH=…`` or say why there is nothing
    to refresh.

    The ARG in the Dockerfile is inert on its own: unset, it takes its default
    (``unset``), the cache key never moves, and the image ships the packages of
    the day the layer first built — silently, with a green build and a green
    scan of an image nobody rebuilt. So the flag is not a detail of the build
    command, it is the half of the mechanism that lives in the script.

    A site with genuinely no apk layer writes ``# no-security-refresh: <why>``
    immediately above the invocation. That is a decision recorded where the next
    reader will be; an undocumented omission is indistinguishable from a
    forgotten one, and gets copied into the build that does need it.
    """
    path, lineno, invocation, preamble = site
    where = f"{path.relative_to(_REPO_ROOT).as_posix()}:{lineno}"

    if "SECURITY_REFRESH" in invocation:
        assert "--build-arg" in invocation, (
            f"{where} names SECURITY_REFRESH without `--build-arg` — a build arg "
            "passed any other way does not reach the Dockerfile."
        )
        return

    assert _EXEMPT_MARKER in preamble, (
        f"{where} builds an image without `--build-arg "
        '"SECURITY_REFRESH=$SECURITY_REFRESH"`. Every Alpine Dockerfile in this '
        "repo declares that ARG and references it in its `apk upgrade` line; "
        "unpassed, it stays at its default and the upgrade layer is served from "
        "cache forever. If this image has no apk layer, say so at the site with "
        f"`{_EXEMPT_MARKER} <reason>` on the line above."
    )
    reason = preamble.split(_EXEMPT_MARKER, 1)[1].strip()
    assert len(reason) >= 20, (
        f"{where} carries the exemption marker with no reason. Name what the "
        "image is FROM and why it has no Alpine package layer — the next reader "
        "has to be able to tell a decision from an oversight."
    )


def _nginx_runtime_dockerfiles() -> list[Path]:
    """Dockerfiles whose runtime stage is the vendor nginx image — derived, not listed."""
    found: list[Path] = []
    for path in _alpine_based_dockerfiles():
        stages = re.findall(r"^FROM\s+(\S+)", path.read_text(encoding="utf-8"), re.M)
        if stages and stages[-1].startswith("nginx:"):
            found.append(path)
    return found


def test_the_nginx_population_is_found() -> None:
    """The control: the UI image is an nginx runtime, so an empty walk cannot pass below."""
    found = {p.relative_to(_REPO_ROOT).as_posix() for p in _nginx_runtime_dockerfiles()}
    assert "ui/Dockerfile" in found, f"the nginx walk lost the UI image: {sorted(found)}"


@pytest.mark.parametrize(
    "dockerfile", _nginx_runtime_dockerfiles(), ids=lambda p: _identifier(p)
)
def test_an_upgraded_nginx_image_does_not_run_the_stock_ipv6_script(dockerfile: Path) -> None:
    """`apk upgrade` on nginx:alpine brings apk-tools whose `apk manifest` hangs the entrypoint.

    Measured 2026-09-23: the base shipped apk-tools 3.0.6, the upgrade brought 3.0.8, and the
    vendor's `10-listen-on-ipv6-by-default.sh` — which calls `apk manifest nginx` with stdin
    inherited from the entrypoint's `while read` loop — never returned. nginx never started, and
    the container sat "Up" resetting every connection. The script only rewrites a STOCK
    default.conf, so an image that replaces it loses nothing by removing the script.
    """
    text = dockerfile.read_text(encoding="utf-8")
    if "apk upgrade" not in text:
        pytest.skip("this image does not upgrade apk-tools past what its base ships")
    assert re.search(r"rm\s+-f\s+/docker-entrypoint\.d/10-listen-on-ipv6-by-default\.sh", text), (
        f"{dockerfile.relative_to(_REPO_ROOT)} upgrades Alpine packages on an nginx runtime and "
        "keeps the vendor's ipv6 entrypoint script, whose `apk manifest` hangs nginx's start"
    )

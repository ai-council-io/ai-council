"""Entrypoint discovery for the per-task workspace (Model B, M4).

Answers "which compose service is the web entrypoint and on what URL" so the
worker (and, later, the human preview) can be pointed at the right place after
``docker compose up``.

Two sources, file overrides heuristic:
  * **heuristic** — parse ``docker compose config --format json`` and pick
    services that PUBLISH a web-ish port (the worker, sharing the container's
    netns, reaches them at ``localhost:<published>``). expose-only ports are out
    of scope (not on localhost) — declare them in the file instead.
  * **``.council/workspace.yml``** — an explicit ``entrypoints:`` list in the
    repo wins entirely (no merge).

Dependency-light (stdlib + PyYAML) on purpose: the same module is baked into the
workspace image so the in-container ``workspace env`` shim reuses this exact
logic instead of duplicating it. The pure functions take already-parsed dicts;
``main()`` does the I/O (read the file, shell ``docker compose config``).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass

# Container ports that look like a web entrypoint. Match on the CONTAINER
# (target) port, not the host port (which may be remapped/ephemeral).
WEB_PORTS: frozenset[int] = frozenset(
    {80, 443, 3000, 3001, 4200, 5000, 5173, 8000, 8080, 8081, 8888, 9000},
)
# Datastores / brokers that sometimes overlap the web set — never an entrypoint.
DATASTORE_PORTS: frozenset[int] = frozenset(
    {5432, 3306, 6379, 27017, 9200, 9300, 5672, 15672, 2181, 9092},
)

_COUNCIL_FILE = ".council/workspace.yml"


@dataclass(frozen=True)
class Entrypoint:
    """A reachable web entrypoint of the task's stack."""

    service: str
    port: int            # the port the worker hits at localhost:<port>
    name: str = ""       # human label (UI)
    path: str = "/"      # landing/health path
    primary: bool = False

    def url(self, host: str = "localhost") -> str:
        return f"http://{host}:{self.port}{self.path if self.path.startswith('/') else '/' + self.path}"


def _as_int(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def entrypoints_from_compose_config(config: dict) -> list[Entrypoint]:
    """Heuristic: services that PUBLISH a web-ish container port.

    ``config`` is the parsed ``docker compose config --format json``. A service
    qualifies when it has a published port whose TARGET (container port) is in
    :data:`WEB_PORTS` and not in :data:`DATASTORE_PORTS`; the entrypoint port is
    the PUBLISHED host port (what ``localhost`` exposes inside the container).
    """
    services = config.get("services")
    if not isinstance(services, dict):
        return []
    found: list[Entrypoint] = []
    for name in sorted(services):
        spec = services[name]
        if not isinstance(spec, dict):
            continue
        for entry in spec.get("ports", []) or []:
            if not isinstance(entry, dict):
                continue
            target = _as_int(entry.get("target"))
            published = _as_int(entry.get("published"))
            if target is None or published is None:
                continue  # expose-only / malformed → not localhost-reachable
            if target in DATASTORE_PORTS or target not in WEB_PORTS:
                continue
            found.append(Entrypoint(service=name, port=published, name=name))
            break  # one entrypoint per service is enough
    return _mark_primary(found)


def entrypoints_from_council_file(data: dict) -> list[Entrypoint]:
    """Parse the ``entrypoints:`` list from a ``.council/workspace.yml`` dict.

    ``service`` + ``port`` are required per entry; ``name``/``path``/``primary``
    optional. Malformed entries are skipped (the heuristic is the fallback only
    when the file has NO usable entrypoints).
    """
    raw = data.get("entrypoints") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[Entrypoint] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        service = item.get("service")
        port = _as_int(item.get("port"))
        if not isinstance(service, str) or not service or port is None:
            continue
        out.append(Entrypoint(
            service=service,
            port=port,
            name=str(item.get("name") or service),
            path=str(item.get("path") or "/"),
            primary=bool(item.get("primary", False)),
        ))
    return _mark_primary(out)


def _mark_primary(entries: list[Entrypoint]) -> list[Entrypoint]:
    """Ensure exactly one ``primary`` (the explicitly-flagged one, else first)."""
    if not entries:
        return entries
    if any(e.primary for e in entries):
        # Keep the first explicitly-flagged primary; clear any others.
        seen = False
        result = []
        for e in entries:
            if e.primary and not seen:
                seen = True
                result.append(e)
            else:
                result.append(Entrypoint(e.service, e.port, e.name, e.path, primary=False))
        return result
    first, *rest = entries
    return [Entrypoint(first.service, first.port, first.name, first.path, primary=True), *rest]


def resolve_entrypoints(
    *, compose_config: dict, council_file: dict | None,
) -> list[Entrypoint]:
    """File overrides heuristic. Returns [] when nothing is discoverable."""
    if council_file:
        from_file = entrypoints_from_council_file(council_file)
        if from_file:
            return from_file
    return entrypoints_from_compose_config(compose_config)


# --------------------------------------------------------------------------- #
# CLI / I/O layer (used by the in-container ``workspace env`` shim).
# --------------------------------------------------------------------------- #

def _load_council_file(project_dir: str) -> dict | None:
    import os
    path = os.path.join(project_dir, _COUNCIL_FILE)
    if not os.path.isfile(path):
        return None
    try:
        import yaml
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 — a broken file falls back to the heuristic
        return None


def _compose_config(project_dir: str) -> dict:
    proc = subprocess.run(  # noqa: S603, S607 — fixed argv, trusted binary
        ["docker", "compose", "config", "--format", "json"],
        cwd=project_dir, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return {}


_COMPOSE_FILENAMES = (
    "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
)


def _has_compose_or_council(directory: str) -> bool:
    """True when ``directory`` carries a compose file or a .council file."""
    return any(
        os.path.isfile(os.path.join(directory, name))
        for name in (*_COMPOSE_FILENAMES, _COUNCIL_FILE)
    )


def discover(project_dir: str) -> list[Entrypoint]:
    """Resolve entrypoints for a project dir (reads the file + shells compose).

    ADR-046 (M5.6): a multi-repo task stand is a CONTAINER directory — the
    compose stacks live in the repository subdirectories. When the root
    itself has neither a compose file nor a ``.council`` file, direct
    subdirectories that do are discovered individually and aggregated
    (entrypoint names prefixed with the subdirectory, one global primary).
    """
    if _has_compose_or_council(project_dir):
        return resolve_entrypoints(
            compose_config=_compose_config(project_dir),
            council_file=_load_council_file(project_dir),
        )
    aggregated: list[Entrypoint] = []
    try:
        subdirs = sorted(
            e for e in os.listdir(project_dir)
            if os.path.isdir(os.path.join(project_dir, e))
            and not e.startswith(".")
        )
    except OSError:
        subdirs = []
    for sub in subdirs:
        sub_dir = os.path.join(project_dir, sub)
        if not _has_compose_or_council(sub_dir):
            continue
        for e in resolve_entrypoints(
            compose_config=_compose_config(sub_dir),
            council_file=_load_council_file(sub_dir),
        ):
            aggregated.append(Entrypoint(
                service=e.service,
                port=e.port,
                name=f"{sub}/{e.name or e.service}",
                path=e.path,
                primary=False,
            ))
    return _mark_primary(aggregated)


# --------------------------------------------------------------------------- #
# Base images the stand must fetch itself (Model B).                           #
# --------------------------------------------------------------------------- #
#
# The VM's pull-through cache only fronts Docker Hub — dockerd's `registry-mirrors`
# has no equivalent for other registries. Everything else goes upstream over
# whatever the host's link is doing, and BuildKit gives up on it far sooner than
# `docker pull` does.
#
# Measured 2026-07-31 from inside a stand, same second: `registry-1.docker.io/v2/`
# answered in 1.18 s (mirrored) and `ghcr.io/v2/` in 27.1 s (not). A worker spent
# its turn on `docker compose build ui`, could not fetch
# `ghcr.io/astral-sh/uv:python3.11-bookworm-slim`, and reported the task BLOCKED —
# while a plain `docker pull` of that same ref from the same stand succeeded.
#
# So: pre-pull the non-Hub bases with the patient client before compose builds, and
# BuildKit finds them already local. The set is DERIVED from the project's own
# Dockerfiles — never a list somebody has to remember to update when a service
# starts using a new registry.

# ``FROM [--platform=…] <ref> [AS <stage>]`` — the ref is the first non-flag token.
_FROM_RE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE | re.MULTILINE)


def is_external_registry(ref: str) -> bool:
    """True when ``ref`` names a registry the Docker Hub mirror does not front.

    A reference is on Hub unless its FIRST path segment looks like a host — i.e.
    carries a dot or a port. That also, deliberately, excludes build-stage names
    (``FROM base AS deps``) and unresolved variables (``FROM ${IMAGE}``): neither
    is something to pull, and both would otherwise look like bare Hub refs.
    """
    if not ref or "$" in ref:
        return False
    head = ref.split("/", 1)[0]
    return "/" in ref and ("." in head or ":" in head)


def base_images_from_dockerfile(text: str) -> list[str]:
    """External base images a Dockerfile pulls, in order, without duplicates."""
    seen: dict[str, None] = {}
    for ref in _FROM_RE.findall(text or ""):
        if is_external_registry(ref):
            seen.setdefault(ref, None)
    return list(seen)


def external_base_images(project_dir: str) -> list[str]:
    """Every non-Hub base image the project's compose services build FROM.

    Reads the Dockerfiles compose actually references rather than globbing: what
    matters is what will be BUILT, and a stray Dockerfile in the tree is not that.

    Searches the same places :func:`discover` does — the root, then its direct
    subdirectories. A repository whose compose file lives one level down (in
    ``infrastructure/``, say) is the normal case, not the exception, and looking
    only at the root finds nothing while reporting success.
    """
    found: dict[str, None] = {}
    for compose_dir in _compose_dirs(project_dir):
        _collect_external_bases(compose_dir, found)
    return list(found)


def _compose_dirs(project_dir: str) -> list[str]:
    """Directories carrying a compose file: the root, else its subdirectories."""
    if _has_compose_or_council(project_dir):
        return [project_dir]
    try:
        subs = sorted(
            e for e in os.listdir(project_dir)
            if os.path.isdir(os.path.join(project_dir, e)) and not e.startswith(".")
        )
    except OSError:
        return []
    return [
        os.path.join(project_dir, sub) for sub in subs
        if _has_compose_or_council(os.path.join(project_dir, sub))
    ]


def _collect_external_bases(project_dir: str, found: dict[str, None]) -> None:
    config = _compose_config(project_dir)
    services = config.get("services")
    if not isinstance(services, dict):
        return
    for spec in services.values():
        build = spec.get("build") if isinstance(spec, dict) else None
        if not isinstance(build, dict):
            continue
        context = str(build.get("context") or ".")
        dockerfile = str(build.get("dockerfile") or "Dockerfile")
        path = os.path.join(project_dir, context, dockerfile)
        if not os.path.isabs(context):
            path = os.path.normpath(os.path.join(project_dir, context, dockerfile))
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            continue
        for ref in base_images_from_dockerfile(text):
            found.setdefault(ref, None)


def port_is_listening(
    port: int, host: str = "127.0.0.1", timeout: float = 0.35,
) -> bool:
    """True when something accepts a TCP connection on ``port``.

    The worker shares the workspace container's netns, so a published port is
    reachable at ``localhost`` exactly when a container is actually serving it.
    """
    with contextlib.closing(socket.socket()) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


_USAGE = """usage: workspace_discovery.py [--external-images] [PROJECT_DIR]

  (default)           JSON list of the project's entrypoints, on stdout.
  --external-images   one non-Hub base image ref per line, for a shell loop.

PROJECT_DIR defaults to the current directory. Exit 2 when it cannot be read;
an empty answer from a readable directory is a result, not a failure."""


def _unreadable(project_dir: str) -> bool:
    """Report an unreadable project dir on stderr; True when the caller must stop.

    An empty ANSWER and an unread DIRECTORY are different facts, and only this
    check separates them: ``discover`` swallows the ``OSError`` from a missing
    path and returns ``[]``, which reads exactly like a stack that declares no
    entrypoints.
    """
    if os.path.isdir(project_dir):
        return False
    print(
        f"workspace_discovery: not a readable directory: {project_dir}",
        file=sys.stderr,
    )
    return True


def main(argv: list[str] | None = None) -> int:
    """``workspace-discovery <project_dir>`` → JSON list of entrypoints to stdout.

    Each entry carries ``listening`` — whether anything is actually serving it
    right now. Discovery reads the compose file, so on its own it can only say
    what the stack DECLARES; an agent about to verify a change needs to know
    what is RUNNING, and handing it the first while it asks the second is how a
    dead port gets reported as a passing check.

    Exit codes: 0 answered (an empty list included), 2 the project dir could not
    be read. ``workspace-env`` branches on this — before it existed, a typo'd
    directory printed ``[]`` and exited 0, and the shell's own failure branch was
    unreachable.
    """
    args = argv if argv is not None else sys.argv[1:]
    if args and args[0] in {"-h", "--help"}:
        # The workspace image smoke-checks this at build time; without a real
        # branch it "passed" by being read as a project dir that does not exist.
        print(_USAGE)
        return 0
    if args and args[0] == "--external-images":
        project_dir = args[1] if len(args) > 1 else "."
        if _unreadable(project_dir):
            return 2
        # One ref per line: the caller is a shell loop, not a JSON parser.
        for ref in external_base_images(project_dir):
            print(ref)
        return 0
    project_dir = args[0] if args else "."
    if _unreadable(project_dir):
        return 2
    entries = discover(project_dir)
    print(json.dumps([
        {**asdict(e), "url": e.url(), "listening": port_is_listening(e.port)}
        for e in entries
    ], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

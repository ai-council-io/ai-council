"""Every container of the open compose files whose PID 1 is one of our programs runs an init.

The MUST rule "killing a process means cleaning up its subtree" requires it: our programs are
not inits, and PID 1 of a container inherits every orphan in its namespace. It also decides
whether ``docker stop`` works at all: a Python PID 1 with no SIGTERM handler ignores the
signal, so the stop waits out its grace period while the program keeps running.

The population is derived: every service of every ``infrastructure/docker-compose*.yml`` built
from one of our Dockerfiles. A build that ships more compose files holds the same rule over its
own set through ``containers_built_from`` and ``containers_without_init``.

What this gate does NOT see: a container of ours that carries no ``build:`` block (an image
pulled by tag only), and an init given to a service by a file outside the set it reads.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from tests.compose_yaml import load_compose_text

_REPO = Path(__file__).resolve().parents[3]
OPEN_DOCKERFILE_ROOTS = ("services/", "infrastructure/docker/")


def open_compose_files() -> list[Path]:
    return sorted((_REPO / "infrastructure").glob("docker-compose*.yml"))


def containers_built_from(paths: Iterable[Path], dockerfile_roots: tuple[str, ...]) -> dict[str, dict]:
    """``<file>:<service>`` -> service, for every service built from a Dockerfile under the roots."""
    population: dict[str, dict] = {}
    for path in paths:
        document = load_compose_text(path.read_text(encoding="utf-8")) or {}
        for name, service in (document.get("services") or {}).items():
            build = service.get("build") if isinstance(service, dict) else None
            dockerfile = build.get("dockerfile", "") if isinstance(build, dict) else ""
            if dockerfile.startswith(dockerfile_roots):
                population[f"{path.name}:{name}"] = service
    return population


def containers_without_init(population: dict[str, dict]) -> list[str]:
    return sorted(key for key, service in population.items() if service.get("init") is not True)


def missing_init_message(missing: list[str]) -> str:
    return (
        "these containers run one of our programs as PID 1 without an init, so orphans are "
        "never reaped and `docker stop` waits out its grace period while the program keeps "
        f"running: {missing}. Add `init: true` (or merge the base file's x-app-common)."
    )


def test_every_open_container_running_our_program_has_an_init() -> None:
    population = containers_built_from(open_compose_files(), OPEN_DOCKERFILE_ROOTS)
    print("containers built from our Dockerfiles:", ", ".join(sorted(population)))
    assert len(population) >= 20, "fewer services than the stack has — the walk is broken"

    missing = containers_without_init(population)
    assert not missing, missing_init_message(missing)


def test_the_walk_sees_both_open_stacks_and_their_store_gates() -> None:
    """Control: the full stack, the development infrastructure stack and a store gate of each."""
    population = containers_built_from(open_compose_files(), OPEN_DOCKERFILE_ROOTS)
    for expected in (
        "docker-compose.yml:api-gateway",
        "docker-compose.yml:postgres-preflight",
        "docker-compose.infra.yml:postgres-preflight",
        "docker-compose.infra.yml:qdrant-restore",
    ):
        assert expected in population, f"{expected} is outside the population — the walk is blind"


def test_a_planted_service_of_ours_without_an_init_is_named(tmp_path: Path) -> None:
    planted = tmp_path / "docker-compose.planted.yml"
    planted.write_text(
        """\
services:
  ours-bare:
    build: {context: .., dockerfile: services/planted/Dockerfile}
  ours-with-init:
    init: true
    build: {context: .., dockerfile: infrastructure/docker/planted/Dockerfile}
  third-party:
    image: postgres:17
  elsewhere:
    build: {context: .., dockerfile: tools/planted/Dockerfile}
""",
        encoding="utf-8",
    )
    population = containers_built_from([planted], OPEN_DOCKERFILE_ROOTS)

    assert sorted(population) == ["docker-compose.planted.yml:ours-bare", "docker-compose.planted.yml:ours-with-init"]
    assert containers_without_init(population) == ["docker-compose.planted.yml:ours-bare"]

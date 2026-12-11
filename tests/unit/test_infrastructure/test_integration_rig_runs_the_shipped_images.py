"""The integration rig runs the third-party images the product ships, not tags of its own.

`tests/integration` starts real Neo4j, Postgres, Qdrant and Redis containers. Their tags used to
be written into the fixtures by hand, and they drifted from the versions the customer's approved
list fixed (ADR-068, ADR-086): Qdrant ``latest`` — 1.19 by then — against a shipped v1.17.0, and
Postgres 17 against a shipped 15. Every integration run exercised servers no installation runs,
and the Qdrant client said so fourteen times per run in a warning nobody read (ADR-122).

The fixtures now take the image from ``tests/integration/shipped_images.py``, which reads it out
of ``infrastructure/docker-compose.yml``. This gate holds both halves: the helper answers with
the compose's own reference, and no container in the integration suite is built from a literal.

What it does not see: an image started any other way than a ``*Container(...)`` call — a
``docker run`` in a subprocess, say. None exists in the suite today.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _REPO_ROOT / "infrastructure" / "docker-compose.yml"
_INTEGRATION = _REPO_ROOT / "tests" / "integration"

#: The four servers the integration fixtures start. Named rather than counted: a walk that
#: stops seeing a constructor says which one it lost.
_SERVERS = ("neo4j", "postgres", "qdrant/qdrant", "redis")
_CONSTRUCTORS = {"DockerContainer", "Neo4jContainer", "PostgresContainer", "RedisContainer"}


def _literal_images(source: str, filename: str) -> tuple[list[str], set[str]]:
    """Container constructions that name their image as a literal, and every constructor seen."""
    offences: list[tuple[int, str]] = []
    seen: set[str] = set()
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if not name.endswith("Container"):
            continue
        seen.add(name)
        image = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == "image"), None
        )
        if isinstance(image, ast.Constant) and isinstance(image.value, str):
            offences.append((node.lineno, f"{filename}:{node.lineno} {name}({image.value!r})"))
    return [text for _, text in sorted(offences)], seen


def test_no_integration_container_is_built_from_a_literal_image() -> None:
    offences: list[str] = []
    seen: set[str] = set()
    for path in sorted(_INTEGRATION.rglob("*.py")):
        found, names = _literal_images(path.read_text(encoding="utf-8"), str(path.relative_to(_REPO_ROOT)))
        offences.extend(found)
        seen |= names
    assert seen >= _CONSTRUCTORS, (
        f"the walk no longer sees {sorted(_CONSTRUCTORS - seen)} — it is blind, not clean"
    )
    assert not offences, (
        "integration containers built from a literal image — take it from "
        "tests/integration/shipped_images.shipped_image(...), so the suite runs what the "
        "product ships:\n  " + "\n  ".join(offences)
    )


def test_the_walk_flags_a_literal_and_passes_the_helper() -> None:
    """The mutation, kept in the test: without it a green walk could simply be a blind one."""
    literal = 'with PostgresContainer("postgres:17-alpine") as pg: pass'
    keyword = 'c = DockerContainer(image="qdrant/qdrant:latest")'
    derived = 'with PostgresContainer(shipped_image("postgres")) as pg: pass'
    assert _literal_images(literal, "m.py")[0] == ["m.py:1 PostgresContainer('postgres:17-alpine')"]
    assert _literal_images(keyword, "m.py")[0] == ["m.py:1 DockerContainer('qdrant/qdrant:latest')"]
    assert _literal_images(derived, "m.py") == ([], {"PostgresContainer"})


@pytest.mark.parametrize("repository", _SERVERS)
def test_the_helper_answers_with_the_image_the_compose_runs(repository: str) -> None:
    from tests.integration.shipped_images import shipped_image

    image = shipped_image(repository)
    assert image.rpartition(":")[0] == repository
    assert re.search(rf"^\s*image:\s*{re.escape(image)}\s*$", _COMPOSE.read_text(encoding="utf-8"), re.M), (
        f"{image} is not an `image:` line of infrastructure/docker-compose.yml"
    )


def test_the_helper_refuses_what_the_compose_does_not_settle(tmp_path: Path) -> None:
    from tests.integration.shipped_images import shipped_image

    compose = tmp_path / "docker-compose.yml"
    compose.write_text(
        "services:\n"
        "  a:\n    image: postgres:15-alpine\n"
        "  b:\n    image: postgres:15-alpine\n"
        "  c:\n    image: redis:7.4-alpine\n"
        "  d:\n    image: redis:8-alpine\n",
        encoding="utf-8",
    )
    assert shipped_image("postgres", compose=compose) == "postgres:15-alpine"
    with pytest.raises(LookupError, match="redis"):
        shipped_image("redis", compose=compose)
    with pytest.raises(LookupError, match="nats"):
        shipped_image("nats", compose=compose)

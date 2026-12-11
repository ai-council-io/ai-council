"""No third-party image of the open compose files reports usage to its vendor.

The stack is built for a closed network: the only traffic it is meant to send outside is
the model call the operator configured. Three of the images it ships phone home by
default — Neo4j sends anonymous usage data, Qdrant sends telemetry, Grafana reports usage
and checks grafana.com for updates — and each has a switch that stops it. Measured
2026-11-30 by capturing the egress of fresh containers of every third-party image below,
started with the settings these files give them (knowledge entry "OC-6.8").

The population is derived: every service of every ``infrastructure/docker-compose*.yml``
whose image is not one of ours. A new third-party image fails here until it is either given
its vendor's switch in ``SWITCHED_OFF`` or recorded in ``MEASURED_SILENT``.

What this gate does NOT see: traffic an image starts only under a setting these files do
not give it, a report sent less often than the measured window (30 minutes), and
anything our own images send — that is read from the code, not from here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

from tests.compose_yaml import load_compose_text

_REPO = Path(__file__).resolve().parents[3]
# Ours: the name the base files give an image this project makes, and the registry name
# docker-compose.images.yml gives the same images (its own gate holds that list to them).
OUR_IMAGE_PREFIXES = ("ai-council/", "${AI_COUNCIL_IMAGE_REGISTRY}/")

# Image repository -> the environment that stops it reporting to its vendor.
SWITCHED_OFF: Mapping[str, Mapping[str, str]] = {
    # Without it: "Anonymous Usage Data is being sent to Neo4j" in the log at start.
    "neo4j": {"NEO4J_dbms_usage__report_enabled": "false"},
    # Without it: a connection to telemetry.qdrant.io at start; "Telemetry reporting enabled".
    "qdrant/qdrant": {"QDRANT__TELEMETRY_DISABLED": "true"},
    # Without them: connections to grafana.com and raw.githubusercontent.com at start. The
    # analytics three alone still left one to grafana.com: the plugin signing key download
    # (the image carries the key, so verification keeps working without it).
    "grafana/grafana": {
        "GF_ANALYTICS_REPORTING_ENABLED": "false",
        "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
        "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
        "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED": "true",
    },
}

# Image repository -> why it needs no switch. Each was captured sending nothing.
MEASURED_SILENT: Mapping[str, str] = {
    "postgres": "no outbound connection in 30 minutes from start",
    "nats": "no outbound connection in 30 minutes from start",
    "redis": "no outbound connection in 30 minutes from start",
    "jaegertracing/jaeger": "no outbound connection in 30 minutes from start",
    "prom/prometheus": "no outbound connection in 30 minutes from start",
    "temporalio/ui": "no outbound connection in 30 minutes from start",
    "temporalio/auto-setup": "no outbound connection in 30 minutes from start (measured 2026-12-08)",
    "temporalio/admin-tools": "no outbound connection in 30 minutes from start (measured 2026-12-08)",
    "natsio/prometheus-nats-exporter": "no outbound connection in 30 minutes from start",
}


def open_compose_files() -> list[Path]:
    return sorted((_REPO / "infrastructure").glob("docker-compose*.yml"))


def repository_of(image: str) -> str:
    """``neo4j:5.26.30-community-ubi10`` -> ``neo4j``; a registry host is kept as written."""
    name = image.rsplit("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    return name[: len(name) - len(last)] + last.split(":", 1)[0]


def third_party_services(paths: Iterable[Path]) -> dict[str, tuple[str, dict]]:
    """``<file>:<service>`` -> (repository, service) for every service on an image not ours."""
    population: dict[str, tuple[str, dict]] = {}
    for path in paths:
        document = load_compose_text(path.read_text(encoding="utf-8")) or {}
        for name, service in (document.get("services") or {}).items():
            image = service.get("image") if isinstance(service, dict) else None
            if isinstance(image, str) and not image.startswith(OUR_IMAGE_PREFIXES):
                population[f"{path.name}:{name}"] = (repository_of(image), service)
    return population


def environment_of(service: dict) -> dict[str, str]:
    environment = service.get("environment") or {}
    if isinstance(environment, list):
        environment = dict(item.split("=", 1) for item in environment if "=" in item)
    return {str(key): str(value).lower() for key, value in environment.items()}


def services_still_reporting(population: dict[str, tuple[str, dict]]) -> list[str]:
    reporting = []
    for key, (repository, service) in sorted(population.items()):
        environment = environment_of(service)
        for variable, value in SWITCHED_OFF.get(repository, {}).items():
            if environment.get(variable) != value:
                reporting.append(f"{key}: {variable} is not {value}")
    return reporting


def unclassified(population: dict[str, tuple[str, dict]]) -> list[str]:
    return sorted(
        f"{key} ({repository})"
        for key, (repository, _) in population.items()
        if repository not in SWITCHED_OFF and repository not in MEASURED_SILENT
    )


def test_no_bundled_image_reports_usage_to_its_vendor() -> None:
    population = third_party_services(open_compose_files())
    print("third-party services:", ", ".join(sorted(population)))
    assert len(population) >= 15, "fewer third-party services than the stacks have — the walk is broken"

    reporting = services_still_reporting(population)
    assert not reporting, (
        "these services ship an image that reports usage to its vendor, and the stack is built "
        f"for a closed network: {reporting}. Set the variable in the service's environment."
    )


def test_every_third_party_image_is_classified() -> None:
    missing = unclassified(third_party_services(open_compose_files()))
    assert not missing, (
        f"these images are in no table: {missing}. Capture what a fresh container of the image "
        "sends (knowledge entry OC-6.8 has the command) and add it to SWITCHED_OFF with the "
        "vendor's switch, or to MEASURED_SILENT if it sent nothing."
    )


def test_every_table_row_names_an_image_the_stacks_use() -> None:
    used = {repository for repository, _ in third_party_services(open_compose_files()).values()}
    stale = sorted((set(SWITCHED_OFF) | set(MEASURED_SILENT)) - used)
    assert not stale, f"rows for images no open compose file uses: {stale}"


def test_the_walk_sees_the_reporting_images_in_both_stacks() -> None:
    """Control: each switched-off image is in the population of both full and dev stacks."""
    population = third_party_services(open_compose_files())
    for expected in (
        "docker-compose.yml:neo4j",
        "docker-compose.yml:qdrant",
        "docker-compose.yml:grafana",
        "docker-compose.infra.yml:neo4j",
        "docker-compose.infra.yml:qdrant",
        "docker-compose.infra.yml:grafana",
    ):
        assert expected in population, f"{expected} is outside the population — the walk is blind"


@pytest.mark.parametrize(
    ("image", "repository"),
    [
        ("neo4j:5.26.30-community-ubi10", "neo4j"),
        ("qdrant/qdrant:v1.17.0", "qdrant/qdrant"),
        ("registry.example.com:5000/grafana/grafana:10.2.3", "registry.example.com:5000/grafana/grafana"),
        ("postgres@sha256:abc", "postgres"),
    ],
)
def test_the_repository_is_read_without_the_tag(image: str, repository: str) -> None:
    assert repository_of(image) == repository


def test_a_planted_reporting_service_is_named(tmp_path: Path) -> None:
    planted = tmp_path / "docker-compose.planted.yml"
    planted.write_text(
        "services:\n"
        "  quiet:\n"
        "    image: qdrant/qdrant:v1.17.0\n"
        "    environment:\n"
        "      QDRANT__TELEMETRY_DISABLED: 'true'\n"
        "  loud:\n"
        "    image: qdrant/qdrant:v1.17.0\n"
        "  listed:\n"
        "    image: grafana/grafana:10.2.3\n"
        "    environment:\n"
        "      - GF_ANALYTICS_REPORTING_ENABLED=false\n"
        "      - GF_ANALYTICS_CHECK_FOR_UPDATES=true\n"
        "      - GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES=false\n"
        "      - GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED=true\n"
        "  unknown:\n"
        "    image: vendor/new-thing:1\n",
        encoding="utf-8",
    )
    population = third_party_services([planted])
    assert services_still_reporting(population) == [
        "docker-compose.planted.yml:listed: GF_ANALYTICS_CHECK_FOR_UPDATES is not false",
        "docker-compose.planted.yml:loud: QDRANT__TELEMETRY_DISABLED is not true",
    ]
    assert unclassified(population) == ["docker-compose.planted.yml:unknown (vendor/new-thing)"]

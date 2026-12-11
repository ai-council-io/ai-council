"""A liveness probe must not cost more than the ceiling it runs under.

Docker gives every healthcheck a wall-clock ceiling and kills the probe at it. That
makes the probe's own COST part of the contract, and it is the half nobody writes
down: the query is trivial, the program that runs it is not.

Neo4j is the case that proved it (AF-215). The probe was `cypher-shell RETURN 1` —
a Java program, so essentially the whole measurement is JVM startup: **1.70-1.75 s
on an idle host** (measured 2026-08-20 on `neo4j:5-community`), **7.2 s on a loaded
one**. Against `timeout: 5s` that reports a perfectly healthy database as
`unhealthy`, and `graph-service` — which waits for `service_healthy` — then refuses
to start behind a database that was answering the whole time. The probe also
started a JVM every 10 s, adding the load it died of.

So this file pins two things a future edit can silently undo:

1. **No healthcheck starts a JVM.** Stated as a rule over every service in both
   compose files, not as a fact about neo4j — the next expensive probe will be
   somewhere else.
2. **The neo4j probe still proves the DATABASE answers**, not merely that a port
   is open. This is the half that a cheap fix loses: an unauthenticated
   `GET http://localhost:7474/` exits **0 without touching any database**
   (measured), so a discovery-or-TCP probe reports healthy exactly during the
   window `depends_on: service_healthy` exists to wait out. The HTTP Query API
   runs the same `RETURN 1` against the same database in **13-23 ms** — ~100x
   cheaper than the CLI and strictly stronger than a port ping.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = REPO_ROOT / "infrastructure"
STACK = INFRA / "docker-compose.yml"
DEV_INFRA = INFRA / "docker-compose.infra.yml"

COMPOSE_FILES = [STACK, DEV_INFRA]

#: Programs whose STARTUP dominates any probe they run. The cost is the JVM, so the
#: entry point is what identifies them — the query being trivial is irrelevant.
JVM_ENTRY_POINTS = ("cypher-shell", "neo4j-admin", "java")


def _services(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def _probe_command(service: dict[str, Any]) -> str:
    """The healthcheck command as one string, whatever form it was written in.

    Compose accepts a list (``["CMD", ...]`` / ``["CMD-SHELL", ...]``) and a bare
    string; a rule that reads only one of them is a rule with a hole in it.
    """
    healthcheck = service.get("healthcheck") or {}
    test = healthcheck.get("test")
    if test is None:
        return ""
    if isinstance(test, str):
        return test
    return " ".join(str(part) for part in test)


def _services_with_healthchecks(path: Path) -> list[tuple[str, str]]:
    return [
        (name, _probe_command(svc))
        for name, svc in _services(path).items()
        if _probe_command(svc)
    ]


def _cases() -> list[tuple[Path, str, str]]:
    return [
        (path, name, command)
        for path in COMPOSE_FILES
        for name, command in _services_with_healthchecks(path)
    ]


def _ids() -> list[str]:
    return [f"{path.name}::{name}" for path, name, _ in _cases()]


# ---------------------------------------------------------------------------
# anti-vacuity — a parametrised rule over an empty roster proves nothing
# ---------------------------------------------------------------------------

def test_the_roster_of_probes_is_not_empty() -> None:
    roster = _cases()
    assert len(roster) >= 8, (
        "introspection found almost no healthchecks, so every case below would pass "
        f"vacuously; found: {_ids()}"
    )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_neo4j_still_has_a_probe_at_all(path: Path) -> None:
    """Deleting the block would make every rule below green. That is not a fix."""
    command = _probe_command(_services(path)["neo4j"])
    assert command, (
        f"{path.name}: the neo4j healthcheck is gone. graph-service waits for "
        "`service_healthy`, so without a probe it either never starts or starts "
        "against a database that is not up yet"
    )


# ---------------------------------------------------------------------------
# the rule: a probe must be cheap
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("path", "service", "command"), _cases(), ids=_ids())
def test_no_healthcheck_starts_a_jvm(path: Path, service: str, command: str) -> None:
    """The probe's cost is part of its contract, and a JVM does not fit any ceiling."""
    for entry_point in JVM_ENTRY_POINTS:
        assert not re.search(rf"(?<![\w-]){re.escape(entry_point)}(?![\w-])", command), (
            f"{path.name}: the `{service}` healthcheck runs `{entry_point}`, whose "
            "STARTUP dominates the probe — measured 1.70-1.75 s idle and 7.2 s on a "
            "loaded host for a trivial `RETURN 1`, against a 5 s ceiling. Under load "
            "the probe fails while the service is perfectly healthy, and everything "
            "behind `depends_on: service_healthy` refuses to start. Probe over a "
            "protocol the service already speaks instead."
        )


# ---------------------------------------------------------------------------
# the other half: cheap must not mean uninformative
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_neo4j_probe_executes_a_query_against_the_application_database(
    path: Path,
) -> None:
    """A port ping would be cheaper still, and would lie during startup.

    Measured on `neo4j:5-community`: `GET http://localhost:7474/` returns the
    discovery document and exits **0 with no credentials and no database touched**.
    A probe of that shape reports healthy in exactly the window where the database
    is not yet answering — which is the window `depends_on: service_healthy` exists
    for.
    """
    command = _probe_command(_services(path)["neo4j"])
    assert "/db/neo4j/query" in command, (
        f"{path.name}: the neo4j probe no longer runs a query against the "
        "application database. A TCP or discovery probe is cheaper and exits 0 "
        "while the database is unavailable, so graph-service would be released "
        "against a database that cannot answer"
    )
    assert "RETURN 1" in command, (
        f"{path.name}: the neo4j probe posts no statement, so it proves the HTTP "
        "server is up and nothing about the database"
    )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_probe_gives_up_before_docker_kills_it(path: Path) -> None:
    """A probe killed by Docker leaves no reason; one that times out itself does.

    Only checked where the probe declares its own ceiling — that is a property of
    the tool, not of every possible probe.
    """
    neo4j = _services(path)["neo4j"]
    command = _probe_command(neo4j)
    own = re.search(r"--timeout=(\d+(?:\.\d+)?)", command)
    if own is None:
        pytest.skip("this probe declares no ceiling of its own")
    ceiling = float(str(neo4j["healthcheck"]["timeout"]).rstrip("s"))
    assert float(own.group(1)) < ceiling, (
        f"{path.name}: the neo4j probe's own timeout ({own.group(1)}s) is not below "
        f"Docker's ({ceiling}s), so Docker kills it first and the failure carries no "
        "reason"
    )


def test_both_compose_files_probe_neo4j_the_same_way() -> None:
    """Otherwise the dev stack checks a different thing than the shipped one.

    The two files have drifted before on other keys, and a probe that differs is the
    worst kind: the stack a developer runs is healthy under rules the stack a user
    runs is not.
    """
    commands = {path.name: _probe_command(_services(path)["neo4j"]) for path in COMPOSE_FILES}
    assert len(set(commands.values())) == 1, (
        "the neo4j healthcheck differs between compose files:\n  "
        + "\n  ".join(f"{name}: {cmd}" for name, cmd in commands.items())
    )

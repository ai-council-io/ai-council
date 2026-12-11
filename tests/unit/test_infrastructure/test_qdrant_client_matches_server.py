"""The Qdrant CLIENT version must track the Qdrant SERVER pin.

qdrant-client refuses to work against a server more than one minor away and says
so at connect time:

    Qdrant client version 1.17.0 is incompatible with server version 1.19.0

That skew reached the integration suite once already and nothing in the unit
tests could have caught it — the agreement lived in a comment in ``pyproject.toml``
asking the next person to "bump BOTH together". This project's standing rule is
that correctness must not depend on remembering, so the agreement is read out of
the two files and compared here.

It bites in both directions, which is the point: the server pin moved DOWN
(1.19.0 → 1.17.0, from the customer's approved-image list), and a client left at
1.19 breaks exactly as loudly as a client left behind on an upgrade.
"""
from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _REPO_ROOT / "infrastructure" / "docker-compose.yml"
_PYPROJECT = _REPO_ROOT / "pyproject.toml"

_SERVER_RE = re.compile(r"^\s*image:\s*qdrant/qdrant:v(\d+)\.(\d+)\.(\d+)\s*$", re.M)
#: Deliberately matches the whole specifier, not just the floor: an unbounded
#: `>=1.17.0` resolves to the newest release, so the skew would come back on the
#: next `uv lock` with every file still looking correct.
_CLIENT_RE = re.compile(r'"qdrant-client([^"]*)"')


def _server_minor() -> tuple[int, int]:
    match = _SERVER_RE.search(_COMPOSE.read_text(encoding="utf-8"))
    assert match, "no `image: qdrant/qdrant:vX.Y.Z` in docker-compose.yml — this test reads nothing"
    return int(match.group(1)), int(match.group(2))


def _client_specifier() -> str:
    text = _PYPROJECT.read_text(encoding="utf-8")
    matches = _CLIENT_RE.findall(text)
    assert matches, "no qdrant-client constraint in pyproject.toml — this test reads nothing"
    assert len(matches) == 1, (
        f"qdrant-client is constrained in {len(matches)} places in pyproject.toml: {matches}. "
        "One constraint, one place — two can disagree."
    )
    return matches[0]


def test_the_client_floor_is_the_server_minor() -> None:
    major, minor = _server_minor()
    spec = _client_specifier()
    floor = re.search(r">=\s*(\d+)\.(\d+)", spec)
    assert floor, f"qdrant-client specifier {spec!r} has no `>=` floor to compare with the server"
    assert (int(floor.group(1)), int(floor.group(2))) == (major, minor), (
        f"qdrant-client floor is {floor.group(0)} but the stack runs qdrant "
        f"{major}.{minor}. The client refuses more than one minor of drift and fails "
        f"at connect time, not at build time. Move both together."
    )


def test_the_client_cannot_drift_upwards_on_the_next_lock() -> None:
    """A floor alone is not a pin: `uv lock` takes the newest compatible release."""
    major, minor = _server_minor()
    spec = _client_specifier()
    upper = re.search(r"<\s*(\d+)\.(\d+)", spec)
    assert upper, (
        f"qdrant-client specifier {spec!r} has no upper bound. `uv lock` would resolve it to "
        f"the newest release and re-open the skew against qdrant {major}.{minor} silently."
    )
    assert (int(upper.group(1)), int(upper.group(2))) == (major, minor + 1), (
        f"qdrant-client upper bound {upper.group(0)} does not confine the client to the "
        f"server's minor ({major}.{minor}); it should be <{major}.{minor + 1}."
    )


def test_the_floor_stays_above_the_grpcio_tools_line() -> None:
    """Below 1.15 qdrant-client declares ``grpcio-tools`` as a RUNTIME dependency.

    That drags ``setuptools`` back into every runtime image and undoes part of the
    CVE remediation (measured 2026-08-11 against a release image that had
    neither). So "just lower the client to match an old server" is not an
    available answer to a skew — the server pin has to be the thing that moves.
    """
    floor = re.search(r">=\s*(\d+)\.(\d+)", _client_specifier())
    assert floor
    assert (int(floor.group(1)), int(floor.group(2))) >= (1, 15), (
        "qdrant-client below 1.15 pulls grpcio-tools (and setuptools) into runtime images"
    )

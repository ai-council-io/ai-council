"""A poll of a dispatched review must reach the process that dispatched it.

`review_service.run_registry` holds a run as an `asyncio.Task` in ONE interpreter,
and that is deliberate: a durable store would outlive the run and go on answering
`RUNNING` about a task that no longer exists — the shape this project already names
as reporting `accepted` under the word `delivered`. The price of the choice is that
the map is per-process, so a second replica of review-service would answer `UNKNOWN`
for runs the other replica is happily working on.

That failure is invisible in every way that matters. It is INTERMITTENT (it needs
the poll to land on the other replica), it looks exactly like a run that was never
dispatched, and the caller's honest response to `UNKNOWN` — re-post, which
re-attaches by content-derived id — turns it into a merely slow review rather than
a broken one. Nothing goes red anywhere.

So review-service being single-replica stopped being incidental the moment the run
moved into that map, and this file is what makes it a declaration instead of a
memory.

## What this gate asserts, and why the obvious version of it would be vacuous

review-service carries no `deploy:` block at all, so "single replica" is a
docker-compose RUNTIME DEFAULT rather than something written down. A gate reading
"the replica count is 1" would therefore pass on a compose that lost the service
entirely, and one reading "no `deploy.replicas` key" would pass on a compose where
nothing anywhere can carry one — a broken parser, a renamed key, a file that failed
to load, or a sweep that never opened the file the key was added to. Each is green
for the wrong reason.

Hence four assertions, of which only one is the property and three are controls:

    1  analysis-worker declares `replicas: 2`     a replica count is READABLE
    2  review-service is in the base compose      a rename cannot silently pass
    3  review-service is in a NON-base file       the sweep REACHES the overlays
    4  no file gives it `deploy.replicas`         the property

Assertion 1 is free — `analysis-worker` has run at two replicas since long before
review-service existed — and it is the only thing separating this gate from one
that cannot see a replica count at all. Raised by the peer session `ai-council-4f`,
which read the property alone and pointed out it proves nothing on its own.

Assertion 3 is the same objection one level out, from the same session: the first
version of this file read `infrastructure/docker-compose.yml` and nothing else,
while the project always invokes compose with the override beside it —

    docker compose -f infrastructure/docker-compose.yml \
                   -f infrastructure/docker-compose.override.yml up -d <svc>

— and review-service has its own block there (its dev source mounts). A
`deploy.replicas` added to that block would apply to every dev stack and this file
would have stayed green. So the sweep now reads EVERY `docker-compose*.yml` in the
directory, and assertion 3 fails if it stops actually opening one that mentions the
service.

## Why the check is per-file rather than a merge

Modelling compose's merge would mean guessing which files are passed together, and
guessing wrong in the direction of a false green. Checking each file on its own
needs no such guess and is strictly stronger: whatever combination of `-f` flags an
operator picks, none of the files can contribute a replica count.

The file set is derived from the glob rather than named, so an overlay added later
falls under the gate without anyone remembering this file exists. It is deliberately
over-inclusive — `docker-compose.infra.yml` is a standalone infrastructure stack,
not an overlay of the base — because that direction of error produces a red a human
reads, not a green nobody questions.

Within a file, the YAML loader resolves `<<: *app-common`, so a `deploy:` arriving
through the anchor is visible here too. `ai-council-4f` probed that from both sides:
injected into the anchor it gives review-service a count while analysis-worker keeps
its own, and injected into review-service's own block it overrides the anchor.

## What this gate does NOT do

It does not stop anyone from scaling review-service with `docker compose up
--scale`, or from an orchestrator outside this repository. It reads files in one
directory.

Nor does it read `infrastructure/helm/ai-council/values.yaml`, which carries a
`replicaCount` per service. That is not a hole today and the reason is measured, not
assumed: neither chart directory under `infrastructure/helm/` has a `templates/` (or
any file besides `Chart.yaml`, `values.yaml` and a `.gitkeep`), so nothing renders; no
script or document in the repository invokes `helm`; and the service list in
`values.yaml` is hand-maintained — review-service is absent from it, along with four
others. If the
chart is ever revived, a `replicaCount: 2` under review-service passes this gate
silently, and closing that means reading the chart here. Raised by the peer session
`ai-council-4f`, which checked each of those four facts rather than assuming the file
was inert.

If review-service ever needs more than one replica, the answer is not to delete this
test — it is to move the registry behind something every replica can see, and then
delete it.

## Since 2026-10-23: every service that dispatches, derived (ADR-215)

The registry moved to `ai_council_shared.run_registry`, and rag-service's knowledge
import and copy dispatch through it too. The population is no longer named: it is
every service whose source subclasses `RunRegistry`, read off the AST, so a third
service that starts dispatching is held here without its author opening this file.
`test_the_population_is_derived_and_holds_the_known_answer` is the control for the
derivation itself — review-service must be found by it, or the sweep reads nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.compose_yaml import load_compose_text

_ROOT = Path(__file__).resolve().parents[3]
_INFRA = _ROOT / "infrastructure"

#: Every compose file an operator could pass to `docker compose -f`. Derived, not
#: listed: an overlay added next month is swept without its author knowing this
#: file exists.
_COMPOSE_GLOB = "docker-compose*.yml"

#: The file the release ships and the one every other is an overlay of.
_BASE = "docker-compose.yml"

#: The base of every in-process run registry a caller polls back.
_REGISTRY_BASE = "RunRegistry"

#: The service known to dispatch through it — the derivation's known answer.
_KNOWN_DISPATCHER = "review-service"


def _subclasses_the_registry(path: Path) -> bool:
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            target = base.value if isinstance(base, ast.Subscript) else base
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if name == _REGISTRY_BASE:
                return True
    return False


def _dispatching_services() -> list[str]:
    """Every service whose source keeps runs in a `RunRegistry` of its own process."""
    return sorted({
        path.relative_to(_ROOT / "services").parts[0]
        for path in (_ROOT / "services").glob("*/src/**/*.py")
        if _subclasses_the_registry(path)
    })


_DISPATCHERS = _dispatching_services()

#: A service known to be multi-replica, used as the control. If the check below
#: cannot see this one's replica count, it cannot see anybody's.
_CONTROL = "analysis-worker"
_CONTROL_REPLICAS = 2


@pytest.fixture(scope="module")
def composed() -> dict[str, dict[str, object]]:
    """Every compose file in `infrastructure/`, keyed by name, services only.

    A file that does not parse, or that parses to something other than a mapping,
    raises here rather than being skipped: a sweep allowed to drop a file quietly
    is a sweep whose green says nothing about that file.
    """
    files = sorted(_INFRA.glob(_COMPOSE_GLOB))
    assert files, f"no {_COMPOSE_GLOB} under {_INFRA} — this gate read nothing"
    out: dict[str, dict[str, object]] = {}
    for path in files:
        loaded = load_compose_text(path.read_text())
        assert isinstance(loaded, dict), f"{path} did not parse as a mapping"
        services = loaded.get("services") or {}
        assert isinstance(services, dict), f"{path} has a non-mapping `services`"
        out[path.name] = services
    return out


def _replicas(service: object) -> object:
    if not isinstance(service, dict):
        return None
    deploy = service.get("deploy")
    if not isinstance(deploy, dict):
        return None
    return deploy.get("replicas")


def test_the_control_service_is_seen_to_declare_a_replica_count(
    composed: dict[str, dict[str, object]],
) -> None:
    """Without this, "review-service declares none" is indistinguishable from
    "this check cannot read a replica count at all"."""
    base = composed[_BASE]
    assert _CONTROL in base, f"the control {_CONTROL} left {_BASE}"
    assert _replicas(base[_CONTROL]) == _CONTROL_REPLICAS, (
        f"{_CONTROL} no longer declares {_CONTROL_REPLICAS} replicas, so this file "
        "has lost its positive control — pick another multi-replica service rather "
        "than trusting the property assertion on its own"
    )


def test_the_population_is_derived_and_holds_the_known_answer() -> None:
    assert _KNOWN_DISPATCHER in _DISPATCHERS, (
        f"the derivation found {_DISPATCHERS} and not {_KNOWN_DISPATCHER}, which "
        f"subclasses {_REGISTRY_BASE} — the sweep below would read nothing"
    )


@pytest.mark.parametrize("service", _DISPATCHERS)
def test_the_service_holding_run_state_is_in_the_compose(
    composed: dict[str, dict[str, object]], service: str,
) -> None:
    """A renamed or removed service must fail here rather than pass by absence."""
    assert service in composed[_BASE]


@pytest.mark.parametrize("service", _DISPATCHERS)
def test_the_sweep_reaches_a_file_other_than_the_base(
    composed: dict[str, dict[str, object]], service: str,
) -> None:
    """The control for the sweep itself: the property below is checked in every
    compose file, and that is worth nothing unless a non-base file is really being
    opened. review-service has its own block in `docker-compose.override.yml`, which
    the project passes on every dev invocation.

    If review-service legitimately loses its overlay entry, do not delete this — it
    would leave the property reading one file again, which is the hole this test
    exists to close. Point it at another service the overlays touch, or state in the
    docstring above that overlays are out of scope and say why.
    """
    elsewhere = [
        name
        for name, services in composed.items()
        if name != _BASE and service in services
    ]
    assert elsewhere, (
        f"{service} appears in no compose file besides {_BASE}, so the "
        "per-file check below cannot be shown to read the overlays at all"
    )


@pytest.mark.parametrize("service", _DISPATCHERS)
def test_no_compose_file_gives_the_service_a_replica_count(
    composed: dict[str, dict[str, object]], service: str,
) -> None:
    """Its run registry is per-process, so a second replica answers UNKNOWN for runs
    the first one is still working on — intermittently, and looking exactly like a
    run that was never dispatched."""
    declared = {
        name: _replicas(services[service])
        for name, services in composed.items()
        if service in services and _replicas(services[service]) is not None
    }
    assert not declared, (
        f"{service} now declares a replica count in {declared}. Its "
        "dispatched runs live in an in-process map (`ai_council_shared.run_registry`), "
        "so a poll that lands on another replica reads UNKNOWN for a healthy run. "
        "Move the registry behind shared storage before scaling this service."
    )
